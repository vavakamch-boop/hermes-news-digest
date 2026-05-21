from __future__ import annotations

from app.ai.openrouter import OpenRouterClient, estimate_cost


def test_extract_text_and_usage() -> None:
    response = {
        "choices": [{"message": {"content": "hello"}}],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
        },
    }
    assert OpenRouterClient.extract_text(response) == "hello"
    usage = OpenRouterClient.extract_usage(response)
    assert usage["prompt_tokens"] == 10
    assert usage["completion_tokens"] == 5
    assert usage["total_tokens"] == 15


def test_safe_json_handles_fenced_block() -> None:
    raw = "```json\n[{\"id\": 1, \"relevance\": 0.5}]\n```"
    parsed = OpenRouterClient.safe_json(raw)
    assert parsed == [{"id": 1, "relevance": 0.5}]


def test_safe_json_plain() -> None:
    parsed = OpenRouterClient.safe_json('{"a": 1}')
    assert parsed == {"a": 1}


def test_estimate_cost_known_model() -> None:
    cost = estimate_cost("openai/gpt-4o-mini", prompt_tokens=1_000_000, completion_tokens=0)
    assert abs(cost - 0.15) < 1e-6


def test_estimate_cost_unknown_model() -> None:
    assert estimate_cost("unknown/model", 100, 100) == 0.0
