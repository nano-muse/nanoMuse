"""Regression tests for runtime & agent core hardening fixes."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest

from nanomuse.agent.core import MuseAgent
from nanomuse.config import Settings
from nanomuse.llm.gemini_backend import to_gemini_payload
from nanomuse.llm.mock import MockLLM
from nanomuse.schema import Function, LLMResponse, Message, Role, ToolCall, ToolResult
from nanomuse.sentinel.audit import AuditLog, channel_of
from nanomuse.sentinel.gate import Sentinel
from nanomuse.tools.base import BaseTool, ToolCollection
from nanomuse.tools.browser import Browser
from nanomuse.tools.web import WebFetch
from nanomuse.ui import HeadlessUI


class _ExplodingTool(BaseTool):
    name: str = "boom"
    description: str = "Raises an unexpected runtime exception."
    parameters: dict[str, Any] = {"type": "object", "properties": {}}

    async def execute(self, **_: Any) -> ToolResult:
        raise RuntimeError("boom!")


class _StopTool(BaseTool):
    name: str = "terminate"
    description: str = "Stops the run."
    parameters: dict[str, Any] = {"type": "object", "properties": {}}

    async def execute(self, **_: Any) -> ToolResult:
        return ToolResult(output="All done.", stop=True)


class _CountTool(BaseTool):
    name: str = "counter"
    description: str = "Counts invocations."
    parameters: dict[str, Any] = {"type": "object", "properties": {}}
    calls: int = 0

    async def execute(self, **_: Any) -> ToolResult:
        self.calls += 1
        return ToolResult(output=f"count={self.calls}")


def _make_agent(tmp_path: Path, llm: MockLLM, tools: list[BaseTool]) -> MuseAgent:
    s = Settings(data_dir=tmp_path)
    s.sentinel.mode = "off"
    audit = AuditLog(tmp_path / "audit.jsonl", session_id="t")
    ui = HeadlessUI()
    sentinel = Sentinel(s.sentinel, audit=audit, ui=ui)
    return MuseAgent(
        llm=llm,
        tools=ToolCollection(*tools),
        sentinel=sentinel,
        settings=s,
        audit=audit,
        ui=ui,
    )


@pytest.mark.asyncio
async def test_agent_repairs_dangling_tool_calls_on_unexpected_exception(tmp_path: Path) -> None:
    call = ToolCall(id="call_boom", function=Function(name="boom", arguments="{}"))
    llm = MockLLM([LLMResponse(content="", tool_calls=[call])])
    agent = _make_agent(tmp_path, llm, [_ExplodingTool()])

    async def _crash(*_a: Any, **_kw: Any) -> ToolResult:
        raise RuntimeError("sentinel boom!")

    agent.sentinel.guard = _crash  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="sentinel boom!"):
        await agent.run("trigger boom")
    tool_msgs = [m for m in agent.messages if m.role == Role.TOOL and m.tool_call_id == "call_boom"]
    assert len(tool_msgs) == 1
    assert "RuntimeError" in (tool_msgs[0].content or "")


@pytest.mark.asyncio
async def test_agent_skips_trailing_parallel_tools_after_terminate(tmp_path: Path) -> None:
    stop_call = ToolCall(id="call_stop", function=Function(name="terminate", arguments="{}"))
    after_call = ToolCall(id="call_after", function=Function(name="counter", arguments="{}"))
    counter = _CountTool()
    llm = MockLLM([LLMResponse(content="", tool_calls=[stop_call, after_call])])
    agent = _make_agent(tmp_path, llm, [_StopTool(), counter])
    out = await agent.run("finish")
    assert out == "All done."
    assert counter.calls == 0
    repaired = [m for m in agent.messages if m.role == Role.TOOL and m.tool_call_id == "call_after"]
    assert len(repaired) == 1
    assert "terminate" in (repaired[0].content or "").lower()


def test_gemini_payload_coalesces_parallel_tool_and_user_turns_and_images(tmp_path: Path) -> None:
    png_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )
    img_path = tmp_path / "shot.png"
    img_path.write_bytes(png_bytes)

    messages = [
        Message.system("Be concise."),
        Message.user("Look at two tools"),
        Message.assistant(
            content="",
            tool_calls=[
                ToolCall(id="c1", function=Function(name="a", arguments="{}")),
                ToolCall(id="c2", function=Function(name="b", arguments="{}")),
            ],
        ),
        Message.tool("res-a", "c1", "a"),
        Message.tool("res-b", "c2", "b"),
        Message.user("Screenshot attached", images=[str(img_path)]),
    ]
    payload = to_gemini_payload(messages, tools=None, max_tokens=256, with_images=True)
    contents = payload["contents"]
    # Expect user -> model -> SINGLE coalesced user turn (containing both functionResponses + text + inlineData)
    assert [c["role"] for c in contents] == ["user", "model", "user"]
    parts = contents[2]["parts"]
    fn_names = [p["functionResponse"]["name"] for p in parts if "functionResponse" in p]
    assert fn_names == ["a", "b"]
    inline = [p["inlineData"] for p in parts if "inlineData" in p]
    assert len(inline) == 1 and inline[0]["mimeType"] == "image/png"


def test_schemeless_url_and_computer_audit_channel(tmp_path: Path) -> None:
    assert channel_of("computer_act") == "gui"
    assert channel_of("computer_screen") == "gui"
    assert WebFetch().assess({"url": "example.com/path"}).egress_target == "example.com"
    browser = Browser(workspace=tmp_path)
    assert (
        browser.assess({"action": "navigate", "url": "example.org/test"}).egress_target
        == "example.org"
    )
