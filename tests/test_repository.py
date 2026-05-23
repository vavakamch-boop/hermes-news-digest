"""Repository helpers for users, channels and subscriptions.

These tests use an in-memory SQLite database wired through SQLAlchemy
async; the production code path is identical (Postgres) save for the
``ON CONFLICT`` clause in :func:`upsert_message`, which has its own
portable fallback branch.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.database.base import Base
from app.database.repository import (
    add_subscription,
    delete_user,
    get_channel,
    get_recent_messages_for_user,
    get_user,
    list_channels,
    list_subscribers,
    list_user_subscriptions,
    list_users,
    normalize_channel_username,
    remove_subscription,
    set_user_paused,
    upsert_channel,
    upsert_message,
    upsert_user,
)


@pytest_asyncio.fixture()
async def session() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("@meduzalive", "meduzalive"),
        ("meduzalive", "meduzalive"),
        ("https://t.me/meduzalive", "meduzalive"),
        ("http://t.me/meduzalive", "meduzalive"),
        ("t.me/meduzalive", "meduzalive"),
        ("https://t.me/meduzalive/1234", "meduzalive"),
        ("https://t.me/meduzalive?single", "meduzalive"),
        ("  @MeduzaLive  ", "MeduzaLive"),
        ("", ""),
        (None, ""),
    ],
)
def test_normalize_channel_username(raw: str | None, expected: str) -> None:
    assert normalize_channel_username(raw or "") == expected


@pytest.mark.asyncio
async def test_upsert_user_is_idempotent(session: AsyncSession) -> None:
    u1 = await upsert_user(
        session, tg_chat_id=42, username="alice", timezone="Europe/Moscow"
    )
    u2 = await upsert_user(
        session, tg_chat_id=42, username="alice2", timezone="Europe/Berlin"
    )
    assert u1.tg_chat_id == u2.tg_chat_id == 42
    assert u2.username == "alice2"
    assert u2.timezone == "Europe/Berlin"

    users = await list_users(session)
    assert [u.tg_chat_id for u in users] == [42]


@pytest.mark.asyncio
async def test_pause_resume_and_delete_user(session: AsyncSession) -> None:
    await upsert_user(session, tg_chat_id=7)
    assert await set_user_paused(session, 7, True) is True
    user = await get_user(session, 7)
    assert user is not None and user.paused is True
    assert await set_user_paused(session, 7, False) is True
    assert (await get_user(session, 7)).paused is False
    assert await delete_user(session, 7) is True
    assert await get_user(session, 7) is None
    # Idempotency: deleting twice returns False.
    assert await delete_user(session, 7) is False


@pytest.mark.asyncio
async def test_upsert_channel_normalises_and_updates(session: AsyncSession) -> None:
    c1 = await upsert_channel(
        session, username="@meduzalive", display_name="Meduza", weight=1.5
    )
    c2 = await upsert_channel(
        session,
        username="https://t.me/meduzalive",
        display_name="Meduza LIVE",
    )
    assert c1.id == c2.id
    assert c2.display_name == "Meduza LIVE"
    assert c2.weight == 1.5  # not overwritten because we did not pass weight=

    assert (await get_channel(session, "@meduzalive")).id == c1.id
    assert (await get_channel(session, "t.me/meduzalive")).id == c1.id
    assert await get_channel(session, "@nonexistent") is None


@pytest.mark.asyncio
async def test_list_channels_filters_inactive(session: AsyncSession) -> None:
    a = await upsert_channel(session, username="@alpha", is_active=True)
    b = await upsert_channel(session, username="@beta", is_active=False)
    active = await list_channels(session, only_active=True)
    assert [c.id for c in active] == [a.id]
    everything = await list_channels(session, only_active=False)
    assert {c.id for c in everything} == {a.id, b.id}


@pytest.mark.asyncio
async def test_subscriptions_and_per_user_messages(session: AsyncSession) -> None:
    await upsert_user(session, tg_chat_id=1, username="primary")
    await upsert_user(session, tg_chat_id=2, username="secondary")
    meduza = await upsert_channel(session, username="@meduzalive")
    bbc = await upsert_channel(session, username="@bbcrussian")
    sota = await upsert_channel(session, username="@sotaproject")

    assert await add_subscription(session, user_id=1, channel_id=meduza.id) is True
    # Idempotent.
    assert await add_subscription(session, user_id=1, channel_id=meduza.id) is False
    assert await add_subscription(session, user_id=1, channel_id=bbc.id) is True
    assert await add_subscription(session, user_id=2, channel_id=sota.id) is True

    subs1 = await list_user_subscriptions(session, 1)
    assert sorted(c.username for c in subs1) == ["bbcrussian", "meduzalive"]
    subs2 = await list_user_subscriptions(session, 2)
    assert [c.username for c in subs2] == ["sotaproject"]

    subscribers_meduza = await list_subscribers(session, "meduzalive")
    assert [u.tg_chat_id for u in subscribers_meduza] == [1]

    # Now insert some messages and ensure per-user queries respect subs.
    now = datetime.now(UTC)
    for i, channel in enumerate(["meduzalive", "bbcrussian", "sotaproject"]):
        await upsert_message(
            session,
            {
                "channel": channel,
                "message_id": 1000 + i,
                "text": f"hello {channel}",
                "cleaned_text": f"hello {channel}",
                "timestamp": now,
                "views": 100 + i,
                "forwards": 1,
                "reactions": None,
                "media_meta": None,
                "category": None,
                "is_filtered": False,
                "filter_reason": None,
                "importance_score": 2.0,
            },
        )

    user1_msgs = await get_recent_messages_for_user(
        session,
        user_id=1,
        since=now.replace(hour=0, minute=0, second=0, microsecond=0),
    )
    assert sorted(m.channel for m in user1_msgs) == ["bbcrussian", "meduzalive"]

    user2_msgs = await get_recent_messages_for_user(
        session,
        user_id=2,
        since=now.replace(hour=0, minute=0, second=0, microsecond=0),
    )
    assert [m.channel for m in user2_msgs] == ["sotaproject"]

    # Removing a subscription propagates to the per-user query.
    assert await remove_subscription(session, user_id=1, channel_id=bbc.id) is True
    user1_after = await get_recent_messages_for_user(
        session,
        user_id=1,
        since=now.replace(hour=0, minute=0, second=0, microsecond=0),
    )
    assert [m.channel for m in user1_after] == ["meduzalive"]
