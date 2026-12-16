"""A follow-up sent while a stopped run is still cleaning up is answered, not stranded."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from nanomuse.config import Settings
from nanomuse.llm import MockLLM
from nanomuse.schema import LLMResponse
from nanomuse.server.service import MuseService


class SlowCancelLLM(MockLLM):
    def __init__(self) -> None:
        super().__init__([])
        self.calls: list[list[str]] = []
        self.entered = asyncio.Event()
        self.release_cancel = asyncio.Event()

    async def ask(self, messages: Any, tools: Any = None, **kwargs: Any) -> LLMResponse:
        users = [str(m.content) for m in messages if m.role.value == "user"]
        self.calls.append(users)
        if len(self.calls) == 1:
            self.entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await self.release_cancel.wait()
                raise
        return LLMResponse(content=f"reply#{len(self.calls)}")


async def test_follow_up_sent_during_stop_cleanup_is_handled(settings: Settings) -> None:
    llm = SlowCancelLLM()
    svc = MuseService(settings, llm=llm)
    t = svc.create_thread("Stop")
    svc.send(t.id, "task A")
    await asyncio.wait_for(llm.entered.wait(), timeout=2)

    assert svc.stop_thread(t.id)
    await asyncio.sleep(0.05)
    first = t.worker
    svc.send(t.id, "do B instead")
    llm.release_cancel.set()
    try:
        await asyncio.wait_for(first, timeout=2)
    except asyncio.CancelledError:
        pass
    for _ in range(100):
        if len(llm.calls) > 1 and t.worker.done() and t.inbox.empty():
            break
        await asyncio.sleep(0.05)

    assert t.inbox.empty()
    assert len(llm.calls) == 2
    assert "do B instead" in llm.calls[1]
    # what HubTurns checks before taking a remote turn on this conversation
    assert not (t.busy or t.device or not t.inbox.empty())


async def test_follow_up_sent_during_shutdown_starts_no_worker(settings: Settings) -> None:
    llm = SlowCancelLLM()
    svc = MuseService(settings, llm=llm)
    t = svc.create_thread("Stop")
    svc.send(t.id, "task A")
    await asyncio.wait_for(llm.entered.wait(), timeout=2)

    assert svc.stop_thread(t.id)
    await asyncio.sleep(0.05)
    first = t.worker
    svc.send(t.id, "do B instead")
    stopping = asyncio.create_task(svc.stop())
    await asyncio.sleep(0.05)
    llm.release_cancel.set()
    await asyncio.wait_for(stopping, timeout=5)

    assert first.done()
    assert t.worker is first
    assert len(llm.calls) == 1


async def test_follow_up_sent_while_a_stopped_goal_collects_is_handled(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = MockLLM([LLMResponse(content="done A"), LLMResponse(content="done B")])
    svc = MuseService(settings, llm=llm)
    t = svc.create_thread("Stop")
    collecting = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def slow_collect(shadow_ctx: Any, thread: Any, *, state: str, stop_reason: str) -> bool:
        nonlocal calls
        calls += 1
        if calls > 1:
            return False
        collecting.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            return True
        return False

    monkeypatch.setattr(svc, "_finish_shadow_goal_async", slow_collect)
    svc.send(t.id, "task A")
    await asyncio.wait_for(collecting.wait(), timeout=2)

    assert svc.stop_thread(t.id)
    await asyncio.sleep(0.05)
    svc.send(t.id, "do B instead")
    release.set()
    for _ in range(100):
        if calls > 1 and t.worker.done() and t.inbox.empty():
            break
        await asyncio.sleep(0.05)

    assert calls == 2
    assert t.inbox.empty()
    assert any("do B instead" in str(m.content) for m in t.agent.messages)
