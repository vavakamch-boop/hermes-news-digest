"""Centralised logging configuration powered by Loguru.

Replaces stdlib ``logging`` handlers so libraries (SQLAlchemy, aiogram,
APScheduler, Telethon …) all flow into the same Loguru sink with consistent
formatting and structured fields.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

from loguru import logger

_DEFAULT_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> "
    "| <level>{level: <8}</level> "
    "| <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> "
    "| <level>{message}</level>"
)


class _InterceptHandler(logging.Handler):
    """Route stdlib logging records to Loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame, depth = logging.currentframe(), 2
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back  # type: ignore[assignment]
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(
            level, record.getMessage()
        )


_CONFIGURED = False


def configure_logging(
    level: str = "INFO",
    *,
    log_dir: str | Path | None = "logs",
    rotation: str = "20 MB",
    retention: str = "14 days",
    serialize: bool = False,
) -> None:
    """Configure Loguru sinks and intercept stdlib logging.

    Safe to call multiple times — subsequent calls are no-ops to avoid
    duplicating sinks (which would multiply log output).
    """
    global _CONFIGURED
    if _CONFIGURED:
        return

    logger.remove()
    logger.add(
        sys.stderr,
        level=level.upper(),
        format=_DEFAULT_FORMAT,
        backtrace=False,
        diagnose=False,
        enqueue=True,
    )

    if log_dir:
        log_path = Path(log_dir)
        log_path.mkdir(parents=True, exist_ok=True)
        logger.add(
            log_path / "hermes-{time:YYYY-MM-DD}.log",
            level=level.upper(),
            rotation=rotation,
            retention=retention,
            compression="gz",
            format=_DEFAULT_FORMAT,
            backtrace=False,
            diagnose=False,
            enqueue=True,
            serialize=serialize,
        )

    # Replace stdlib root handler with our interceptor.
    logging.basicConfig(handlers=[_InterceptHandler()], level=0, force=True)
    for name in (
        "telethon",
        "aiogram",
        "apscheduler",
        "sqlalchemy.engine",
        "httpx",
        "asyncio",
    ):
        lg = logging.getLogger(name)
        lg.handlers = [_InterceptHandler()]
        lg.propagate = False

    _CONFIGURED = True
    logger.info("Logging configured (level={})", level.upper())


def get_logger(name: str | None = None) -> Any:
    """Return a Loguru logger bound with ``name`` for structured filtering."""
    if name:
        return logger.bind(component=name)
    return logger
