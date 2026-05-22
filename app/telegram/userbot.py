"""Telethon userbot that listens to the configured channels.

For each new message we:
1. Build a :class:`Candidate` (cleans the text, extracts metadata).
2. Run the synchronous filter pipeline.
3. Run fuzzy + embedding deduplication against recent messages.
4. Compute an importance score.
5. Persist the message (and metadata) in Postgres.

The client auto-reconnects via Telethon's built-in resilience plus an outer
supervisor coroutine that restarts the connection after fatal errors.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from telethon import TelegramClient, events
from telethon.errors import (
    AuthKeyDuplicatedError,
    AuthKeyUnregisteredError,
    FloodWaitError,
    RPCError,
)
from telethon.tl.types import Message as TLMessage

from app.ai.embeddings import embed_texts
from app.ai.openrouter import OpenRouterClient
from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.base import session_scope
from app.database.repository import (
    get_candidates_for_dedup,
    mark_filtered,
    update_scoring,
    upsert_message,
)
from app.digest.scoring import ScoringInput, compute_importance
from app.filters.pipeline import FilterPipeline, candidate_from_raw

if TYPE_CHECKING:
    from app.bot.delivery import DigestDeliveryBot

log = get_logger("userbot")


class TelegramUserBot:
    """Telethon-based listener.

    Parameters
    ----------
    session_path:
        Path / name of the Telethon session file. Defaults to
        ``sessions/<TG_SESSION_NAME>``.
    enable_embeddings:
        Whether to compute embeddings for every accepted message. When the
        LLM API key is missing — or ``LLM_DISABLE_EMBEDDINGS=true`` — this
        is silently disabled and the pipeline falls back to fuzzy dedup
        only.
    """

    def __init__(
        self,
        session_path: str | None = None,
        *,
        enable_embeddings: bool = True,
        feed_publisher: DigestDeliveryBot | None = None,
    ) -> None:
        settings = get_settings()
        self._settings = settings
        self._enable_embeddings = (
            enable_embeddings
            and bool(settings.env.openrouter_api_key)
            and not settings.env.llm_disable_embeddings
        )
        self._feed_publisher = feed_publisher

        if settings.env.tg_api_id is None or not settings.env.tg_api_hash:
            raise RuntimeError("TG_API_ID / TG_API_HASH must be set to start userbot")

        session_path = session_path or f"sessions/{settings.env.tg_session_name}"
        self._client = TelegramClient(
            session_path,
            settings.env.tg_api_id,
            settings.env.tg_api_hash,
            auto_reconnect=True,
            connection_retries=10,
            retry_delay=5,
            request_retries=5,
        )
        self._filters = FilterPipeline(settings.app)
        self._openrouter: OpenRouterClient | None = None
        self._channels = [c.username for c in settings.app.channels]
        self._stop_event = asyncio.Event()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> None:
        """Connect, register handlers, and run until ``stop()`` is called."""
        await self._client.start(phone=self._settings.env.tg_phone or None)
        log.info("Telethon connected (user={} channels={})",
                 (await self._client.get_me()).id, self._channels)

        @self._client.on(events.NewMessage(chats=self._channels or None))
        async def _on_new_message(event: events.NewMessage.Event) -> None:
            try:
                await self._handle_event(event)
            except Exception as e:
                log.exception("Failed to handle message: {}", e)

        # Supervisor loop: stay connected, log reconnects, exit on stop_event.
        await self._supervise()

    async def stop(self) -> None:
        self._stop_event.set()
        if self._openrouter is not None:
            await self._openrouter.aclose()
            self._openrouter = None
        if self._client.is_connected():
            await self._client.disconnect()

    async def _supervise(self) -> None:
        """Outer-loop reconnect/backoff in case Telethon's auto-reconnect
        gives up (e.g. on AuthKeyDuplicatedError)."""
        backoff = 5.0
        while not self._stop_event.is_set():
            try:
                await self._client.run_until_disconnected()
                if self._stop_event.is_set():
                    break
                log.warning("Telethon disconnected — reconnecting in {}s", backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 300.0)
                await self._client.connect()
            except (AuthKeyDuplicatedError, AuthKeyUnregisteredError) as e:
                log.error("Telethon auth key invalid: {} — stopping", e)
                break
            except FloodWaitError as e:
                log.warning("FloodWait: sleeping {}s", e.seconds)
                await asyncio.sleep(e.seconds + 1)
            except RPCError as e:
                log.error("Telethon RPC error: {}", e)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 300.0)

    # ------------------------------------------------------------------
    # Event handling
    # ------------------------------------------------------------------
    async def _handle_event(self, event: events.NewMessage.Event) -> None:
        msg: TLMessage = event.message
        if msg is None:
            return

        channel = await self._resolve_channel_name(event)
        candidate = candidate_from_raw(
            channel=channel,
            message_id=msg.id,
            text=msg.message,
            timestamp=msg.date,
            views=int(getattr(msg, "views", 0) or 0),
            forwards=int(getattr(msg, "forwards", 0) or 0),
            reactions=self._extract_reactions(msg),
            media_meta=self._extract_media_meta(msg),
        )

        # 1. Synchronous filters
        sync_result = self._filters.synchronous_check(candidate)
        # Persist all messages so we have a complete audit trail, but mark
        # filtered ones up-front so they don't reach digests.
        payload: dict[str, Any] = {
            "channel": candidate.channel,
            "message_id": candidate.message_id,
            "text": candidate.text,
            "cleaned_text": candidate.cleaned_text,
            "timestamp": candidate.timestamp,
            "views": candidate.views,
            "forwards": candidate.forwards,
            "reactions": candidate.reactions,
            "media_meta": candidate.media_meta,
            "category": self._settings.app.channel_category(candidate.channel),
            "is_filtered": not sync_result.accepted,
            "filter_reason": sync_result.reason,
        }

        async with session_scope() as session:
            obj = await upsert_message(session, payload)

        if not sync_result.accepted or obj is None:
            log.debug(
                "Dropped {} #{} ({})",
                candidate.channel,
                candidate.message_id,
                sync_result.reason,
            )
            return

        # 2. Duplicate detection (fuzzy + semantic).
        await self._dedup_and_score(obj.id, candidate)

    async def _dedup_and_score(self, message_pk: int, candidate: Any) -> None:
        settings = self._settings.app
        async with session_scope() as session:
            recent = await get_candidates_for_dedup(
                session,
                channel=None,
                lookback_hours=settings.filters.duplicate_lookback_hours,
                limit=500,
                exclude_id=message_pk,
            )

        recent_texts = [r.cleaned_text or "" for r in recent]
        recent_embeddings = [r.embedding for r in recent if r.embedding]

        if self._filters.is_fuzzy_duplicate(candidate, recent_texts):
            async with session_scope() as session:
                await mark_filtered(session, message_pk, "fuzzy_duplicate")
            return

        # Compute embedding (best-effort).
        embedding: list[float] | None = None
        if self._enable_embeddings:
            try:
                if self._openrouter is None:
                    self._openrouter = OpenRouterClient()
                vectors = await embed_texts(
                    self._openrouter,
                    [candidate.cleaned_text],
                    operation="ingest_embedding",
                )
                if vectors:
                    embedding = vectors[0]
            except Exception as e:
                log.warning("Embedding failed: {}", e)

        if embedding is not None:
            candidate.embedding = embedding
            if self._filters.is_semantic_duplicate(candidate, recent_embeddings):
                async with session_scope() as session:
                    await mark_filtered(session, message_pk, "semantic_duplicate")
                return

        # 3. Importance scoring.
        score = compute_importance(
            ScoringInput(
                cleaned_text=candidate.cleaned_text,
                channel=candidate.channel,
                views=candidate.views,
                forwards=candidate.forwards,
                reactions=candidate.reactions,
                ai_relevance=0.0,
            ),
            config=settings,
        )

        async with session_scope() as session:
            await update_scoring(
                session,
                message_pk,
                importance_score=score,
                category=settings.channel_category(candidate.channel),
                embedding=embedding,
            )
        log.debug(
            "Stored {} #{} (score={:.2f})",
            candidate.channel,
            candidate.message_id,
            score,
        )

        # 4. Live-feed publish (best-effort; never blocks ingestion).
        await self._maybe_publish_feed(candidate, score)

    async def _maybe_publish_feed(self, candidate: Any, score: float) -> None:
        """Forward an accepted message to the feed channel if configured.

        The publisher is gated on:
        - the bot wrapper being passed to the userbot,
        - ``FEED_CHAT_ID`` being set,
        - ``feed.enabled`` in YAML config,
        - the candidate's importance ≥ ``feed.min_importance``.
        """
        publisher = self._feed_publisher
        if publisher is None or not publisher.feed_chat_id:
            return
        feed_cfg = self._settings.app.feed
        if not feed_cfg.enabled or score < feed_cfg.min_importance:
            return
        try:
            await publisher.publish_to_feed(
                channel=candidate.channel,
                message_id=candidate.message_id,
                text=candidate.text or candidate.cleaned_text or "",
                max_text_length=feed_cfg.max_text_length,
            )
        except Exception as e:
            log.warning(
                "Feed publish swallowed exception for {}/{}: {}",
                candidate.channel,
                candidate.message_id,
                e,
            )

    # ------------------------------------------------------------------
    # Telethon helpers
    # ------------------------------------------------------------------
    async def _resolve_channel_name(
        self, event: events.NewMessage.Event
    ) -> str:
        try:
            entity = await event.get_chat()
        except Exception:
            return f"id:{event.chat_id}"
        username = getattr(entity, "username", None)
        if username:
            return username
        title = getattr(entity, "title", None)
        return title or f"id:{event.chat_id}"

    @staticmethod
    def _extract_reactions(msg: TLMessage) -> dict[str, Any] | None:
        reactions = getattr(msg, "reactions", None)
        if reactions is None:
            return None
        out: dict[str, Any] = {}
        results = getattr(reactions, "results", None) or []
        total = 0
        for r in results:
            reaction = getattr(r, "reaction", None)
            emoticon = getattr(reaction, "emoticon", None) if reaction else None
            count = int(getattr(r, "count", 0) or 0)
            if emoticon:
                out[emoticon] = count
            total += count
        out["_total"] = total
        return out or None

    @staticmethod
    def _extract_media_meta(msg: TLMessage) -> dict[str, Any] | None:
        media = getattr(msg, "media", None)
        if media is None:
            return None
        return {"type": type(media).__name__}
