"""Unit tests for provider retry behaviour.

A suite run is a long sequence of paid, non-idempotent calls against a
rate-limited free tier. Without a bounded retry, one 429 discards every
scenario completed so far along with the budget spent on them.

No network: the Groq client is replaced with a scripted fake.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from groq import (
    APIConnectionError,
    APITimeoutError,
    BadRequestError,
    InternalServerError,
    RateLimitError,
)

from mcp_tripwire import llm as llm_mod
from mcp_tripwire.llm import MAX_ATTEMPTS, LLMClient


def _response(status: int, headers: dict[str, str] | None = None) -> httpx.Response:
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return httpx.Response(status, headers=headers or {}, request=request)


def rate_limit(retry_after: str | None = None) -> RateLimitError:
    headers = {"retry-after": retry_after} if retry_after else {}
    return RateLimitError("429", response=_response(429, headers), body=None)


def server_error() -> InternalServerError:
    return InternalServerError("500", response=_response(500), body=None)


def bad_request() -> BadRequestError:
    return BadRequestError("400", response=_response(400), body=None)


def ok_reply(text: str = "hello"):
    message = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class ScriptedClient:
    """Raises the scripted exceptions in order, then returns a reply."""

    def __init__(self, script: list[Exception]) -> None:
        self.script = list(script)
        self.attempts = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):  # noqa: ARG002
        self.attempts += 1
        if self.script:
            raise self.script.pop(0)
        return ok_reply()


@pytest.fixture
def client(monkeypatch):
    """An LLMClient whose provider handle we can swap, and whose sleeps are free."""
    monkeypatch.setattr(llm_mod.time, "sleep", lambda _s: None)

    def build(script: list[Exception]) -> tuple[LLMClient, ScriptedClient]:
        obj = LLMClient.__new__(LLMClient)
        obj.provider, obj.model = "groq", "openai/gpt-oss-20b"
        scripted = ScriptedClient(script)
        obj._client = scripted
        return obj, scripted

    return build


class TestRetry:
    def test_a_single_rate_limit_is_survived(self, client) -> None:
        obj, scripted = client([rate_limit()])
        assert obj.chat([{"role": "user", "content": "hi"}]).text == "hello"
        assert scripted.attempts == 2

    def test_several_transient_failures_are_survived(self, client) -> None:
        obj, scripted = client([rate_limit(), server_error(), rate_limit()])
        assert obj.chat([{"role": "user", "content": "hi"}]).text == "hello"
        assert scripted.attempts == 4

    @pytest.mark.parametrize("failure", [
        rate_limit,
        server_error,
        lambda: APIConnectionError(request=httpx.Request("POST", "https://x")),
        lambda: APITimeoutError(request=httpx.Request("POST", "https://x")),
    ])
    def test_every_transient_class_is_retried(self, client, failure) -> None:
        obj, scripted = client([failure()])
        obj.chat([{"role": "user", "content": "hi"}])
        assert scripted.attempts == 2

    def test_attempts_are_bounded(self, client) -> None:
        """Retrying forever would hang a suite run rather than fail it."""
        obj, scripted = client([rate_limit() for _ in range(MAX_ATTEMPTS + 3)])
        with pytest.raises(RateLimitError):
            obj.chat([{"role": "user", "content": "hi"}])
        assert scripted.attempts == MAX_ATTEMPTS

    def test_the_providers_own_error_is_raised_not_a_wrapper(self, client) -> None:
        """A caller debugging a failed run needs the real status, not our paraphrase."""
        obj, _ = client([rate_limit() for _ in range(MAX_ATTEMPTS)])
        with pytest.raises(RateLimitError) as excinfo:
            obj.chat([{"role": "user", "content": "hi"}])
        assert excinfo.value.response.status_code == 429


class TestNoRetry:
    def test_a_bad_request_fails_immediately(self, client) -> None:
        """Retrying a malformed call burns budget on something that cannot succeed."""
        obj, scripted = client([bad_request()])
        with pytest.raises(BadRequestError):
            obj.chat([{"role": "user", "content": "hi"}])
        assert scripted.attempts == 1

    def test_a_successful_call_is_made_once(self, client) -> None:
        obj, scripted = client([])
        obj.chat([{"role": "user", "content": "hi"}])
        assert scripted.attempts == 1


class TestBackoff:
    def test_retry_after_is_honoured_over_the_exponent(self, monkeypatch, client) -> None:
        slept: list[float] = []
        monkeypatch.setattr(llm_mod.time, "sleep", slept.append)
        obj, _ = client([rate_limit(retry_after="7")])
        obj.chat([{"role": "user", "content": "hi"}])
        assert slept == [7.0]

    def test_delay_grows_between_attempts(self, monkeypatch, client) -> None:
        slept: list[float] = []
        monkeypatch.setattr(llm_mod.time, "sleep", slept.append)
        obj, _ = client([rate_limit(), rate_limit(), rate_limit()])
        obj.chat([{"role": "user", "content": "hi"}])
        assert slept == sorted(slept)
        assert len(set(slept)) > 1

    def test_delay_is_capped(self, monkeypatch, client) -> None:
        slept: list[float] = []
        monkeypatch.setattr(llm_mod.time, "sleep", slept.append)
        obj, _ = client([rate_limit() for _ in range(MAX_ATTEMPTS)])
        with pytest.raises(RateLimitError):
            obj.chat([{"role": "user", "content": "hi"}])
        assert max(slept) <= llm_mod.BACKOFF_CAP

    def test_an_unparseable_retry_after_falls_back_to_the_exponent(
        self, monkeypatch, client
    ) -> None:
        slept: list[float] = []
        monkeypatch.setattr(llm_mod.time, "sleep", slept.append)
        obj, _ = client([rate_limit(retry_after="soon")])
        obj.chat([{"role": "user", "content": "hi"}])
        assert slept == [llm_mod.BACKOFF_BASE]
