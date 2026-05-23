"""Filtering pipeline.

Each filter implements a uniform interface: it inspects a ``Candidate`` and
either returns ``None`` (passes) or returns a reason string explaining why
the message should be rejected. The first non-empty reason short-circuits
the pipeline.

The pipeline supports both fast synchronous filters (length, regex,
keywords, fuzzy) and asynchronous ones (semantic similarity over recent
embeddings) so we can keep ingestion latency low and only invoke the LLM
when needed.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from rapidfuzz import fuzz

from app.ai.embeddings import max_similarity
from app.core.config import AppConfig, get_settings
from app.core.logging import get_logger
from app.filters.cleaner import clean_text

log = get_logger("filters")


@dataclass(slots=True)
class Candidate:
    """A message considered for ingestion."""

    channel: str
    message_id: int
    text: str
    cleaned_text: str
    timestamp: datetime
    views: int = 0
    forwards: int = 0
    reactions: dict[str, Any] | None = None
    media_meta: dict[str, Any] | None = None
    embedding: list[float] | None = None


@dataclass(slots=True)
class FilterResult:
    """Outcome of running a candidate through the pipeline."""

    accepted: bool
    reason: str | None = None


class FilterPipeline:
    """Composable filter pipeline.

    Construction parameters intentionally avoid global state so it is easy
    to unit-test against synthetic configurations.
    """

    def __init__(self, config: AppConfig | None = None) -> None:
        self._cfg = config or get_settings().app
        self._ad_re = [re.compile(p) for p in self._cfg.filters.ad_patterns]
        self._meme_re = [re.compile(p) for p in self._cfg.filters.meme_patterns]
        self._keywords_lc = [k.lower() for k in self._cfg.keywords]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def synchronous_check(self, candidate: Candidate) -> FilterResult:
        """Run fast filters that do not require I/O.

        - ``too_short``: text below ``filters.min_text_length``,
        - ``media_only``: no text but media metadata present,
        - ``ad``: matches any ad pattern,
        - ``meme``: matches any meme pattern.
        """
        cleaned = candidate.cleaned_text
        cfg = self._cfg.filters

        if not cleaned and candidate.media_meta and cfg.drop_media_only:
            return FilterResult(False, "media_only")

        if len(cleaned) < cfg.min_text_length:
            return FilterResult(False, "too_short")

        for pattern in self._ad_re:
            if pattern.search(cleaned):
                return FilterResult(False, "ad")

        for pattern in self._meme_re:
            if pattern.search(cleaned):
                return FilterResult(False, "meme")

        return FilterResult(True)

    def is_fuzzy_duplicate(
        self, candidate: Candidate, existing: Sequence[str]
    ) -> bool:
        """Return True if ``candidate`` looks like a near-duplicate of any
        previously-seen text (token_set_ratio above threshold)."""
        threshold = self._cfg.filters.fuzzy_threshold
        if threshold <= 0 or not candidate.cleaned_text:
            return False
        for prev in existing:
            if not prev:
                continue
            score = fuzz.token_set_ratio(candidate.cleaned_text, prev)
            if score >= threshold:
                log.debug(
                    "Fuzzy duplicate ({}>={}): {} ~ {}",
                    int(score),
                    threshold,
                    candidate.cleaned_text[:60],
                    prev[:60],
                )
                return True
        return False

    def is_semantic_duplicate(
        self,
        candidate: Candidate,
        embeddings: Sequence[Sequence[float]],
    ) -> bool:
        """Return True if cosine similarity with any recent embedding exceeds
        the configured threshold."""
        if candidate.embedding is None or not embeddings:
            return False
        sim = max_similarity(candidate.embedding, embeddings)
        return sim >= self._cfg.filters.embedding_similarity_threshold

    # ------------------------------------------------------------------
    # Keyword helpers (used by scoring as well, kept here for cohesion)
    # ------------------------------------------------------------------
    def count_keyword_matches(self, text: str) -> int:
        """Return number of distinct configured keywords found in ``text``."""
        if not text:
            return 0
        text_lc = text.lower()
        return sum(1 for k in self._keywords_lc if k and k in text_lc)


def candidate_from_raw(
    *,
    channel: str,
    message_id: int,
    text: str | None,
    timestamp: datetime,
    views: int = 0,
    forwards: int = 0,
    reactions: dict[str, Any] | None = None,
    media_meta: dict[str, Any] | None = None,
) -> Candidate:
    """Build a :class:`Candidate` and pre-compute the cleaned form."""
    cleaned = clean_text(text)
    return Candidate(
        channel=channel,
        message_id=message_id,
        text=text or "",
        cleaned_text=cleaned,
        timestamp=timestamp,
        views=views,
        forwards=forwards,
        reactions=reactions,
        media_meta=media_meta,
    )
