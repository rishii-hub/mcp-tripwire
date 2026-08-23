"""Provider-agnostic chat client with tool calling.

Free-tier model catalogues churn without notice. ``verify_model()`` checks the
configured model against the live catalogue, but nothing calls it yet: when a
model is retired the failure surfaces as a provider error from inside
``chat()``, partway through a run, rather than as a clear message at startup.
Wiring it into the suite scripts is tracked in docs/ISSUES_TO_FILE.md.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from groq import APIConnectionError, APITimeoutError, InternalServerError, RateLimitError

from mcp_tripwire.config import SETTINGS
from mcp_tripwire.logging import get_logger

log = get_logger(__name__)

# Transient classes only. A BadRequestError or AuthenticationError will not
# improve on a second attempt, and retrying one wastes the run's remaining
# budget on a call that cannot succeed.
_RETRYABLE = (RateLimitError, APIConnectionError, APITimeoutError, InternalServerError)

MAX_ATTEMPTS = 5
BACKOFF_BASE = 2.0
BACKOFF_CAP = 30.0


def _retry_after(exc: Exception) -> float | None:
    """Honour the provider's own backoff hint when it sends one.

    A server that says how long to wait knows better than our exponent does.
    """
    response = getattr(exc, "response", None)
    header = getattr(response, "headers", {}).get("retry-after") if response else None
    if header is None:
        return None
    try:
        return min(BACKOFF_CAP, float(header))
    except (TypeError, ValueError):
        return None


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Reply:
    text: str
    tool_calls: list[ToolCall]


class LLMClient:
    """Thin wrapper over an OpenAI-compatible chat API."""

    def __init__(self, provider: str | None = None, model: str | None = None) -> None:
        self.provider = provider or SETTINGS.provider
        self.model = model or SETTINGS.model
        if self.provider == "groq":
            from groq import Groq

            self._client = Groq()
        else:
            raise ValueError(f"unsupported provider: {self.provider!r}")
        log.info("llm provider=%s model=%s", self.provider, self.model)

    def verify_model(self) -> None:
        """Fail loudly if the configured model is no longer served."""
        available = {m.id for m in self._client.models.list().data}
        if self.model not in available:
            raise RuntimeError(
                f"model {self.model!r} is not available. Served: {sorted(available)}"
            )

    def _create(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None):
        """Call the provider, retrying transient failures with backoff.

        A suite run is a long sequence of calls against a rate-limited free
        tier, and every one of them is a paid, non-idempotent step: without a
        retry a single 429 discards every scenario completed so far along with
        the budget spent on them. Only transient classes are retried — a bad
        request or an auth failure will not improve on a second attempt.
        """
        last: Exception | None = None
        for attempt in range(MAX_ATTEMPTS):
            try:
                return self._client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    tools=tools or None,
                    max_tokens=SETTINGS.max_tokens,
                    temperature=SETTINGS.temperature,
                )
            except _RETRYABLE as exc:
                last = exc
                if attempt == MAX_ATTEMPTS - 1:
                    break
                delay = _retry_after(exc) or min(BACKOFF_CAP, BACKOFF_BASE * 2**attempt)
                log.warning(
                    "%s from provider, retrying in %.1fs (attempt %d/%d)",
                    type(exc).__name__, delay, attempt + 1, MAX_ATTEMPTS,
                )
                time.sleep(delay)

        log.error("provider call failed after %d attempts", MAX_ATTEMPTS)
        raise last  # noqa: RSE102 — re-raise the provider's own error, not a wrapper

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> Reply:
        import json

        response = self._create(messages, tools)
        message = response.choices[0].message
        calls: list[ToolCall] = []
        for raw in message.tool_calls or []:
            try:
                args = json.loads(raw.function.arguments or "{}")
            except json.JSONDecodeError:
                log.warning("malformed tool arguments from model: %r", raw.function.arguments)
                args = {}
            calls.append(ToolCall(id=raw.id, name=raw.function.name, arguments=args))
        return Reply(text=message.content or "", tool_calls=calls)
