from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from app.bot.delivery import _parse_chat_id_list
from app.bot.formatting import (
    TELEGRAM_HARD_LIMIT,
    _polish_digest_body,
    escape_markdown_v2,
    format_digest,
    format_digest_for_telegram,
    format_feed_item,
    markdownish_to_html,
    split_for_telegram,
)


@dataclass
class _FakeResult:
    """Mirror of DigestResult for unit tests (avoids DB / SQLAlchemy)."""

    type: str
    content: str
    window_start: datetime
    window_end: datetime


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


def test_markdownish_to_html_converts_links() -> None:
    body = "Новость [src](https://t.me/meduzalive/142625) от Медузы."
    out = markdownish_to_html(body)
    assert '<a href="https://t.me/meduzalive/142625">src</a>' in out


def test_markdownish_to_html_does_not_break_bold_with_link() -> None:
    body = "**Главное** [src](https://t.me/bbcrussian/100)"
    out = markdownish_to_html(body)
    assert "<b>Главное</b>" in out
    assert '<a href="https://t.me/bbcrussian/100">src</a>' in out


def test_format_feed_item_basic() -> None:
    out = format_feed_item(
        channel="meduzalive",
        message_id=142625,
        text="Главные новости 21 мая: ...",
    )
    assert '<a href="https://t.me/meduzalive/142625">@meduzalive</a>' in out
    assert "Главные новости 21 мая" in out


def test_format_feed_item_escapes_html_and_truncates() -> None:
    raw = "Заголовок <script> и хвост " + "x" * 200
    out = format_feed_item(
        channel="bbcrussian",
        message_id=1,
        text=raw,
        max_text_length=80,
    )
    # No literal "<script>" in output — must be HTML-escaped.
    assert "<script>" not in out
    assert "&lt;script&gt;" in out
    # Truncation marker present.
    assert "…" in out


def test_polish_digest_body_normalizes_sections_and_links() -> None:
    html = (
        "<b>1. Россия и СНГ</b>\n"
        '- Новость один. <a href="https://t.me/meduzalive/142625">src</a>\n'
        "<b>2. Мировые новости</b>\n"
        '* Новость два. <a href="https://t.me/bbcrussian/95179">src1</a>\n'
        "<b>Тренды дня</b>\n"
        "- Тенденция.\n"
    )
    out = _polish_digest_body(html)
    assert "🇷🇺 <b>Россия и СНГ</b>" in out
    assert "🌍 <b>Мировые новости</b>" in out
    assert "📈 <b>Тренды дня</b>" in out
    # Link text normalized to @channel.
    assert '<a href="https://t.me/meduzalive/142625">@meduzalive</a>' in out
    assert '<a href="https://t.me/bbcrussian/95179">@bbcrussian</a>' in out
    # Bullets converted (no leading "- " / "* " in output).
    assert "▪️ Новость один." in out
    assert "▪️ Новость два." in out


def test_polish_digest_body_caps_links_per_bullet() -> None:
    """Each bullet keeps at most 3 distinct channel links."""
    html = (
        "- Новость. "
        '<a href="https://t.me/a/1">src</a> '
        '<a href="https://t.me/b/2">src</a> '
        '<a href="https://t.me/c/3">src</a> '
        '<a href="https://t.me/d/4">src</a> '
        '<a href="https://t.me/e/5">src</a>'
    )
    out = _polish_digest_body(html)
    assert "@a" in out
    assert "@b" in out
    assert "@c" in out
    # Beyond the cap.
    assert "@d" not in out
    assert "@e" not in out


def test_polish_digest_body_dedups_same_channel_in_bullet() -> None:
    """Multiple posts from the same channel collapse to a single link."""
    html = (
        "- Новость. "
        '<a href="https://t.me/a/1">src</a> '
        '<a href="https://t.me/a/2">src</a> '
        '<a href="https://t.me/b/3">src</a>'
    )
    out = _polish_digest_body(html)
    assert out.count("@a") == 1
    assert "@b" in out


def test_polish_digest_body_does_not_double_emoji_when_llm_added_one() -> None:
    """The LLM may already prefix the header with the same emoji we
    want — our normalizer must not stack a second one."""
    html = "🇷🇺 <b>Россия и СНГ</b>\n🌍 <b>Мировые новости</b>\n"
    out = _polish_digest_body(html)
    assert out.count("🇷🇺") == 1
    assert out.count("🌍") == 1


def test_format_digest_for_telegram_full_layout() -> None:
    start = datetime(2026, 5, 21, 20, 0, tzinfo=UTC)
    end = datetime(2026, 5, 22, 5, 0, tzinfo=UTC)
    body = (
        "**1. Россия и СНГ**\n"
        "- Удар по НПЗ. [src](https://t.me/meduzalive/100)\n"
        "\n"
        "**2. Мировые новости**\n"
        "- ЕС встретился. [src](https://t.me/bbcrussian/200)\n"
    )
    result = _FakeResult(
        type="morning",
        content=body,
        window_start=start,
        window_end=end,
    )
    out = format_digest_for_telegram(result)
    # Header.
    assert out.startswith("🌅 <b>Утренний дайджест</b>")
    # Subtitle is rendered in Moscow time (UTC+3): 20:00 UTC -> 23:00 MSK.
    assert "23:00" in out
    assert "08:00" in out  # 05:00 UTC + 3h
    assert "мая" in out
    # Emoji sections from the polish step.
    assert "🇷🇺 <b>Россия и СНГ</b>" in out
    assert "🌍 <b>Мировые новости</b>" in out
    # Bullets and @channel links.
    assert "▪️ Удар по НПЗ." in out
    assert '<a href="https://t.me/meduzalive/100">@meduzalive</a>' in out


def test_parse_chat_id_list_handles_separators() -> None:
    assert _parse_chat_id_list(None) == []
    assert _parse_chat_id_list("") == []
    assert _parse_chat_id_list(" 123 ") == ["123"]
    assert _parse_chat_id_list("1,2,3") == ["1", "2", "3"]
    assert _parse_chat_id_list("1, 2;3\n4") == ["1", "2", "3", "4"]
    # Deduplicated, order preserved.
    assert _parse_chat_id_list("5,5,7,5") == ["5", "7"]
