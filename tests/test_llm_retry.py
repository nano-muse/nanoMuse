"""Unit tests for shared LLM transient-error retry classification and Retry-After handling."""

from __future__ import annotations

import httpx
import openai

from nanomuse.llm.codex import UpstreamError
from nanomuse.llm.gemini_oauth import GeminiOAuthError
from nanomuse.llm.openai_chat import EmptyCompletion, PartialStreamError
from nanomuse.llm.retry import (
    extract_retry_after_seconds,
    is_retryable_llm_error,
    wait_with_retry_after,
)


def _req() -> httpx.Request:
    return httpx.Request("POST", "https://cloud.nanomuse.cn/v1/chat/completions")


def test_inline_sse_upstream_busy_api_error_is_retryable() -> None:
    exc = openai.APIError(
        "The model provider is busy; try again in a moment",
        request=_req(),
        body={
            "error": {
                "message": "The model provider is busy; try again in a moment",
                "type": "upstream",
                "code": "upstream_busy",
                "retry_after": 6,
            }
        },
    )
    assert is_retryable_llm_error(exc) is True
    assert extract_retry_after_seconds(exc) == 6.0


def test_permanent_refusals_and_partial_stream_are_never_retried() -> None:
    exhausted = openai.RateLimitError(
        "The free allowance is used up.",
        response=httpx.Response(429, request=_req()),
        body={
            "error": {"code": "allowance_exhausted", "message": "The free allowance is used up."}
        },
    )
    assert is_retryable_llm_error(exhausted) is False

    daily_cap = openai.RateLimitError(
        "Today's share is used up.",
        response=httpx.Response(429, request=_req()),
        body={"error": {"code": "daily_cap", "message": "Today's share is used up."}},
    )
    assert is_retryable_llm_error(daily_cap) is False

    paused = openai.RateLimitError(
        "Allowance paused",
        response=httpx.Response(429, request=_req()),
        body={"error": {"code": "rate_limited", "paused": True}},
    )
    assert is_retryable_llm_error(paused) is False

    content_rejected = openai.APIError(
        "Content check declined",
        request=_req(),
        body={"error": {"code": "content_rejected", "message": "declined"}},
    )
    assert is_retryable_llm_error(content_rejected) is False

    assert is_retryable_llm_error(PartialStreamError("already streamed")) is False


def test_transient_http_429_5xx_empty_and_oauth_backends_are_retryable() -> None:
    busy_429 = openai.RateLimitError(
        "Too many requests",
        response=httpx.Response(429, headers={"Retry-After": "9"}, request=_req()),
        body={"error": {"code": "provider_busy", "message": "busy"}},
    )
    assert is_retryable_llm_error(busy_429) is True
    assert extract_retry_after_seconds(busy_429) == 9.0

    assert is_retryable_llm_error(EmptyCompletion("empty")) is True
    assert (
        is_retryable_llm_error(UpstreamError(503, "overloaded", retry_after="4", code="upstream"))
        is True
    )
    assert (
        extract_retry_after_seconds(
            UpstreamError(503, "overloaded", retry_after="4", code="upstream")
        )
        == 4.0
    )
    assert is_retryable_llm_error(UpstreamError(429, "quota", code="quota")) is False
    assert is_retryable_llm_error(GeminiOAuthError("http_503", "busy", status=503)) is True
    assert is_retryable_llm_error(GeminiOAuthError("http_400", "bad request", status=400)) is False


def test_wait_with_retry_after_caps_duration() -> None:
    class _Outcome:
        def __init__(self, exc: BaseException) -> None:
            self._exc = exc

        def exception(self) -> BaseException:
            return self._exc

    class _State:
        attempt_number = 1
        outcome = _Outcome(
            openai.APIError(
                "busy",
                request=_req(),
                body={"error": {"code": "upstream_busy", "retry_after": 120}},
            )
        )

    waiter = wait_with_retry_after(min_s=2.0, max_s=30.0)
    assert waiter(_State()) == 30.0  # type: ignore[arg-type]
