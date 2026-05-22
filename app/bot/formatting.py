"""Helpers for shaping LLM output into Telegram-friendly messages.

Telegram caps message bodies at 4096 characters. Markdown messages also
need balanced ``*`` / ``_`` / `` ` `` runs — splitting in the middle of an
emphasised fragment makes the entire message render as plain text. This
module performs paragraph-aware splitting and tries to stay below the
configured chunk size while preserving structure.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.digest.generator import DigestResult

TELEGRAM_HARD_LIMIT = 4096
MSK_TZ = timezone(timedelta(hours=3))

_RU_MONTHS = {
    1: "января",
    2: "февраля",
    3: "марта",
    4: "апреля",
    5: "мая",
    6: "июня",
    7: "июля",
    8: "августа",
    9: "сентября",
    10: "октября",
    11: "ноября",
    12: "декабря",
}


def split_for_telegram(
    text: str, *, max_chunk: int = 3800
) -> list[str]:
    """Split ``text`` into chunks that fit Telegram's message limit.

    Algorithm:
    1. clamp ``max_chunk`` to the Telegram hard limit,
    2. split on double newlines (paragraphs) and pack greedily,
    3. if a single paragraph is too long, split it on single newlines,
    4. as a final fallback, split on whitespace.

    Returns an empty list for empty input.
    """
    if not text:
        return []
    max_chunk = max(64, min(max_chunk, TELEGRAM_HARD_LIMIT))

    paragraphs = re.split(r"\n{2,}", text)
    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0
    sep = "\n\n"
    sep_len = len(sep)

    for paragraph in paragraphs:
        if not paragraph:
            continue
        # Long paragraph — split it first.
        if len(paragraph) > max_chunk:
            sub_chunks = _split_paragraph(paragraph, max_chunk)
        else:
            sub_chunks = [paragraph]

        for sub in sub_chunks:
            piece_len = len(sub) + (sep_len if buf else 0)
            if buf_len + piece_len > max_chunk and buf:
                chunks.append(sep.join(buf))
                buf = [sub]
                buf_len = len(sub)
            else:
                buf.append(sub)
                buf_len += piece_len

    if buf:
        chunks.append(sep.join(buf))

    # Final guard — every chunk must fit Telegram's hard limit.
    safe: list[str] = []
    for chunk in chunks:
        if len(chunk) <= TELEGRAM_HARD_LIMIT:
            safe.append(chunk)
        else:
            safe.extend(_hard_split(chunk, TELEGRAM_HARD_LIMIT))
    return safe


def _split_paragraph(paragraph: str, max_chunk: int) -> list[str]:
    """Split a single oversized paragraph along newlines first, then spaces."""
    lines = paragraph.split("\n")
    out: list[str] = []
    buf: list[str] = []
    buf_len = 0
    for line in lines:
        line_len = len(line) + (1 if buf else 0)
        if buf_len + line_len > max_chunk and buf:
            out.append("\n".join(buf))
            buf = [line]
            buf_len = len(line)
        else:
            buf.append(line)
            buf_len += line_len
    if buf:
        out.append("\n".join(buf))

    final: list[str] = []
    for chunk in out:
        if len(chunk) <= max_chunk:
            final.append(chunk)
        else:
            final.extend(_hard_split(chunk, max_chunk))
    return final


def _hard_split(text: str, max_chunk: int) -> list[str]:
    out: list[str] = []
    while text:
        if len(text) <= max_chunk:
            out.append(text)
            break
        cut = text.rfind(" ", 0, max_chunk)
        if cut <= 0:
            cut = max_chunk
        out.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return out


_MD_SPECIAL = r"_*[]()~`>#+-=|{}.!\\"


def escape_markdown_v2(text: str) -> str:
    """Escape characters reserved by Telegram's MarkdownV2."""
    return "".join("\\" + ch if ch in _MD_SPECIAL else ch for ch in text)


_BOLD_RE = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+?)`")
# Italic underscore form (``_text_``) only matches when bounded by
# whitespace / start-of-string to avoid eating identifiers like ``foo_bar``.
_ITALIC_RE = re.compile(r"(^|[\s(])_([^_\n]+?)_(?=$|[\s.,;:!?)])", re.MULTILINE)
# Markdown links ``[text](https://...)``. Matched against the already-
# HTML-escaped string, so the URL parens use ``%28`` / ``%29`` if literal;
# the LLM normally emits clean ``t.me/...`` URLs without unescaped parens.
_MD_LINK_RE = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)")


def _escape_html(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def markdownish_to_html(text: str) -> str:
    """Convert CommonMark-style markdown emitted by the LLM to Telegram HTML.

    Telegram's HTML parser is strict about a small whitelist of tags but
    is otherwise much more forgiving than MarkdownV2 — in particular it
    does not require us to escape periods, parentheses or hyphens. We
    therefore HTML-escape the raw content, then re-introduce ``<b>``,
    ``<i>``, ``<code>`` and ``<a href>`` for the constructs the model is
    likely to emit.
    """
    escaped = _escape_html(text)
    escaped = _MD_LINK_RE.sub(r'<a href="\2">\1</a>', escaped)
    escaped = _BOLD_RE.sub(r"<b>\1</b>", escaped)
    escaped = _INLINE_CODE_RE.sub(r"<code>\1</code>", escaped)
    escaped = _ITALIC_RE.sub(r"\1<i>\2</i>", escaped)
    return escaped


def format_digest(title: str, body: str) -> str:
    """Wrap a digest body with a bold title (Telegram HTML).

    Kept for backward compatibility / unit tests; production delivery
    uses :func:`format_digest_for_telegram` which adds the polished
    header and runs the body through :func:`_polish_digest_body`.
    """
    return f"<b>{_escape_html(title)}</b>\n\n{markdownish_to_html(body.strip())}"


# Section header normalization. Each entry maps a regex over the
# already-HTML-rendered body to an emoji-prefixed canonical header.
# Optional leading emoji/flag the LLM may already have prepended to a
# section header. We consume it so the canonical replacement (with the
# emoji we want) doesn't end up duplicated as "🇷🇺 🇷🇺 <b>…</b>".
_LEADING_EMOJI = (
    r"(?:[\U0001F1E6-\U0001F1FF]{2}|[\U0001F300-\U0001FAFF]|\u26A1|\u2728)?\s*"
)

_SECTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            _LEADING_EMOJI
            + r"<b>\s*(?:\d+\.\s*)?(?:Россия(?:\s+и\s+СНГ)?)\s*</b>",
            re.IGNORECASE,
        ),
        "🇷🇺 <b>Россия и СНГ</b>",
    ),
    (
        re.compile(
            _LEADING_EMOJI
            + r"<b>\s*(?:\d+\.\s*)?(?:Мировые(?:\s+новости)?|Мир)\s*</b>",
            re.IGNORECASE,
        ),
        "🌍 <b>Мировые новости</b>",
    ),
    (
        re.compile(
            _LEADING_EMOJI
            + r"<b>\s*(?:\d+\.\s*)?(?:Тренды(?:\s+дня)?)\s*</b>",
            re.IGNORECASE,
        ),
        "📈 <b>Тренды дня</b>",
    ),
]

_BULLET_RE = re.compile(r"(?m)^(?:[\-*•]\s*)+")

# A single Telegram post link (``https://t.me/<channel>/<message_id>``)
# wrapped around arbitrary anchor text — this is what the LLM emits
# inline now (anchor = a short meaningful phrase from the bullet).
_TG_LINK_TAG_RE = re.compile(
    r'<a href="https://t\.me/([A-Za-z0-9_]+)/\d+">([^<]+)</a>'
)
_TG_LINK_SPLIT_RE = re.compile(
    r'(<a href="https://t\.me/[A-Za-z0-9_]+/\d+">[^<]+</a>)'
)
# Anchor labels that are not meaningful content (``src``, ``@channel``,
# ``Источник``, ``Подробнее``, ``link``, ``[1]``, …). When the LLM
# relapses into a tail-style attribution we strip the ``<a>`` entirely
# rather than leaving a clickable but content-free word in the bullet.
_LEGACY_TAIL_LABEL_RE = re.compile(
    r"^(?:"
    r"@[A-Za-z0-9_]+"  # @channel
    r"|src\d*"  # src / src1 / src2
    r"|link\d*"  # link
    r"|подробнее"
    r"|подробности"
    r"|источник"
    r"|источники"
    r"|ссылка"
    r"|ссылки"
    r"|тут|здесь"
    r"|\[\d+\]"  # [1] [2] …
    r"|\d+"  # raw numeric label
    r")$",
    re.IGNORECASE,
)

MAX_SOURCES_PER_BULLET = 3


def _dedup_inline_links_per_line(html: str, *, max_links: int) -> str:
    """For each line:

    * Keep the first ``<a>`` tag per channel; later occurrences of the
      same channel collapse to their plain anchor text (the sentence
      is preserved verbatim, just no longer clickable).
    * Cap at ``max_links`` distinct channels per line; further links
      also collapse to plain text.
    * Drop legacy ``@channel`` / ``src`` tail-style link labels (no
      meaningful anchor text — just noise).
    """

    def _process(line: str) -> str:
        if "<a href=" not in line:
            return line
        pieces = _TG_LINK_SPLIT_RE.split(line)
        seen: set[str] = set()
        kept = 0
        out: list[str] = []
        for piece in pieces:
            m = _TG_LINK_TAG_RE.fullmatch(piece)
            if m is None:
                out.append(piece)
                continue
            channel, anchor = m.group(1), m.group(2).strip()
            # Legacy "src" / "@channel" anchor text is pure noise — drop
            # the tag *and* trim a leftover separator space.
            if _LEGACY_TAIL_LABEL_RE.fullmatch(anchor):
                if out and out[-1].endswith(" "):
                    out[-1] = out[-1].rstrip(" ")
                continue
            if channel in seen or kept >= max_links:
                # Preserve the anchor wording, just unwrap the link.
                out.append(anchor)
                continue
            seen.add(channel)
            kept += 1
            out.append(piece)
        return "".join(out)

    return "\n".join(_process(line) for line in html.split("\n"))


def _polish_digest_body(html: str) -> str:
    """Normalize the LLM output without disturbing inline anchors:

    * canonical emoji-prefixed section headers,
    * ``▪️`` bullets in place of ``- ``/``* ``,
    * each ``<a>`` to a Telegram post is kept as-is — but per line we
      dedup by channel and cap the number of distinct sources, so a
      bullet that the LLM linked to the same channel multiple times
      stays readable.
    """
    out = html
    for pattern, replacement in _SECTION_PATTERNS:
        out = pattern.sub(replacement, out)
    out = _dedup_inline_links_per_line(out, max_links=MAX_SOURCES_PER_BULLET)
    out = _BULLET_RE.sub("▪️ ", out)
    return out


def _format_window_subtitle(start: datetime, end: datetime) -> str:
    """Render the digest window as a Moscow-time human label."""
    s = start.astimezone(MSK_TZ)
    e = end.astimezone(MSK_TZ)
    same_day = s.date() == e.date()
    if same_day:
        return (
            f"{s.day} {_RU_MONTHS[s.month]} · "
            f"{s:%H:%M}–{e:%H:%M} МСК"
        )
    return (
        f"{s.day} {_RU_MONTHS[s.month]} {s:%H:%M} — "
        f"{e.day} {_RU_MONTHS[e.month]} {e:%H:%M} МСК"
    )


def format_digest_for_telegram(result: DigestResult) -> str:
    """Build the final HTML payload for a digest delivery.

    Layout:

        🌅/🌆 <b>Утренний/Вечерний дайджест</b>
        <i>22 мая · 23:51–11:51 МСК</i>
        ──────────────

        🇷🇺 <b>Россия и СНГ</b>

        ▪️ <text> <a href="…">@channel</a> …
        ▪️ …

        🌍 <b>Мировые новости</b>
        …
    """
    icon = {"morning": "🌅", "evening": "🌆"}.get(result.type, "🗞")
    label = {
        "morning": "Утренний дайджест",
        "evening": "Вечерний дайджест",
    }.get(result.type, "Дайджест")
    subtitle = _format_window_subtitle(result.window_start, result.window_end)

    header = (
        f"{icon} <b>{_escape_html(label)}</b>\n"
        f"<i>{_escape_html(subtitle)}</i>\n"
        f"──────────────"
    )

    body = _polish_digest_body(markdownish_to_html(result.content.strip()))
    return f"{header}\n\n{body}"


def format_feed_item(
    *,
    channel: str,
    message_id: int,
    text: str,
    max_text_length: int = 3500,
) -> str:
    """Format a single Telegram post for republishing to the feed channel.

    Layout:
        <b><a href="https://t.me/<channel>/<id>">@channel</a></b>
        <text, possibly truncated>

    Plain text from the source channel is HTML-escaped but otherwise
    preserved; we deliberately do NOT try to interpret embedded
    markdown because source channels often emit literal asterisks.
    """
    url = f"https://t.me/{channel}/{message_id}"
    body = (text or "").strip()
    if len(body) > max_text_length:
        body = body[: max_text_length - 1].rstrip() + "…"
    body_html = _escape_html(body)
    header = f'<b><a href="{_escape_html(url)}">@{_escape_html(channel)}</a></b>'
    return f"{header}\n\n{body_html}"
