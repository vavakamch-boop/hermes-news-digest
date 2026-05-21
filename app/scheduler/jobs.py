"""Scheduled jobs.

We use APScheduler's asyncio scheduler so the same event loop handles the
Telethon listener, the digest bot, and cron triggers.

Two production jobs run by default:

- ``digest_morning`` at 09:00 (local time, see ``scheduler.timezone``),
- ``digest_evening`` at 21:00.

An optional housekeeping job prunes ancient messages.
"""

from __future__ import annotations

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.bot.delivery import DigestDeliveryBot
from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.base import session_scope
from app.database.repository import prune_old_messages
from app.digest.generator import DigestGenerator

log = get_logger("scheduler")


async def _run_digest(kind: str, bot: DigestDeliveryBot) -> None:
    log.info("Running scheduled job: digest_{}", kind)
    async with DigestGenerator() as gen:
        result = (
            await gen.morning() if kind == "morning" else await gen.evening()
        )
    try:
        await bot.send_digest(result)
    except Exception as e:
        log.exception("Failed to deliver {} digest: {}", kind, e)


async def _run_housekeeping() -> None:
    settings = get_settings().app.scheduler
    if settings.prune_messages_older_than_days <= 0:
        return
    async with session_scope() as session:
        n = await prune_old_messages(
            session, older_than_days=settings.prune_messages_older_than_days
        )
    log.info("Housekeeping: pruned {} old messages", n)


def build_scheduler(bot: DigestDeliveryBot) -> AsyncIOScheduler:
    """Build (but do not start) the APScheduler instance."""
    settings = get_settings().app.scheduler
    scheduler = AsyncIOScheduler(timezone=settings.timezone)

    scheduler.add_job(
        _run_digest,
        CronTrigger.from_crontab(settings.morning_cron, timezone=settings.timezone),
        kwargs={"kind": "morning", "bot": bot},
        id="digest_morning",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=600,
    )
    scheduler.add_job(
        _run_digest,
        CronTrigger.from_crontab(settings.evening_cron, timezone=settings.timezone),
        kwargs={"kind": "evening", "bot": bot},
        id="digest_evening",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=600,
    )
    if settings.prune_messages_older_than_days > 0:
        scheduler.add_job(
            _run_housekeeping,
            CronTrigger.from_crontab(
                settings.housekeeping_cron, timezone=settings.timezone
            ),
            id="housekeeping_prune",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
    return scheduler
