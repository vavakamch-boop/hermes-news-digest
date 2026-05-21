from app.filters.cleaner import clean_text


def test_clean_text_strips_url_and_mentions() -> None:
    out = clean_text("Hello @user check https://example.com/path #news")
    assert "https" not in out
    assert "@user" not in out
    assert "#news" not in out
    assert "Hello" in out and "check" in out


def test_clean_text_handles_empty() -> None:
    assert clean_text(None) == ""
    assert clean_text("") == ""


def test_clean_text_collapses_whitespace() -> None:
    out = clean_text("foo   bar\n\nbaz   ")
    assert out == "foo bar baz"


def test_clean_text_drops_emoji() -> None:
    out = clean_text("Привет 🚀🚀 это новость 🎉")
    assert "🚀" not in out
    assert "🎉" not in out
    assert "Привет" in out
