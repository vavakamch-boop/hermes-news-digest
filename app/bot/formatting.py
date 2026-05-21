"""Helpers for shaping LLM output into Telegram-friendly messages.

Telegram caps message bodies at 4096 characters. Markdown messages also
need balanced ``*`` / ``_`` / `` ` `` runs — splitting in the middle of an
emphasised fragment makes the entire message render as plain text. This
module performs paragraph-aware splitting and tries to stay below the
configured chunk size while preserving structure.
"""

from __future__ import annotations

import re

TELEGRAM_HARD_LIMIT = 4096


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


def format_digest(title: str, body: str) -> str:
    """Wrap a digest body with a bold title (MarkdownV2 compatible)."""
    title_escaped = escape_markdown_v2(title)
    return f"*{title_escaped}*\n\n{body.strip()}"
