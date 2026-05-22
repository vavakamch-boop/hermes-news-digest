"""Application entrypoint.

Two run modes:

- ``worker`` (default) — boots DB, scheduler, Telethon listener, and the
  delivery bot (no polling) in a single asyncio event loop. Suitable for
  the production VPS deployment.
- ``digest-once`` — generate a single morning or evening digest, deliver
  it, and exit. Useful for cron-like setups or manual triggers.
- ``run-bot`` — start the delivery bot in long-polling mode so you can use
  ``/digest_morning`` and ``/digest_evening`` slash commands.
"""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys

from app.bot.delivery import DigestDeliveryBot
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.core.redis_client import close_redis
from app.core.redis_client import ping as redis_ping
from app.database.base import dispose_engine, init_db
from app.digest.generator import DigestGenerator
from app.scheduler.jobs import build_scheduler
from app.telegram.userbot import TelegramUserBot


async def _run_worker() -> None:
    log = get_logger("worker")
    settings = get_settings()
    log.info("Starting hermes-news-digest worker (channels={})", settings.channel_usernames)

    await init_db()
    log.info("Database schema ensured")

    if await redis_ping():
        log.info("Redis OK")
    else:
        log.warning("Redis ping failed — continuing without cache")

    bot = DigestDeliveryBot()
    bot.attach_digest_commands(DigestGenerator)

    scheduler = build_scheduler(bot)
    scheduler.start()
    log.info(
        "Scheduler started: morning='{}' evening='{}' tz={}",
        settings.app.scheduler.morning_cron,
        settings.app.scheduler.evening_cron,
        settings.app.scheduler.timezone,
    )

    userbot = TelegramUserBot(feed_publisher=bot)

    stop_event = asyncio.Event()

    def _request_stop(signum: int) -> None:
        log.info("Received signal {} — shutting down", signum)
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop, sig)
        except NotImplementedError:  # Windows
            pass

    listener_task = asyncio.create_task(userbot.start(), name="telethon-listener")

    try:
        await stop_event.wait()
    finally:
        log.info("Stopping userbot, scheduler, bot…")
        await userbot.stop()
        try:
            scheduler.shutdown(wait=False)
        except Exception as e:
            log.warning("Scheduler shutdown error: {}", e)
        try:
            await bot.aclose()
        except Exception as e:
            log.warning("Bot close error: {}", e)
        listener_task.cancel()
        try:
            await listener_task
        except (asyncio.CancelledError, Exception):
            pass
        await close_redis()
        await dispose_engine()
        log.info("Shutdown complete")


async def _run_digest_once(kind: str) -> None:
    log = get_logger("digest-once")
    log.info("Generating ad-hoc {} digest", kind)
    await init_db()
    bot = DigestDeliveryBot()
    async with DigestGenerator() as gen:
        result = await (gen.morning() if kind == "morning" else gen.evening())
    await bot.send_digest(result)
    await bot.aclose()
    await dispose_engine()


async def _run_bot_polling() -> None:
    await init_db()
    bot = DigestDeliveryBot()
    bot.attach_digest_commands(DigestGenerator)
    try:
        await bot.run_polling()
    finally:
        await bot.aclose()
        await dispose_engine()


def _build_argparser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hermes")
    sub = parser.add_subparsers(dest="command", required=False)

    sub.add_parser("worker", help="Run the full worker (listener + scheduler + bot)")

    digest = sub.add_parser("digest-once", help="Generate and deliver one digest")
    digest.add_argument("--kind", choices=["morning", "evening"], default="morning")

    sub.add_parser("run-bot", help="Run delivery bot long-polling (slash commands)")

    return parser


def run() -> None:
    """Console entrypoint declared via ``pyproject.toml`` ``[project.scripts]``."""
    args = _build_argparser().parse_args()
    settings = get_settings()
    configure_logging(settings.env.log_level)

    command = args.command or "worker"
    if command == "worker":
        asyncio.run(_run_worker())
    elif command == "digest-once":
        asyncio.run(_run_digest_once(args.kind))
    elif command == "run-bot":
        asyncio.run(_run_bot_polling())
    else:  # pragma: no cover - argparse already validates
        print(f"Unknown command: {command}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":  # pragma: no cover
    run()
