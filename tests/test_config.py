from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from app.core.config import load_settings


@pytest.fixture()
def yaml_path(tmp_path: Path) -> Path:
    data = {
        "channels": [
            {"username": "@ai_news", "weight": 1.5, "category": "ai"},
            "crypto_alpha",
        ],
        "keywords": ["OpenAI", "Anthropic"],
        "filters": {"min_text_length": 50},
        "scoring": {"digest_threshold": 1.0},
        "ai": {"chat_model": "openai/gpt-4o-mini"},
        "digest": {"morning_lookback_hours": 6},
        "scheduler": {"morning_cron": "0 8 * * *"},
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True))
    return path


def test_load_settings_normalises_channels(yaml_path: Path) -> None:
    settings = load_settings(yaml_path)
    usernames = [c.username for c in settings.app.channels]
    assert "ai_news" in usernames
    assert "crypto_alpha" in usernames
    # @ stripped from input.
    assert all(not u.startswith("@") for u in usernames)


def test_settings_helpers(yaml_path: Path) -> None:
    settings = load_settings(yaml_path)
    assert settings.app.channel_weight("ai_news") == 1.5
    assert settings.app.channel_category("ai_news") == "ai"
    # Unknown channel falls back to 1.0 / None.
    assert settings.app.channel_weight("unknown") == 1.0
    assert settings.app.channel_category("unknown") is None
    assert settings.app.filters.min_text_length == 50
    assert settings.app.scoring.digest_threshold == 1.0
    assert settings.app.digest.morning_lookback_hours == 6
    assert settings.app.scheduler.morning_cron == "0 8 * * *"


def test_load_settings_missing_file(tmp_path: Path) -> None:
    # Non-existent path should still produce defaults.
    settings = load_settings(tmp_path / "nope.yaml")
    assert settings.app.channels == []
    assert settings.app.filters.min_text_length == 40
