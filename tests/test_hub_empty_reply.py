"""Regression tests for stale assistant text on empty remote task replies."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from test_hub import hub_server as hub_server_fixture
from test_hub import relay as relay_fixture
from test_hub import sign_in, tc, wait_for

from nanomuse.hub.service import HubService
from nanomuse.schema import LLMResponse, ToolResult
from nanomuse.server.events import EventBus
from nanomuse.server.webui import WebUI
from nanomuse.tools.terminate import Terminate

hub_server = hub_server_fixture
relay = relay_fixture


def test_begin_run_clears_last_assistant_text_only_for_target_thread() -> None:
    """Starting a new run drops cached reply text only for that thread."""
    ui = WebUI(EventBus(), lambda _tid: None)
    ui.last_assistant_text["t1"] = "Old answer"
    ui.last_assistant_text["t2"] = "Other thread answer"
    ui.begin_run("t1")
    assert "t1" not in ui.last_assistant_text
    assert ui.last_assistant_text["t2"] == "Other thread answer"


def test_relay_run_does_not_fallback_to_cached_or_quiet_last_assistant_text() -> None:
    """_relay_run returns '' when only quiet events arrive, even if last_assistant_text is set."""

    async def run() -> str:
        bus = EventBus()
        ui = SimpleNamespace(last_assistant_text={"t1": "Cached quiet or stale text"})
        hub = HubService.__new__(HubService)
        hub.svc = SimpleNamespace(bus=bus, ui=ui)
        thread = SimpleNamespace(id="t1", busy=False, inbox=asyncio.Queue())
        forwarded: list[dict[str, Any]] = []

        async def record_event(payload: dict[str, Any]) -> None:
            forwarded.append(payload)

        call = SimpleNamespace(event=record_event)
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        queue.put_nowait({"kind": "thread", "thread": {"id": "t1", "busy": True, "queued": 0}})
        queue.put_nowait(
            {
                "kind": "event",
                "event": {
                    "id": "a1",
                    "thread": "t1",
                    "type": "assistant",
                    "text": "Background quiet note",
                    "quiet": True,
                },
            }
        )
        queue.put_nowait({"kind": "thread", "thread": {"id": "t1", "busy": False, "queued": 0}})
        result = await hub._relay_run(thread, call, queue)
        assert forwarded == []
        return result

    assert asyncio.run(run()) == ""


def test_relay_run_ignores_prior_bubble_update_but_keeps_current_run_patch() -> None:
    """An update to an earlier turn's bubble (e.g. thumbs-up feedback) must not become
    this turn's answer, while a patch to a bubble created in this run (e.g. retry summary)
    is still preserved."""

    async def run_with_prior_bubble_update() -> str:
        bus = EventBus()
        ui = SimpleNamespace(last_assistant_text={})
        hub = HubService.__new__(HubService)
        hub.svc = SimpleNamespace(bus=bus, ui=ui)
        thread = SimpleNamespace(id="t1", busy=False, inbox=asyncio.Queue())

        async def record_event(_payload: dict[str, Any]) -> None:
            return None

        call = SimpleNamespace(event=record_event)
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        queue.put_nowait({"kind": "thread", "thread": {"id": "t1", "busy": True, "queued": 0}})
        queue.put_nowait(
            {
                "kind": "update",
                "event": {
                    "id": "prior-bubble-1",
                    "thread": "t1",
                    "type": "assistant",
                    "text": "Old answer",
                    "feedback": "up",
                },
            }
        )
        queue.put_nowait({"kind": "thread", "thread": {"id": "t1", "busy": False, "queued": 0}})
        return await hub._relay_run(thread, call, queue)

    async def run_with_current_bubble_retry_patch() -> str:
        bus = EventBus()
        ui = SimpleNamespace(last_assistant_text={})
        hub = HubService.__new__(HubService)
        hub.svc = SimpleNamespace(bus=bus, ui=ui)
        thread = SimpleNamespace(id="t1", busy=False, inbox=asyncio.Queue())

        async def record_event(_payload: dict[str, Any]) -> None:
            return None

        call = SimpleNamespace(event=record_event)
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        queue.put_nowait({"kind": "thread", "thread": {"id": "t1", "busy": True, "queued": 0}})
        queue.put_nowait(
            {
                "kind": "event",
                "event": {
                    "id": "cur-bubble-2",
                    "thread": "t1",
                    "type": "assistant",
                    "text": "Current answer",
                },
            }
        )
        queue.put_nowait(
            {
                "kind": "update",
                "event": {
                    "id": "cur-bubble-2",
                    "thread": "t1",
                    "type": "assistant",
                    "text": "Current answer\n\nRetried once.",
                    "final": True,
                },
            }
        )
        queue.put_nowait({"kind": "thread", "thread": {"id": "t1", "busy": False, "queued": 0}})
        return await hub._relay_run(thread, call, queue)

    assert asyncio.run(run_with_prior_bubble_update()) == ""
    assert asyncio.run(run_with_current_bubble_retry_patch()) == "Current answer\n\nRetried once."


def test_relay_run_ignores_earlier_same_turn_bubble_update_after_later_reply() -> None:
    """Liking/patching an earlier interim bubble from the same run must not overwrite
    a later reply in that run, while patching the latest reply itself still updates it."""

    async def run() -> str:
        bus = EventBus()
        ui = SimpleNamespace(last_assistant_text={})
        hub = HubService.__new__(HubService)
        hub.svc = SimpleNamespace(bus=bus, ui=ui)
        thread = SimpleNamespace(id="t1", busy=False, inbox=asyncio.Queue())

        async def record_event(_payload: dict[str, Any]) -> None:
            return None

        call = SimpleNamespace(event=record_event)
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        queue.put_nowait({"kind": "thread", "thread": {"id": "t1", "busy": True, "queued": 0}})
        queue.put_nowait(
            {
                "kind": "event",
                "event": {
                    "id": "step-1",
                    "thread": "t1",
                    "type": "assistant",
                    "text": "Interim",
                },
            }
        )
        queue.put_nowait(
            {
                "kind": "event",
                "event": {
                    "id": "step-2",
                    "thread": "t1",
                    "type": "assistant",
                    "text": "Final answer",
                    "final": True,
                },
            }
        )
        queue.put_nowait(
            {
                "kind": "update",
                "event": {
                    "id": "step-1",
                    "thread": "t1",
                    "type": "assistant",
                    "text": "Interim",
                    "feedback": "up",
                },
            }
        )
        queue.put_nowait({"kind": "thread", "thread": {"id": "t1", "busy": False, "queued": 0}})
        return await hub._relay_run(thread, call, queue)

    assert asyncio.run(run()) == "Final answer"


def test_task_with_an_empty_reply_does_not_return_the_previous_answer(
    hub_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device task whose turn produces no assistant text answers with '' instead of the prior reply."""
    client, service, llm, relay = hub_server
    sign_in(client)
    wait_for(lambda: client.get("/api/hub").json()["state"] == "connected")

    async def silent_terminate(
        self: Terminate, status: str = "success", summary: str = "", **_: Any
    ) -> ToolResult:
        return ToolResult(output="", stop=True)

    monkeypatch.setattr(Terminate, "execute", silent_terminate)

    llm.script.append(LLMResponse(content="Old answer"))
    relay.call_runtime("task", {"text": "first", "conversation": "conv-empty"}, "e1")
    res = relay.next_frame("result")
    assert res["id"] == "e1" and res["ok"] is True
    assert res["body"]["text"] == "Old answer"

    llm.script.append(
        LLMResponse(content="", tool_calls=[tc("terminate", status="success", summary="")])
    )
    relay.call_runtime("task", {"text": "second", "conversation": "conv-empty"}, "e2")
    res = relay.next_frame("result")
    assert res["id"] == "e2" and res["ok"] is True
    assert res["body"]["text"] == ""
    assert service.ui.last_assistant_text.get(res["body"]["thread"], "") == ""

    llm.script.append(LLMResponse(content="New answer"))
    relay.call_runtime("task", {"text": "third", "conversation": "conv-empty"}, "e3")
    res = relay.next_frame("result")
    assert res["id"] == "e3" and res["ok"] is True
    assert res["body"]["text"] == "New answer"
