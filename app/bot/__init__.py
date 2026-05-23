"""Digest rendering helpers.

This package historically wrapped the aiogram delivery bot. After the
project was refactored to live as a Hermes Skill, message delivery is
owned by Hermes' messaging gateway and only the pure formatting helpers
remain — they are still useful to the CLI when emitting HTML for Hermes
to relay verbatim.
"""

from app.bot.formatting import (
    format_digest_for_telegram,
    format_feed_item,
    split_for_telegram,
)

__all__ = ["format_digest_for_telegram", "format_feed_item", "split_for_telegram"]
