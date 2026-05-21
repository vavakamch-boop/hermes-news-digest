"""Telegram delivery bot (aiogram)."""

from app.bot.delivery import DigestDeliveryBot
from app.bot.formatting import split_for_telegram

__all__ = ["DigestDeliveryBot", "split_for_telegram"]
