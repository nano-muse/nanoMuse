"""Shared transient-error retry policy for all nanoMuse Python LLM backends.

Distinguishes genuinely transient failures (upstream 429 busy/rate-limit, HTTP 5xx,
embedded SSE ``upstream_busy``/``provider_busy``/``overloaded`` errors, transport drops,
empty replies) from permanent account/billing/request refusals (``allowance_exhausted``,
``daily_cap``, ``allowance_paused``, ``out_of_tokens``, ``insufficient_quota``,
``content_rejected``, ``PartialStreamError``).
"""

from __future__ import annotations

import random
import re
from typing import Any

import httpx
import openai
from tenacity import RetryCallState

# Refusal codes that must NEVER be retried because waiting will not resolve them.
_NON_RETRYABLE_CODES = frozenset(
    {
        "allowance_exhausted",
        "allowance_paused",
        "daily_cap",
        "out_of_tokens",
        "session_budget",
        "daily_budget",
        "locked",
        "account_disabled",
        "account_deleted",
        "bad_key",
        "client_not_supported",
        "service_paused",
        "content_rejected",
        "insufficient_quota",
        "billing_hard_limit_reached",
        "invalid_api_key",
        "region_blocked",
        "hosted_media_retired",
        "quota",
        "unauthorized",
        "forbidden",
    }
)

# Error codes that explicitly signify transient upstream saturation or failure.
_RETRYABLE_CODES = frozenset(
    {
        "upstream_busy",
        "provider_busy",
        "rate_limited",
        "too_many_in_flight",
        "rate_limit_exceeded",
        "rate_limit",
        "overloaded",
        "overloaded_error",
        "server_error",
        "upstream",
        "unreachable",
        "timeout",
        "upstream_500",
        "upstream_502",
        "upstream_503",
        "upstream_504",
        "upstream_529",
        "service_unavailable",
        "internal_error",
    }
)

_NON_RETRYABLE_TEXT_RE = re.compile(
    r"allowance_exhausted|allowance_paused|daily_cap|out_of_tokens|insufficient_quota|"
    r"billing_hard_limit|quota exceeded|exceeded your current quota|content_rejected",
    re.IGNORECASE,
)

_RETRYABLE_TEXT_RE = re.compile(
    r"provider is busy|upstream_busy|provider_busy|too many requests|rate.?limit|"
    r"overloaded|temporarily unavailable|try again in a moment|try again later|"
    r"server_error|bad gateway|gateway timeout|service unavailable",
    re.IGNORECASE,
)


def inline_error(value: Any) -> dict[str, Any]:
    """An error inside a successful HTTP response. Ignore empty placeholders."""
    if hasattr(value, "model_dump"):
        value = value.model_dump(exclude_none=True)
    if isinstance(value, str):
        value = {"message": value.strip()}
    if not isinstance(value, dict):
        return {}
    if not any(v.strip() if isinstance(v, str) else v for v in value.values()):
        return {}
    return value


def inline_error_label(error: dict[str, Any]) -> str:
    """Only display known codes. Gateways sometimes echo the request in an error."""
    transient = ""
    for field in ("code", "type", "message"):
        code = error.get(field)
        if isinstance(code, str):
            code = code.strip().lower()
            if code in _NON_RETRYABLE_CODES:
                return code
            if code in _RETRYABLE_CODES and not transient:
                transient = code
    return transient or "upstream error"


def _extract_error_dict(exc: BaseException) -> dict[str, Any]:
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        inner = body.get("error")
        if isinstance(inner, dict):
            return inner
        return body
    return {}


def extract_error_code(exc: BaseException) -> str:
    err = _extract_error_dict(exc)
    raw = err.get("code") or getattr(exc, "code", None)
    if isinstance(raw, str) and raw.strip():
        return raw.strip().lower()
    raw_type = err.get("type") or getattr(exc, "type", None)
    if isinstance(raw_type, str) and raw_type.strip():
        return raw_type.strip().lower()
    return ""


def extract_retry_after_seconds(exc: BaseException, *, cap_s: float = 30.0) -> float | None:
    """Return a bounded Retry-After duration in seconds from HTTP headers or JSON body."""
    err = _extract_error_dict(exc)
    raw = err.get("retry_after")
    if raw is None:
        raw = getattr(exc, "retry_after", None)
    if isinstance(raw, (int, float)) and raw > 0:
        return max(1.0, min(float(raw), cap_s))
    if isinstance(raw, str):
        try:
            val = float(raw.strip())
            if val > 0:
                return max(1.0, min(val, cap_s))
        except ValueError:
            pass
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) if response is not None else None
    if headers is not None:
        hdr = headers.get("retry-after") or headers.get("Retry-After")
        if isinstance(hdr, str):
            text = hdr.strip()
            try:
                val = float(text)
                if val > 0:
                    return max(1.0, min(val, cap_s))
            except ValueError:
                pass
    return None


def is_retryable_llm_error(exc: BaseException) -> bool:
    """True when retrying the LLM request after backoff can reasonably succeed."""
    cls_name = type(exc).__name__
    if cls_name == "PartialStreamError":
        return False
    if cls_name == "EmptyCompletion":
        return True
    if isinstance(
        exc,
        (
            openai.APIConnectionError,
            openai.APITimeoutError,
            httpx.TransportError,
            httpx.TimeoutException,
        ),
    ):
        return True
    if isinstance(
        exc,
        (
            openai.AuthenticationError,
            openai.PermissionDeniedError,
            openai.BadRequestError,
            openai.NotFoundError,
        ),
    ):
        return False

    code = extract_error_code(exc)
    if code in _NON_RETRYABLE_CODES:
        return False

    err = _extract_error_dict(exc)
    if err.get("paused") is True or inline_error_label(err) in _NON_RETRYABLE_CODES:
        return False

    msg = str(exc)
    # A gateway error can have a deliberately generic display label. Its message
    # still distinguishes a temporary overload from a permanent quota refusal.
    if isinstance(err.get("message"), str):
        msg += "\n" + err["message"]
    if _NON_RETRYABLE_TEXT_RE.search(msg):
        return False

    if isinstance(exc, openai.InternalServerError):
        return True
    if isinstance(exc, openai.RateLimitError):
        return True

    if code in _RETRYABLE_CODES or code.startswith("upstream_5"):
        return True

    status = getattr(exc, "status_code", None) or getattr(exc, "status", None) or err.get("status")
    if isinstance(status, int) and (status == 429 or status >= 500):
        return True
    if err.get("retryable") is True:
        return True

    # Embedded SSE error frames inside HTTP 200 raise base openai.APIError.
    if isinstance(exc, openai.APIError) and _RETRYABLE_TEXT_RE.search(msg):
        return True

    return False


def wait_with_retry_after(
    *,
    min_s: float = 2.0,
    max_s: float = 30.0,
    multiplier: float = 2.0,
):
    """Tenacity wait callback honoring Retry-After with jittered exponential fallback."""

    def _wait(retry_state: RetryCallState) -> float:
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        if exc is not None:
            ra = extract_retry_after_seconds(exc, cap_s=max_s)
            if ra is not None:
                return ra
        attempt = max(1, retry_state.attempt_number)
        base = min(max_s, max(min_s, multiplier * (2 ** (attempt - 1))))
        jitter = random.uniform(0.85, 1.15)
        return min(max_s, max(min_s, base * jitter))

    return _wait
