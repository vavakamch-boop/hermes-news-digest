"""Repository layer — data access helpers.

Keeps SQL out of business logic and makes it easy to unit-test components
that need to read/write messages and summaries.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.database.models import ApiCostLog, Message, Summary

log = get_logger("repo")


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------
async def upsert_message(session: AsyncSession, payload: dict[str, Any]) -> Message | None:
    """Insert a new message; if (channel, message_id) already exists, update
    the volatile fields (views, reactions) and leave the rest intact.

    Falls back to a portable two-step upsert when not running on Postgres.
    """
    channel = payload["channel"]
    message_id = payload["message_id"]

    dialect_name = session.bind.dialect.name if session.bind else ""
    if dialect_name == "postgresql":
        stmt = pg_insert(Message).values(**payload)
        update_cols = {
            "views": stmt.excluded.views,
            "forwards": stmt.excluded.forwards,
            "reactions": stmt.excluded.reactions,
        }
        stmt = stmt.on_conflict_do_update(
            index_elements=[Message.channel, Message.message_id],
            set_=update_cols,
        ).returning(Message)
        result = await session.execute(stmt)
        return result.scalar_one_or_none()

    # Portable path (SQLite, etc.).
    existing = await session.execute(
        select(Message).where(
            Message.channel == channel, Message.message_id == message_id
        )
    )
    obj = existing.scalar_one_or_none()
    if obj is None:
        obj = Message(**payload)
        session.add(obj)
        try:
            await session.flush()
        except IntegrityError:
            await session.rollback()
            return await upsert_message(session, payload)
        return obj

    obj.views = payload.get("views", obj.views)
    obj.forwards = payload.get("forwards", obj.forwards)
    obj.reactions = payload.get("reactions", obj.reactions)
    await session.flush()
    return obj


async def mark_filtered(
    session: AsyncSession, message_pk: int, reason: str
) -> None:
    obj = await session.get(Message, message_pk)
    if obj is None:
        return
    obj.is_filtered = True
    obj.filter_reason = reason
    await session.flush()


async def update_scoring(
    session: AsyncSession,
    message_pk: int,
    importance_score: float,
    category: str | None,
    embedding: list[float] | None,
) -> None:
    obj = await session.get(Message, message_pk)
    if obj is None:
        return
    obj.importance_score = importance_score
    if category:
        obj.category = category
    if embedding is not None:
        obj.embedding = embedding
    await session.flush()


async def get_recent_messages(
    session: AsyncSession,
    *,
    since: datetime,
    until: datetime | None = None,
    include_filtered: bool = False,
    min_importance: float | None = None,
    limit: int | None = None,
) -> Sequence[Message]:
    stmt = select(Message).where(Message.timestamp >= since)
    if until is not None:
        stmt = stmt.where(Message.timestamp <= until)
    if not include_filtered:
        stmt = stmt.where(Message.is_filtered.is_(False))
    if min_importance is not None:
        stmt = stmt.where(Message.importance_score >= min_importance)
    stmt = stmt.order_by(Message.importance_score.desc(), Message.timestamp.desc())
    if limit:
        stmt = stmt.limit(limit)
    result = await session.execute(stmt)
    return result.scalars().all()


async def get_candidates_for_dedup(
    session: AsyncSession,
    *,
    channel: str | None,
    lookback_hours: int,
    limit: int = 500,
    exclude_id: int | None = None,
) -> Sequence[Message]:
    """Return recent messages used as comparison candidates for duplicate
    detection (cleaned_text + embedding).

    ``exclude_id`` filters out the candidate currently being scored — its
    row already exists in the table (upsert happens before dedup) and
    would otherwise match itself with similarity 100.
    """
    since = datetime.now(UTC) - timedelta(hours=lookback_hours)
    stmt = (
        select(Message)
        .where(Message.timestamp >= since)
        .where(Message.cleaned_text.is_not(None))
        .where(Message.is_filtered.is_(False))
    )
    if exclude_id is not None:
        stmt = stmt.where(Message.id != exclude_id)
    if channel:
        # cross-channel duplicates are common; this branch is reserved.
        pass
    stmt = stmt.order_by(Message.timestamp.desc()).limit(limit)
    result = await session.execute(stmt)
    return result.scalars().all()


async def prune_old_messages(session: AsyncSession, *, older_than_days: int) -> int:
    """Delete messages older than ``older_than_days``. Returns rows deleted."""
    if older_than_days <= 0:
        return 0
    cutoff = datetime.now(UTC) - timedelta(days=older_than_days)
    stmt = delete(Message).where(Message.timestamp < cutoff)
    result = await session.execute(stmt)
    return result.rowcount or 0


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------
async def insert_summary(
    session: AsyncSession,
    *,
    digest_type: str,
    content: str,
    window_start: datetime,
    window_end: datetime,
    source_count: int,
    cost_usd: float,
    model: str | None,
) -> Summary:
    summary = Summary(
        type=digest_type,
        content=content,
        window_start=window_start,
        window_end=window_end,
        source_message_count=source_count,
        cost_usd=cost_usd,
        model=model,
    )
    session.add(summary)
    await session.flush()
    return summary


# ---------------------------------------------------------------------------
# Cost log
# ---------------------------------------------------------------------------
async def log_api_cost(
    session: AsyncSession,
    *,
    provider: str,
    model: str,
    operation: str,
    prompt_tokens: int,
    completion_tokens: int,
    cost_usd: float,
) -> None:
    entry = ApiCostLog(
        provider=provider,
        model=model,
        operation=operation,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        cost_usd=cost_usd,
    )
    session.add(entry)
    await session.flush()


async def total_cost_since(
    session: AsyncSession, *, since: datetime
) -> float:
    stmt = select(func.coalesce(func.sum(ApiCostLog.cost_usd), 0.0)).where(
        ApiCostLog.created_at >= since
    )
    result = await session.execute(stmt)
    return float(result.scalar_one() or 0.0)


def chunk_iter(seq: Iterable[Any], size: int) -> Iterable[list[Any]]:
    """Yield successive ``size``-sized chunks from ``seq``."""
    buf: list[Any] = []
    for item in seq:
        buf.append(item)
        if len(buf) >= size:
            yield buf
            buf = []
    if buf:
        yield buf
