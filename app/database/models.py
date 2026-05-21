"""ORM models for messages and summaries.

The embedding column is stored as a JSON-encoded list of floats by default
(portable across SQLite-for-tests and Postgres). When ``pgvector`` is
available on the target Postgres instance you can swap the column to a
``Vector`` type and add an IVFFLAT index — see the README for instructions.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class Message(Base):
    """A single Telegram message captured from a monitored channel."""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)

    channel: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)

    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    cleaned_text: Mapped[str | None] = mapped_column(Text, nullable=True)

    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )

    views: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    forwards: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    reactions: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    media_meta: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    importance_score: Mapped[float] = mapped_column(
        Float, default=0.0, nullable=False, index=True
    )
    category: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)

    # JSON-encoded embedding vector; can be migrated to pgvector if installed.
    embedding: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)

    is_filtered: Mapped[bool] = mapped_column(default=False, nullable=False)
    filter_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("channel", "message_id", name="uq_messages_channel_msgid"),
        Index("ix_messages_channel_ts", "channel", "timestamp"),
        Index("ix_messages_importance", "importance_score"),
    )


class Summary(Base):
    """Generated digest output."""

    __tablename__ = "summaries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # 'morning' | 'evening' | 'ad-hoc' etc.
    type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        index=True,
    )
    # Window covered by this digest.
    window_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    window_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    source_message_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Approximate USD cost reported by the LLM provider (best-effort).
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # Model used for this digest.
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)


class ApiCostLog(Base):
    """Per-call accounting of LLM usage for observability."""

    __tablename__ = "api_cost_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(32), default="openrouter", nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
