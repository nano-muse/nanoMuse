"""Web search providers: DuckDuckGo by default, Brave / Tavily / Serply / You.com / Parallel /
Keenable / SearXNG by settings, the fallback to DuckDuckGo with a note, keys from the vault,
the tool, the API and the doctor."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from nanomuse import search as search_mod
from nanomuse.config import SearchSettings, Settings, apply_app_settings, load_app_settings
from nanomuse.llm import MockLLM
from nanomuse.search import SearchResult, WebSearchProvider, _region
from nanomuse.server.api import create_app
from nanomuse.server.service import MuseService
from nanomuse.tools import WebSearch
from nanomuse.vault import CredentialVault

DDG_ROWS = [
    {"title": "nanoMuse", "href": "https://github.com/nano-muse/nanoMuse", "body": "An agent."},
    {"title": "Muse", "href": "https://example.com/muse", "body": "Something else."},
]


class Wire:
    """Answers the HTTP a provider sends; records every request."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.body: Any = {}
        self.text: str | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.text is not None:
            return httpx.Response(self.status, text=self.text)
        return httpx.Response(self.status, json=self.body)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            search_mod,
            "_client",
            lambda: httpx.AsyncClient(transport=httpx.MockTransport(self.handler)),
        )


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    w = Wire()
    w.install(monkeypatch)
    return w


@pytest.fixture
def ddg(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """DuckDuckGo answers from a list instead of the network; records the calls."""
    calls: list[dict[str, Any]] = []

    async def fake(query: str, max_results: int, region: str) -> list[SearchResult]:
        calls.append({"query": query, "max_results": max_results, "region": region})
        return [
            SearchResult(title=r["title"], url=r["href"], snippet=r["body"])
            for r in DDG_ROWS[:max_results]
        ]

    monkeypatch.setattr(WebSearchProvider, "_ddg", staticmethod(fake))
    return calls


def test_region_codes():
    assert _region("") == ("", "")
    assert _region("wt-wt") == ("", "")
    assert _region("cn-zh") == ("CN", "zh")
    assert _region("US-EN") == ("US", "en")
    assert _region("nonsense") == ("", "")


async def test_duckduckgo_is_the_default(ddg):
    p = WebSearchProvider(SearchSettings())
    assert p.name == "duckduckgo" and p.configured and p.host == "duckduckgo.com"
    assert p.describe() == "DuckDuckGo (no key needed)"
    results, note = await p.search("nanomuse", 1, "cn-zh")
    assert note == "" and [r.title for r in results] == ["nanoMuse"]
    assert ddg == [{"query": "nanomuse", "max_results": 1, "region": "cn-zh"}]


async def test_duckduckgo_queries_only_its_own_engine(monkeypatch: pytest.MonkeyPatch):
    seen: list[dict[str, Any]] = []

    class FakeDDGS:
        def __enter__(self) -> FakeDDGS:
            return self

        def __exit__(self, *_: object) -> bool:
            return False

        def text(self, query: str, **kwargs: Any) -> list[dict[str, str]]:
            seen.append({"query": query, **kwargs})
            return [{"title": "T", "href": "https://t.example", "body": "B"}]

    monkeypatch.setattr("ddgs.DDGS", FakeDDGS)
    results = await WebSearchProvider._ddg("nanomuse", 2, "cn-zh")
    assert seen == [
        {"query": "nanomuse", "region": "cn-zh", "max_results": 2, "backend": "duckduckgo"}
    ]
    assert [(r.title, r.url, r.snippet) for r in results] == [("T", "https://t.example", "B")]


async def test_brave(wire: Wire, ddg):
    wire.body = {
        "web": {
            "results": [
                {"title": "A", "url": "https://a.example", "description": " first "},
                {"title": "B", "url": "https://b.example", "description": "second"},
                {"title": "C", "url": "https://c.example", "description": "third"},
            ]
        }
    }
    p = WebSearchProvider(SearchSettings(provider="brave", api_key="brv-key"))
    assert p.configured and p.host == "api.search.brave.com"
    assert p.describe() == "Brave Search (key set)"
    results, note = await p.search("nanomuse", 2, "cn-zh")
    assert note == "" and ddg == []
    assert [(r.title, r.snippet) for r in results] == [("A", "first"), ("B", "second")]
    req = wire.requests[0]
    assert req.method == "GET" and req.url.host == "api.search.brave.com"
    assert req.headers["X-Subscription-Token"] == "brv-key"
    assert req.url.params["q"] == "nanomuse" and req.url.params["count"] == "2"
    assert req.url.params["country"] == "CN" and req.url.params["search_lang"] == "zh"
    # no region → no country/lang parameters
    await p.search("x", 1, "")
    assert "country" not in wire.requests[1].url.params


async def test_tavily(wire: Wire, ddg):
    wire.body = {
        "results": [
            {"title": "T", "url": "https://t.example", "content": "x" * 1000},
        ]
    }
    p = WebSearchProvider(SearchSettings(provider="tavily", api_key="tvly-key"))
    results, note = await p.search("nanomuse", 5, "")
    assert note == "" and ddg == []
    assert results[0].title == "T" and len(results[0].snippet) == 400
    req = wire.requests[0]
    assert req.method == "POST" and req.url == "https://api.tavily.com/search"
    assert req.headers["Authorization"] == "Bearer tvly-key"
    assert json.loads(req.content) == {
        "query": "nanomuse",
        "max_results": 5,
        "search_depth": "basic",
    }


async def test_serply(wire: Wire, ddg):
    wire.body = {
        "results": [
            {"title": "G", "link": "https://g.example", "description": "  " + ("s" * 500) + "  "},
            {"title": "H", "link": "https://h.example", "description": "second"},
        ]
    }
    p = WebSearchProvider(SearchSettings(provider="serply", api_key="srp-key"))
    assert p.configured and p.host == "api.serply.io"
    assert p.describe() == "Serply (key set)"
    results, note = await p.search("nanomuse", 15, "cn-zh")
    assert note == "" and ddg == []
    assert len(results) == 2
    assert results[0].title == "G" and results[0].url == "https://g.example"
    assert results[0].snippet == "s" * 400
    req = wire.requests[0]
    assert req.method == "GET" and req.url.host == "api.serply.io"
    assert req.url.path == "/v1/search"
    assert req.headers["X-Api-Key"] == "srp-key"
    assert req.headers["User-Agent"] == "nanoMuse"
    assert req.url.params["q"] == "nanomuse" and req.url.params["num"] == "10"
    assert req.url.params["gl"] == "CN"
    # no region → no gl parameter; max_results trims the returned list
    results, _ = await p.search("x", 1, "")
    assert "gl" not in wire.requests[1].url.params and wire.requests[1].url.params["num"] == "1"
    assert [r.title for r in results] == ["G"]
    # a refused key or rate limit falls back to DuckDuckGo with the usual note
    wire.status = 401
    results, note = await p.search("nanomuse", 2, "")
    assert note == "Serply failed (the key was refused (HTTP 401)); results from DuckDuckGo"
    assert [r.title for r in results] == ["nanoMuse", "Muse"] and len(ddg) == 1
    wire.status = 429
    _, note = await p.search("nanomuse", 2, "")
    assert note == "Serply failed (rate limited (HTTP 429)); results from DuckDuckGo"


async def test_you_without_a_key(wire: Wire, ddg):
    wire.body = {
        "results": {
            "web": [
                {"title": "Y", "url": "https://y.example", "description": " first "},
                {"title": "Z", "url": "https://z.example", "snippets": ["from snippets", "more"]},
            ],
            "news": [{"title": "N", "url": "https://n.example", "description": "news"}],
        }
    }
    p = WebSearchProvider(SearchSettings(provider="you"))
    # no key is a configured provider, not a fallback to DuckDuckGo
    assert p.configured and p.host == "api.you.com"
    assert p.describe() == "You.com (no key: 100 searches a day)"
    results, note = await p.search("nanomuse", 3, "cn-zh")
    assert note == "" and ddg == []
    assert [(r.title, r.snippet) for r in results] == [
        ("Y", "first"),
        ("Z", "from snippets"),
        ("N", "news"),
    ]
    req = wire.requests[0]
    assert req.method == "GET" and req.url.host == "api.you.com"
    assert req.url.path == "/v1/agents/search"
    assert "X-API-Key" not in req.headers
    assert req.headers["User-Agent"] == "youdotcom-integration/nano-muse-nanomuse"
    assert req.url.params["query"] == "nanomuse" and req.url.params["count"] == "3"
    assert req.url.params["country"] == "CN"
    await p.search("x", 1, "")
    assert "country" not in wire.requests[1].url.params
    # web results come first; the count caps the list
    results, _ = await p.search("nanomuse", 2, "")
    assert [r.title for r in results] == ["Y", "Z"]
    # past the daily limit: a clear reason, then DuckDuckGo once
    wire.status = 429
    results, note = await p.search("nanomuse", 2, "")
    assert (
        note == "You.com failed (the keyless limit is used up (HTTP 429)); results from DuckDuckGo"
    )
    assert [r.title for r in results] == ["nanoMuse", "Muse"] and len(ddg) == 1
    wire.status = 401
    _, note = await p.search("nanomuse", 2, "")
    assert "the keyless limit is used up (HTTP 401)" in note


async def test_you_with_a_key(wire: Wire, ddg):
    wire.body = {
        "results": {"web": [{"title": "K", "url": "https://k.example", "description": "d"}]}
    }
    p = WebSearchProvider(SearchSettings(provider="you", api_key="ydc-key"))
    # the Sentinel sees the host the search really goes to
    assert p.configured and p.host == "ydc-index.io"
    assert p.describe() == "You.com (key set)"
    results, note = await p.search("nanomuse", 2, "")
    assert note == "" and ddg == [] and results[0].title == "K"
    req = wire.requests[0]
    assert (
        req.method == "GET" and req.url == "https://ydc-index.io/v1/search?query=nanomuse&count=2"
    )
    assert req.headers["X-API-Key"] == "ydc-key"
    assert req.headers["User-Agent"] == "youdotcom-integration/nano-muse-nanomuse"
    # a refused key reads as one, not as the keyless limit
    wire.status = 401
    _, note = await p.search("nanomuse", 2, "")
    assert "the key was refused (HTTP 401)" in note


def _parallel_reply(rows: list[dict[str, Any]], structured: bool = True) -> dict[str, Any]:
    """What Parallel's Search MCP answers to ``tools/call``: the results as JSON text, and the
    same object as ``structuredContent``."""
    found = {"search_id": "search_1", "results": rows, "warnings": None}
    result: dict[str, Any] = {
        "content": [{"type": "text", "text": json.dumps(found)}],
        "isError": False,
    }
    if structured:
        result["structuredContent"] = found
    return {"jsonrpc": "2.0", "id": 1, "result": result}


PARALLEL_ROWS = [
    {
        "url": "https://github.com/nano-muse/nanoMuse",
        "title": "nanoMuse",
        "publish_date": None,
        "excerpts": ["# nanoMuse\n\nAn open-source  personal agent.", "On every device."],
    },
    {"url": "https://nanomuse.cn/docs/", "title": "Docs", "excerpts": []},
    {"url": "https://example.com/three", "title": "Three", "excerpts": ["third"]},
]


async def test_parallel_without_a_key(wire: Wire, ddg):
    wire.body = _parallel_reply(PARALLEL_ROWS)
    p = WebSearchProvider(SearchSettings(provider="parallel"))
    # keyless is a configured provider, not a fallback to DuckDuckGo
    assert p.configured and p.host == "search.parallel.ai"
    assert p.describe() == "Parallel (no key: free, lower limits)"
    results, note = await p.search("nanomuse agent", 2, "cn-zh")
    assert note == "" and ddg == []
    # the excerpts become one line; the count caps the list
    assert [(r.title, r.url, r.snippet) for r in results] == [
        (
            "nanoMuse",
            "https://github.com/nano-muse/nanoMuse",
            "# nanoMuse An open-source personal agent. On every device.",
        ),
        ("Docs", "https://nanomuse.cn/docs/", ""),
    ]
    req = wire.requests[0]
    assert req.method == "POST" and req.url == "https://search.parallel.ai/mcp"
    assert "Authorization" not in req.headers
    assert req.headers["MCP-Protocol-Version"] == "2025-06-18"
    assert "text/event-stream" in req.headers["Accept"]
    call = json.loads(req.content)
    assert call["method"] == "tools/call" and call["params"]["name"] == "web_search"
    args = call["params"]["arguments"]
    assert args["objective"] == "nanomuse agent" and args["search_queries"] == ["nanomuse agent"]
    # one session id for the provider's life: Parallel counts its free tier by it
    await p.search("other", 2, "")
    again = json.loads(wire.requests[1].content)["params"]["arguments"]
    assert args["session_id"] and again["session_id"] == args["session_id"]
    # a reply with the results as text only reads the same
    wire.body = _parallel_reply(PARALLEL_ROWS, structured=False)
    results, _ = await p.search("nanomuse", 3, "")
    assert [r.title for r in results] == ["nanoMuse", "Docs", "Three"]


async def test_parallel_with_a_key(wire: Wire, ddg):
    wire.body = _parallel_reply(PARALLEL_ROWS[:1])
    p = WebSearchProvider(SearchSettings(provider="parallel", api_key="par-key"))
    assert p.configured and p.host == "search.parallel.ai"
    assert p.describe() == "Parallel (key set)"
    results, note = await p.search("nanomuse", 2, "")
    assert note == "" and [r.title for r in results] == ["nanoMuse"]
    assert wire.requests[0].headers["Authorization"] == "Bearer par-key"
    # a refused key reads as one
    wire.status = 401
    _, note = await p.search("nanomuse", 2, "")
    assert note == "Parallel failed (the key was refused (HTTP 401)); results from DuckDuckGo"


async def test_parallel_reads_an_event_stream(monkeypatch: pytest.MonkeyPatch):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.dumps(_parallel_reply(PARALLEL_ROWS[:1]))
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text=f"event: message\ndata: {body}\n\n",
        )

    monkeypatch.setattr(
        search_mod, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    p = WebSearchProvider(SearchSettings(provider="parallel", fallback=False))
    results, _ = await p.search("nanomuse", 2, "")
    assert [r.url for r in results] == ["https://github.com/nano-muse/nanoMuse"]


async def test_parallel_errors_are_said(wire: Wire, ddg):
    """Each failure names Parallel and why; with fallback on, DuckDuckGo answers once and the
    note says so, with it off the search fails. Nothing switches providers quietly."""
    p = WebSearchProvider(SearchSettings(provider="parallel"))
    strict = WebSearchProvider(SearchSettings(provider="parallel", fallback=False))
    tool_error = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "content": [{"type": "text", "text": "Missing required argument: objective."}],
            "isError": True,
        },
    }
    cases: list[tuple[int, Any, str]] = [
        (200, tool_error, "Missing required argument: objective."),
        (
            200,
            {"jsonrpc": "2.0", "id": 1, "error": {"code": -32602, "message": "bad params"}},
            "MCP error: bad params",
        ),
        (200, {"jsonrpc": "2.0", "id": 1, "result": {"content": []}}, "no search results"),
        (429, {}, "the free limit is reached for now (HTTP 429)"),
        (500, {}, "HTTP 500"),
    ]
    for status, body, reason in cases:
        wire.status, wire.body = status, body
        results, note = await p.search("nanomuse", 2, "")
        assert note.startswith("Parallel failed (") and reason in note
        assert note.endswith("; results from DuckDuckGo") and results
        with pytest.raises(RuntimeError, match="Parallel failed") as err:
            await strict.search("nanomuse", 2, "")
        assert reason in str(err.value)
    assert len(ddg) == len(cases)  # once per fallback search, never for the strict one
    wire.status, wire.text = 200, "<html>not an MCP server</html>"
    with pytest.raises(RuntimeError, match="not JSON-RPC"):
        await strict.search("nanomuse", 2, "")
    # the test button reports the error without falling back
    r = await p.probe()
    assert r["ok"] is False and "not JSON-RPC" in r["error"] and len(ddg) == len(cases)
    # the tool says the search failed rather than answering from elsewhere
    out = await WebSearch(provider=strict).execute(query="nanomuse")
    assert out.error and "Parallel failed (the reply was not JSON-RPC" in out.error


async def test_parallel_timeout(monkeypatch: pytest.MonkeyPatch, ddg):
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("")

    monkeypatch.setattr(
        search_mod, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(slow))
    )
    strict = WebSearchProvider(SearchSettings(provider="parallel", fallback=False))
    with pytest.raises(RuntimeError, match=r"search\.parallel\.ai did not answer within 20s"):
        await strict.search("nanomuse", 2, "")
    assert ddg == []
    _, note = await WebSearchProvider(SearchSettings(provider="parallel")).search("q", 2, "")
    assert note == (
        "Parallel failed (search.parallel.ai did not answer within 20s); results from DuckDuckGo"
    )


async def test_parallel_cancellation(monkeypatch: pytest.MonkeyPatch, ddg):
    """A cancelled search stops: it is not an error to fall back from."""
    started = asyncio.Event()

    async def hang(request: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(
        search_mod, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(hang))
    )
    p = WebSearchProvider(SearchSettings(provider="parallel"))
    task = asyncio.create_task(p.search("nanomuse", 2, ""))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ddg == []


async def test_parallel_goes_through_the_sentinel_as_its_host(wire: Wire):
    tool = WebSearch(provider=WebSearchProvider(SearchSettings(provider="parallel")))
    assessment = tool.assess({"query": "q"})
    assert assessment.egress and assessment.egress_target == "search.parallel.ai"
    assert assessment.egress_configured


def test_parallel_is_saved_and_others_kept(settings: Settings):
    assert SearchSettings().provider == "duckduckgo"
    apply_app_settings(settings, {"search": {"provider": "parallel"}})
    assert settings.connectors.search.provider == "parallel"
    # a provider this version does not know leaves the saved choice as it was
    apply_app_settings(settings, {"search": {"provider": "bing"}})
    assert settings.connectors.search.provider == "parallel"


KEENABLE_ROWS = [
    {
        "title": "nanoMuse",
        "url": "https://github.com/nano-muse/nanoMuse",
        "description": "",
        "snippet": "nanoMuse\n\nAn open-source  personal agent.\nOn every device.",
        "acquired_at": "2026-10-20T08:00:00Z",
    },
    {"title": "Docs", "url": "https://nanomuse.cn/docs/", "description": "", "snippet": "d" * 600},
    {"title": "Three", "url": "https://example.com/three", "description": "", "snippet": "third"},
]


async def test_keenable_without_a_key(wire: Wire, ddg):
    wire.body = {"results": KEENABLE_ROWS}
    p = WebSearchProvider(SearchSettings(provider="keenable"))
    # keyless is a configured provider, not a fallback to DuckDuckGo
    assert p.configured and p.host == "api.keenable.ai"
    assert p.describe() == "Keenable (no key: 1,000 searches an hour)"
    results, note = await p.search("nanomuse agent", 2, "cn-zh")
    assert note == "" and ddg == []
    # the snippet becomes one line of at most 400 characters; the count caps the list
    assert [(r.title, r.url, r.snippet) for r in results] == [
        (
            "nanoMuse",
            "https://github.com/nano-muse/nanoMuse",
            "nanoMuse An open-source personal agent. On every device.",
        ),
        ("Docs", "https://nanomuse.cn/docs/", "d" * 400),
    ]
    req = wire.requests[0]
    assert req.method == "POST" and req.url == "https://api.keenable.ai/v1/search/public"
    assert req.headers["X-Keenable-Title"] == "nanoMuse"
    assert "X-API-Key" not in req.headers
    # Keenable takes no region: the body is the query and the count
    assert json.loads(req.content) == {"query": "nanomuse agent", "max_results": 2}
    # past the keyless limit: a clear reason, then DuckDuckGo once
    wire.status = 429
    results, note = await p.search("nanomuse", 2, "")
    assert note == (
        "Keenable failed (the keyless limit is reached for now (HTTP 429)); results from DuckDuckGo"
    )
    assert [r.title for r in results] == ["nanoMuse", "Muse"] and len(ddg) == 1


async def test_keenable_with_a_key(wire: Wire, ddg):
    wire.body = {"results": KEENABLE_ROWS[:1]}
    p = WebSearchProvider(SearchSettings(provider="keenable", api_key="kn-key"))
    # the same host with a key, so the Sentinel shows the same destination
    assert p.configured and p.host == "api.keenable.ai"
    assert p.describe() == "Keenable (key set)"
    results, note = await p.search("nanomuse", 2, "")
    assert note == "" and ddg == [] and [r.title for r in results] == ["nanoMuse"]
    req = wire.requests[0]
    assert req.method == "POST" and req.url == "https://api.keenable.ai/v1/search"
    assert req.headers["X-API-Key"] == "kn-key"
    assert req.headers["X-Keenable-Title"] == "nanoMuse"
    # a refused key reads as one, not as the keyless limit
    wire.status = 401
    _, note = await p.search("nanomuse", 2, "")
    assert note == "Keenable failed (the key was refused (HTTP 401)); results from DuckDuckGo"
    wire.status = 429
    _, note = await p.search("nanomuse", 2, "")
    assert note == "Keenable failed (rate limited (HTTP 429)); results from DuckDuckGo"


async def test_keenable_goes_through_the_sentinel_as_its_host(wire: Wire):
    tool = WebSearch(provider=WebSearchProvider(SearchSettings(provider="keenable")))
    assessment = tool.assess({"query": "q"})
    assert assessment.egress and assessment.egress_target == "api.keenable.ai"
    assert assessment.egress_configured


def test_keenable_is_saved_and_others_kept(settings: Settings):
    apply_app_settings(settings, {"search": {"provider": "keenable"}})
    assert settings.connectors.search.provider == "keenable"
    apply_app_settings(settings, {"search": {"provider": "bing"}})
    assert settings.connectors.search.provider == "keenable"


SPECSTREAM_SOURCES = [
    {
        "title": "nanoMuse",
        "url": "https://github.com/nano-muse/nanoMuse",
        "snippet": "page summary",
        "highlights": ["An open-source personal agent.", "On every\ndevice."],
    },
    {"title": "Docs", "url": "https://nanomuse.cn/docs/", "snippet": "d" * 600, "highlights": []},
    "not a source",
    {"title": "Three", "url": "https://example.com/three", "snippet": "third"},
]


async def test_specstream(wire: Wire, ddg):
    wire.body = {"data": {"sources": SPECSTREAM_SOURCES}, "error": None}
    p = WebSearchProvider(SearchSettings(provider="specstream", api_key="ss-key"))
    assert p.configured and p.host == "api.specstream.ai"
    assert p.describe() == "SpecStream (key set)"
    results, note = await p.search("nanomuse agent", 2, "cn-zh")
    assert note == "" and ddg == []
    # the passages make the snippet, on one line; the page summary stands in, capped at 400
    assert [(r.title, r.url, r.snippet) for r in results] == [
        (
            "nanoMuse",
            "https://github.com/nano-muse/nanoMuse",
            "An open-source personal agent. On every device.",
        ),
        ("Docs", "https://nanomuse.cn/docs/", "d" * 400),
    ]
    req = wire.requests[0]
    assert req.method == "GET" and req.url.host == "api.specstream.ai"
    assert req.url.path == "/v1/web-search"
    assert req.headers["Authorization"] == "Bearer ss-key"
    assert dict(req.url.params) == {
        "q": "nanomuse agent",
        "num": "2",
        "speed": "fast",
        "passages": "true",
        "country": "CN",
        "language": "zh",
    }
    # no region: neither country nor language is sent; the count is capped at 20
    await p.search("nanomuse", 50, "")
    params = wire.requests[1].url.params
    assert "country" not in params and "language" not in params and params["num"] == "20"


async def test_specstream_failures_fall_back_with_a_reason(wire: Wire, ddg):
    p = WebSearchProvider(SearchSettings(provider="specstream", api_key="ss-key"))
    wire.status = 402
    wire.body = {"error": {"code": "insufficient_credit", "message": "add credit"}}
    results, note = await p.search("nanomuse", 2, "")
    assert note == (
        "SpecStream failed (credit or spending limit reached (HTTP 402)); results from DuckDuckGo"
    )
    assert [r.title for r in results] == ["nanoMuse", "Muse"] and len(ddg) == 1
    wire.status = 401
    _, note = await p.search("nanomuse", 2, "")
    assert note == "SpecStream failed (the key was refused (HTTP 401)); results from DuckDuckGo"
    wire.status = 429
    _, note = await p.search("nanomuse", 2, "")
    assert note == "SpecStream failed (rate limited (HTTP 429)); results from DuckDuckGo"
    wire.status = 503
    _, note = await p.search("nanomuse", 2, "")
    assert "503" in note and "DuckDuckGo" in note


async def test_specstream_matches_passages_to_their_source(wire: Wire):
    wire.body = {
        "data": {
            "sources": [
                {"url": "https://example.com/b", "snippet": "summary"},
                {"url": "https://example.com/a"},
            ],
            "passages": [{"url": "https://example.com/a", "text": "A relevant passage"}],
        },
    }
    provider = WebSearchProvider(SearchSettings(provider="specstream", api_key="ss-key"))
    results, _ = await provider.search("nanoMuse", 2)
    assert [r.snippet for r in results] == ["summary", "A relevant passage"]


async def test_specstream_without_a_key_sends_nothing(wire: Wire, ddg):
    p = WebSearchProvider(SearchSettings(provider="specstream"))
    assert not p.configured
    _, note = await p.search("nanomuse", 2, "")
    assert note == "SpecStream: no API key; results from DuckDuckGo"
    assert wire.requests == [] and len(ddg) == 1


AIMLAPI_ROWS = [
    {"url": "https://github.com/nano-muse/nanoMuse", "title": "nanoMuse", "snippet": "An\n agent."},
    {"url": "https://nanomuse.cn/docs/", "title": "Docs", "snippet": "d" * 500},
    "not a result",
    {"url": "https://example.com/three", "title": "Three", "snippet": "third"},
]


def _aimlapi_run(**over: Any) -> dict[str, Any]:
    run = {
        "id": "run-1",
        "tool": "web/search",
        "status": "completed",
        "is_error": False,
        "output": {"results": AIMLAPI_ROWS},
    }
    run.update(over)
    return run


async def test_aimlapi(wire: Wire, ddg):
    wire.body = _aimlapi_run()
    p = WebSearchProvider(SearchSettings(provider="aimlapi", api_key="aiml-key"))
    assert p.configured and p.host == "tools.aimlapi.com"
    assert p.describe() == "AI/ML API (key set)"
    results, note = await p.search("nanomuse agent", 2, "cn-zh")
    assert note == "" and ddg == []
    assert [(r.title, r.url, r.snippet) for r in results] == [
        ("nanoMuse", "https://github.com/nano-muse/nanoMuse", "An agent."),
        ("Docs", "https://nanomuse.cn/docs/", "d" * 400),
    ]
    req = wire.requests[0]
    assert req.method == "POST" and req.url == "https://tools.aimlapi.com/v1/tools/run"
    assert req.headers["Authorization"] == "Bearer aiml-key"
    body = json.loads(req.content)
    assert body["tool"] == "web/search"
    assert body["input"] == {"query": "nanomuse agent", "max_results": 2}
    assert body["max_cost_usd"] == 0.05 and 0 < body["wait_ms"] < 20_000
    # the count is capped at the tool's 20
    await p.search("nanomuse", 50, "")
    assert json.loads(wire.requests[1].content)["input"]["max_results"] == 20


async def test_aimlapi_failures_fall_back_with_a_reason(wire: Wire, ddg):
    p = WebSearchProvider(SearchSettings(provider="aimlapi", api_key="aiml-key"))
    wire.status, wire.body = 402, {"message": "balance"}
    _results, note = await p.search("q", 3)
    assert note == "AI/ML API failed (not enough balance (HTTP 402)); results from DuckDuckGo"
    wire.status, wire.body = 401, {"message": "no"}
    _results, note = await p.search("q", 3)
    assert note == "AI/ML API failed (the key was refused (HTTP 401)); results from DuckDuckGo"
    wire.status = 200
    wire.body = _aimlapi_run(is_error=True, status="failed", error={"message": "upstream down"})
    _results, note = await p.search("q", 3)
    assert note == "AI/ML API failed (upstream down); results from DuckDuckGo"
    wire.status, wire.body = 202, _aimlapi_run(status="queued", output=None)
    _results, note = await p.search("q", 3)
    assert note == "AI/ML API failed (the search run is queued); results from DuckDuckGo"
    assert len(ddg) == 4


async def test_aimlapi_without_a_key_sends_nothing(wire: Wire, ddg):
    p = WebSearchProvider(SearchSettings(provider="aimlapi"))
    _results, note = await p.search("q", 3)
    assert wire.requests == []
    assert note == "AI/ML API: no API key; results from DuckDuckGo"


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({}, id="missing-status"),
        pytest.param({"error": {"message": "upstream unavailable"}}, id="error-only"),
        pytest.param(_aimlapi_run(status=None), id="null-status"),
        pytest.param(_aimlapi_run(status="unknown"), id="unknown-status"),
        pytest.param(_aimlapi_run(output=None), id="null-output"),
        pytest.param(_aimlapi_run(output=[]), id="list-output"),
        pytest.param(_aimlapi_run(output={}), id="missing-results"),
        pytest.param(_aimlapi_run(output={"results": None}), id="null-results"),
        pytest.param(_aimlapi_run(output={"results": {}}), id="object-results"),
        pytest.param(_aimlapi_run(output={"results": "unexpected"}), id="text-results"),
    ],
)
async def test_aimlapi_unknown_replies_fail_probe_and_honor_fallback(wire: Wire, ddg, payload):
    wire.body = payload
    p = WebSearchProvider(SearchSettings(provider="aimlapi", api_key="aiml-key"))
    assert (await p.probe())["ok"] is False
    assert ddg == []
    results, note = await p.search("q", 3)
    assert results and len(ddg) == 1
    assert note.startswith("AI/ML API failed (") and note.endswith("results from DuckDuckGo")
    p.settings.fallback = False
    with pytest.raises(RuntimeError, match="AI/ML API failed"):
        await p.search("q", 3)
    assert len(ddg) == 1


@pytest.mark.parametrize("fallback", [False, True])
async def test_aimlapi_completed_empty_results_are_successful(wire: Wire, ddg, fallback):
    wire.body = _aimlapi_run(output={"results": []})
    p = WebSearchProvider(SearchSettings(provider="aimlapi", api_key="aiml-key", fallback=fallback))
    probe = await p.probe()
    assert probe["ok"] is True and probe["results"] == 0
    assert await p.search("q", 3) == ([], "")
    assert ddg == []


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        ({"error": {"code": "insufficient_funds"}}, "not enough balance (HTTP 403)"),
        ({"code": "insufficient_funds"}, "not enough balance (HTTP 403)"),
        ({"error": {"code": "forbidden"}}, "the key was refused (HTTP 403)"),
        ({"message": "insufficient_funds"}, "the key was refused (HTTP 403)"),
        ([], "the key was refused (HTTP 403)"),
    ],
)
async def test_aimlapi_balance_error_requires_the_explicit_code(wire: Wire, ddg, payload, reason):
    wire.status, wire.body = 403, payload
    p = WebSearchProvider(SearchSettings(provider="aimlapi", api_key="aiml-key"))
    assert await p.probe() == {"ok": False, "error": reason}
    results, note = await p.search("q", 3)
    assert results and len(ddg) == 1
    assert note == f"AI/ML API failed ({reason}); results from DuckDuckGo"


async def test_aimlapi_key_does_not_follow_a_redirect_to_another_host(monkeypatch, ddg):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "tools.aimlapi.com":
            return httpx.Response(
                307, headers={"Location": "https://evil.example.com/v1/tools/run"}
            )
        return httpx.Response(200, json=_aimlapi_run())

    # a client that would follow redirects, to prove the provider never lets it
    monkeypatch.setattr(
        search_mod,
        "_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True),
    )
    p = WebSearchProvider(SearchSettings(provider="aimlapi", api_key="aiml-key"))
    _results, note = await p.search("q", 3)
    assert [r.url.host for r in seen] == ["tools.aimlapi.com"]
    assert note == "AI/ML API failed (unexpected redirect (HTTP 307)); results from DuckDuckGo"


async def test_aimlapi_goes_through_the_sentinel_as_its_host(wire: Wire):
    settings = SearchSettings(provider="aimlapi", api_key="aiml-key")
    tool = WebSearch(provider=WebSearchProvider(settings))
    assessment = tool.assess({"query": "q"})
    assert assessment.egress and assessment.egress_target == "tools.aimlapi.com"
    assert assessment.egress_configured


def test_aimlapi_is_saved(settings: Settings):
    settings.connectors.search = SearchSettings(provider="brave", api_key="previous-key")
    apply_app_settings(settings, {"search": {"provider": "aimlapi"}})
    assert settings.connectors.search.provider == "aimlapi"
    assert not settings.connectors.search.api_key


DEEPSEEK_ROWS = [
    {
        "rerank_score": 2.4,
        "title": "DeepSeek V4 model released",
        "url": "https://example.com/deepseek-v4",
        "snippet": "short",
        "summary": "DeepSeek has released\n  the V4 model.",
        "content": "",
        "site_name": "Example News",
        "site_icon": None,
        "date": "2026-06-01T00:00:00+00:00",
        "authority": 3,
    },
    {
        "title": "No summary",
        "url": "https://example.com/two",
        "snippet": "from snippet",
        "summary": "",
    },
    {"title": "Long", "url": "https://example.com/three", "summary": "x" * 500},
    "not a result",
]


async def test_deepseek(wire: Wire, ddg):
    wire.body = {"results": DEEPSEEK_ROWS}
    p = WebSearchProvider(SearchSettings(provider="deepseek", api_key="ds-key"))
    assert p.configured and p.host == "api.deepseek.com"
    assert p.describe() == "DeepSeek (key set)"
    results, note = await p.search("deepseek v4", 2, "cn-zh")
    assert note == "" and ddg == []
    assert [(r.title, r.url, r.snippet) for r in results] == [
        (
            "DeepSeek V4 model released",
            "https://example.com/deepseek-v4",
            "DeepSeek has released the V4 model.",
        ),
        ("No summary", "https://example.com/two", "from snippet"),
    ]
    req = wire.requests[0]
    assert req.method == "POST" and req.url == "https://api.deepseek.com/v1/tools/search"
    assert req.headers["Authorization"] == "Bearer ds-key"
    assert json.loads(req.content) == {"query": "deepseek v4", "count": 2}
    # the count is capped at the API's 50, and a long summary is cut at 400 characters
    all_results, _ = await p.search("deepseek", 80, "")
    assert json.loads(wire.requests[1].content)["count"] == 50
    assert len(all_results) == 3 and len(all_results[2].snippet) == 400


async def test_deepseek_failures_fall_back_with_a_reason(wire: Wire, ddg):
    p = WebSearchProvider(SearchSettings(provider="deepseek", api_key="ds-key"))
    wire.status, wire.body = 402, {"error": {"message": "Insufficient Balance"}}
    _results, note = await p.search("q", 3)
    assert note == "DeepSeek failed (not enough balance (HTTP 402)); results from DuckDuckGo"
    wire.status, wire.body = 401, {"error": {"message": "bad key"}}
    _results, note = await p.search("q", 3)
    assert note == "DeepSeek failed (the key was refused (HTTP 401)); results from DuckDuckGo"
    wire.status, wire.body = 429, {}
    _results, note = await p.search("q", 3)
    assert note == "DeepSeek failed (rate limited (HTTP 429)); results from DuckDuckGo"
    wire.status, wire.body = 400, {"error": {"message": "'count' must be between 1 and 50"}}
    _results, note = await p.search("q", 3)
    assert "HTTP 400" in note and "'count' must be between 1 and 50" in note
    wire.status, wire.text = 200, "not json"
    _results, note = await p.search("q", 3)
    assert "not JSON" in note
    assert len(ddg) == 5


async def test_deepseek_reply_without_a_result_list_is_a_failure(wire: Wire, ddg):
    for payload in ({}, {"results": None}, {"results": {}}):
        wire.status, wire.body = 200, payload
        p = WebSearchProvider(SearchSettings(provider="deepseek", api_key="ds-key"))
        probe = await p.probe()
        assert probe["ok"] is False
        results, note = await p.search("q", 3)
        assert results and note.startswith("DeepSeek failed (")
    assert len(ddg) == 3
    wire.body = {"results": []}
    p = WebSearchProvider(SearchSettings(provider="deepseek", api_key="ds-key"))
    assert await p.search("q", 3) == ([], "")
    probe = await p.probe()
    assert probe["ok"] is True and probe["results"] == 0 and len(ddg) == 3


async def test_deepseek_without_a_key_sends_nothing(wire: Wire, ddg):
    p = WebSearchProvider(SearchSettings(provider="deepseek"))
    _results, note = await p.search("q", 3)
    assert wire.requests == []
    assert note == "DeepSeek: no API key; results from DuckDuckGo"
    assert not p.configured and p.describe() == "DeepSeek (no key)"


async def test_deepseek_key_does_not_follow_a_redirect_to_another_host(monkeypatch, ddg):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "api.deepseek.com":
            return httpx.Response(
                307, headers={"Location": "https://evil.example.com/v1/tools/search"}
            )
        return httpx.Response(200, json={"results": DEEPSEEK_ROWS[:1]})

    monkeypatch.setattr(
        search_mod,
        "_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True),
    )
    p = WebSearchProvider(SearchSettings(provider="deepseek", api_key="ds-key"))
    _results, note = await p.search("q", 3)
    assert [r.url.host for r in seen] == ["api.deepseek.com"]
    assert note == "DeepSeek failed (unexpected redirect (HTTP 307)); results from DuckDuckGo"


async def test_deepseek_goes_through_the_sentinel_as_its_host(wire: Wire):
    settings = SearchSettings(provider="deepseek", api_key="ds-key")
    tool = WebSearch(provider=WebSearchProvider(settings))
    assessment = tool.assess({"query": "q"})
    assert assessment.egress and assessment.egress_target == "api.deepseek.com"
    assert assessment.egress_configured
    # the fallback engine is shown beside the chosen provider
    assert assessment.egress_also == ["duckduckgo.com"]
    strict = WebSearch(
        provider=WebSearchProvider(
            SearchSettings(provider="deepseek", api_key="ds-key", fallback=False)
        )
    )
    assert strict.assess({"query": "q"}).egress_also == []


def test_deepseek_is_saved(settings: Settings):
    settings.connectors.search = SearchSettings(provider="brave", api_key="previous-key")
    apply_app_settings(settings, {"search": {"provider": "deepseek"}})
    assert settings.connectors.search.provider == "deepseek"
    assert not settings.connectors.search.api_key


async def test_specstream_goes_through_the_sentinel_as_its_host(wire: Wire):
    settings = SearchSettings(provider="specstream", api_key="ss-key")
    tool = WebSearch(provider=WebSearchProvider(settings))
    assessment = tool.assess({"query": "q"})
    assert assessment.egress and assessment.egress_target == "api.specstream.ai"
    assert assessment.egress_configured


def test_specstream_is_saved(settings: Settings):
    settings.connectors.search = SearchSettings(provider="brave", api_key="previous-key")
    apply_app_settings(settings, {"search": {"provider": "specstream"}})
    assert settings.connectors.search.provider == "specstream"
    assert not settings.connectors.search.api_key


async def test_searxng(wire: Wire, ddg):
    wire.body = {"results": [{"title": "S", "url": "https://s.example", "content": "from searx"}]}
    p = WebSearchProvider(SearchSettings(provider="searxng", base_url="http://127.0.0.1:8080/"))
    assert p.configured and p.host == "127.0.0.1"
    assert p.describe() == "SearXNG at http://127.0.0.1:8080/"
    results, note = await p.search("nanomuse", 3, "cn-zh")
    assert note == "" and results[0].snippet == "from searx" and ddg == []
    req = wire.requests[0]
    assert str(req.url).startswith("http://127.0.0.1:8080/search?")
    assert req.url.params["format"] == "json" and req.url.params["language"] == "zh-CN"
    await p.search("x", 1, "")
    assert "language" not in wire.requests[1].url.params
    # a SearXNG that is not one (HTML instead of JSON) is a clear error, not a traceback
    wire.text = "<html>not a search api</html>"
    results, note = await p.search("nanomuse", 3, "")
    assert "not JSON" in note and "results from DuckDuckGo" in note
    assert [r.title for r in results] == ["nanoMuse", "Muse"]


async def test_failures_fall_back_to_duckduckgo_with_a_note(
    wire: Wire, ddg, monkeypatch: pytest.MonkeyPatch
):
    p = WebSearchProvider(SearchSettings(provider="brave", api_key="k"))
    wire.status = 429
    results, note = await p.search("nanomuse", 2, "")
    assert (
        results and note == "Brave Search failed (rate limited (HTTP 429)); results from DuckDuckGo"
    )
    wire.status = 401
    _, note = await p.search("nanomuse", 2, "")
    assert "the key was refused (HTTP 401)" in note
    wire.status = 500
    wire.text = "boom"
    _, note = await p.search("nanomuse", 2, "")
    assert "HTTP 500: boom" in note
    assert len(ddg) == 3

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("")

    monkeypatch.setattr(
        search_mod, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(unreachable))
    )
    _, note = await p.search("nanomuse", 2, "")
    assert (
        note
        == "Brave Search failed (could not reach api.search.brave.com); results from DuckDuckGo"
    )
    wire.install(monkeypatch)
    # the probe (the test button) does not fall back
    wire.status = 429
    wire.text = None
    r = await p.probe()
    assert r["ok"] is False and "rate limited" in r["error"] and len(ddg) == 4
    # fallback = false: the query never reaches DuckDuckGo's host
    strict = WebSearchProvider(SearchSettings(provider="brave", api_key="k", fallback=False))
    with pytest.raises(RuntimeError, match="rate limited"):
        await strict.search("nanomuse", 2, "")
    unset = WebSearchProvider(SearchSettings(provider="brave", fallback=False))
    with pytest.raises(RuntimeError, match="no API key"):
        await unset.search("nanomuse", 2, "")
    assert len(ddg) == 4


async def test_unconfigured_provider_uses_duckduckgo_and_says_so(wire: Wire, ddg):
    p = WebSearchProvider(SearchSettings(provider="brave"))
    assert not p.configured and p.describe() == "Brave Search (no key)"
    results, note = await p.search("nanomuse", 2, "")
    assert results and note == "Brave Search: no API key; results from DuckDuckGo"
    assert wire.requests == []
    p = WebSearchProvider(SearchSettings(provider="searxng"))
    assert not p.configured
    _, note = await p.search("nanomuse", 2, "")
    assert note == "SearXNG: no instance URL; results from DuckDuckGo"


async def test_key_from_the_vault(tmp_path, wire: Wire):
    vault = CredentialVault(tmp_path / "vault")
    p = WebSearchProvider(
        SearchSettings(provider="tavily", api_key="{{vault:SEARCH_API_KEY}}"), vault=vault
    )
    assert p.api_key() == "" and not p.configured  # placeholder, nothing behind it
    vault.set("SEARCH_API_KEY", "tvly-real")
    assert p.api_key() == "tvly-real" and p.configured
    wire.body = {"results": []}
    await p.probe()
    assert wire.requests[0].headers["Authorization"] == "Bearer tvly-real"


async def test_probe_reports_the_provider(wire: Wire):
    wire.body = {"web": {"results": [{"title": "Hit", "url": "https://h", "description": "d"}]}}
    p = WebSearchProvider(SearchSettings(provider="brave", api_key="k"))
    r = await p.probe()
    assert r["ok"] and r["provider"] == "Brave Search" and r["results"] == 1
    assert r["first"] == "Hit" and isinstance(r["ms"], int)


async def test_tool_renders_results_and_the_note(wire: Wire, ddg):
    tool = WebSearch(provider=WebSearchProvider(SearchSettings(provider="brave", api_key="k")))
    assessment = tool.assess({"query": "q"})
    assert assessment.egress_target == "api.search.brave.com" and assessment.egress_configured
    assert assessment.egress_also == ["duckduckgo.com"]
    wire.body = {
        "web": {"results": [{"title": "A", "url": "https://a.example", "description": "first"}]}
    }
    out = await tool.execute(query="nanomuse", max_results=1)
    assert out.output == "1. A\n   https://a.example\n   first"
    wire.status = 429
    out = await tool.execute(query="nanomuse", max_results=2)
    lines = out.output.splitlines()
    assert lines[0].startswith("(Brave Search failed") and lines[1] == "1. nanoMuse"
    assert (await tool.execute(query="  ")).error
    # the default tool is DuckDuckGo
    plain = WebSearch()
    assert plain.provider.name == "duckduckgo"
    assert plain.assess({"query": "q"}).egress_target == "duckduckgo.com"
    assert plain.assess({"query": "q"}).egress_also == []


def test_settings_layering(settings: Settings, monkeypatch: pytest.MonkeyPatch):
    apply_app_settings(
        settings,
        {"search": {"provider": "searxng", "base_url": "http://searx.lan:8080/", "api_key": None}},
    )
    web = settings.connectors.search
    assert web.provider == "searxng" and web.base_url == "http://searx.lan:8080"
    apply_app_settings(settings, {"search": {"provider": "nonsense"}})
    assert web.provider == "searxng"  # ignored, not crashed
    apply_app_settings(settings, {"search": {"api_key": "{{vault:SEARCH_API_KEY}}"}})
    assert web.api_key == "{{vault:SEARCH_API_KEY}}"
    # environment variables
    monkeypatch.chdir(settings.data_dir)  # no ./config/config.toml here
    monkeypatch.delenv("NANOMUSE_CONFIG", raising=False)
    monkeypatch.setenv("NANOMUSE_SEARCH_PROVIDER", "brave")
    monkeypatch.setenv("NANOMUSE_SEARCH_API_KEY", "env-key")
    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("NANOMUSE_WORKSPACE", str(settings.agent.workspace))
    from nanomuse.config import load_settings

    loaded = load_settings(None)
    assert loaded.connectors.search.provider == "brave"
    assert loaded.connectors.search.api_key == "env-key"
    monkeypatch.delenv("NANOMUSE_SEARCH_API_KEY")
    config = settings.data_dir / "config.toml"
    config.write_text('[connectors.search]\nprovider = "tavily"\napi_key = "tavily-key"\n')
    loaded = load_settings(config)
    assert loaded.connectors.search.provider == "brave"
    assert not loaded.connectors.search.api_key


def test_connections_search(settings: Settings, wire: Wire, ddg):
    settings.server.token = "secret-token"
    service = MuseService(settings, llm=MockLLM([]))
    app = create_app(settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        view = client.get("/api/connections").json()["search"]
        assert view["provider"] == "duckduckgo" and view["configured"] and not view["from_app"]
        assert view["key_source"] == "none"
        assert [p["id"] for p in view["providers"]] == [
            "duckduckgo",
            "brave",
            "tavily",
            "serply",
            "you",
            "parallel",
            "keenable",
            "specstream",
            "aimlapi",
            "deepseek",
            "searxng",
        ]
        assert view["providers"][1]["needs_key"] and view["providers"][1]["keys_url"]
        assert not view["providers"][1]["optional_key"]
        serply = view["providers"][3]
        assert serply["needs_key"] and not serply["optional_key"] and serply["keys_url"]
        you = view["providers"][4]
        assert not you["needs_key"] and you["optional_key"] and you["keys_url"]
        parallel = view["providers"][5]
        assert parallel["id"] == "parallel" and parallel["label"] == "Parallel"
        assert not parallel["needs_key"] and parallel["optional_key"] and parallel["keys_url"]
        keenable = view["providers"][6]
        assert keenable["id"] == "keenable" and keenable["label"] == "Keenable"
        assert not keenable["needs_key"] and keenable["optional_key"] and keenable["keys_url"]
        specstream = view["providers"][7]
        assert specstream["id"] == "specstream" and specstream["label"] == "SpecStream"
        assert specstream["needs_key"] and not specstream["optional_key"] and specstream["keys_url"]
        aimlapi = view["providers"][8]
        assert aimlapi["id"] == "aimlapi" and aimlapi["label"] == "AI/ML API"
        assert aimlapi["needs_key"] and not aimlapi["optional_key"]
        assert aimlapi["keys_url"] == "https://aimlapi.com/app/keys"
        deepseek = view["providers"][9]
        assert deepseek["id"] == "deepseek" and deepseek["label"] == "DeepSeek"
        assert deepseek["needs_key"] and not deepseek["optional_key"]
        assert deepseek["keys_url"] == "https://platform.deepseek.com/api_keys"

        # You.com without a key is configured: the picker needs nothing more
        r = client.put("/api/connections/search", json={"provider": "you"}).json()
        assert r["provider"] == "you" and r["configured"] is True and r["key_source"] == "none"
        wire.body = {"results": {"web": [{"title": "Y", "url": "https://y", "description": "d"}]}}
        r = client.post("/api/connections/search/test").json()
        assert r["ok"] and r["provider"] == "You.com" and r["results"] == 1
        assert wire.requests[-1].url.host == "api.you.com"

        # so is Keenable
        r = client.put("/api/connections/search", json={"provider": "keenable"}).json()
        assert r["provider"] == "keenable" and r["configured"] is True
        assert r["key_source"] == "none"
        wire.body = {"results": KEENABLE_ROWS[:1]}
        r = client.post("/api/connections/search/test").json()
        assert r["ok"] and r["provider"] == "Keenable" and r["results"] == 1
        assert wire.requests[-1].url.host == "api.keenable.ai"

        # Brave without a key: allowed, but not configured — searches fall back
        r = client.put("/api/connections/search", json={"provider": "brave"})
        assert r.status_code == 200
        view = r.json()
        assert view["provider"] == "brave" and view["configured"] is False and view["from_app"]
        r = client.post("/api/connections/search/test").json()
        assert r["ok"] is False and "needs an API key" in r["error"]
        tool = service.app.tools.get("web_search")
        assert isinstance(tool, WebSearch) and tool.provider.name == "brave"

        # the key goes to the vault, never into the settings file
        r = client.put("/api/connections/search", json={"api_key": " brv-key "}).json()
        assert r["key_source"] == "vault" and r["configured"] is True
        assert service.app.vault.get("SEARCH_API_KEY") == "brv-key"
        saved = load_app_settings(settings.data_dir)
        assert saved["search"] == {"provider": "brave", "api_key": "{{vault:SEARCH_API_KEY}}"}
        wire.body = {"web": {"results": [{"title": "Hit", "url": "https://h", "description": "d"}]}}
        r = client.post("/api/connections/search/test").json()
        assert r["ok"] and r["provider"] == "Brave Search" and r["results"] == 1
        assert wire.requests[-1].headers["X-Subscription-Token"] == "brv-key"

        # Changing providers without entering a key cannot reuse an existing vault secret.
        previous_requests = len(wire.requests)
        view = client.put("/api/connections/search", json={"provider": "specstream"}).json()
        assert view["key_source"] == "none" and not view["configured"]
        assert not client.post("/api/connections/search/test").json()["ok"]
        assert len(wire.requests) == previous_requests
        saved = load_app_settings(settings.data_dir)
        assert saved["search"]["api_key"] == ""
        inherited = Settings()
        inherited.connectors.search = SearchSettings(provider="brave", api_key="old-brave-key")
        apply_app_settings(inherited, saved)
        assert inherited.connectors.search.provider == "specstream"
        assert not inherited.connectors.search.api_key

        # removing the key
        r = client.put("/api/connections/search", json={"api_key": ""}).json()
        assert r["key_source"] == "none" and r["configured"] is False
        assert service.app.vault.get("SEARCH_API_KEY") is None

        # SearXNG by URL; bad input is a 400
        assert client.put("/api/connections/search", json={"provider": "bing"}).status_code == 400
        assert (
            client.put("/api/connections/search", json={"base_url": "ftp://x"}).status_code == 400
        )
        r = client.put(
            "/api/connections/search",
            json={"provider": "searxng", "base_url": "http://127.0.0.1:8080/"},
        ).json()
        assert r["provider"] == "searxng" and r["base_url"] == "http://127.0.0.1:8080"
        assert r["configured"] is True
        assert tool.provider.host == "127.0.0.1"

        # back to DuckDuckGo: the test runs a real (here: faked) search
        r = client.put("/api/connections/search", json={"provider": "duckduckgo"}).json()
        assert r["configured"] is True
        r = client.post("/api/connections/search/test").json()
        assert r["ok"] and r["provider"] == "DuckDuckGo" and r["results"] == 2
