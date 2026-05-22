"""Configuration loader.

Combines:
- environment variables (secrets, infra wiring) via pydantic-settings,
- YAML config (channels, filters, scoring, digest layout) via PyYAML.

The YAML config path is taken from the ``HERMES_CONFIG`` env var, defaulting
to ``configs/config.yaml``. The YAML is parsed into strongly-typed
pydantic models, so downstream code can rely on attribute access and
validation.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import AliasChoices, BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# ---------------------------------------------------------------------------
# Environment-driven settings (secrets + infrastructure URLs).
# ---------------------------------------------------------------------------
class EnvSettings(BaseSettings):
    """Environment variables. Loaded from process env and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Telegram userbot (Telethon)
    tg_api_id: int | None = Field(default=None, alias="TG_API_ID")
    tg_api_hash: str | None = Field(default=None, alias="TG_API_HASH")
    tg_phone: str | None = Field(default=None, alias="TG_PHONE")
    tg_session_name: str = Field(default="hermes", alias="TG_SESSION_NAME")

    # Delivery bot (aiogram).
    #
    # The system supports two delivery targets:
    # - ``FEED_CHAT_ID``: a Telegram channel/group that receives every
    #   accepted message as a real-time feed (with a hyperlink to the
    #   original Telegram post). Optional.
    # - ``DIGEST_DM_CHAT_ID``: where the bot delivers AI-generated
    #   digests on a schedule. Typically the user's private chat id.
    #
    # ``DIGEST_CHAT_ID`` is kept as a legacy alias for the DM target so
    # existing .env files continue to work.
    bot_token: str | None = Field(default=None, alias="BOT_TOKEN")
    digest_dm_chat_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("DIGEST_DM_CHAT_ID", "DIGEST_CHAT_ID"),
    )
    feed_chat_id: str | None = Field(default=None, alias="FEED_CHAT_ID")

    # LLM provider.
    #
    # The repo ships with OpenRouter defaults but the client speaks the
    # OpenAI-compatible REST dialect (``/v1/chat/completions``,
    # ``/v1/embeddings`` + Bearer auth), so you can point it at any compatible
    # provider — Ollama Cloud, vLLM, llama.cpp server, Together, Fireworks —
    # just by changing ``LLM_BASE_URL`` and ``LLM_CHAT_MODEL``.
    openrouter_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("LLM_API_KEY", "OPENROUTER_API_KEY"),
    )
    llm_base_url: str | None = Field(default=None, alias="LLM_BASE_URL")
    llm_chat_model: str | None = Field(default=None, alias="LLM_CHAT_MODEL")
    llm_embedding_model: str | None = Field(default=None, alias="LLM_EMBEDDING_MODEL")
    llm_disable_embeddings: bool = Field(
        default=False, alias="LLM_DISABLE_EMBEDDINGS"
    )
    openrouter_http_referer: str = Field(
        default="https://github.com/vavakamch-boop/hermes-news-digest",
        alias="OPENROUTER_HTTP_REFERER",
    )
    openrouter_app_title: str = Field(
        default="hermes-news-digest", alias="OPENROUTER_APP_TITLE"
    )

    # Storage
    database_url: str = Field(
        default="postgresql+asyncpg://hermes:hermes@postgres:5432/hermes",
        alias="DATABASE_URL",
    )
    redis_url: str = Field(default="redis://redis:6379/0", alias="REDIS_URL")

    # App
    hermes_config: str = Field(
        default="configs/config.yaml", alias="HERMES_CONFIG"
    )
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    tz: str = Field(default="Europe/Berlin", alias="TZ")


# ---------------------------------------------------------------------------
# YAML-driven settings.
# ---------------------------------------------------------------------------
class ChannelConfig(BaseModel):
    username: str
    weight: float = 1.0
    category: str | None = None

    @field_validator("username")
    @classmethod
    def _strip_at(cls, v: str) -> str:
        return v.lstrip("@").strip()


class FiltersConfig(BaseModel):
    min_text_length: int = 40
    drop_media_only: bool = True
    ad_patterns: list[str] = Field(default_factory=list)
    meme_patterns: list[str] = Field(default_factory=list)
    fuzzy_threshold: int = 92
    embedding_similarity_threshold: float = 0.92
    duplicate_lookback_hours: int = 24


class ScoringConfig(BaseModel):
    channel_multiplier: float = 1.0
    views_norm: float = 5000.0
    reactions_norm: float = 50.0
    keyword_weight: float = 0.5
    keyword_cap: float = 3.0
    ai_weight: float = 2.0
    digest_threshold: float = 1.5


class AIConfig(BaseModel):
    base_url: str = "https://openrouter.ai/api/v1"
    chat_model: str = "openai/gpt-4o-mini"
    embedding_model: str = "openai/text-embedding-3-small"
    max_context_chars: int = 60_000
    temperature: float = 0.2
    max_output_tokens: int = 900
    max_retries: int = 4
    retry_backoff_seconds: float = 2.0


class DigestConfig(BaseModel):
    morning_lookback_hours: int = 12
    evening_lookback_hours: int = 24
    max_messages_per_digest: int = 80
    telegram_message_chunk_size: int = 3800


class SchedulerConfig(BaseModel):
    timezone: str = "Europe/Moscow"
    morning_cron: str = "0 8 * * *"
    evening_cron: str = "0 23 * * *"
    prune_messages_older_than_days: int = 30
    housekeeping_cron: str = "30 3 * * *"


class FeedConfig(BaseModel):
    """Live-feed publisher: every accepted message is forwarded to a
    Telegram channel with a hyperlink to the original post.
    """

    enabled: bool = True
    # Minimum importance score required to forward to the feed channel.
    # Defaults to 0.0 (everything that survives the filter pipeline).
    min_importance: float = 0.0
    # Per-message body length cap (chars). Telegram caps at 4096; we leave
    # headroom for the header and the source link.
    max_text_length: int = 3500


class AppConfig(BaseModel):
    """Top-level YAML configuration."""

    channels: list[ChannelConfig] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    filters: FiltersConfig = Field(default_factory=FiltersConfig)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    digest: DigestConfig = Field(default_factory=DigestConfig)
    feed: FeedConfig = Field(default_factory=FeedConfig)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)

    @field_validator("channels", mode="before")
    @classmethod
    def _coerce_channels(cls, value: Any) -> Any:
        """Allow ``channels`` to be a list of plain strings as a shortcut."""
        if not isinstance(value, list):
            return value
        normalized: list[Any] = []
        for item in value:
            if isinstance(item, str):
                normalized.append({"username": item})
            else:
                normalized.append(item)
        return normalized

    # ------------------------------------------------------------------
    # Convenience helpers used by the rest of the codebase.
    # ------------------------------------------------------------------
    def channel_weight(self, username: str) -> float:
        """Return the configured weight for ``username`` (default 1.0)."""
        username = username.lstrip("@").lower()
        for ch in self.channels:
            if ch.username.lower() == username:
                return ch.weight
        return 1.0

    def channel_category(self, username: str) -> str | None:
        username = username.lstrip("@").lower()
        for ch in self.channels:
            if ch.username.lower() == username:
                return ch.category
        return None


# ---------------------------------------------------------------------------
# Composite settings object.
# ---------------------------------------------------------------------------
class Settings(BaseModel):
    """Runtime settings — env + YAML."""

    env: EnvSettings
    app: AppConfig

    @property
    def channel_usernames(self) -> list[str]:
        return [c.username for c in self.app.channels]


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Config file {path} must contain a mapping at the top level")
    return data


def load_settings(config_path: str | os.PathLike[str] | None = None) -> Settings:
    """Load environment and YAML settings.

    The function is intentionally side-effect free so it can be called from
    tests. Production code should use :func:`get_settings`, which caches the
    result.
    """
    env = EnvSettings()
    path = Path(config_path or env.hermes_config)
    raw = _read_yaml(path)
    app_cfg = AppConfig.model_validate(raw)
    return Settings(env=env, app=app_cfg)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings accessor for application code."""
    return load_settings()


def reset_settings_cache() -> None:
    """Drop the cached settings — primarily for tests."""
    get_settings.cache_clear()
