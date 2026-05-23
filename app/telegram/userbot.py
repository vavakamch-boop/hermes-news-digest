"""Telethon userbot that listens to the channels stored in the DB.

For each new message we:

1. Build a :class:`Candidate` (cleans the text, extracts metadata).
2. Run the synchronous filter pipeline.
3. Run fuzzy + embedding deduplication against recent messages.
4. Compute an importance score.
5. Persist the message (and metadata) in Postgres.

The set of channels we listen to is sourced from the ``channels`` table
at startup. The CLI publishes ``channels.add`` / ``channels.remove``
events on the ``hermes:channels`` Redis channel; the userbot reacts to
them live (joining/leaving public channels via Telethon and updating its
in-memory allowlist) so the operator never has to restart the daemon
after a subscription change.

The client auto-reconnects via Telethon's built-in resilience plus an
outer supervisor coroutine that restarts the connection after fatal
errors.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from telethon import TelegramClient, events
from telethon.errors import (
    AuthKeyDuplicatedError,
    AuthKeyUnregisteredError,
    ChannelPrivateError,
    FloodWaitError,
    RPCError,
    UsernameInvalidError,
    UsernameNotOccupiedError,
)
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.types import Message as TLMessage

from app.ai.embeddings import embed_texts
from app.ai.openrouter import OpenRouterClient
from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.redis_client import get_redis
from app.database.base import session_scope
from app.database.repository import (
    get_candidates_for_dedup,
    list_active_channel_usernames,
    mark_filtered,
    normalize_channel_username,
    update_scoring,
    upsert_channel,
    upsert_message,
)
from app.digest.scoring import ScoringInput, compute_importance
from app.filters.pipeline import FilterPipeline, candidate_from_raw

log = get_logger("userbot")

CHANNEL_EVENTS_KEY = "hermes:channels"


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
    ) -> None:
        settings = get_settings()
        self._settings = settings
        self._enable_embeddings = (
            enable_embeddings
            and bool(settings.env.openrouter_api_key)
            and not settings.env.llm_disable_embeddings
        )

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
        # ``_known_channels`` is the live in-memory allowlist of channel
        # usernames (lowercased) we accept messages from. It is reloaded
        # from the DB on startup and mutated by ``_handle_channel_event``.
        self._known_channels: set[str] = set()
        self._stop_event = asyncio.Event()
        self._listener_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> None:
        """Connect, register handlers, and run until ``stop()`` is called."""
        await self._client.start(phone=self._settings.env.tg_phone or None)

        # Load the current allowlist from the DB. We intentionally subscribe
        # to *all* dialogs (no ``chats=`` filter) and filter in the handler
        # so new channels added at runtime via ``channels add`` are picked
        # up without re-registering the handler.
        await self._reload_channels_from_db()
        log.info(
            "Telethon connected (user={} channels={})",
            (await self._client.get_me()).id,
            sorted(self._known_channels),
        )

        @self._client.on(events.NewMessage())
        async def _on_new_message(event: events.NewMessage.Event) -> None:
            try:
                await self._handle_event(event)
            except Exception as e:
                log.exception("Failed to handle message: {}", e)

        self._listener_task = asyncio.create_task(
            self._listen_for_channel_events(), name="channel-events"
        )

        # Supervisor loop: stay connected, log reconnects, exit on stop_event.
        await self._supervise()

    async def stop(self) -> None:
        self._stop_event.set()
        if self._listener_task is not None:
            self._listener_task.cancel()
            try:
                await self._listener_task
            except (asyncio.CancelledError, Exception):
                pass
            self._listener_task = None
        if self._openrouter is not None:
            await self._openrouter.aclose()
            self._openrouter = None
        if self._client.is_connected():
            await self._client.disconnect()

    # ------------------------------------------------------------------
    # Channel allowlist & hot-reload
    # ------------------------------------------------------------------
    async def _reload_channels_from_db(self) -> None:
        async with session_scope() as session:
            names = await list_active_channel_usernames(session)
        self._known_channels = {n.lower() for n in names}

    async def _listen_for_channel_events(self) -> None:
        """Subscribe to Redis pub/sub for ``channels.add``/``channels.remove``.

        Each event payload is a JSON object like
        ``{"action": "add", "username": "sotaproject"}``. We update the
        in-memory allowlist and, for ``add``, attempt to ``JoinChannel``
        so the userbot starts receiving messages immediately.
        """
        try:
            redis = get_redis()
        except Exception as e:
            log.warning("Redis unavailable; channel hot-reload disabled ({})", e)
            return

        pubsub = redis.pubsub()
        try:
            await pubsub.subscribe(CHANNEL_EVENTS_KEY)
            log.info("Subscribed to {} for channel hot-reload", CHANNEL_EVENTS_KEY)
            while not self._stop_event.is_set():
                msg = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=1.0
                )
                if msg is None:
                    continue
                try:
                    payload = json.loads(msg.get("data") or "{}")
                except (ValueError, TypeError):
                    log.warning("Ignoring malformed channel event: {}", msg)
                    continue
                await self._handle_channel_event(payload)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("Channel event listener stopped: {}", e)
        finally:
            try:
                await pubsub.unsubscribe(CHANNEL_EVENTS_KEY)
                await pubsub.close()
            except Exception:
                pass

    async def _handle_channel_event(self, payload: dict[str, Any]) -> None:
        action = (payload.get("action") or "").lower()
        username = normalize_channel_username(payload.get("username") or "")
        if not username:
            return
        if action == "add":
            self._known_channels.add(username.lower())
            joined = await self._try_join_channel(username)
            log.info(
                "Channel event: add @{} (joined_by_userbot={})", username, joined
            )
        elif action == "remove":
            self._known_channels.discard(username.lower())
            log.info("Channel event: remove @{}", username)
        elif action == "reload":
            await self._reload_channels_from_db()
            log.info(
                "Channel event: reload — allowlist now {}",
                sorted(self._known_channels),
            )

    async def _try_join_channel(self, username: str) -> bool:
        """Best-effort ``JoinChannel``. Returns whether the userbot is now a
        member of the channel.

        Already-joined / private / nonexistent channels are swallowed and
        logged so a bad ``channels add`` never crashes the daemon.
        """
        try:
            await self._client(JoinChannelRequest(username))
        except FloodWaitError as e:
            log.warning("FloodWait while joining @{}: {}s", username, e.seconds)
            return False
        except (
            ChannelPrivateError,
            UsernameInvalidError,
            UsernameNotOccupiedError,
        ) as e:
            log.warning("Cannot join @{}: {}", username, e.__class__.__name__)
            return False
        except RPCError as e:
            # ``USER_ALREADY_PARTICIPANT`` / similar — already a member.
            log.debug("Join @{} RPC: {}", username, e)
        except Exception as e:
            log.warning("Unexpected join error for @{}: {}", username, e)
            return False
        async with session_scope() as session:
            await upsert_channel(
                session, username=username, joined_by_userbot=True
            )
        return True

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
        # Filter against the live allowlist. Without this the userbot would
        # ingest *every* chat the underlying TG account is a member of,
        # which would dilute the digest with personal/work messages.
        if channel.lower() not in self._known_channels:
            return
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

        # 3. Touch ``channels.last_seen_at`` opportunistically — the CLI
        #    surfaces it in ``stats`` so the operator can spot a silent
        #    channel quickly.
        try:
            async with session_scope() as session:
                await upsert_channel(
                    session,
                    username=candidate.channel,
                    is_active=True,
                )
        except Exception:  # never block ingestion on bookkeeping
            pass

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
