"""Thin async client for OpenAI-compatible chat/embedding APIs.

The canonical target is OpenRouter (``https://openrouter.ai/api/v1``) but
any provider that exposes ``/v1/chat/completions`` (and optionally
``/v1/embeddings``) with Bearer-token auth works — e.g. Ollama Cloud
(``https://ollama.com/v1``), vLLM, llama.cpp server, Together, Fireworks.
The base URL and model name are configurable via env vars
(``LLM_BASE_URL`` / ``LLM_CHAT_MODEL``) or the YAML ``ai`` block.

We use ``httpx`` directly instead of the full ``openai`` SDK to keep the
surface tiny and easy to mock in tests.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.config import get_settings
from app.core.logging import get_logger

log = get_logger("openrouter")


class OpenRouterError(RuntimeError):
    """Raised when the OpenRouter API returns an unrecoverable error."""


# Best-effort per-model pricing in USD per 1M tokens. The real cost is
# returned by OpenRouter in ``X-OR-Usage`` headers when available; this map
# is a fallback for accounting only.
_FALLBACK_PRICING: dict[str, tuple[float, float]] = {
    # model -> (prompt $/MTok, completion $/MTok)
    "openai/gpt-4o-mini": (0.15, 0.60),
    "openai/gpt-4o": (5.00, 15.00),
    "anthropic/claude-3.5-sonnet": (3.00, 15.00),
    "anthropic/claude-3-haiku": (0.25, 1.25),
    "openai/text-embedding-3-small": (0.02, 0.0),
    "openai/text-embedding-3-large": (0.13, 0.0),
}


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Return a USD cost estimate using :data:`_FALLBACK_PRICING`.

    Returns 0.0 if the model is unknown — accounting will under-report rather
    than mislead.
    """
    pricing = _FALLBACK_PRICING.get(model)
    if not pricing:
        return 0.0
    prompt_rate, completion_rate = pricing
    return (
        prompt_tokens * prompt_rate / 1_000_000.0
        + completion_tokens * completion_rate / 1_000_000.0
    )


class OpenRouterClient:
    """Async OpenRouter client with retry/backoff and accounting hooks.

    Parameters
    ----------
    api_key:
        OpenRouter API key. Defaults to the ``OPENROUTER_API_KEY`` env var.
    base_url:
        API base URL. Defaults to the YAML config value.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        settings = get_settings()
        self._api_key = api_key or settings.env.openrouter_api_key
        # Resolution order for base URL: explicit arg → env override
        # (LLM_BASE_URL) → YAML config (ai.base_url).
        resolved = base_url or settings.env.llm_base_url or settings.app.ai.base_url
        self._base_url = resolved.rstrip("/")
        self._referer = settings.env.openrouter_http_referer
        self._app_title = settings.env.openrouter_app_title
        self._timeout = timeout
        self._max_retries = settings.app.ai.max_retries
        self._backoff = settings.app.ai.retry_backoff_seconds

        self._client: httpx.AsyncClient | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def __aenter__(self) -> OpenRouterClient:
        self._client = self._build_client()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    def _build_client(self) -> httpx.AsyncClient:
        headers = {
            "Content-Type": "application/json",
            "HTTP-Referer": self._referer,
            "X-Title": self._app_title,
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return httpx.AsyncClient(
            base_url=self._base_url,
            headers=headers,
            timeout=self._timeout,
        )

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = self._build_client()
        return self._client

    # ------------------------------------------------------------------
    # Core HTTP
    # ------------------------------------------------------------------
    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self._api_key:
            raise OpenRouterError("OPENROUTER_API_KEY is not set")

        client = self._ensure_client()
        retryable = (
            httpx.TimeoutException,
            httpx.ConnectError,
            httpx.ReadError,
            httpx.RemoteProtocolError,
        )

        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(max(1, self._max_retries)),
                wait=wait_exponential(multiplier=self._backoff, min=self._backoff, max=30.0),
                retry=retry_if_exception_type(retryable),
                reraise=True,
            ):
                with attempt:
                    response = await client.post(path, json=payload)
                    # 5xx and 429 — retry; 4xx — bail out.
                    if response.status_code >= 500 or response.status_code == 429:
                        log.warning(
                            "OpenRouter {} returned {} — retrying", path, response.status_code
                        )
                        raise httpx.RemoteProtocolError(
                            f"retryable status {response.status_code}", request=response.request
                        )
                    if response.status_code >= 400:
                        log.error(
                            "OpenRouter {} failed {}: {}",
                            path,
                            response.status_code,
                            response.text[:500],
                        )
                        raise OpenRouterError(
                            f"OpenRouter {path} failed: {response.status_code}"
                        )
                    return response.json()
        except RetryError as e:  # pragma: no cover - defensive
            raise OpenRouterError(f"OpenRouter {path} retries exhausted: {e}") from e
        raise OpenRouterError(f"OpenRouter {path} retries exhausted")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    async def chat(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run a chat completion. Returns the parsed JSON response."""
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if response_format is not None:
            payload["response_format"] = response_format

        return await self._post("/chat/completions", payload)

    async def embeddings(self, *, model: str, inputs: list[str]) -> dict[str, Any]:
        """Run an embeddings request. Inputs are batched by the caller."""
        if not inputs:
            return {"data": [], "usage": {"prompt_tokens": 0, "total_tokens": 0}}
        payload = {"model": model, "input": inputs}
        return await self._post("/embeddings", payload)

    # ------------------------------------------------------------------
    # Convenience helpers
    # ------------------------------------------------------------------
    @staticmethod
    def extract_text(response: dict[str, Any]) -> str:
        """Pull the first choice's text content from a chat response."""
        try:
            return response["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise OpenRouterError(f"Unexpected chat response shape: {e}") from e

    @staticmethod
    def extract_usage(response: dict[str, Any]) -> dict[str, int]:
        """Return prompt/completion/total tokens, defaulting to zeros."""
        usage = response.get("usage") or {}
        return {
            "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
            "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
            "total_tokens": int(usage.get("total_tokens", 0) or 0),
        }

    @staticmethod
    def safe_json(text: str) -> Any:
        """Parse JSON from a model response, tolerating fenced code blocks."""
        text = text.strip()
        if text.startswith("```"):
            # strip ```json ... ``` fence
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:]
            text = text.strip("`\n ")
        return json.loads(text)
