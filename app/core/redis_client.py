"""Async Redis client factory.

Redis is used for:
- ephemeral state (e.g. last digest timestamps, lock keys),
- coalescing reconnect storms by storing backoff hints,
- cheap deduplication caches.
"""

from __future__ import annotations

from typing import Any

import redis.asyncio as aioredis

from app.core.config import get_settings

_client: aioredis.Redis | None = None


def get_redis() -> aioredis.Redis:
    """Return a process-wide singleton Redis client."""
    global _client
    if _client is None:
        settings = get_settings()
        _client = aioredis.from_url(
            settings.env.redis_url,
            encoding="utf-8",
            decode_responses=True,
            health_check_interval=30,
        )
    return _client


async def close_redis() -> None:
    """Close the singleton if it was created. Idempotent."""
    global _client
    if _client is not None:
        try:
            await _client.aclose()
        except Exception:
            pass
        _client = None


async def ping() -> bool:
    """Health check helper."""
    client = get_redis()
    try:
        pong: Any = await client.ping()
        return bool(pong)
    except Exception:
        return False
