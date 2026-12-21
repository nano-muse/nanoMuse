"""Web fetch behind the ``web_fetch`` tool.

By default the runtime fetches the page from this machine with a GET and converts it to
Markdown or text. When DeepSeek's Fetch API is picked in ``[connectors.fetch]`` or from
*Connections → Web fetch*, the page is fetched from DeepSeek's servers and returned as
Markdown, with a DeepSeek API key (the same key as its models and its search provider),
billed per successful fetch to that account. A failed fetch falls back to the direct GET
once, with a note, so a lapsed key or a refused page does not stop a task.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import httpx

from nanomuse.config import FetchSettings
from nanomuse.logger import logger
from nanomuse.vault import CredentialVault

PROVIDERS: dict[str, dict[str, Any]] = {
    "http": {"label": "Direct fetch", "needs_key": False, "host": ""},
    # DeepSeek: the Fetch API at api.deepseek.com/v1/tools/fetch with a DeepSeek API key,
    # billed per successful request to that account.
    "deepseek": {
        "label": "DeepSeek",
        "needs_key": True,
        "host": "api.deepseek.com",
        "keys_url": "https://platform.deepseek.com/api_keys",
    },
}
TIMEOUT = 30.0
DEEPSEEK_FETCH_URL = "https://api.deepseek.com/v1/tools/fetch"
# A probe URL for the test button: a public page that does not need an account.
PROBE_URL = "https://example.com/"


def _client(timeout: float = TIMEOUT) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout)


@dataclass
class FetchResult:
    title: str
    content: str


class FetchError(Exception):
    """The provider did not answer with page content."""


class WebFetchProvider:
    """One fetch provider, chosen by settings: the direct GET on this machine or DeepSeek's
    Fetch API, with the direct GET behind it as the fallback."""

    def __init__(self, settings: FetchSettings, vault: CredentialVault | None = None):
        self.settings = settings
        self.vault = vault

    @property
    def name(self) -> str:
        return self.settings.provider

    @property
    def label(self) -> str:
        return PROVIDERS[self.name]["label"]

    @property
    def host(self) -> str:
        """Where a DeepSeek fetch goes, or empty for the direct fetch."""
        return str(PROVIDERS[self.name]["host"])

    def api_key(self) -> str:
        key = self.settings.api_key
        if key and self.vault is not None and self.vault.has_placeholders(key):
            key = self.vault.resolve(key, strict=False)
            if self.vault.has_placeholders(key):
                key = ""
        return key

    @property
    def configured(self) -> bool:
        if PROVIDERS[self.name]["needs_key"]:
            return bool(self.api_key())
        return True

    def describe(self) -> str:
        if self.name == "http":
            return "Direct fetch (no key needed)"
        return f"{self.label} ({'key set' if self.api_key() else 'no key'})"

    def explain(self, exc: Exception) -> str:
        """Why a fetch failed, in words: httpx's timeouts have empty messages."""
        if isinstance(exc, httpx.ConnectTimeout | httpx.ConnectError):
            return f"could not reach {self.host}" + (f" ({exc})" if str(exc) else "")
        if isinstance(exc, httpx.TimeoutException):
            return f"{self.host} did not answer within {TIMEOUT:g}s"
        if isinstance(exc, FetchError):
            return str(exc)
        return f"{type(exc).__name__}: {str(exc)[:160]}".rstrip(": ")

    async def fetch(self, url: str, timeout: float = TIMEOUT) -> FetchResult:
        """Fetch ``url`` through DeepSeek's Fetch API: the page comes back as Markdown with
        its title. Redirects are not followed: the key goes to api.deepseek.com only."""
        async with _client(timeout) as client:
            resp = await client.post(
                DEEPSEEK_FETCH_URL,
                json={"url": url},
                headers={
                    "Accept": "application/json",
                    "Authorization": f"Bearer {self.api_key()}",
                    "Content-Type": "application/json",
                },
                follow_redirects=False,
            )
        if resp.status_code == 401:
            raise FetchError("the key was refused (HTTP 401)")
        if resp.status_code == 402:
            raise FetchError("not enough balance (HTTP 402)")
        if resp.status_code == 403:
            raise FetchError("blocked by security policy (HTTP 403)")
        if resp.status_code == 404:
            raise FetchError("no usable page content (HTTP 404)")
        if resp.status_code == 429:
            raise FetchError("rate limited (HTTP 429)")
        if 300 <= resp.status_code < 400:
            raise FetchError(f"unexpected redirect (HTTP {resp.status_code})")
        if resp.status_code >= 400:
            raise FetchError(f"HTTP {resp.status_code}: {_error_message(resp)[:120]}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise FetchError("the reply was not JSON (is the URL a fetch API?)") from exc
        if not isinstance(data, dict) or not isinstance(data.get("content"), str):
            raise FetchError("the reply carried no page content")
        title = data.get("title")
        return FetchResult(title=title if isinstance(title, str) else "", content=data["content"])

    async def probe(self, url: str = PROBE_URL) -> dict[str, Any]:
        """One fetch against the configured provider, no fallback, for the test button."""
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            if self.name == "http":
                from nanomuse.tools.web import USER_AGENT, fetch_public

                resp = await fetch_public(
                    url,
                    timeout=TIMEOUT,
                    headers={"User-Agent": USER_AGENT, "Accept-Language": "en,zh;q=0.8"},
                )
                if resp.status_code >= 400:
                    raise FetchError(f"HTTP {resp.status_code}")
                result = FetchResult(title="", content=resp.text)
            else:
                result = await self.fetch(url)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": self.explain(exc)}
        return {
            "ok": True,
            "provider": self.label,
            "title": result.title,
            "chars": len(result.content),
            "ms": int((loop.time() - started) * 1000),
        }

    def fallback_note(self, reason: str | None = None) -> str:
        """The note put on top of a direct fetch that stood in for DeepSeek."""
        if reason is None:
            return f"{self.label}: no API key; fetched directly"
        return f"{self.label} failed ({reason}); fetched directly"

    def log_fallback(self, reason: str | None = None) -> None:
        if reason is None:
            logger.warning(
                "{} is the fetch provider but has no API key; fetching directly", self.label
            )
        else:
            logger.warning("{} fetch failed ({}); fetching directly", self.label, reason)


def _error_message(resp: httpx.Response) -> str:
    try:
        data = resp.json()
    except ValueError:
        return resp.text.strip()[:120]
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message.strip():
                return message.strip()[:120]
    return resp.text.strip()[:120]


__all__ = [
    "DEEPSEEK_FETCH_URL",
    "PROBE_URL",
    "PROVIDERS",
    "FetchError",
    "FetchResult",
    "WebFetchProvider",
]
