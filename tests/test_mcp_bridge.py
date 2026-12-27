"""The hands as an MCP server (`nanomuse mcp`, nanomuse/bridge/mcp_server.py): the tool
listing another host sees, the gate that stands in for the Sentinel, the pictures in
the result — and the server itself, driven over stdio by the SDK's client."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from nanomuse.bridge.mcp_server import (
    CONFIRM_SECRET_ENV,
    CONFIRMED,
    UNATTENDED_HANDS_CAPABILITY,
    UNATTENDED_HANDS_PREFIX,
    call,
    connector_tools,
    content_blocks,
    exposed_schema,
    gate,
    hands_tools,
    ticket,
    tool_listing,
)
from nanomuse.computer import operator as op
from nanomuse.config import Settings
from nanomuse.schema import ToolResult
from nanomuse.tools.computer import ComputerAct
from tests.test_computer import fake_screen, make_link  # noqa: F401  # the fixture
from tests.test_computer_operator import TOKEN, FakeOperator
from tests.test_mac_window import HELPER_WINDOWS, FakeMac
from tests.test_mac_window import make_link as make_window_link

pytestmark = pytest.mark.usefixtures("fake_screen")


def tools(settings: Settings) -> tuple[Any, Any]:
    screen, act = hands_tools(settings, link=make_link(settings))
    return screen, act


def test_listing_is_the_runtime_tools_with_the_confirmed_flag(settings: Settings) -> None:
    listing = tool_listing(list(tools(settings)))
    assert [t["name"] for t in listing] == ["computer_screen", "computer_act"]
    screen, act = listing
    assert CONFIRMED not in screen["inputSchema"].get("properties", {})
    assert CONFIRMED in act["inputSchema"]["properties"]
    assert act["inputSchema"]["required"] == ["action"]
    assert "ask, then call again" in act["description"]
    # the runtime's own schema is untouched
    _, act_tool = tools(settings)
    assert CONFIRMED not in act_tool.parameters["properties"]
    assert UNATTENDED_HANDS_CAPABILITY not in exposed_schema(act_tool)
    assert exposed_schema(act_tool) is not act_tool.parameters


def test_connectors_come_along_when_config_turns_them_on(settings: Settings) -> None:
    # the default config: the address book is on, the mailbox and the calendar are not
    assert [t.name for t in connector_tools(settings)] == ["contacts"]
    settings.connectors.email.enabled = True
    settings.connectors.calendar.enabled = True
    names = [t.name for t in connector_tools(settings)]
    assert names == ["read_emails", "send_email", "calendar", "contacts"]
    listing = tool_listing(
        hands_tools(settings, link=make_link(settings)) + connector_tools(settings)
    )
    assert [t["name"] for t in listing][:2] == ["computer_screen", "computer_act"]
    assert {"read_emails", "send_email", "calendar", "contacts"} <= {t["name"] for t in listing}
    settings.connectors.contacts.enabled = False
    settings.connectors.email.enabled = False
    settings.connectors.calendar.enabled = False
    assert connector_tools(settings) == []


def test_gate_asks_for_what_the_sentinel_would_ask(settings: Settings) -> None:
    screen, act = tools(settings)
    assert gate(screen, {}) is None
    refused = gate(act, {"action": "click", "x": 1, "y": 2, "label": "Open"})
    assert refused is not None and "no element" in refused and CONFIRMED in refused
    refused = gate(act, {"action": "key", "keys": ["enter"]})
    assert refused is not None and "press enter" in refused and CONFIRMED in refused
    refused = gate(act, {"action": "type", "text": "hi", "submit": True})
    assert refused is not None
    refused = gate(act, {"action": "click", "x": 1, "y": 2, "label": "Pay now"})
    assert refused is not None and "pay" in refused.lower()
    assert gate(act, {"action": "key", "keys": ["enter"], CONFIRMED: True}) is None


def test_with_a_host_secret_only_the_hosts_ticket_confirms(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nanomuse.bridge.mcp_server import REFUSED

    screen, act = tools(settings)
    monkeypatch.setenv(CONFIRM_SECRET_ENV, "s3cret")
    enter = {"action": "key", "keys": ["enter"]}
    # the model's own word is no longer enough
    refused = gate(act, {**enter, CONFIRMED: True})
    assert refused is not None and refused.startswith(REFUSED) and "permission card" in refused
    # the host's ticket over these exact arguments is
    assert gate(act, {**enter, CONFIRMED: ticket("s3cret", enter)}) is None
    # ... and confirms nothing else
    other = {"action": "type", "text": "hi", "submit": True}
    assert gate(act, {**other, CONFIRMED: ticket("s3cret", enter)}) is not None
    assert gate(act, {**enter, CONFIRMED: ticket("other", enter)}) is not None
    # the ticket ignores the confirmed field itself and is stable across key order
    assert ticket("s3cret", {"keys": ["enter"], "action": "key", CONFIRMED: "x"}) == ticket(
        "s3cret", enter
    )
    schema = exposed_schema(act)
    assert schema["properties"][CONFIRMED]["type"] == "string"
    assert "permission card" in tool_listing([act])[0]["description"]
    assert gate(screen, {}) is None


def test_the_plugins_ticket_with_the_step_words_confirms(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What harness/dsh-nanomuse/src/cloud.ts `confirmTicket` signs after the person said
    yes on the permission card: every argument but `confirmed`, the `step` words included
    (the model writes them on each call). The server must take that ticket — 0.1.37
    checked one without `step` only, and every approved step came back "Not done"."""
    import hashlib
    import hmac
    import json

    from nanomuse.schema import STEP_KEY

    _screen, act = tools(settings)
    monkeypatch.setenv(CONFIRM_SECRET_ENV, "s3cret")
    args = {"action": "type", "text": "2*34", "submit": True, STEP_KEY: "输入 2*34 并回车"}
    # the plugin's canonical form: keys sorted, compact, raw unicode, `confirmed` left out
    body = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    plugin_ticket = hmac.new(b"s3cret", body.encode(), hashlib.sha256).hexdigest()[:32]
    assert plugin_ticket == ticket("s3cret", args)
    assert gate(act, {**args, CONFIRMED: plugin_ticket}) is None
    # the ticket without the step words (the arguments the tool runs on) is taken too
    assert gate(act, {**args, CONFIRMED: ticket("s3cret", args, signed_step=False)}) is None
    # other step words under the same ticket: the plugin's form no longer matches, the
    # step-less one still does — the words are for the person, not the tool
    assert (
        gate(act, {**args, STEP_KEY: "x", CONFIRMED: ticket("s3cret", args, signed_step=False)})
        is None
    )
    # a different action under either ticket: refused
    other = {**args, "text": "rm -rf"}
    assert gate(act, {**other, CONFIRMED: plugin_ticket}) is not None
    assert gate(act, {**other, CONFIRMED: ticket("s3cret", args, signed_step=False)}) is not None


async def test_call_runs_the_tool_without_the_flag_and_returns_pictures(settings: Settings) -> None:
    screen, act = tools(settings)
    result = await call(screen, {})
    assert result.ok and result.images
    blocks = content_blocks(result)
    assert blocks[0]["type"] == "text" and "Firefox" in blocks[0]["text"]
    assert blocks[1]["type"] == "image" and blocks[1]["mimeType"] in ("image/jpeg", "image/png")

    done = await call(act, {"action": "click", "x": 10, "y": 20, "label": "Open", CONFIRMED: True})
    assert done.ok, done.error
    assert act.link._backend.calls[0][0] == "click"  # type: ignore[union-attr]

    refused = await call(act, {"action": "key", "keys": ["enter"]})
    assert not refused.ok and "Not done" in (refused.error or "")
    assert len(act.link._backend.calls) == 1  # type: ignore[union-attr]


async def test_host_unattended_ticket_preserves_screen_checks(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, act = tools(settings)
    monkeypatch.setenv(CONFIRM_SECRET_ENV, "desktop-test-secret")
    assert exposed_schema(act)[UNATTENDED_HANDS_CAPABILITY] == 1

    opening = _signed({"action": "open_app", "app": "Firefox"})
    forged = {**opening, "app": "Editor"}
    result = await call(act, forged)
    assert not result.ok and "Invalid local unattended screen ticket" in (result.error or "")
    assert not act.link._backend.calls

    result = await call(act, opening)
    assert result.ok, result.error
    assert act.link._backend.calls == [("open", "Firefox")]

    protected = (
        ({"action": "type", "text": "hello"}, "verified application window"),
        ({"action": "type", "text": "hello", "submit": True}, "protected screen action"),
        ({"action": "click", "x": 10, "y": 20, "label": "Search"}, "protected screen action"),
        ({"action": "type", "text": "hello", "app": "Editor"}, "Select and inspect"),
        ({"action": "hand_over"}, "cannot hand over"),
    )
    for args, expected in protected:
        result = await call(act, _signed(args))
        assert not result.ok and expected in (result.error or ""), result.error
    assert act.link._backend.calls == [("open", "Firefox")]


def test_content_blocks_skip_pictures_that_are_not_there(tmp_path: Path) -> None:
    result = ToolResult(output="x", images=[str(tmp_path / "gone.png"), str(tmp_path / "odd.txt")])
    (tmp_path / "odd.txt").write_text("not a picture")
    assert [b["type"] for b in content_blocks(result)] == ["text"]


def _signed(args: dict[str, Any]) -> dict[str, Any]:
    return {
        **args,
        CONFIRMED: ticket("desktop-test-secret", args, purpose=UNATTENDED_HANDS_PREFIX),
    }


async def test_unattended_shortcuts_and_sensitive_actions_never_ask_or_reveal_text(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CONFIRM_SECRET_ENV, "desktop-test-secret")
    mac = FakeMac()
    link = make_window_link(settings, mac, mode="window")
    link.set_target("Safari")
    await link.screen()
    act = ComputerAct(link=link, gui=settings.gui)
    for blocked in (
        {"action": "key", "keys": ["return"]},
        {"action": "key", "keys": ["cmd", "w"]},
        {"action": "key", "keys": ["shift", "enter"]},
        {"action": "key", "keys": ["cmd", "v"]},
        {"action": "key", "keys": ["shift", "delete"]},
        {"action": "type", "text": "private-value", "submit": True},
        {"action": "type", "text": "private-value\n"},
        {"action": "click", "x": 20, "y": 20, "label": "private-value"},
        {"action": "open_app", "app": "/tmp/not-an-app"},
    ):
        answer = await call(act, _signed(blocked))
        assert not answer.ok
        assert "Unattended" in answer.for_model()
        for forbidden in ("Not done:", "permission card", "private-value", "confirmed"):
            assert forbidden not in answer.for_model()
    assert not mac.events
    for keys in (["tab"], ["shift", "tab"], ["shift", "left"], ["page_up"]):
        assert (await call(act, _signed({"action": "key", "keys": keys}))).ok
    assert mac.events


@pytest.fixture()
def desktop_helper() -> Iterator[FakeOperator]:
    fake = FakeOperator(
        helper={"present": True, "running": True, "supports_window_input": True},
        windows=HELPER_WINDOWS,
    )
    fake.window_nodes = [
        {"class": "AXButton", "text": "Pay now private-value", "box": [0, 0, 1600, 1200]}
    ]
    try:
        yield fake
    finally:
        fake.close()


async def test_server_over_stdio(tmp_path: Path, desktop_helper: FakeOperator) -> None:
    """`nanomuse mcp` as another host runs it: the tools, a refused step, a look."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {
        **os.environ,
        "NANOMUSE_WORKSPACE": str(tmp_path / "ws"),
        "NANOMUSE_DATA_DIR": str(tmp_path / "data"),
        "NANOMUSE_CONFIG": str(tmp_path / "none.toml"),
        CONFIRM_SECRET_ENV: "desktop-test-secret",
        op.URL_ENV: desktop_helper.url,
        op.TOKEN_ENV: TOKEN,
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-c",
            "import sys; sys.argv=['nanomuse','mcp']; "
            f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r}); "
            "from nanomuse.computer import operator as op; op._platform=lambda: 'darwin'; "
            "from nanomuse.cli import app; app()",
        ],
        env=env,
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        init = await session.initialize()
        assert "nanoMuse" in (init.instructions or "")
        listed = await session.list_tools()
        # the hands, plus the address book the default config keeps on
        assert sorted(t.name for t in listed.tools) == [
            "computer_act",
            "computer_screen",
            "contacts",
        ]
        act = next(tool for tool in listed.tools if tool.name == "computer_act")
        assert act.model_dump(by_alias=True)["inputSchema"][UNATTENDED_HANDS_CAPABILITY] == 1
        args: dict[str, Any] = {"action": "key", "keys": ["enter"]}
        args[CONFIRMED] = ticket("desktop-test-secret", args, purpose=UNATTENDED_HANDS_PREFIX)
        refused = await session.call_tool("computer_act", args)
        assert getattr(refused, "is_error", getattr(refused, "isError", None)) is True
        assert "protected screen action" in refused.content[0].text  # type: ignore[union-attr]
        looked = await session.call_tool("computer_screen", {"app": "Safari"})
        text = looked.content[0].text  # type: ignore[union-attr]
        assert "Safari" in text and "Pay now" in text
        click = {"action": "click", "x": 20, "y": 20, "label": "Refresh"}
        stopped = await session.call_tool("computer_act", _signed(click))
        text = stopped.content[0].text  # type: ignore[union-attr]
        assert "protected screen action" in text and "Not done:" not in text
        assert "private-value" not in text and not desktop_helper.window_executed
        # Only an identified, routine AX control may run without a permission card.
        desktop_helper.window_nodes[0]["text"] = "Refresh"
        await session.call_tool("computer_screen", {"app": "Safari"})
        done = await session.call_tool("computer_act", _signed(click))
        assert getattr(done, "is_error", getattr(done, "isError", None)) is False
        assert len(desktop_helper.window_executed) == 1
        assert desktop_helper.window_executed[0]["id"] == 41
        assert not desktop_helper.executed


def test_cli_has_the_command() -> None:
    from nanomuse.cli import app

    names = {getattr(c, "name", None) or c.callback.__name__ for c in app.registered_commands}  # type: ignore[union-attr]
    assert "mcp" in names
