from __future__ import annotations

from app.core.config import AppConfig
from app.digest.scoring import ScoringInput, compute_importance, is_digest_eligible


def test_channel_weight_applied(app_config: AppConfig) -> None:
    score = compute_importance(
        ScoringInput(cleaned_text="hello world", channel="ai_news"),
        config=app_config,
    )
    # channel_weight=1.2 -> score >= 1.2
    assert score >= 1.2


def test_keywords_increase_score(app_config: AppConfig) -> None:
    base = compute_importance(
        ScoringInput(cleaned_text="hello world", channel="ai_news"),
        config=app_config,
    )
    boosted = compute_importance(
        ScoringInput(
            cleaned_text="OpenAI Anthropic released new model",
            channel="ai_news",
        ),
        config=app_config,
    )
    assert boosted > base


def test_views_and_reactions_normalised(app_config: AppConfig) -> None:
    score = compute_importance(
        ScoringInput(
            cleaned_text="OpenAI announces new feature",
            channel="ai_news",
            views=1_000_000,
            forwards=1_000,
            reactions={"_total": 10_000},
        ),
        config=app_config,
    )
    # All sub-scores are capped at 1.0; total must remain finite.
    assert score < 100.0
    assert score > 1.5


def test_ai_relevance_component(app_config: AppConfig) -> None:
    cold = compute_importance(
        ScoringInput(cleaned_text="random text", channel="ai_news", ai_relevance=0.0),
        config=app_config,
    )
    hot = compute_importance(
        ScoringInput(cleaned_text="random text", channel="ai_news", ai_relevance=1.0),
        config=app_config,
    )
    assert hot - cold == app_config.scoring.ai_weight


def test_digest_eligibility(app_config: AppConfig) -> None:
    assert is_digest_eligible(2.0, config=app_config) is True
    assert is_digest_eligible(0.5, config=app_config) is False
