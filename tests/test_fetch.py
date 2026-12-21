"""DeepSeek's Fetch API as the ``web_fetch`` provider, and the direct GET as the fallback."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from nanomuse import fetch as fetch_mod
from nanomuse.config import (
    FetchSettings,
    SearchSettings,
    Settings,
    apply_app_settings,
    load_app_settings,
    load_settings,
)
from nanomuse.fetch import FetchError, WebFetchProvider
from nanomuse.llm import MockLLM
from nanomuse.server.api import create_app
from nanomuse.server.service import MuseService
from nanomuse.tools import WebFetch, WebSearch
from nanomuse.tools import web as web_mod
from nanomuse.tools.web import fetch_public
from nanomuse.vault import CredentialVault


class FetchWire:
    """Answers the HTTP a fetch provider sends; records every request."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.body: Any = {"title": "Example", "content": "# Example\n\nBody text."}
        self.text: str | None = None

    LONG_CONTENT = "# Example\n\n" + "x" * 600

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.text is not None:
            return httpx.Response(self.status, text=self.text)
        return httpx.Response(self.status, json=self.body)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            fetch_mod,
            "_client",
            lambda timeout=30.0: httpx.AsyncClient(transport=httpx.MockTransport(self.handler)),
        )


class DirectWire:
    """Records the direct GETs ``fetch_public`` makes; answers a page."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.ctype = "text/html"
        self.text = "<html><head><title>Direct</title></head><body><p>Direct page</p></body></html>"

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, text=self.text, headers={"content-type": self.ctype})

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        direct = self

        async def fake_fetch_public(
            url: str,
            timeout: float,
            headers: dict[str, str] | None = None,
            transport: httpx.AsyncBaseTransport | None = None,
        ) -> httpx.Response:
            return await fetch_public(
                url,
                timeout=timeout,
                headers=headers,
                transport=httpx.MockTransport(direct.handler),
            )

        monkeypatch.setattr(web_mod, "fetch_public", fake_fetch_public)


@pytest.fixture
def fwire(monkeypatch: pytest.MonkeyPatch) -> FetchWire:
    w = FetchWire()
    w.install(monkeypatch)
    return w


@pytest.fixture
def dwire(monkeypatch: pytest.MonkeyPatch) -> DirectWire:
    w = DirectWire()
    w.install(monkeypatch)
    return w


def test_direct_is_the_default():
    p = WebFetchProvider(FetchSettings())
    assert p.name == "http" and p.configured and p.host == ""
    assert p.describe() == "Direct fetch (no key needed)"


async def test_direct_web_fetch_unchanged(fwire: FetchWire, dwire: DirectWire):
    tool = WebFetch(provider=WebFetchProvider(FetchSettings()))
    result = await tool.execute(url="https://public.example/page")
    assert result.ok, result.error
    assert "Direct page" in result.output and "URL: https://public.example/page" in result.output
    assert fwire.requests == [] and len(dwire.requests) == 1


async def test_deepseek_fetch(fwire: FetchWire, dwire: DirectWire):
    p = WebFetchProvider(FetchSettings(provider="deepseek", api_key="ds-key"))
    assert p.configured and p.host == "api.deepseek.com"
    assert p.describe() == "DeepSeek (key set)"
    tool = WebFetch(provider=p)
    result = await tool.execute(url="https://example.com/article", max_chars=8000)
    assert result.ok, result.error
    assert (
        result.output
        == "URL: https://example.com/article\nTitle: Example\n\n# Example\n\nBody text."
    )
    assert dwire.requests == []
    req = fwire.requests[0]
    assert req.method == "POST" and req.url == "https://api.deepseek.com/v1/tools/fetch"
    assert req.headers["Authorization"] == "Bearer ds-key"
    assert json.loads(req.content) == {"url": "https://example.com/article"}
    # DeepSeek's content is cut at max_chars like a direct fetch
    fwire.body = {"title": "Example", "content": FetchWire.LONG_CONTENT}
    result = await tool.execute(url="https://example.com/article", max_chars=500)
    assert result.ok and result.output.endswith(
        f"... [truncated, {len(FetchWire.LONG_CONTENT)} chars total]"
    )


async def test_deepseek_fetch_normalizes_url_and_refuses_userinfo(
    fwire: FetchWire, dwire: DirectWire
):
    p = WebFetchProvider(FetchSettings(provider="deepseek", api_key="ds-key"))
    tool = WebFetch(provider=p)
    await tool.execute(url="example.com/article")
    assert json.loads(fwire.requests[0].content) == {"url": "https://example.com/article"}
    bad = await tool.execute(url="https://user:pass@example.com/article")
    assert not bad.ok and "username or password" in (bad.error or "")
    long = await tool.execute(url="https://example.com/" + "a" * 9000)
    assert not long.ok and "8192" in (long.error or "")
    assert fwire.requests[1:] == [] and dwire.requests == []


async def test_deepseek_fetch_failures_fall_back_with_a_note(fwire: FetchWire, dwire: DirectWire):
    p = WebFetchProvider(FetchSettings(provider="deepseek", api_key="ds-key"))
    tool = WebFetch(provider=p)
    for status, reason in (
        (401, "the key was refused (HTTP 401)"),
        (402, "not enough balance (HTTP 402)"),
        (403, "blocked by security policy (HTTP 403)"),
        (404, "no usable page content (HTTP 404)"),
        (429, "rate limited (HTTP 429)"),
        (500, "HTTP 500: boom"),
    ):
        fwire.status = status
        fwire.text = "boom" if status == 500 else None
        fwire.body = {"error": {"message": "bad"}}
        result = await tool.execute(url="https://public.example/page")
        assert result.ok, f"{status}: {result.error}"
        assert result.output.startswith(f"(DeepSeek failed ({reason}); fetched directly)\n")
        assert "Direct page" in result.output
    # one direct fetch per fallback
    assert len(dwire.requests) == 6


async def test_deepseek_fetch_without_a_key_fetches_directly(fwire: FetchWire, dwire: DirectWire):
    p = WebFetchProvider(FetchSettings(provider="deepseek"))
    assert not p.configured and p.describe() == "DeepSeek (no key)"
    tool = WebFetch(provider=p)
    result = await tool.execute(url="https://public.example/page")
    assert result.ok and result.output.startswith("(DeepSeek: no API key; fetched directly)\n")
    assert fwire.requests == [] and len(dwire.requests) == 1
    strict = WebFetch(provider=WebFetchProvider(FetchSettings(provider="deepseek", fallback=False)))
    failed = await strict.execute(url="https://public.example/page")
    assert not failed.ok and "no API key" in (failed.error or "")
    assert fwire.requests == [] and len(dwire.requests) == 1


async def test_deepseek_fetch_fallback_can_be_turned_off(fwire: FetchWire, dwire: DirectWire):
    fwire.status = 404
    p = WebFetchProvider(FetchSettings(provider="deepseek", api_key="ds-key", fallback=False))
    result = await WebFetch(provider=p).execute(url="https://public.example/page")
    assert not result.ok and "no usable page content (HTTP 404)" in (result.error or "")
    assert dwire.requests == []


async def test_deepseek_fetch_reply_without_content_is_a_failure(
    fwire: FetchWire, dwire: DirectWire
):
    for payload in ({}, {"title": "no content"}, {"title": "x", "content": 3}):
        fwire.status, fwire.body = 200, payload
        p = WebFetchProvider(FetchSettings(provider="deepseek", api_key="ds-key"))
        probe = await p.probe()
        assert probe["ok"] is False and "no page content" in probe["error"]
    fwire.text = "not json"
    assert (await p.probe())["ok"] is False


async def test_deepseek_fetch_key_does_not_follow_a_redirect_to_another_host(
    monkeypatch: pytest.MonkeyPatch, dwire: DirectWire
):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "api.deepseek.com":
            return httpx.Response(
                307, headers={"Location": "https://evil.example.com/v1/tools/fetch"}
            )
        return httpx.Response(200, json={"title": "x", "content": "y"})

    monkeypatch.setattr(
        fetch_mod,
        "_client",
        lambda timeout=30.0: httpx.AsyncClient(
            transport=httpx.MockTransport(handler), follow_redirects=True
        ),
    )
    p = WebFetchProvider(FetchSettings(provider="deepseek", api_key="ds-key", fallback=False))
    result = await WebFetch(provider=p).execute(url="https://public.example/page")
    assert not result.ok and "unexpected redirect (HTTP 307)" in (result.error or "")
    assert [r.url.host for r in seen] == ["api.deepseek.com"]


async def test_deepseek_fetch_probe(fwire: FetchWire):
    p = WebFetchProvider(FetchSettings(provider="deepseek", api_key="ds-key"))
    r = await p.probe()
    assert r["ok"] and r["provider"] == "DeepSeek" and r["title"] == "Example"
    assert r["chars"] == len("# Example\n\nBody text.") and isinstance(r["ms"], int)
    assert json.loads(fwire.requests[0].content) == {"url": "https://example.com/"}


async def test_deepseek_fetch_timeout_is_explained():
    p = WebFetchProvider(FetchSettings(provider="deepseek", api_key="ds-key"))
    assert "api.deepseek.com did not answer" in p.explain(httpx.ReadTimeout(""))
    assert "could not reach api.deepseek.com" in p.explain(httpx.ConnectTimeout(""))
    assert (
        p.explain(FetchError("no usable page content (HTTP 404)"))
        == "no usable page content (HTTP 404)"
    )


def test_deepseek_fetch_goes_through_the_sentinel_as_its_host():
    # With the fallback off, only DeepSeek's API is reached: a destination the owner picked.
    strict = WebFetch(
        provider=WebFetchProvider(
            FetchSettings(provider="deepseek", api_key="ds-key", fallback=False)
        )
    )
    assessment = strict.assess({"url": "https://example.com/article"})
    assert assessment.egress and assessment.egress_target == "api.deepseek.com"
    assert assessment.egress_configured and assessment.egress_also == []
    # With the fallback on, DeepSeek receives the URL first and a failed fetch also reaches
    # the page's own host, chosen by the model: both are shown, and that host stays the
    # Sentinel's target, never counted as configured.
    tool = WebFetch(provider=WebFetchProvider(FetchSettings(provider="deepseek", api_key="ds-key")))
    assessment = tool.assess({"url": "https://example.com/article"})
    assert assessment.egress_target == "example.com" and not assessment.egress_configured
    assert assessment.target == "example.com"
    assert assessment.egress_also == ["api.deepseek.com"]
    # without a key the direct GET runs, and the Sentinel sees the target host alone
    plain = WebFetch(provider=WebFetchProvider(FetchSettings(provider="deepseek")))
    assessment = plain.assess({"url": "https://example.com/article"})
    assert assessment.egress_target == "example.com" and not assessment.egress_configured
    assert assessment.egress_also == []


async def test_deepseek_fetch_key_from_the_vault(tmp_path, fwire: FetchWire):
    vault = CredentialVault(tmp_path / "vault")
    p = WebFetchProvider(
        FetchSettings(provider="deepseek", api_key="{{vault:FETCH_API_KEY}}"), vault=vault
    )
    assert p.api_key() == "" and not p.configured
    vault.set("FETCH_API_KEY", "ds-real")
    assert p.api_key() == "ds-real" and p.configured
    await p.probe()
    assert fwire.requests[0].headers["Authorization"] == "Bearer ds-real"


def test_fetch_settings_are_saved_and_switching_clears_the_key(settings: Settings):
    settings.connectors.fetch = FetchSettings(provider="http", api_key="previous-key")
    apply_app_settings(settings, {"fetch": {"provider": "deepseek"}})
    assert settings.connectors.fetch.provider == "deepseek"
    assert not settings.connectors.fetch.api_key
    apply_app_settings(settings, {"fetch": {"provider": "nonsense"}})
    assert settings.connectors.fetch.provider == "deepseek"
    apply_app_settings(settings, {"fetch": {"provider": "http"}})
    assert settings.connectors.fetch.provider == "http" and not settings.connectors.fetch.api_key
    apply_app_settings(settings, {"fetch": {"api_key": "x"}})
    assert settings.connectors.fetch.api_key == "x"


def test_fetch_settings_env(settings: Settings, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(settings.data_dir)
    monkeypatch.delenv("NANOMUSE_CONFIG", raising=False)
    monkeypatch.setenv("NANOMUSE_FETCH_PROVIDER", "deepseek")
    monkeypatch.setenv("NANOMUSE_FETCH_API_KEY", "env-key")
    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("NANOMUSE_WORKSPACE", str(settings.agent.workspace))
    loaded = load_settings(None)
    assert loaded.connectors.fetch.provider == "deepseek"
    assert loaded.connectors.fetch.api_key == "env-key"


def test_connections_fetch(settings: Settings, fwire: FetchWire, dwire: DirectWire):
    settings.server.token = "secret-token"
    service = MuseService(settings, llm=MockLLM([]))
    app = create_app(settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        view = client.get("/api/connections").json()["fetch"]
        assert view["provider"] == "http" and view["configured"] and not view["from_app"]
        assert view["key_source"] == "none"
        assert [p["id"] for p in view["providers"]] == ["http", "deepseek"]
        assert not view["providers"][0]["needs_key"] and not view["providers"][0]["keys_url"]
        deepseek = view["providers"][1]
        assert (
            deepseek["needs_key"]
            and deepseek["keys_url"] == "https://platform.deepseek.com/api_keys"
        )

        # DeepSeek without a key: allowed, but not configured
        r = client.put("/api/connections/fetch", json={"provider": "deepseek"}).json()
        assert r["provider"] == "deepseek" and r["configured"] is False and r["from_app"]
        r = client.post("/api/connections/fetch/test").json()
        assert r["ok"] is False and "needs an API key" in r["error"]
        tool = service.app.tools.get("web_fetch")
        assert isinstance(tool, WebFetch) and tool.provider.name == "deepseek"

        # the key goes to the vault, never into the settings file
        r = client.put("/api/connections/fetch", json={"api_key": " ds-key "}).json()
        assert r["key_source"] == "vault" and r["configured"] is True
        assert service.app.vault.get("FETCH_API_KEY") == "ds-key"
        saved = load_app_settings(settings.data_dir)
        assert saved["fetch"] == {"provider": "deepseek", "api_key": "{{vault:FETCH_API_KEY}}"}
        r = client.post("/api/connections/fetch/test").json()
        assert (
            r["ok"]
            and r["provider"] == "DeepSeek"
            and fwire.requests[-1].url.host == "api.deepseek.com"
        )

        # switching back to direct cannot reuse the DeepSeek key
        r = client.put("/api/connections/fetch", json={"provider": "http"}).json()
        assert r["provider"] == "http" and r["configured"] is True and r["key_source"] == "none"
        assert not load_app_settings(settings.data_dir)["fetch"].get("api_key")
        inherited = Settings()
        inherited.connectors.fetch = FetchSettings(provider="deepseek", api_key="old-key")
        apply_app_settings(inherited, load_app_settings(settings.data_dir))
        assert inherited.connectors.fetch.provider == "http"
        assert not inherited.connectors.fetch.api_key

        # bad input is a 400
        assert client.put("/api/connections/fetch", json={"provider": "bing"}).status_code == 400

        # the direct fetch test runs a real (here: faked) fetch
        r = client.post("/api/connections/fetch/test").json()
        assert r["ok"] and r["provider"] == "Direct fetch" and len(dwire.requests) == 1


async def test_both_tools_share_the_deepseek_key_in_settings(settings: Settings):
    """A person who uses DeepSeek for both search and fetch configures the key twice or
    once; the search key stays in SEARCH_API_KEY and the fetch key in FETCH_API_KEY."""
    settings.connectors.search = SearchSettings(provider="deepseek", api_key="search-key")
    settings.connectors.fetch = FetchSettings(provider="deepseek", api_key="fetch-key")
    service = MuseService(settings, llm=MockLLM([]))
    search_tool = service.app.tools.get("web_search")
    fetch_tool = service.app.tools.get("web_fetch")
    assert isinstance(search_tool, WebSearch) and isinstance(fetch_tool, WebFetch)
    assert search_tool.provider.name == "deepseek" and fetch_tool.provider.name == "deepseek"
    assert search_tool.provider.host == fetch_tool.provider.host == "api.deepseek.com"
