"""Lightweight trend / duplicate-cluster detection used by the evening digest.

We avoid heavy ML deps and rely on rapidfuzz for string similarity plus the
already-computed embeddings for semantic grouping (when present).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
from rapidfuzz import fuzz

from app.ai.embeddings import cosine_similarity


@dataclass(slots=True)
class Cluster:
    """A group of messages considered to be about the same topic."""

    leader_idx: int
    members: list[int] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)


def cluster_messages(
    texts: Sequence[str],
    *,
    embeddings: Sequence[Sequence[float]] | None = None,
    sim_threshold: float = 0.86,
    fuzzy_threshold: int = 85,
) -> list[Cluster]:
    """Greedy single-link clustering.

    The leader of each cluster is the first message that didn't fit into an
    existing one. Subsequent messages are compared against every leader and
    appended to the first cluster whose similarity exceeds the threshold.
    """
    clusters: list[Cluster] = []
    use_emb = bool(embeddings) and len(embeddings) == len(texts)  # type: ignore[arg-type]

    for i, text in enumerate(texts):
        placed = False
        for cluster in clusters:
            leader_idx = cluster.leader_idx
            similar = False
            if use_emb:
                e_a = embeddings[i]  # type: ignore[index]
                e_b = embeddings[leader_idx]  # type: ignore[index]
                if e_a and e_b and cosine_similarity(e_a, e_b) >= sim_threshold:
                    similar = True
            if not similar and text and texts[leader_idx]:
                score = fuzz.token_set_ratio(text, texts[leader_idx])
                if score >= fuzzy_threshold:
                    similar = True
            if similar:
                cluster.members.append(i)
                placed = True
                break
        if not placed:
            clusters.append(Cluster(leader_idx=i, members=[i]))

    return clusters


def top_keywords(texts: Sequence[str], *, top_k: int = 8) -> list[tuple[str, int]]:
    """Return ``top_k`` most common tokens (length >= 4) across ``texts``."""
    counter: Counter[str] = Counter()
    for text in texts:
        for token in text.lower().split():
            token = token.strip(".,!?:;()[]\"'«»—–-…")
            if len(token) >= 4 and not token.isdigit():
                counter[token] += 1
    return counter.most_common(top_k)


def centroid(vectors: Sequence[Sequence[float]]) -> list[float]:
    """Average vector — used to summarize a topic cluster."""
    if not vectors:
        return []
    arr = np.asarray(vectors, dtype=np.float32)
    return arr.mean(axis=0).tolist()
