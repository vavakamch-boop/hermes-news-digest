"""One-shot DB seeding helpers.

The userbot loads its channel allowlist from the ``channels`` table; on
a fresh deployment that table is empty, so the first thing we do at
boot is import the channels declared in ``configs/config.yaml`` (the
historical, single-tenant source of truth). After that, channels are
added/removed via the CLI — the YAML becomes irrelevant.
"""

from __future__ import annotations

from sqlalchemy import select

from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.base import session_scope
from app.database.models import Channel
from app.database.repository import upsert_channel

log = get_logger("seed")


async def seed_channels_from_config() -> int:
    """Populate ``channels`` from YAML if it's empty.

    Returns the number of channels inserted (0 if the table was already
    populated or the YAML has no channels).
    """
    settings = get_settings()
    yaml_channels = settings.app.channels
    if not yaml_channels:
        return 0

    async with session_scope() as session:
        existing = (await session.execute(select(Channel.id).limit(1))).first()
        if existing is not None:
            log.info("Channels table already populated; skipping YAML seed")
            return 0

        inserted = 0
        for ch in yaml_channels:
            await upsert_channel(
                session,
                username=ch.username,
                weight=ch.weight,
                category=ch.category,
                is_active=True,
            )
            inserted += 1

    log.info(
        "Seeded {} channel(s) from {}",
        inserted,
        settings.env.hermes_config,
    )
    return inserted
