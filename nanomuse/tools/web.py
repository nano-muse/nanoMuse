"""Web tools: search (DuckDuckGo by default, Brave / Tavily / SearXNG by settings) and fetch
(read-only GET → markdown, or DeepSeek's Fetch API when picked in settings)."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import Field

from nanomuse import __version__
from nanomuse.config import FetchSettings, SearchSettings
from nanomuse.fetch import WebFetchProvider
from nanomuse.schema import RiskLevel, ToolResult
from nanomuse.search import WebSearchProvider
from nanomuse.tools.base import BaseTool, CallAssessment, int_arg

USER_AGENT = (
    f"Mozilla/5.0 (X11; Linux x86_64) nanoMuse/{__version__} "
    "(+https://github.com/nano-muse/nanoMuse)"
)


def host_of(url: str) -> str | None:
    try:
        host = urlparse(url).hostname
    except ValueError:
        return None
    return host.lower() if host else None


def _is_private_host(host: str) -> bool:
    """SSRF guard: refuse every address that is not globally routable: loopback, link-local
    (the cloud metadata address among them), the private ranges, the carrier-grade NAT
    block 100.64.0.0/10 (a Tailscale or an ISP network), multicast, reserved and
    unspecified addresses, in IPv4 and IPv6 alike (IPv4-mapped addresses included). A
    name that does not resolve is left to the request, which reports the DNS error."""
    if host in ("localhost",) or host.endswith((".local", ".internal", ".localhost")):
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False  # let httpx report the DNS error
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (
            not ip.is_global
            or ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return True
    return False


MAX_REDIRECTS = 5
# a page is read up to here (8 MB); `max_chars` cuts the text further
MAX_BODY_BYTES = 8 * 1024 * 1024


async def fetch_public(
    url: str,
    timeout: float,
    headers: dict[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.Response:
    """GET ``url`` following at most :data:`MAX_REDIRECTS` redirects, checking every hop
    against the private-host guard. A redirect to ``http://169.254.169.254/`` or to
    ``localhost`` is refused instead of followed. The body is read up to
    :data:`MAX_BODY_BYTES` and cut there: a link to a disk image does not fill memory.

    Raises :class:`PermissionError` for a private destination, :class:`httpx.HTTPError`
    for transport problems.
    """
    async with httpx.AsyncClient(
        follow_redirects=False, timeout=timeout, headers=headers, transport=transport
    ) as c:
        for _ in range(MAX_REDIRECTS + 1):
            host = host_of(url)
            if not host:
                raise PermissionError("invalid url")
            if await asyncio.to_thread(_is_private_host, host):
                raise PermissionError(f"refusing to fetch private/internal host '{host}'")
            resp = await c.send(c.build_request("GET", url), stream=True)
            try:
                if resp.is_redirect and "location" in resp.headers:
                    url = (
                        str(resp.next_request.url)
                        if resp.next_request
                        else resp.headers["location"]
                    )
                    continue
                body = await read_capped(resp, MAX_BODY_BYTES)
            finally:
                await resp.aclose()
            # `read_capped` already undid the transfer encoding, so the response handed
            # back must not say `content-encoding: gzip`: httpx would decode the body a
            # second time and fail on every compressed page (#641). The length is the
            # cut body's, not the wire's.
            kept = [
                (k, v)
                for k, v in resp.headers.multi_items()
                if k.lower() not in ("content-encoding", "content-length")
            ]
            return httpx.Response(
                resp.status_code, headers=kept, content=body, request=resp.request
            )
        raise PermissionError(f"more than {MAX_REDIRECTS} redirects")


async def read_capped(resp: httpx.Response, limit: int) -> bytes:
    """The first ``limit`` bytes of a streamed response; the rest is never read."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in resp.aiter_bytes():
        chunks.append(chunk)
        size += len(chunk)
        if size >= limit:
            break
    return b"".join(chunks)[:limit]


class WebSearch(BaseTool):
    """``web_search``: whichever provider ``[connectors.search]`` names (DuckDuckGo when
    none is), with DuckDuckGo as the fallback when that one fails."""

    name: str = "web_search"
    description: str = (
        "Search the web. Returns titles, URLs and snippets. Use `web_fetch` to read a result in "
        "full."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 20},
            "region": {
                "type": "string",
                "description": "e.g. 'wt-wt' (default), 'cn-zh', 'us-en'.",
            },
        },
        "required": ["query"],
    }
    risk: RiskLevel = RiskLevel.SAFE
    egress: bool = True
    # Reads the settings live, so a provider picked in the app applies to the next search.
    provider: WebSearchProvider = Field(default_factory=lambda: WebSearchProvider(SearchSettings()))

    def assess(self, args: dict[str, Any]) -> CallAssessment:
        # With the fallback on, a failed search may also go to DuckDuckGo's own engine, so
        # the approval card shows both destinations.
        also = (
            ["duckduckgo.com"]
            if self.provider.name != "duckduckgo" and self.provider.settings.fallback
            else []
        )
        return CallAssessment(
            # the query goes to the search service: a public fetch, not a read
            risk=RiskLevel.MODERATE,
            egress=True,
            egress_target=self.provider.host,
            egress_configured=True,  # the owner picked the provider; the model cannot redirect it
            egress_also=also,
            summary=f"web_search: {str(args.get('query', ''))[:120]}",
        )

    async def execute(
        self, query: str = "", max_results: int = 6, region: str = "wt-wt", **_: Any
    ) -> ToolResult:
        if not query.strip():
            return ToolResult.fail("empty query")
        max_results = int_arg(max_results, 6, 1, 20)
        try:
            results, note = await self.provider.search(query, max_results, region or "")
        except Exception as exc:  # noqa: BLE001
            return ToolResult.fail(f"search failed: {exc}")
        if not results:
            return ToolResult(output=f"({note})\nNo results." if note else "No results.")
        lines = [r.render(i) for i, r in enumerate(results, 1)]
        if note:
            lines.insert(0, f"({note})")
        return ToolResult(output="\n".join(lines))


class WebFetch(BaseTool):
    name: str = "web_fetch"
    description: str = (
        "Fetch a public web page or API and return its readable content as markdown/text. "
        "By default it is a direct HTTP GET (HTML is converted, JSON is pretty-printed); "
        "when DeepSeek's Fetch API is chosen in settings, the page comes back as Markdown. "
        "Use for reading articles, docs, prices, schedules."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "url": {"type": "string"},
            "max_chars": {"type": "integer", "description": "Truncate output (default 8000)."},
        },
        "required": ["url"],
    }
    risk: RiskLevel = RiskLevel.MODERATE
    egress: bool = True
    timeout: float = 30.0
    # Reads the settings live, so a provider picked in the app applies to the next fetch.
    provider: WebFetchProvider = Field(default_factory=lambda: WebFetchProvider(FetchSettings()))

    def assess(self, args: dict[str, Any]) -> CallAssessment:
        url = str(args.get("url", ""))
        page_host = host_of(url)
        # When DeepSeek is picked, has a key and does not fall back, the URL goes only to
        # DeepSeek's Fetch API, a destination the owner picked. With the fallback on,
        # DeepSeek first receives the URL and a failed fetch then reaches the page's own
        # host, which the model chose: the approval shows both, and that page host stays
        # the target and the checked, unconfigured destination.
        if self.provider.name == "deepseek" and self.provider.configured:
            if not self.provider.settings.fallback:
                return CallAssessment(
                    risk=RiskLevel.MODERATE,
                    egress=True,
                    egress_target=self.provider.host,
                    egress_configured=True,
                    summary=f"web_fetch: {url[:160]}",
                )
            return CallAssessment(
                risk=RiskLevel.MODERATE,
                egress=True,
                egress_target=page_host,
                egress_configured=False,
                egress_also=[self.provider.host] if self.provider.host != page_host else [],
                target=page_host,
                summary=f"web_fetch: {url[:160]}",
            )
        return CallAssessment(
            risk=RiskLevel.MODERATE,
            egress=True,
            egress_target=page_host,
            summary=f"web_fetch: {url[:160]}",
        )

    async def execute(self, url: str = "", max_chars: int = 8_000, **_: Any) -> ToolResult:
        url = url.strip()
        if not url:
            return ToolResult.fail("empty url")
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        parsed = urlparse(url)
        if not host_of(url):
            return ToolResult.fail("invalid url")
        max_chars = int_arg(max_chars, 8_000, 500, 60_000)
        note = ""
        if self.provider.name == "deepseek":
            if parsed.username or parsed.password:
                return ToolResult.fail("an address with a username or password is not allowed")
            if len(url) > 8192:
                return ToolResult.fail("url is longer than 8192 characters")
            if not self.provider.configured:
                if not self.provider.settings.fallback:
                    return ToolResult.fail(f"{self.provider.label}: no API key")
                self.provider.log_fallback()
                note = self.provider.fallback_note()
            else:
                try:
                    found = await self.provider.fetch(url, timeout=self.timeout)
                    text = found.content
                    if len(text) > max_chars:
                        text = text[:max_chars] + f"\n... [truncated, {len(text)} chars total]"
                    head = f"URL: {url}"
                    if found.title:
                        head += f"\nTitle: {found.title}"
                    return ToolResult(output=f"{head}\n\n{text}")
                except Exception as exc:  # noqa: BLE001 — a failed provider may fall back
                    reason = self.provider.explain(exc)
                    if not self.provider.settings.fallback:
                        return ToolResult.fail(f"{self.provider.label} failed ({reason})")
                    self.provider.log_fallback(reason)
                    note = self.provider.fallback_note(reason)
        try:
            resp = await fetch_public(
                url,
                timeout=self.timeout,
                headers={"User-Agent": USER_AGENT, "Accept-Language": "en,zh;q=0.8"},
            )
        except PermissionError as exc:
            return ToolResult.fail(str(exc))
        except httpx.HTTPError as exc:
            return ToolResult.fail(f"request failed: {exc}")
        ctype = resp.headers.get("content-type", "")
        # parsing a page of a few megabytes takes seconds; off the loop so the server
        # keeps answering meanwhile
        text = await asyncio.to_thread(_to_text, resp, ctype)
        if resp.status_code >= 400:
            body = text[:max_chars]
            out = f"({note})\n{body}" if note else body
            return ToolResult(output=out, error=f"HTTP {resp.status_code}")
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n... [truncated, {len(text)} chars total]"
        prefix = f"({note})\n" if note else ""
        return ToolResult(output=f"{prefix}URL: {resp.url}\nContent-Type: {ctype}\n\n{text}")


def _to_text(resp: httpx.Response, ctype: str) -> str:
    if "json" in ctype:
        try:
            return json.dumps(resp.json(), ensure_ascii=False, indent=2)
        except ValueError:
            return resp.text
    if "html" in ctype or resp.text.lstrip()[:15].lower().startswith(("<!doctype html", "<html")):
        return html_to_markdown(resp.text)
    return resp.text


def html_to_markdown(html: str) -> str:
    from bs4 import BeautifulSoup
    from html2text import HTML2Text

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "iframe", "nav", "footer", "header"]):
        tag.decompose()
    title = soup.title.get_text(strip=True) if soup.title else ""
    main = soup.find("main") or soup.find("article") or soup.body or soup
    h = HTML2Text()
    h.ignore_images = True
    h.ignore_emphasis = False
    h.body_width = 0
    h.skip_internal_links = True
    text = h.handle(str(main))
    # squeeze blank lines
    lines = [ln.rstrip() for ln in text.splitlines()]
    out: list[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    body = "\n".join(out).strip()
    return f"# {title}\n\n{body}" if title else body


__all__ = ["MAX_REDIRECTS", "WebFetch", "WebSearch", "fetch_public", "host_of", "html_to_markdown"]
