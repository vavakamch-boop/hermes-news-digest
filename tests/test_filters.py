from __future__ import annotations

from datetime import UTC, datetime

from app.core.config import AppConfig
from app.filters.pipeline import FilterPipeline, candidate_from_raw


def _candidate(text: str, **extra):
    return candidate_from_raw(
        channel="ai_news",
        message_id=1,
        text=text,
        timestamp=datetime.now(UTC),
        **extra,
    )


def test_short_messages_dropped(app_config: AppConfig) -> None:
    pipe = FilterPipeline(app_config)
    c = _candidate("short text")
    assert pipe.synchronous_check(c).accepted is False
    assert pipe.synchronous_check(c).reason == "too_short"


def test_long_messages_accepted(app_config: AppConfig) -> None:
    pipe = FilterPipeline(app_config)
    text = "OpenAI представила новую модель, она работает значительно быстрее предыдущей."
    c = _candidate(text)
    assert pipe.synchronous_check(c).accepted is True


def test_ads_rejected(app_config: AppConfig) -> None:
    pipe = FilterPipeline(app_config)
    text = "Срочно купить курс по AI, переходи по ссылке и получи скидку 90 процентов"
    result = pipe.synchronous_check(_candidate(text))
    assert result.accepted is False
    assert result.reason == "ad"


def test_meme_rejected(app_config: AppConfig) -> None:
    pipe = FilterPipeline(app_config)
    # meme pattern requires the meme tokens to lead the message
    text = "лолкек это просто очень смешной мем и больше ничего тут нет"
    result = pipe.synchronous_check(_candidate(text))
    assert result.accepted is False
    assert result.reason == "meme"


def test_fuzzy_duplicate_detected(app_config: AppConfig) -> None:
    pipe = FilterPipeline(app_config)
    a = "OpenAI представила новую модель GPT, она быстрее предыдущей"
    b = "OpenAI представила новую модель GPT, работает быстрее предыдущей"
    cand = _candidate(b)
    assert pipe.is_fuzzy_duplicate(cand, [a]) is True


def test_fuzzy_unrelated_not_duplicate(app_config: AppConfig) -> None:
    pipe = FilterPipeline(app_config)
    a = "Биткоин обновил исторический максимум 100к"
    b = "OpenAI представила новую модель GPT-5"
    cand = _candidate(b)
    assert pipe.is_fuzzy_duplicate(cand, [a]) is False


def test_keyword_match_count(app_config: AppConfig) -> None:
    pipe = FilterPipeline(app_config)
    n = pipe.count_keyword_matches("OpenAI и Anthropic запустили новые модели")
    assert n == 2


def test_semantic_duplicate(app_config: AppConfig) -> None:
    pipe = FilterPipeline(app_config)
    cand = _candidate("foo bar baz longer text to pass length filter etc etc")
    cand.embedding = [1.0, 0.0, 0.0]
    others = [[0.99, 0.01, 0.0]]
    assert pipe.is_semantic_duplicate(cand, others) is True

    others2 = [[0.0, 1.0, 0.0]]
    assert pipe.is_semantic_duplicate(cand, others2) is False
