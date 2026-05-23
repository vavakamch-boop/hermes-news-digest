from __future__ import annotations

import math

from app.ai.embeddings import cosine_similarity, max_similarity


def test_cosine_similarity_basic() -> None:
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == 1.0
    assert math.isclose(cosine_similarity([1.0, 0.0], [0.0, 1.0]), 0.0, abs_tol=1e-6)


def test_cosine_similarity_handles_empty() -> None:
    assert cosine_similarity([], [1.0, 0.0]) == 0.0
    assert cosine_similarity([1.0, 0.0], []) == 0.0
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0


def test_max_similarity_returns_best() -> None:
    assert max_similarity([1.0, 0.0], [[0.0, 1.0], [0.9, 0.1]]) > 0.9
