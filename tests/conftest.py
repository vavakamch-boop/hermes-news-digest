"""Shared test fixtures.

We construct AppConfig instances explicitly so tests do not depend on
environment variables or YAML files being present in the sandbox.
"""

from __future__ import annotations

import pytest

from app.core.config import (
    AIConfig,
    AppConfig,
    ChannelConfig,
    DigestConfig,
    FiltersConfig,
    SchedulerConfig,
    ScoringConfig,
)


@pytest.fixture()
def app_config() -> AppConfig:
    return AppConfig(
        channels=[
            ChannelConfig(username="ai_news", weight=1.2, category="ai"),
            ChannelConfig(username="crypto_alpha", weight=1.0, category="crypto"),
        ],
        keywords=["OpenAI", "Anthropic", "Crypto"],
        filters=FiltersConfig(
            min_text_length=40,
            drop_media_only=True,
            ad_patterns=[r"(?i)\bpromo\b", r"(?i)купить\s+курс"],
            meme_patterns=[r"^[\W_]{0,5}(лол|кек){2,}"],
            fuzzy_threshold=92,
            embedding_similarity_threshold=0.92,
            duplicate_lookback_hours=24,
        ),
        scoring=ScoringConfig(),
        ai=AIConfig(),
        digest=DigestConfig(),
        scheduler=SchedulerConfig(),
    )
