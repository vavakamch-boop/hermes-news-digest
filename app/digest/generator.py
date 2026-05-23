"""Digest generator: orchestrates DB → LLM → DB persistence.

Two entry points are exposed:

- :meth:`DigestGenerator.morning` — sweep of the last N hours (default 12),
- :meth:`DigestGenerator.evening` — daily aggregate with trend detection.

Both methods return a :class:`DigestResult`, which the delivery bot can
publish to Telegram.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.ai.openrouter import OpenRouterClient, estimate_cost
from app.ai.prompts import (
    EVENING_USER_PROMPT,
    MORNING_USER_PROMPT,
    SYSTEM_PROMPT,
)
from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.base import session_scope
from app.database.models import Message
from app.database.repository import (
    get_recent_messages,
    get_recent_messages_for_user,
    insert_summary,
    log_api_cost,
)
from app.digest.trends import cluster_messages, top_keywords

log = get_logger("digest")


@dataclass(slots=True)
class DigestResult:
    """Result of running a digest.

    ``user_id`` is the Hermes user the digest was personalised for, or
    ``None`` for the global / un-personalised variant.
    """

    type: str
    content: str
    window_start: datetime
    window_end: datetime
    source_message_count: int
    cost_usd: float
    model: str
    user_id: int | None = None


class DigestGenerator:
    """High-level digest orchestrator."""

    def __init__(self, client: OpenRouterClient | None = None) -> None:
        self._client = client
        self._owns_client = client is None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def __aenter__(self) -> DigestGenerator:
        if self._client is None:
            self._client = OpenRouterClient()
            await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    def _ensure_client(self) -> OpenRouterClient:
        if self._client is None:
            raise RuntimeError("DigestGenerator must be used as async context manager")
        return self._client

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    async def morning(
        self,
        *,
        now: datetime | None = None,
        user_id: int | None = None,
    ) -> DigestResult:
        settings = get_settings().app
        end = now or datetime.now(UTC)
        start = end - timedelta(hours=settings.digest.morning_lookback_hours)
        return await self._generate(
            digest_type="morning",
            window_start=start,
            window_end=end,
            prompt_template=MORNING_USER_PROMPT,
            include_trends=False,
            user_id=user_id,
        )

    async def evening(
        self,
        *,
        now: datetime | None = None,
        user_id: int | None = None,
    ) -> DigestResult:
        settings = get_settings().app
        end = now or datetime.now(UTC)
        start = end - timedelta(hours=settings.digest.evening_lookback_hours)
        return await self._generate(
            digest_type="evening",
            window_start=start,
            window_end=end,
            prompt_template=EVENING_USER_PROMPT,
            include_trends=True,
            user_id=user_id,
        )

    # ------------------------------------------------------------------
    # Core generation
    # ------------------------------------------------------------------
    async def _generate(
        self,
        *,
        digest_type: str,
        window_start: datetime,
        window_end: datetime,
        prompt_template: str,
        include_trends: bool,
        user_id: int | None = None,
    ) -> DigestResult:
        full_settings = get_settings()
        settings = full_settings.app
        cfg = settings.digest
        ai_cfg = settings.ai
        # LLM_CHAT_MODEL env var overrides the YAML chat_model.
        chat_model = full_settings.env.llm_chat_model or ai_cfg.chat_model

        async with session_scope() as session:
            if user_id is None:
                messages: Sequence[Message] = await get_recent_messages(
                    session,
                    since=window_start,
                    until=window_end,
                    include_filtered=False,
                    min_importance=settings.scoring.digest_threshold,
                    limit=cfg.max_messages_per_digest,
                )
            else:
                messages = await get_recent_messages_for_user(
                    session,
                    user_id=user_id,
                    since=window_start,
                    until=window_end,
                    include_filtered=False,
                    min_importance=settings.scoring.digest_threshold,
                    limit=cfg.max_messages_per_digest,
                )

        log.info(
            "Building {} digest: {} -> {} ({} messages)",
            digest_type,
            window_start.isoformat(),
            window_end.isoformat(),
            len(messages),
        )

        if not messages:
            empty = (
                f"_За окно {window_start:%Y-%m-%d %H:%M}–{window_end:%Y-%m-%d %H:%M} UTC_\n\n"
                "Существенных новостей за этот период не зафиксировано."
            )
            await self._persist_summary(
                digest_type,
                empty,
                window_start,
                window_end,
                0,
                0.0,
                chat_model,
                user_id=user_id,
            )
            return DigestResult(
                type=digest_type,
                content=empty,
                window_start=window_start,
                window_end=window_end,
                source_message_count=0,
                cost_usd=0.0,
                model=chat_model,
                user_id=user_id,
            )

        messages_block = self._format_messages_block(
            messages, max_chars=ai_cfg.max_context_chars
        )

        user_prompt = prompt_template.format(
            hours=int((window_end - window_start).total_seconds() // 3600),
            window_start=window_start.strftime("%Y-%m-%d %H:%M"),
            window_end=window_end.strftime("%Y-%m-%d %H:%M"),
            count=len(messages),
            messages_block=messages_block,
        )

        if include_trends:
            trend_block = self._build_trend_block(messages)
            if trend_block:
                user_prompt += "\n\nКонтекст для аналитики (не повторяй дословно):\n" + trend_block

        client = self._ensure_client()
        response = await client.chat(
            model=chat_model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=ai_cfg.temperature,
            max_tokens=ai_cfg.max_output_tokens,
        )

        content = client.extract_text(response).strip()
        usage = client.extract_usage(response)
        cost = estimate_cost(
            chat_model, usage["prompt_tokens"], usage["completion_tokens"]
        )

        log.info(
            "Generated {} digest: {} chars, tokens={}, est_cost=${:.4f}",
            digest_type,
            len(content),
            usage["total_tokens"],
            cost,
        )

        await self._persist_summary(
            digest_type,
            content,
            window_start,
            window_end,
            len(messages),
            cost,
            chat_model,
            usage=usage,
            user_id=user_id,
        )

        return DigestResult(
            type=digest_type,
            content=content,
            window_start=window_start,
            window_end=window_end,
            source_message_count=len(messages),
            cost_usd=cost,
            model=chat_model,
            user_id=user_id,
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _format_messages_block(
        messages: Sequence[Message], *, max_chars: int
    ) -> str:
        lines: list[str] = []
        used = 0
        for idx, m in enumerate(messages, start=1):
            text = (m.cleaned_text or m.text or "").strip()
            if not text:
                continue
            link = f"https://t.me/{m.channel}/{m.message_id}"
            line = (
                f"[#{idx}] (channel={m.channel}, score={m.importance_score:.2f}, "
                f"link={link}) {text}"
            )
            if used + len(line) > max_chars:
                lines.append("[…truncated…]")
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines)

    @staticmethod
    def _build_trend_block(messages: Sequence[Message]) -> str:
        texts = [(m.cleaned_text or m.text or "") for m in messages]
        embeddings = [m.embedding for m in messages if m.embedding] or None
        cluster_input_embeddings = (
            [m.embedding or [] for m in messages] if embeddings else None
        )
        clusters = cluster_messages(
            texts,
            embeddings=cluster_input_embeddings,
        )
        notable = [c for c in clusters if len(c.members) >= 2]
        keywords = top_keywords(texts, top_k=8)

        parts: list[str] = []
        if notable:
            parts.append("Кластеры повторяющихся тем (число постов):")
            for cluster in notable[:5]:
                leader_text = texts[cluster.leader_idx][:80].replace("\n", " ")
                parts.append(f"- {len(cluster.members)}× — {leader_text}")
        if keywords:
            parts.append(
                "Топ-слова: " + ", ".join(f"{w}({n})" for w, n in keywords)
            )
        return "\n".join(parts)

    @staticmethod
    async def _persist_summary(
        digest_type: str,
        content: str,
        window_start: datetime,
        window_end: datetime,
        source_count: int,
        cost: float,
        model: str,
        *,
        usage: dict[str, int] | None = None,
        user_id: int | None = None,
    ) -> None:
        async with session_scope() as session:
            await insert_summary(
                session,
                digest_type=digest_type,
                content=content,
                window_start=window_start,
                window_end=window_end,
                source_count=source_count,
                cost_usd=cost,
                model=model,
                user_id=user_id,
            )
            if usage:
                await log_api_cost(
                    session,
                    provider="openrouter",
                    model=model,
                    operation=f"digest:{digest_type}",
                    prompt_tokens=usage["prompt_tokens"],
                    completion_tokens=usage["completion_tokens"],
                    cost_usd=cost,
                )
