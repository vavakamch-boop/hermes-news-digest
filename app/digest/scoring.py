"""Importance scoring.

Implements::

    importance = keyword_weight
               + channel_weight
               + views_score
               + reactions_score
               + ai_relevance_score

with normalization and configurable weights. Keeping the scorer pure
(no I/O, no globals) makes it cheap to unit-test.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from app.core.config import AppConfig, get_settings


def _coerce_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _sum_reactions(reactions: dict[str, Any] | None) -> int:
    if not reactions:
        return 0
    if "_total" in reactions:
        return _coerce_int(reactions.get("_total"))
    total = 0
    for v in reactions.values():
        total += _coerce_int(v)
    return total


@dataclass(slots=True)
class ScoringInput:
    """Data needed to score a single message."""

    cleaned_text: str
    channel: str
    views: int = 0
    forwards: int = 0
    reactions: dict[str, Any] | None = None
    # AI-derived relevance ∈ [0, 1]. Default 0 means "unknown / not yet scored".
    ai_relevance: float = 0.0


def compute_importance(
    inp: ScoringInput,
    *,
    config: AppConfig | None = None,
) -> float:
    """Return the importance score (>= 0) for one message."""
    cfg = config or get_settings().app
    scoring = cfg.scoring

    # --- keyword component ---
    text_lc = inp.cleaned_text.lower()
    keyword_hits = sum(1 for k in cfg.keywords if k and k.lower() in text_lc)
    keyword_component = min(
        keyword_hits * scoring.keyword_weight, scoring.keyword_cap
    )

    # --- channel component ---
    channel_component = cfg.channel_weight(inp.channel) * scoring.channel_multiplier

    # --- views & reactions (log-normalized, capped at 1.0) ---
    views_score = (
        math.log1p(max(inp.views, 0)) / math.log1p(scoring.views_norm)
        if scoring.views_norm > 0
        else 0.0
    )
    views_score = max(0.0, min(1.0, views_score))

    reactions_total = _sum_reactions(inp.reactions) + _coerce_int(inp.forwards)
    reactions_score = (
        math.log1p(max(reactions_total, 0)) / math.log1p(scoring.reactions_norm)
        if scoring.reactions_norm > 0
        else 0.0
    )
    reactions_score = max(0.0, min(1.0, reactions_score))

    # --- AI relevance ---
    ai_component = max(0.0, min(1.0, inp.ai_relevance)) * scoring.ai_weight

    total = (
        keyword_component
        + channel_component
        + views_score
        + reactions_score
        + ai_component
    )
    return round(total, 4)


def is_digest_eligible(score: float, *, config: AppConfig | None = None) -> bool:
    cfg = config or get_settings().app
    return score >= cfg.scoring.digest_threshold
