"""Embedding helpers — wraps :class:`OpenRouterClient` and provides
cosine-similarity utilities used by the filtering layer."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np

from app.ai.openrouter import OpenRouterClient, estimate_cost
from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.base import session_scope
from app.database.repository import log_api_cost

log = get_logger("embeddings")


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Return cosine similarity between two equal-length vectors."""
    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    if va.size == 0 or vb.size == 0 or va.shape != vb.shape:
        return 0.0
    na = float(np.linalg.norm(va))
    nb = float(np.linalg.norm(vb))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(np.dot(va, vb) / (na * nb))


def max_similarity(query: Sequence[float], candidates: Sequence[Sequence[float]]) -> float:
    """Return the maximum cosine similarity between ``query`` and any of the
    ``candidates``. Returns 0.0 if ``candidates`` is empty."""
    best = 0.0
    for c in candidates:
        s = cosine_similarity(query, c)
        if s > best:
            best = s
    return best


async def embed_texts(
    client: OpenRouterClient,
    texts: list[str],
    *,
    batch_size: int = 32,
    operation: str = "embeddings",
) -> list[list[float]]:
    """Embed a list of texts in batches. Persists cost metrics."""
    if not texts:
        return []

    settings = get_settings()
    # LLM_EMBEDDING_MODEL env var overrides the YAML embedding_model.
    model = settings.env.llm_embedding_model or settings.app.ai.embedding_model
    results: list[list[float]] = []
    total_prompt_tokens = 0

    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        resp = await client.embeddings(model=model, inputs=batch)
        data: list[dict[str, Any]] = resp.get("data") or []
        for item in data:
            vec = item.get("embedding")
            if isinstance(vec, list):
                results.append([float(x) for x in vec])
            else:
                results.append([])
        usage = client.extract_usage(resp)
        total_prompt_tokens += usage["prompt_tokens"]

    cost = estimate_cost(model, total_prompt_tokens, 0)
    try:
        async with session_scope() as session:
            await log_api_cost(
                session,
                provider="openrouter",
                model=model,
                operation=operation,
                prompt_tokens=total_prompt_tokens,
                completion_tokens=0,
                cost_usd=cost,
            )
    except Exception as e:
        log.warning("Failed to persist embedding cost: {}", e)

    return results
