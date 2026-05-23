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
from app.database.models import (
    ApiCostLog,
    Channel,
    Message,
    Summary,
    User,
    UserSubscription,
)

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
        insert_stmt = pg_insert(Message).values(**payload)
        update_cols = {
            "views": insert_stmt.excluded.views,
            "forwards": insert_stmt.excluded.forwards,
            "reactions": insert_stmt.excluded.reactions,
        }
        returning_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[Message.channel, Message.message_id],
            set_=update_cols,
        ).returning(Message)
        result = await session.execute(returning_stmt)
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
    user_id: int | None = None,
) -> Summary:
    summary = Summary(
        user_id=user_id,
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


async def get_latest_summary(
    session: AsyncSession,
    *,
    digest_type: str | None = None,
    user_id: int | None = None,
) -> Summary | None:
    """Most recent digest matching the optional ``type`` / ``user_id`` filter."""
    stmt = select(Summary)
    if digest_type is not None:
        stmt = stmt.where(Summary.type == digest_type)
    if user_id is not None:
        stmt = stmt.where(Summary.user_id == user_id)
    stmt = stmt.order_by(Summary.generated_at.desc()).limit(1)
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
async def upsert_user(
    session: AsyncSession,
    *,
    tg_chat_id: int,
    username: str | None = None,
    display_name: str | None = None,
    timezone: str | None = None,
) -> User:
    """Create the user if missing; otherwise update mutable fields."""
    existing = await session.get(User, tg_chat_id)
    if existing is None:
        existing = User(
            tg_chat_id=tg_chat_id,
            username=username,
            display_name=display_name,
            timezone=timezone or "Europe/Moscow",
        )
        session.add(existing)
        await session.flush()
        return existing
    if username is not None:
        existing.username = username
    if display_name is not None:
        existing.display_name = display_name
    if timezone is not None:
        existing.timezone = timezone
    await session.flush()
    return existing


async def get_user(session: AsyncSession, tg_chat_id: int) -> User | None:
    return await session.get(User, tg_chat_id)


async def list_users(
    session: AsyncSession, *, include_paused: bool = True
) -> Sequence[User]:
    stmt = select(User).order_by(User.created_at)
    if not include_paused:
        stmt = stmt.where(User.paused.is_(False))
    result = await session.execute(stmt)
    return result.scalars().all()


async def set_user_paused(
    session: AsyncSession, tg_chat_id: int, paused: bool
) -> bool:
    user = await session.get(User, tg_chat_id)
    if user is None:
        return False
    user.paused = paused
    await session.flush()
    return True


async def delete_user(session: AsyncSession, tg_chat_id: int) -> bool:
    user = await session.get(User, tg_chat_id)
    if user is None:
        return False
    await session.delete(user)
    await session.flush()
    return True


# ---------------------------------------------------------------------------
# Channels
# ---------------------------------------------------------------------------
def normalize_channel_username(raw: str) -> str:
    """Strip ``@``, full URLs and case for stable channel lookups.

    Accepts ``@meduzalive``, ``meduzalive``, ``https://t.me/meduzalive``,
    ``t.me/meduzalive`` and returns ``meduzalive``.
    """
    raw = (raw or "").strip()
    if not raw:
        return ""
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix) :]
            break
    raw = raw.lstrip("@").strip()
    if "?" in raw:
        raw = raw.split("?", 1)[0]
    if "/" in raw:
        raw = raw.split("/", 1)[0]
    return raw


async def upsert_channel(
    session: AsyncSession,
    *,
    username: str,
    display_name: str | None = None,
    weight: float | None = None,
    category: str | None = None,
    is_active: bool | None = None,
    joined_by_userbot: bool = False,
) -> Channel:
    """Insert a channel if missing; otherwise update only the fields the
    caller explicitly passed.

    ``weight`` / ``is_active`` are ``None`` by default precisely so we can
    distinguish "leave the existing value alone" from "set to the default
    of 1.0 / True". The first time a channel appears we still want
    sensible defaults, hence the inline fallbacks inside the ``Channel(...)``
    constructor.
    """
    norm = normalize_channel_username(username)
    if not norm:
        raise ValueError("channel username cannot be empty")
    stmt = select(Channel).where(func.lower(Channel.username) == norm.lower())
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing is None:
        existing = Channel(
            username=norm,
            display_name=display_name,
            weight=weight if weight is not None else 1.0,
            category=category,
            is_active=is_active if is_active is not None else True,
            joined_by_userbot=joined_by_userbot,
        )
        session.add(existing)
        await session.flush()
        return existing
    if display_name is not None:
        existing.display_name = display_name
    if weight is not None:
        existing.weight = weight
    if category is not None:
        existing.category = category
    if is_active is not None:
        existing.is_active = is_active
    if joined_by_userbot:
        existing.joined_by_userbot = True
    await session.flush()
    return existing


async def get_channel(
    session: AsyncSession, username: str
) -> Channel | None:
    norm = normalize_channel_username(username)
    if not norm:
        return None
    stmt = select(Channel).where(func.lower(Channel.username) == norm.lower())
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_channels(
    session: AsyncSession, *, only_active: bool = True
) -> Sequence[Channel]:
    stmt = select(Channel).order_by(Channel.username)
    if only_active:
        stmt = stmt.where(Channel.is_active.is_(True))
    result = await session.execute(stmt)
    return result.scalars().all()


async def list_active_channel_usernames(session: AsyncSession) -> list[str]:
    rows = await list_channels(session, only_active=True)
    return [c.username for c in rows]


async def set_channel_active(
    session: AsyncSession, username: str, is_active: bool
) -> bool:
    ch = await get_channel(session, username)
    if ch is None:
        return False
    ch.is_active = is_active
    await session.flush()
    return True


# ---------------------------------------------------------------------------
# Subscriptions
# ---------------------------------------------------------------------------
async def add_subscription(
    session: AsyncSession, *, user_id: int, channel_id: int
) -> bool:
    """Idempotent subscribe. Returns ``True`` if a new row was inserted."""
    existing = await session.get(UserSubscription, (user_id, channel_id))
    if existing is not None:
        return False
    session.add(UserSubscription(user_id=user_id, channel_id=channel_id))
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        return False
    return True


async def remove_subscription(
    session: AsyncSession, *, user_id: int, channel_id: int
) -> bool:
    existing = await session.get(UserSubscription, (user_id, channel_id))
    if existing is None:
        return False
    await session.delete(existing)
    await session.flush()
    return True


async def list_user_subscriptions(
    session: AsyncSession, user_id: int
) -> Sequence[Channel]:
    """Channels a user is subscribed to (ordered by username)."""
    stmt = (
        select(Channel)
        .join(UserSubscription, UserSubscription.channel_id == Channel.id)
        .where(UserSubscription.user_id == user_id)
        .order_by(Channel.username)
    )
    result = await session.execute(stmt)
    return result.scalars().all()


async def list_subscribers(
    session: AsyncSession, channel_username: str
) -> Sequence[User]:
    """Users subscribed to ``channel_username``."""
    norm = normalize_channel_username(channel_username)
    stmt = (
        select(User)
        .join(UserSubscription, UserSubscription.user_id == User.tg_chat_id)
        .join(Channel, Channel.id == UserSubscription.channel_id)
        .where(func.lower(Channel.username) == norm.lower())
    )
    result = await session.execute(stmt)
    return result.scalars().all()


async def get_recent_messages_for_user(
    session: AsyncSession,
    *,
    user_id: int,
    since: datetime,
    until: datetime | None = None,
    include_filtered: bool = False,
    min_importance: float | None = None,
    limit: int | None = None,
) -> Sequence[Message]:
    """Like :func:`get_recent_messages` but restricted to the channels
    the given user is subscribed to."""
    subq = (
        select(Channel.username)
        .join(UserSubscription, UserSubscription.channel_id == Channel.id)
        .where(UserSubscription.user_id == user_id)
        .where(Channel.is_active.is_(True))
    ).subquery()
    stmt = (
        select(Message)
        .where(Message.timestamp >= since)
        .where(Message.channel.in_(select(subq.c.username)))
    )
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
