from __future__ import annotations

from app.bot.formatting import (
    TELEGRAM_HARD_LIMIT,
    escape_markdown_v2,
    format_digest,
    split_for_telegram,
)


def test_split_short_message_returns_single_chunk() -> None:
    text = "Hello world"
    assert split_for_telegram(text) == ["Hello world"]


def test_split_empty_returns_empty_list() -> None:
    assert split_for_telegram("") == []


def test_split_respects_max_chunk() -> None:
    paragraphs = ["abc def ghi jkl mno" * 50 for _ in range(10)]
    text = "\n\n".join(paragraphs)
    chunks = split_for_telegram(text, max_chunk=1000)
    assert all(len(c) <= 1000 for c in chunks)
    # Lossless: characters preserved.
    rejoined = "\n\n".join(chunks)
    assert text == rejoined


def test_split_handles_oversized_paragraph() -> None:
    paragraph = "a" * 5000  # bigger than hard limit
    chunks = split_for_telegram(paragraph, max_chunk=1000)
    assert all(len(c) <= TELEGRAM_HARD_LIMIT for c in chunks)
    assert "".join(chunks) == paragraph


def test_escape_markdown_v2() -> None:
    out = escape_markdown_v2("hello.world-1*2_")
    # all special chars must be escaped
    for ch in ".-*_":
        assert "\\" + ch in out


def test_format_digest_wraps_title() -> None:
    out = format_digest("Title 1.0", "body line")
    assert out.startswith("<b>Title 1.0</b>")
    assert "body line" in out


def test_format_digest_converts_bold_and_escapes_html() -> None:
    body = "**Главное**\n\nДоход компании <Меркурий> вырос на 25%."
    out = format_digest("Утро", body)
    assert "<b>Главное</b>" in out
    # HTML-significant chars from the body are escaped.
    assert "&lt;Меркурий&gt;" in out
    # Periods, hyphens, parentheses must NOT be escaped (we are in HTML mode).
    assert "25%." in out
