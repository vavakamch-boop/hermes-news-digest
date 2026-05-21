from __future__ import annotations

from app.digest.trends import cluster_messages, top_keywords


def test_cluster_groups_near_duplicates() -> None:
    texts = [
        "OpenAI представила новую модель GPT-5 которая значительно быстрее",
        "OpenAI представила новую модель GPT 5, работает быстрее предыдущей",
        "Биткоин обновил исторический максимум 100к долларов",
    ]
    clusters = cluster_messages(texts, fuzzy_threshold=70)
    members = [sorted(c.members) for c in clusters]
    assert [0, 1] in members
    assert [2] in members


def test_top_keywords() -> None:
    texts = [
        "openai openai новая модель новая",
        "openai новая модель",
    ]
    tops = top_keywords(texts, top_k=3)
    words = [w for w, _ in tops]
    assert "openai" in words
    assert "новая" in words
