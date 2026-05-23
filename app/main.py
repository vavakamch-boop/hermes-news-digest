"""Userbot daemon entrypoint.

This module exposes a single ``run()`` console entrypoint registered in
``pyproject.toml`` as ``hermes-userbot``. It boots:

- the database (creates tables and seeds the channel catalogue from
  ``configs/config.yaml`` on the very first run),
- the Telethon listener (which loads the channel allowlist from the DB
  and subscribes to Redis pub/sub for live hot-reloads).

Scheduling and message delivery are intentionally **not** here — they
are owned by the Hermes agent on the host. The user-facing commands
(``user register``, ``channels add``, ``digest``, …) live in
:mod:`app.cli`.
"""

from __future__ import annotations

import argparse
import asyncio
import signal

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.core.redis_client import close_redis
from app.core.redis_client import ping as redis_ping
from app.database.base import dispose_engine, init_db
from app.database.seed import seed_channels_from_config
from app.telegram.userbot import TelegramUserBot


async def _run_userbot() -> None:
    log = get_logger("userbot-daemon")
    settings = get_settings()
    log.info("Starting hermes-news-digest userbot daemon")

    await init_db()
    log.info("Database schema ensured")
    seeded = await seed_channels_from_config()
    if seeded:
        log.info("Seeded {} channel(s) from YAML on first boot", seeded)

    if await redis_ping():
        log.info("Redis OK (channel hot-reload enabled)")
    else:
        log.warning("Redis ping failed — continuing without hot-reload")

    userbot = TelegramUserBot()
    stop_event = asyncio.Event()

    def _request_stop(signum: int) -> None:
        log.info("Received signal {} — shutting down", signum)
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop, sig)
        except NotImplementedError:  # pragma: no cover - Windows
            pass

    listener_task = asyncio.create_task(userbot.start(), name="telethon-listener")

    try:
        await stop_event.wait()
    finally:
        log.info("Stopping userbot…")
        await userbot.stop()
        listener_task.cancel()
        try:
            await listener_task
        except (asyncio.CancelledError, Exception):
            pass
        await close_redis()
        await dispose_engine()
        log.info("Shutdown complete")
    _ = settings  # retain reference for log clarity


def _build_argparser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hermes-userbot")
    parser.add_argument(
        "command",
        nargs="?",
        default="userbot",
        choices=["userbot"],
        help="Subcommand (only 'userbot' for now; CLI commands live in `hermes-digest`).",
    )
    return parser


def run() -> None:
    """Console entrypoint declared via ``pyproject.toml`` ``[project.scripts]``."""
    args = _build_argparser().parse_args()
    settings = get_settings()
    configure_logging(settings.env.log_level)
    if args.command == "userbot":
        asyncio.run(_run_userbot())


if __name__ == "__main__":  # pragma: no cover
    run()
