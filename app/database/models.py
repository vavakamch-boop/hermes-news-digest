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
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base

_BigIntPK = BigInteger().with_variant(Integer, "sqlite")


class Message(Base):
    """A single Telegram message captured from a monitored channel."""

    __tablename__ = "messages"

    # ``BigInteger`` on Postgres, ``Integer`` on SQLite — the latter is the
    # only way to get ``INTEGER PRIMARY KEY AUTOINCREMENT`` semantics in
    # SQLite, which the test suite relies on.
    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True)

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
    """Generated digest output.

    ``user_id`` scopes the digest to a single Hermes user; ``None`` means a
    global / un-personalised digest (used by ``digest --kind morning`` with
    no ``--user``). The same digest run may produce multiple ``Summary``
    rows (one per user) when scheduled across the whole user base.
    """

    __tablename__ = "summaries"

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.tg_chat_id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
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


class User(Base):
    """A Hermes user that receives per-user digests.

    Identified by the same ``tg_chat_id`` Hermes uses to address them on
    Telegram; we deliberately re-use it as our primary key so the Hermes
    skill can pass ``$HERMES_USER_CHAT_ID`` through verbatim without an
    extra translation layer.
    """

    __tablename__ = "users"

    tg_chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    display_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    timezone: Mapped[str] = mapped_column(
        String(64), default="Europe/Moscow", nullable=False
    )
    paused: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    subscriptions = relationship(
        "UserSubscription",
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class Channel(Base):
    """Catalogue row for a Telegram channel the userbot is watching.

    The userbot reads the current set of channels from this table at
    startup and reacts to subsequent ``add``/``remove`` events via Redis
    pub/sub, so this is the single source of truth for what gets
    ingested.
    """

    __tablename__ = "channels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tg_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    weight: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    joined_by_userbot: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    subscriptions = relationship(
        "UserSubscription",
        back_populates="channel",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class UserSubscription(Base):
    """Join table: which channels each user wants in their digest."""

    __tablename__ = "user_subscriptions"

    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.tg_chat_id", ondelete="CASCADE"),
        primary_key=True,
    )
    channel_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("channels.id", ondelete="CASCADE"),
        primary_key=True,
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    user = relationship("User", back_populates="subscriptions")
    channel = relationship("Channel", back_populates="subscriptions")


class ApiCostLog(Base):
    """Per-call accounting of LLM usage for observability."""

    __tablename__ = "api_cost_log"

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True)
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
