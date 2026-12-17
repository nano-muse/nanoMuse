"""A chat can accept new work while the previous turn is still cancelling."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from nanomuse.config import Settings
from nanomuse.llm import MockLLM
from nanomuse.schema import LLMResponse
from nanomuse.server.service import MuseService


@pytest.mark.parametrize("action", ["send", "stop_again", "shutdown", "delete", "replace"])
async def test_inbox_during_stop(settings: Settings, action: str) -> None:
    started, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class PausedLLM(MockLLM):
        async def ask(self, *args: Any, **kwargs: Any) -> LLMResponse:
            if not started.is_set():
                started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    cleaning.set()
                    await release.wait()
                    raise
            return await super().ask(*args, **kwargs)

    llm = PausedLLM([LLMResponse(content="Done")])
    service = MuseService(settings, llm)
    thread = service.create_thread()
    service.send(thread.id, "Old task")
    await asyncio.wait_for(started.wait(), 3)
    worker = thread.worker
    assert worker is not None
    service.send(thread.id, "Queued before Stop")
    assert service.stop_thread(thread.id)
    await asyncio.wait_for(cleaning.wait(), 3)
    service.send(thread.id, "New task")
    if action == "stop_again":
        assert service.stop_thread(thread.id)
        service.send(thread.id, "Latest task")
    elif action == "shutdown":
        await asyncio.wait_for(service.stop(), 3)
    elif action in ("delete", "replace"):
        assert service.delete_thread(thread.id)
        if action == "replace":
            service._make_thread(thread.id, "Replacement")
    release.set()
    await asyncio.wait_for(asyncio.gather(worker, return_exceptions=True), 3)

    if action in ("send", "stop_again"):
        assert thread.worker is not None and thread.worker is not worker
        await asyncio.wait_for(thread.worker, 3)
        assert len(llm.calls) == 1
        users = [m.content for m in llm.calls[0]["messages"] if m.role.value == "user"]
        assert users[-1] == ("Latest task" if action == "stop_again" else "New task")
        assert "Queued before Stop" not in users
        if action == "stop_again":
            assert "New task" not in users
        assert not thread.busy and not thread.stopping and thread.inbox.empty()
    else:
        assert thread.worker is worker and not llm.calls
    if action != "shutdown":
        await service.stop()
