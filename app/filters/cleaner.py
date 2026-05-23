"""Text normalization utilities used before filtering and scoring."""

from __future__ import annotations

import re
import unicodedata

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_MENTION_RE = re.compile(r"@[A-Za-z0-9_]{3,}")
_HASHTAG_RE = re.compile(r"#[\wа-яА-ЯёЁ_]+", re.UNICODE)
_MULTI_WS_RE = re.compile(r"\s+", re.UNICODE)
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002700-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "\U00002600-\U000026FF"
    "\u200d"
    "]+",
    flags=re.UNICODE,
)


def clean_text(text: str | None) -> str:
    """Normalize a Telegram message for downstream filtering.

    The function:
    - drops URLs, @mentions, hashtags,
    - strips emoji and zero-width joiners,
    - normalizes Unicode (NFKC) and collapses whitespace.

    The original text is preserved upstream — :func:`clean_text` returns the
    canonical form used for length filters, fuzzy comparison and embeddings.
    """
    if not text:
        return ""
    t = unicodedata.normalize("NFKC", text)
    t = _URL_RE.sub(" ", t)
    t = _MENTION_RE.sub(" ", t)
    t = _HASHTAG_RE.sub(" ", t)
    t = _EMOJI_RE.sub(" ", t)
    t = _MULTI_WS_RE.sub(" ", t)
    return t.strip()
