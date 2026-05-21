"""Telegram delivery bot built on aiogram 3.x.

Responsibilities:
- send digests to the configured chat (channel/group/user),
- expose ``/digest_morning`` and ``/digest_evening`` slash commands for
  manual triggers,
- expose ``/status`` for liveness checks,
- split long messages along paragraph boundaries before sending.

The bot is initialized lazily; long-running polling is *not* started by
default — the system runs as a webhook-less broadcaster. Use
``run_polling`` if you want to enable slash commands.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import Message as TGMessage

from app.bot.formatting import format_digest, split_for_telegram
from app.core.config import get_settings
from app.core.logging import get_logger

if TYPE_CHECKING:
    from app.digest.generator import DigestGenerator, DigestResult

log = get_logger("bot")


class DigestDeliveryBot:
    """Singleton bot wrapper used by the scheduler and the dispatcher."""

    def __init__(
        self,
        token: str | None = None,
        default_chat_id: str | None = None,
    ) -> None:
        settings = get_settings().env
        self._token = token or settings.bot_token
        self._chat_id = default_chat_id or settings.digest_chat_id
        self._bot: Bot | None = None
        self._dp: Dispatcher | None = None
        self._digest_factory: type[DigestGenerator] | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def _ensure_bot(self) -> Bot:
        if self._bot is None:
            if not self._token:
                raise RuntimeError("BOT_TOKEN is not configured")
            self._bot = Bot(
                token=self._token,
                default=DefaultBotProperties(parse_mode=ParseMode.MARKDOWN_V2),
            )
        return self._bot

    async def aclose(self) -> None:
        if self._bot is not None:
            session = getattr(self._bot, "session", None)
            if session is not None:
                await session.close()
            self._bot = None
            self._dp = None

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------
    async def send_digest(
        self,
        result: DigestResult,
        *,
        chat_id: str | None = None,
    ) -> None:
        """Send a :class:`DigestResult` to Telegram."""
        target = chat_id or self._chat_id
        if not target:
            raise RuntimeError("DIGEST_CHAT_ID is not configured")

        title_map = {
            "morning": "Утренний дайджест",
            "evening": "Вечерний дайджест",
        }
        title = (
            f"{title_map.get(result.type, 'Дайджест')} · "
            f"{result.window_start:%Y-%m-%d %H:%M}–{result.window_end:%H:%M} UTC"
        )
        full_message = format_digest(title, result.content)

        settings = get_settings().app.digest
        chunks = split_for_telegram(
            full_message, max_chunk=settings.telegram_message_chunk_size
        )
        log.info(
            "Sending {} digest ({} chunks, {} chars) to {}",
            result.type,
            len(chunks),
            len(full_message),
            target,
        )
        bot = self._ensure_bot()
        for chunk in chunks:
            await self._send_with_retry(bot, target, chunk)

    @staticmethod
    async def _send_with_retry(bot: Bot, chat_id: str, text: str) -> None:
        """Send a single chunk, honouring Telegram's flood-wait."""
        attempts = 0
        while True:
            try:
                await bot.send_message(chat_id=chat_id, text=text)
                return
            except TelegramRetryAfter as e:
                attempts += 1
                if attempts > 3:
                    raise
                wait = float(e.retry_after) + 0.5
                log.warning("Telegram flood-wait: sleeping {}s", wait)
                await asyncio.sleep(wait)

    # ------------------------------------------------------------------
    # Optional polling for slash commands
    # ------------------------------------------------------------------
    def attach_digest_commands(self, digest_factory: type[DigestGenerator]) -> None:
        """Bind ``/digest_morning`` and ``/digest_evening`` handlers."""
        self._digest_factory = digest_factory
        dp = self._ensure_dispatcher()

        @dp.message(Command("status"))
        async def _status(msg: TGMessage) -> None:
            await msg.answer("ok")

        @dp.message(Command(commands=["digest_morning", "digest_evening"]))
        async def _digest(msg: TGMessage) -> None:
            if self._digest_factory is None:  # pragma: no cover - defensive
                await msg.answer("Digest factory not configured")
                return
            kind = "morning" if "morning" in (msg.text or "") else "evening"
            await msg.answer(f"Generating {kind} digest…")
            async with self._digest_factory() as gen:
                result = (
                    await gen.morning() if kind == "morning" else await gen.evening()
                )
            await self.send_digest(result, chat_id=str(msg.chat.id))

        @dp.message(F.text)
        async def _fallback(msg: TGMessage) -> None:
            await msg.answer("Команды: /status, /digest_morning, /digest_evening")

    def _ensure_dispatcher(self) -> Dispatcher:
        if self._dp is None:
            self._dp = Dispatcher()
        return self._dp

    async def run_polling(self) -> None:
        """Start long-polling loop. Intended to be run as a foreground task."""
        bot = self._ensure_bot()
        dp = self._ensure_dispatcher()
        log.info("Starting bot long-polling")
        await dp.start_polling(bot)
