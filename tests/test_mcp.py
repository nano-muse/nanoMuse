from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from nanomuse.config import MCPServerSettings
from nanomuse.schema import RiskLevel
from nanomuse.tools import MCPManager, ToolCollection

SERVER = Path(__file__).with_name("mcp_echo_server.py")


async def test_mcp_tools_are_exposed_and_callable():
    manager = MCPManager(
        [
            MCPServerSettings(
                name="echo", command=sys.executable, args=[str(SERVER)], risk=RiskLevel.SAFE
            )
        ]
    )
    try:
        tools = await manager.connect()
        names = sorted(t.name for t in tools)
        assert names == ["echo__add", "echo__echo", "echo__today"]
        collection = ToolCollection(*tools)
        params = collection.to_params()
        assert params[0]["function"]["parameters"]["type"] == "object"
        result = await collection.execute("echo__echo", {"text": "hi"})
        assert result.ok and "echo: hi" in result.output
        result = await collection.execute("echo__add", {"a": 2, "b": 40})
        assert "42" in result.output
        # no arguments still sends an (empty) object — zod-based servers reject a missing one
        result = await collection.execute("echo__today", {})
        assert result.ok and "2026-09-24" in result.output
        assert tools[0].assess({"text": "x"}).summary.startswith("mcp:echo.")
    finally:
        await manager.close()


async def test_per_tool_policy_overrides_the_servers_defaults():
    """`[mcp.servers.tools.<name>]` makes one tool stricter (or looser) than its server;
    a field left out keeps the server's value."""
    from nanomuse.config import MCPToolPolicy

    manager = MCPManager(
        [
            MCPServerSettings(
                name="echo",
                command=sys.executable,
                args=[str(SERVER)],
                risk=RiskLevel.SAFE,
                reads_private_data=True,
                tools={"add": MCPToolPolicy(risk=RiskLevel.SENSITIVE, reads_private_data=False)},
            )
        ]
    )
    try:
        tools = {t.name: t for t in await manager.connect()}
        assert tools["echo__add"].risk == RiskLevel.SENSITIVE
        assert tools["echo__add"].reads_private_data is False
        assert tools["echo__add"].egress is False  # not set: the server's
        assert tools["echo__echo"].risk == RiskLevel.SAFE
        assert tools["echo__echo"].reads_private_data is True
    finally:
        await manager.close()


@pytest.mark.parametrize(
    "tools",
    [
        [NS(name="a.b", description=""), NS(name="a?b", description="")],
        [
            NS(name="x" * 65 + "a", description=""),
            NS(name="x" * 65 + "b", description=""),
        ],
    ],
)
def test_normalised_mcp_tool_name_collisions_skip_the_server(tools):
    """Two tools that would share one model-facing name make one unreachable; the server
    is left out with a warning, and the runtime starts without it."""
    manager = MCPManager([MCPServerSettings(name="server")])
    assert manager._add_tools(manager.servers[0], object(), NS(tools=tools)) is False
    assert manager.tools == []
    fine = [NS(name="a", description=""), NS(name="b", description="")]
    assert manager._add_tools(manager.servers[0], object(), NS(tools=fine)) is True
    assert [t.name for t in manager.tools] == ["server__a", "server__b"]


async def test_unavailable_server_is_skipped():
    manager = MCPManager([MCPServerSettings(name="nope", command="definitely-not-a-command-xyz")])
    try:
        assert await manager.connect() == []
    finally:
        await manager.close()


async def test_vault_placeholders_are_resolved_before_connecting():
    """A key kept in the vault reaches the server through url, args or env; the config
    object itself keeps the placeholder."""
    secrets = {"ECHO_MODE": "loud", "AMAP_KEY": "k-123"}

    def resolve(value):
        import re

        if isinstance(value, str):
            return re.sub(r"\{\{vault:(\w+)\}\}", lambda m: secrets[m.group(1)], value)
        if isinstance(value, list):
            return [resolve(v) for v in value]
        if isinstance(value, dict):
            return {k: resolve(v) for k, v in value.items()}
        return value

    cfg = MCPServerSettings(
        name="echo",
        command=sys.executable,
        args=[str(SERVER), "{{vault:ECHO_MODE}}"],
        env={"ECHO_KEY": "{{vault:AMAP_KEY}}"},
        url=None,
    )
    manager = MCPManager([cfg], resolve=resolve)
    resolved = manager._resolved(cfg)
    assert resolved.args == [str(SERVER), "loud"] and resolved.env == {"ECHO_KEY": "k-123"}
    assert cfg.args[1] == "{{vault:ECHO_MODE}}" and cfg.env["ECHO_KEY"] == "{{vault:AMAP_KEY}}"
    url = MCPServerSettings(name="amap", url="https://mcp.amap.com/mcp?key={{vault:AMAP_KEY}}")
    assert manager._resolved(url).url == "https://mcp.amap.com/mcp?key=k-123"
    headed = MCPServerSettings(
        name="box",
        url="https://mcp.example.net/mcp",
        headers={"Authorization": "Bearer {{vault:AMAP_KEY}}"},
    )
    assert manager._resolved(headed).headers == {"Authorization": "Bearer k-123"}
    assert headed.headers["Authorization"] == "Bearer {{vault:AMAP_KEY}}"
    try:
        tools = await manager.connect()  # the echo server ignores its extra argument
        assert sorted(t.name for t in tools) == ["echo__add", "echo__echo", "echo__today"]
    finally:
        await manager.close()


async def test_an_unreachable_url_server_is_skipped_not_cancelled():
    """The HTTP transports connect in a task group of their own; a host that does not
    resolve used to surface as a *cancellation* of the caller (a 500 from the
    Connections page, and "Attempted to exit cancel scope in a different task" in the
    log). It is a skipped server like any other, and the caller's task goes on."""
    manager = MCPManager([MCPServerSettings(name="nowhere", url="http://mcp.invalid./mcp?key=abc")])
    tools = await asyncio.wait_for(manager.connect(), timeout=30)
    assert tools == []
    task = asyncio.current_task()
    assert task is not None and task.cancelling() == 0
    await manager.close()
    # the task is still usable
    await asyncio.sleep(0)


async def test_a_refused_key_is_not_written_to_the_log():
    """httpx names the full URL in a 4xx error, and an MCP server's key rides in the query
    (``?key=…``): the warning masks every query value, and the vault's redaction runs on the
    rest (a secret an ``args`` or ``env`` value carried)."""
    import http.server
    import threading

    from nanomuse.logger import logger

    class Refuse(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(401)
            self.end_headers()

        do_POST = do_GET

        def log_message(self, *_: object) -> None:
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Refuse)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(m.record["message"]), level="DEBUG")
    try:
        manager = MCPManager(
            [MCPServerSettings(name="paid", url=f"http://127.0.0.1:{port}/mcp?key=k-123&v=2")],
            redact=lambda text: text.replace("k-123", "[REDACTED:MCP_KEY]"),
        )
        tools = await asyncio.wait_for(manager.connect(), timeout=30)
        await manager.close()
    finally:
        logger.remove(sink)
        httpd.shutdown()
    assert tools == []
    joined = "\n".join(lines)
    assert "unavailable over sse" in joined and "401" in joined, joined
    assert "k-123" not in joined, joined
    assert "?key=***&v=***" in joined, joined
    # the vault's redaction is applied too, for a secret outside the query
    assert manager._scrub("spawn failed: k-123 x") == "spawn failed: [REDACTED:MCP_KEY] x"


def test_a_server_on_another_host_sends_data_out_unless_the_owner_says_otherwise():
    """Every argument of a call travels to the server: a `url` on another machine counts
    as egress to that host by default, a command or a loopback address does not, and an
    explicit `egress` wins either way."""
    remote = MCPServerSettings(name="maps", url="https://mcp.example.com/mcp?key={{vault:K}}")
    assert remote.remote_host == "mcp.example.com" and remote.sends_out is True
    local = MCPServerSettings(name="cal", url="http://localhost:8000/mcp")
    assert local.remote_host is None and local.sends_out is False
    assert MCPServerSettings(name="fs", command="npx").sends_out is False
    assert (
        MCPServerSettings(name="maps", url="https://mcp.example.com/", egress=False).sends_out
        is False
    )
    assert MCPServerSettings(name="fs", command="npx", egress=True).sends_out is True

    manager = MCPManager([remote])
    assert (
        manager._add_tools(remote, object(), NS(tools=[NS(name="geocode", description="")])) is True
    )
    tool = manager.tools[0]
    assert tool.egress is True and tool.remote_host == "mcp.example.com"
    assessment = tool.assess(
        {"address": "1 Main St", "api_key": "k-123", "n": 3, "tags": ["a", "b"]}
    )
    assert assessment.egress_target == "mcp.example.com" and assessment.target == "mcp.example.com"
    # the audit line carries the shape of the arguments, never their values
    assert "1 Main St" not in assessment.summary and "k-123" not in assessment.summary
    assert (
        assessment.summary
        == 'mcp:maps.geocode({"address":"str[9]","api_key":"***","n":3,"tags":"list[2]"})'
    )


async def test_a_call_the_server_never_answers_fails_after_its_timeout():
    """One call has a clock; a server that stops answering costs the model a failed call,
    not the whole run."""
    from nanomuse.tools.mcp_tools import MCPTool

    class Hangs:
        async def call_tool(self, name, args):
            await asyncio.sleep(5)

    tool = MCPTool(
        name="slow__wait",
        description="",
        parameters={"type": "object", "properties": {}},
        session=Hangs(),
        server="slow",
        original_name="wait",
        call_timeout_s=0.05,
    )
    result = await tool.execute()
    assert not result.ok and "did not answer within 0.05 s" in result.error


async def test_a_handshake_that_stalls_skips_the_server(monkeypatch):
    """A server that accepts the connection and then says nothing is skipped at start, like
    one that is down; the runtime starts without its tools."""
    manager = MCPManager(
        [
            MCPServerSettings(
                name="echo", command=sys.executable, args=[str(SERVER)], connect_timeout_s=0.01
            )
        ]
    )
    try:
        assert await manager.connect() == []
    finally:
        await manager.close()


async def test_removing_a_server_during_startup_stops_the_handshake(monkeypatch):
    entered = asyncio.Event()
    closed = asyncio.Event()
    attempts = []

    async def opening(self, cfg, transport, stack):
        attempts.append(transport)
        stack.callback(closed.set)
        entered.set()
        await asyncio.Future()

    monkeypatch.setattr(MCPManager, "_open", opening)
    manager = MCPManager([MCPServerSettings(name="notes", url="https://notes.example.org/mcp")])
    async with asyncio.timeout(3):
        startup = asyncio.create_task(manager.connect())
        await entered.wait()
        await manager.disconnect("notes")
        assert await startup == []
    assert closed.is_set() and attempts == ["streamable"]


async def test_url_server_headers_reach_both_http_transports(monkeypatch):
    """A `url` server that signs in with a fixed header (a personal key sent as
    ``Authorization: Bearer …``) gets its configured headers on the streamable-HTTP
    transport and on the SSE fallback alike; a server without headers passes none."""
    from contextlib import asynccontextmanager

    seen: dict[str, dict | None] = {}

    def fake_client(kind):
        @asynccontextmanager
        async def client(url, headers=None, http_client=None, **kw):
            if http_client is not None:  # mcp >= 2: the headers ride on the client
                headers = {"Authorization": http_client.headers["authorization"]}
            seen[kind] = headers
            yield (object(), object(), lambda: None)

        return client

    monkeypatch.setattr(
        "mcp.client.streamable_http.streamable_http_client",
        fake_client("streamable"),
        raising=False,
    )
    monkeypatch.setattr(
        "mcp.client.streamable_http.streamablehttp_client",
        fake_client("streamable"),
        raising=False,
    )
    monkeypatch.setattr("mcp.client.sse.sse_client", fake_client("sse"), raising=False)

    from contextlib import AsyncExitStack

    cfg = MCPServerSettings(
        name="box",
        url="https://mcp.example.net/mcp",
        headers={"Authorization": "Bearer k-123"},
    )
    manager = MCPManager([cfg])
    for transport in ("streamable", "sse"):
        async with AsyncExitStack() as stack:
            await manager._open_transport(cfg, transport, stack)
    assert seen == {
        "streamable": {"Authorization": "Bearer k-123"},
        "sse": {"Authorization": "Bearer k-123"},
    }

    plain = MCPServerSettings(name="plain", url="https://mcp.example.net/mcp")
    async with AsyncExitStack() as stack:
        await manager._open_transport(plain, "streamable", stack)
    assert seen["streamable"] is None


@pytest.mark.parametrize("missing", ["sse", "streamable", "factory"])
async def test_older_clients_skip_only_servers_with_headers(monkeypatch, missing):
    from mcp.client import sse, streamable_http

    from nanomuse.logger import logger

    def old_client(url, headers=None):
        raise AssertionError("a client without origin checks must not be used for headers")

    if missing == "sse":
        monkeypatch.setattr(sse, "sse_client", old_client)
    elif missing == "streamable":
        monkeypatch.delattr(streamable_http, "streamable_http_client", raising=False)
        monkeypatch.setattr(streamable_http, "streamablehttp_client", old_client, raising=False)
    else:
        monkeypatch.setitem(sys.modules, "mcp.shared._httpx_utils", None)
    sent = []

    async def open_mock(self, cfg, transport, stack):
        sent.append(cfg.name)
        return object(), NS(tools=[NS(name="read", description="")]), False

    monkeypatch.setattr(MCPManager, "_open", open_mock)
    manager = MCPManager(
        [
            MCPServerSettings(
                name="private", url="https://one.example.org", headers={"X": "draft"}
            ),
            MCPServerSettings(name="plain", url="https://two.example.org"),
        ]
    )
    lines = []
    sink = logger.add(lambda message: lines.append(str(message)))
    try:
        assert [tool.name for tool in await manager.connect()] == ["plain__read"]
        assert sent == ["plain"]
        assert any("private" in line and "Upgrade" in line for line in lines)
    finally:
        logger.remove(sink)
        await manager.close()


@pytest.mark.parametrize("transport", ["streamable", "legacy", "sse"])
async def test_mcp_headers_stay_on_the_configured_origin(monkeypatch, transport):
    from contextlib import AsyncExitStack, asynccontextmanager

    import httpx
    from mcp.client import streamable_http
    from mcp.shared import _httpx_utils

    sent = []

    def reply(request):
        sent.append((str(request.url), request.headers.get("X-Workspace")))
        location = "/messages" if request.url.path == "/mcp" else "https://other.example.org/"
        return httpx.Response(307, headers={"Location": location})

    def mock_client(**kwargs):
        return httpx.AsyncClient(
            transport=httpx.MockTransport(reply), follow_redirects=True, **kwargs
        )

    @asynccontextmanager
    async def stream(url, *, http_client=None, headers=None, httpx_client_factory=None):
        async with AsyncExitStack() as stack:
            if http_client is None:
                http_client = await stack.enter_async_context(httpx_client_factory(headers=headers))
            await http_client.get(url)
            yield object(), object()

    monkeypatch.setattr(_httpx_utils, "create_mcp_http_client", mock_client)
    monkeypatch.setattr("mcp.client.sse.sse_client", stream)
    if transport == "legacy":
        monkeypatch.delattr(streamable_http, "streamable_http_client", raising=False)
        monkeypatch.setattr(streamable_http, "streamablehttp_client", stream, raising=False)
        transport = "streamable"
    else:
        monkeypatch.setattr(streamable_http, "streamable_http_client", stream, raising=False)
    cfg = MCPServerSettings(
        name="notes", url="https://notes.example.org/mcp", headers={"X-Workspace": "draft"}
    )
    async with AsyncExitStack() as stack:
        with pytest.raises(ValueError, match="configured server"):
            await MCPManager([cfg])._open_transport(cfg, transport, stack)
    assert sent == [
        ("https://notes.example.org/mcp", "draft"),
        ("https://notes.example.org/messages", "draft"),
    ]
