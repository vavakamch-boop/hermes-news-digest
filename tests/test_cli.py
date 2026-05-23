"""End-to-end CLI tests.

We exercise ``app.cli`` through Click's ``CliRunner`` against an
in-memory SQLite database. The Redis and LLM dependencies are patched
out so the CLI works hermetically — the goal here is to verify the
contract Hermes will rely on (exit codes, ``--json`` shape, error
``code`` values) rather than the underlying digest content.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from click.testing import CliRunner
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.database.base import Base
from app.database.repository import upsert_channel


@pytest.fixture()
def cli_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Wire app.cli to use a fresh SQLite DB and a fake Redis."""

    # 1. Force a writable, isolated SQLite DB for this test.
    db_path = tmp_path / "cli.sqlite"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    engine = create_async_engine(db_url)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)

    @asynccontextmanager
    async def _session_scope() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def _init_db() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def _dispose() -> None:
        await engine.dispose()

    import app.cli as cli_module

    monkeypatch.setattr(cli_module, "session_scope", _session_scope)
    monkeypatch.setattr(cli_module, "init_db", _init_db)
    monkeypatch.setattr(cli_module, "dispose_engine", _dispose)

    # 2. Stub Redis publish + close so we don't need a real broker.
    async def _close_redis() -> None:
        return None

    monkeypatch.setattr(cli_module, "close_redis", _close_redis)

    class _FakeRedis:
        async def publish(self, channel: str, payload: str) -> None:
            return None

    def _get_redis() -> _FakeRedis:
        return _FakeRedis()

    monkeypatch.setattr(cli_module, "get_redis", _get_redis)

    # 3. Pre-seed a couple of channels so `channels add --catalog-only`
    #    has something to find in the integration test below.
    import asyncio

    async def _seed() -> None:
        async with factory() as session:
            await upsert_channel(session, username="@meduzalive", display_name="Meduza")
            await upsert_channel(session, username="@bbcrussian", display_name="BBC")
            await session.commit()

    asyncio.run(_init_db())
    asyncio.run(_seed())


def _run(args: list[str]) -> tuple[int, str]:
    from app.cli import cli

    runner = CliRunner(mix_stderr=False)
    result = runner.invoke(cli, args, catch_exceptions=False)
    return result.exit_code, result.output


def test_help(cli_env: None) -> None:  # noqa: ARG001
    code, out = _run(["--help"])
    assert code == 0
    assert "hermes" in out.lower()


def test_user_register_and_list_json(cli_env: None) -> None:  # noqa: ARG001
    code, out = _run(["user", "register", "255767649", "--tz", "Europe/Moscow", "--json"])
    assert code == 0, out
    payload = json.loads(out.strip())
    assert payload["ok"] is True
    assert payload["user_id"] == 255767649
    assert payload["timezone"] == "Europe/Moscow"

    code, out = _run(["user", "list", "--json"])
    assert code == 0, out
    users = json.loads(out.strip())
    assert len(users) == 1
    assert users[0]["user_id"] == 255767649


def test_pause_and_resume_user(cli_env: None) -> None:  # noqa: ARG001
    _run(["user", "register", "1", "--json"])

    code, out = _run(["user", "pause", "1", "--json"])
    assert code == 0
    assert json.loads(out.strip()) == {"ok": True, "user_id": 1, "paused": True}

    code, out = _run(["user", "resume", "1", "--json"])
    assert code == 0
    assert json.loads(out.strip()) == {"ok": True, "user_id": 1, "paused": False}


def test_channels_add_remove_list(cli_env: None) -> None:  # noqa: ARG001
    _run(["user", "register", "1", "--json"])

    code, out = _run(["channels", "add", "1", "@meduzalive", "--json"])
    assert code == 0, out
    payload = json.loads(out.strip())
    assert payload["ok"] is True
    assert payload["channel"] == "meduzalive"
    assert payload["newly_subscribed"] is True

    # Idempotent: second add reports newly_subscribed=false.
    code, out = _run(["channels", "add", "1", "@meduzalive", "--json"])
    payload = json.loads(out.strip())
    assert payload["newly_subscribed"] is False

    # Accept full URL syntax.
    code, out = _run(["channels", "add", "1", "https://t.me/bbcrussian", "--json"])
    assert json.loads(out.strip())["channel"] == "bbcrussian"

    code, out = _run(["channels", "list", "1", "--json"])
    payload = json.loads(out.strip())
    assert sorted(c["channel"] for c in payload) == ["bbcrussian", "meduzalive"]

    code, out = _run(["channels", "remove", "1", "@bbcrussian", "--json"])
    assert json.loads(out.strip())["removed"] is True
    code, out = _run(["channels", "list", "1", "--json"])
    assert [c["channel"] for c in json.loads(out.strip())] == ["meduzalive"]


def test_channels_add_creates_new_in_catalog(cli_env: None) -> None:  # noqa: ARG001
    _run(["user", "register", "1", "--json"])
    code, out = _run(["channels", "add", "1", "@sotaproject", "--json"])
    assert code == 0, out
    assert json.loads(out.strip())["channel"] == "sotaproject"

    code, out = _run(["channels", "catalog", "--json"])
    catalog = {c["channel"] for c in json.loads(out.strip())}
    assert "sotaproject" in catalog


def test_channels_add_unknown_with_catalog_only_fails(cli_env: None) -> None:  # noqa: ARG001
    _run(["user", "register", "1", "--json"])
    code, out = _run(
        ["channels", "add", "1", "@unknown_channel", "--catalog-only", "--json"]
    )
    assert code == 1
    payload = json.loads(out.strip())
    assert payload["ok"] is False
    assert payload["error"] == "channel_not_in_catalog"


def test_channels_add_unregistered_user_fails(cli_env: None) -> None:  # noqa: ARG001
    code, out = _run(["channels", "add", "999", "@meduzalive", "--json"])
    assert code == 1
    payload = json.loads(out.strip())
    assert payload["error"] == "user_not_registered"


def test_stats_for_unknown_user_fails(cli_env: None) -> None:  # noqa: ARG001
    code, out = _run(["stats", "999", "--json"])
    assert code == 1
    assert json.loads(out.strip())["error"] == "user_not_registered"


def test_stats_for_registered_user(cli_env: None) -> None:  # noqa: ARG001
    _run(["user", "register", "1", "--json"])
    _run(["channels", "add", "1", "@meduzalive", "--json"])
    code, out = _run(["stats", "1", "--json"])
    assert code == 0
    payload = json.loads(out.strip())
    assert payload["user_id"] == 1
    assert payload["subscription_count"] == 1
    assert payload["channels"] == ["meduzalive"]
    assert payload["last_morning_at"] is None
    assert payload["last_evening_at"] is None


def test_digest_without_subscriptions_fails(cli_env: None) -> None:  # noqa: ARG001
    _run(["user", "register", "1", "--json"])
    code, out = _run(["digest", "1", "--kind", "now", "--format", "json"])
    assert code == 1
    payload = json.loads(out.strip())
    assert payload["error"] == "no_subscriptions"


def test_bootstrap(cli_env: None) -> None:  # noqa: ARG001
    code, out = _run(["bootstrap", "--no-from-yaml", "--json"])
    assert code == 0
    assert json.loads(out.strip()) == {"ok": True, "channels_seeded": 0}
