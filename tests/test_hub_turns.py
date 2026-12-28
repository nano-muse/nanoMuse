from __future__ import annotations

import asyncio
import threading
import uuid
from typing import Any

import pytest
from test_hub import PHONE, sign_in, tc, wait_for
from test_hub import hub_server as hub_server_fixture
from test_hub import relay as relay_fixture

from nanomuse.cloud import CloudClient
from nanomuse.hub.client import HubClient, IncomingCall
from nanomuse.hub.turns import LiveTurn
from nanomuse.schema import LLMResponse

hub_server = hub_server_fixture
relay = relay_fixture


@pytest.fixture()
def persistent_server(hub_server, monkeypatch: pytest.MonkeyPatch):
    client, service, llm, relay = hub_server

    async def me(_cloud: CloudClient) -> dict[str, Any]:
        return {"account": {"id": "verified-account"}}

    monkeypatch.setattr(CloudClient, "me", me)
    sign_in(client)
    wait_for(lambda: client.get("/api/hub").json()["state"] == "connected")
    yield client, service, llm, relay


def turn_args(text: str = "first task") -> dict[str, Any]:
    return {
        "conversation": str(uuid.uuid4()),
        "turn_id": str(uuid.uuid4()),
        "new_conversation": True,
        "text": text,
        "stream": True,
    }


def test_reusing_turn_with_different_input_is_rejected(persistent_server) -> None:
    _client, _service, llm, relay = persistent_server
    args = turn_args()
    llm.script.append(LLMResponse(content="first answer"))
    relay.call_runtime("task", args, "first")
    assert relay.next_frame("result")["body"]["state"] == "completed"
    relay.call_runtime("task", {**args, "text": "different task"}, "changed")
    response = relay.next_frame("result")
    assert response["ok"] is False and response["error"] == "conflict"
    assert len(llm.calls) == 1


def test_relay_change_cannot_read_the_previous_relay_turn(persistent_server) -> None:
    client, service, llm, relay = persistent_server
    args = turn_args()
    llm.script.append(LLMResponse(content="first relay answer"))
    relay.call_runtime("task", args)
    assert relay.next_frame("result")["body"]["state"] == "completed"

    async def lookup_on_another_relay() -> dict[str, Any]:
        hub = service.hub
        old_client, old_cloud = hub.client, hub.cloud
        other = HubClient("wss://other.example/v1/hub", "test-key", "pc", "Other", [])
        other_cloud = CloudClient("https://other.example", "test-key")
        try:
            hub.client, hub.cloud, hub.turns.identity = other, other_cloud, None
            return await hub.turns._handle(
                IncomingCall("status", PHONE, "task.status", args, other)
            )
        finally:
            hub.client, hub.cloud, hub.turns.identity = old_client, old_cloud, None
            await other_cloud.close()

    assert client.portal.call(lookup_on_another_relay) == {"state": "unknown"}


def test_deleting_accepted_chat_does_not_recreate_and_execute_it(
    persistent_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, service, llm, relay = persistent_server
    entered, release = threading.Event(), threading.Event()
    original = LiveTurn.event

    async def hold_acceptance(self: LiveTurn, body: dict[str, Any]) -> None:
        await original(self, body)
        if body.get("stage") == "accepted":
            entered.set()
            await asyncio.to_thread(release.wait, 5)

    monkeypatch.setattr(LiveTurn, "event", hold_acceptance)
    llm.script.append(LLMResponse(content="must never execute"))
    relay.call_runtime("task", turn_args(), "delete")
    assert entered.wait(3)
    thread_id = next(t.id for t in service.threads.values() if t.remote_from)
    try:
        assert client.delete(f"/api/threads/{thread_id}").status_code == 200
    finally:
        release.set()
    assert relay.next_frame("result")["body"]["state"] == "cancelled"
    assert thread_id not in service.threads
    assert not llm.calls


def test_failed_session_save_cannot_silently_restore_old_context(
    persistent_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nanomuse.agent.core import MuseAgent

    client, service, llm, relay = persistent_server
    args = turn_args()
    llm.script.append(LLMResponse(content="old answer"))
    relay.call_runtime("task", args, "first")
    assert relay.next_frame("result")["body"]["state"] == "completed"
    thread = next(t for t in service.threads.values() if t.remote_from)
    monkeypatch.setattr(MuseAgent, "_save_session", lambda _self: None)
    llm.script.append(LLMResponse(content="new answer"))
    args.update(turn_id=str(uuid.uuid4()), new_conversation=False, text="second task")
    relay.call_runtime("task", args, "second")
    result = relay.next_frame("result")["body"]
    assert result == {"state": "failed", "error": "storage"}
    # Reload the persisted history, as a restarted server would. It still contains
    # the first turn, so the previous nonempty-history check silently accepted it.
    thread.agent.load_session(thread.agent.session_file)
    service.hub.turns.instance = uuid.uuid4().hex
    args.update(turn_id=str(uuid.uuid4()), text="follow up")
    relay.call_runtime("task", args, "third")
    response = relay.next_frame("result")
    assert response["ok"] is False and response["error"] == "context_lost"
    assert len(llm.calls) == 2


@pytest.fixture()
def accepted_barrier(monkeypatch: pytest.MonkeyPatch):
    entered, release = threading.Event(), threading.Event()
    original = LiveTurn.event

    async def hold(self: LiveTurn, body: dict[str, Any]) -> None:
        await original(self, body)
        if body.get("stage") == "accepted":
            entered.set()
            await asyncio.to_thread(release.wait, 8)

    monkeypatch.setattr(LiveTurn, "event", hold)
    yield entered, release
    release.set()


def test_pending_chat_cannot_be_cleared_and_local_stop_prevents_execution(
    persistent_server, accepted_barrier
) -> None:
    client, service, llm, wire = persistent_server
    entered, release = accepted_barrier
    args = turn_args()
    wire.call_runtime("task", args, "pending")
    assert entered.wait(3)
    thread = next(t for t in service.threads.values() if t.remote_from)
    assert client.post(f"/api/threads/{thread.id}/clear").status_code == 409
    assert client.post(f"/api/threads/{thread.id}/stop").json() == {"ok": True}
    release.set()
    assert wire.next_frame("result")["body"] == {"state": "cancelled"}
    wire.call_runtime("task.status", args)
    assert wire.next_frame("result")["body"] == {"state": "cancelled"}
    assert not llm.calls


def test_disconnect_recovers_one_accepted_execution(persistent_server, accepted_barrier) -> None:
    client, service, llm, wire = persistent_server
    entered, release = accepted_barrier
    args = turn_args()
    llm.script.append(LLMResponse(content="one execution"))
    wire.call_runtime("task", args, "original")
    assert entered.wait(3)
    connections = wire.connections
    asyncio.run_coroutine_threadsafe(wire.ws.close(), wire.loop).result(3)
    wait_for(lambda: wire.connections > connections)
    wait_for(lambda: client.get("/api/hub").json()["state"] == "connected")
    wire.call_runtime("task.status", args, "recover")
    assert wire.next_frame("result")["body"]["state"] == "accepted"
    wire.call_runtime("task", args, "duplicate")
    assert wire.next_frame("result")["body"]["state"] == "accepted"
    release.set()
    wait_for(lambda: not service.hub.turns.live)
    wire.call_runtime("task.status", args, "finished")
    assert wire.next_frame("result")["body"] == {"state": "completed", "text": "one execution"}
    assert len(llm.calls) == 1


def test_restored_history_and_local_followup_remain_available(persistent_server) -> None:
    client, service, llm, wire = persistent_server
    args = turn_args()
    llm.script.append(LLMResponse(content="remote answer"))
    wire.call_runtime("task", args)
    assert wire.next_frame("result")["body"]["state"] == "completed"
    thread = next(t for t in service.threads.values() if t.remote_from)
    llm.script.append(LLMResponse(content="local answer"))
    assert (
        client.post(f"/api/threads/{thread.id}/send", json={"text": "local note"}).status_code
        == 200
    )
    wait_for(lambda: thread.worker.done())

    def reload() -> None:
        service._load_threads()
        service.hub.turns.instance = uuid.uuid4().hex

    client.portal.call(reload)
    llm.script.append(LLMResponse(content="followup answer"))
    args.update(turn_id=str(uuid.uuid4()), new_conversation=False, text="remote followup")
    wire.call_runtime("task", args)
    assert wire.next_frame("result")["body"]["text"] == "followup answer"
    texts = [m.content for m in llm.calls[-1]["messages"]]
    assert "remote answer" in texts and "local note" in texts and "local answer" in texts
    assert client.post(f"/api/threads/{thread.id}/clear").status_code == 200
    llm.script.append(LLMResponse(content="new local context"))
    client.post(f"/api/threads/{thread.id}/send", json={"text": "fresh local question"})
    wait_for(lambda: service.threads[thread.id].worker.done())
    args.update(turn_id=str(uuid.uuid4()))
    wire.call_runtime("task", args)
    assert wire.next_frame("result")["error"] == "context_lost"


def test_unknown_and_interrupted_turns_do_not_run_again(persistent_server) -> None:
    from contextlib import closing

    _client, service, llm, wire = persistent_server
    args = turn_args()
    wire.call_runtime("task.status", args)
    assert wire.next_frame("result")["body"] == {"state": "unknown"}
    llm.script.append(LLMResponse(content="finished"))
    wire.call_runtime("task", args)
    assert wire.next_frame("result")["body"]["state"] == "completed"
    with closing(service.hub.turns._db()) as db, db:
        # A lost process may already have caused effects, even if its last history
        # checkpoint is intact. A different turn must not reuse that live binding.
        db.execute("UPDATE received_turns SET state='accepted', instance='lost-process'")
        db.execute("UPDATE received_conversations SET active=?", (args["turn_id"],))
    wire.call_runtime("task", args)
    assert wire.next_frame("result")["body"] == {"state": "interrupted"}
    wire.call_runtime("task", {**args, "turn_id": str(uuid.uuid4()), "new_conversation": False})
    assert wire.next_frame("result")["error"] == "context_lost"
    assert len(llm.calls) == 1


def test_persistent_approval_snapshot_still_requires_the_original_device(persistent_server) -> None:
    _client, service, llm, wire = persistent_server
    args = turn_args()
    llm.script.extend(
        [
            LLMResponse(tool_calls=[tc("shell", command="echo careful")]),
            LLMResponse(content="did not run it"),
        ]
    )
    wire.call_runtime("task", args, "task")
    frame = wire.next_frame("event")
    while frame["body"].get("stage") != "approval":
        frame = wire.next_frame("event")
    card = frame["body"]
    wire.call_runtime("task.status", args, "recover")
    snapshot = wire.next_frame("result")["body"]["events"]
    assert any(e.get("approval_id") == card["approval_id"] for e in snapshot)
    approve = {"approval_id": card["approval_id"], "allow": True}
    wire.send(
        {
            "type": "call",
            "id": "other",
            "from": {**PHONE, "id": "other-phone"},
            "action": "approve",
            "args": approve,
        }
    )
    assert wire.next_frame("result")["body"]["ok"] is False
    wire.call_runtime("approve", {**approve, "allow": False}, "deny")
    results = {r["id"]: r for r in (wire.next_frame("result"), wire.next_frame("result"))}
    assert results["deny"]["body"]["ok"] is True
    assert results["task"]["body"]["state"] == "completed"
    thread = next(t for t in service.threads.values() if t.remote_from)
    tool_cards = [e for e in thread.timeline.events if e.get("type") == "tool"]
    assert tool_cards and all(e["status"] == "blocked" for e in tool_cards)


@pytest.mark.parametrize("action", ["task", "coding.send"])
def test_relay_cancellation_survives_a_simultaneous_bus_message(
    persistent_server, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    client, service, _llm, _wire = persistent_server

    async def exercise() -> None:
        class SignOutQueue(asyncio.Queue[dict[str, Any]]):
            async def get(self) -> dict[str, Any]:
                msg = await super().get()
                # Schedule sign-out cancellation on the same tick as the read completes.
                asyncio.get_running_loop().call_soon(forward.cancel)
                return msg

        async def send(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {"id": "coding-run", "status": "running"}

        call = IncomingCall("running", PHONE, action, turn_args(), service.hub.client)
        queue = SignOutQueue()
        if action == "coding.send":
            monkeypatch.setattr(service.coding, "send", send)
            monkeypatch.setattr(service.bus, "subscribe", lambda: queue)
            forward = asyncio.create_task(service.hub._coding_call(call))
        else:
            thread = service.create_thread("Remote task")
            forward = asyncio.create_task(service.hub._relay_run(thread, call, queue))
        try:
            queue.put_nowait({"kind": "status"})
            done, _ = await asyncio.wait({forward}, timeout=1)
            assert forward in done and forward.cancelled()
        finally:
            if not forward.done():
                forward.cancel()
                await asyncio.wait({forward}, timeout=1)

    client.portal.call(exercise)


@pytest.mark.parametrize("cause", ["stop", "timeout", "signout"])
def test_worker_is_settled_before_ownership_is_released(
    persistent_server, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    client, service, llm, wire = persistent_server
    entered, cancelled = threading.Event(), threading.Event()

    async def wait_for_cancel(*_args: Any, **_kwargs: Any) -> LLMResponse:
        entered.set()
        try:
            # Bound the worker even if sign-out gets stuck waiting for its event relay.
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        raise AssertionError("worker was not cancelled")

    monkeypatch.setattr(llm, "ask", wait_for_cancel)
    if cause == "timeout":
        monkeypatch.setattr("nanomuse.hub.service.TASK_TIMEOUT_S", 0.1)
    args = turn_args()
    wire.call_runtime("task", args, "running")
    # Wait for durable acceptance separately from the worker starting on a slow runner.
    accepted = wire.next_frame("event")
    assert accepted["id"] == "running" and accepted["body"]["stage"] == "accepted"
    assert accepted["body"]["turn_id"] == args["turn_id"]
    assert entered.wait(3)
    thread = next(t for t in service.threads.values() if t.remote_from)
    if cause == "stop":
        wire.call_runtime("stop", args, "stop")
        results = {r["id"]: r for r in (wire.next_frame("result"), wire.next_frame("result"))}
        assert results["stop"]["body"] == {"stopped": True}
        assert results["running"]["body"] == {"state": "cancelled"}
    elif cause == "signout":
        assert client.post("/api/cloud/sign-out").status_code == 200
    else:
        assert wire.next_frame("result")["body"] == {"state": "failed", "error": "timeout"}
    assert cancelled.wait(3)
    wait_for(lambda: not service.hub.turns.live)
    assert thread.worker.done() and not thread.busy


@pytest.mark.parametrize("source", ["remote", "local"])
def test_double_storage_failure_never_restores_old_context(
    persistent_server, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    import sqlite3

    from nanomuse.agent.core import MuseAgent

    client, service, llm, wire = persistent_server
    args = turn_args()
    llm.script.append(LLMResponse(content="old answer"))
    wire.call_runtime("task", args)
    assert wire.next_frame("result")["body"]["state"] == "completed"
    thread = next(t for t in service.threads.values() if t.remote_from)
    endpoint = service.hub.turns
    original_settled, original_db = endpoint.worker_settled, endpoint._db

    def unavailable_db():
        raise sqlite3.OperationalError("simulated temporary disk error")

    def fail_checkpoint(thread):
        monkeypatch.setattr(endpoint, "_db", unavailable_db)
        try:
            original_settled(thread)
        finally:
            monkeypatch.setattr(endpoint, "_db", original_db)

    with monkeypatch.context() as context:
        context.setattr(MuseAgent, "_save_session", lambda _self: None)
        context.setattr(endpoint, "worker_settled", fail_checkpoint)
        llm.script.append(LLMResponse(content="lost new answer"))
        if source == "remote":
            args.update(turn_id=str(uuid.uuid4()), new_conversation=False, text="second task")
            wire.call_runtime("task", args)
            assert wire.next_frame("result")["body"] == {"state": "failed", "error": "storage"}
        else:
            client.post(f"/api/threads/{thread.id}/send", json={"text": "local followup"})
            wait_for(lambda: thread.worker.done())
    client.portal.call(service._load_threads)
    endpoint.instance = uuid.uuid4().hex
    args.update(turn_id=str(uuid.uuid4()), new_conversation=False, text="follow up")
    wire.call_runtime("task", args)
    response = wire.next_frame("result")
    assert response["ok"] is False and response["error"] == "context_lost"
    assert len(llm.calls) == 2


def test_stop_after_worker_creation_before_first_tick(
    persistent_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    _client, service, llm, wire = persistent_server
    stopped: list[bool] = []
    original_send = service.send

    def send_with_queued_stop(thread_id: str, *args: Any, **kwargs: Any):
        asyncio.get_running_loop().call_soon(lambda: stopped.append(service.stop_thread(thread_id)))
        return original_send(thread_id, *args, **kwargs)

    monkeypatch.setattr(service, "send", send_with_queued_stop)
    llm.script.append(LLMResponse(content="must not run after stop"))
    wire.call_runtime("task", turn_args())
    assert wire.next_frame("result", timeout=3)["body"] == {"state": "cancelled"}
    assert stopped == [True] and not llm.calls


def test_unrelated_local_chat_does_not_require_turn_storage(
    persistent_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    client, service, llm, _wire = persistent_server

    def unavailable_db():
        raise sqlite3.OperationalError("simulated unavailable turn database")

    monkeypatch.setattr(service.hub.turns, "_db", unavailable_db)
    thread = client.portal.call(service.create_thread, "Local")
    llm.script.append(LLMResponse(content="ordinary local reply"))
    assert client.post(f"/api/threads/{thread.id}/send", json={"text": "hello"}).status_code == 200
    wait_for(lambda: thread.worker.done())
    assert any(e.get("text") == "ordinary local reply" for e in thread.timeline.events)
    assert client.post(f"/api/threads/{thread.id}/clear").status_code == 200
    assert client.delete(f"/api/threads/{thread.id}").status_code == 200


def test_turn_database_lock_rejects_before_execution(persistent_server) -> None:
    from contextlib import closing

    _client, service, llm, wire = persistent_server
    with closing(service.hub.turns._db()) as db:
        db.execute("BEGIN IMMEDIATE")
        wire.call_runtime("task", turn_args())
        result = wire.next_frame("result", timeout=2)
        assert result["ok"] is False and result["error"] == "busy"
    assert not llm.calls


@pytest.mark.parametrize("action", ["clear", "delete"])
def test_removing_chat_content_clears_cached_reply_but_never_replays(
    persistent_server, action: str
) -> None:
    from contextlib import closing

    client, service, llm, wire = persistent_server
    args = turn_args()
    llm.script.append(LLMResponse(content="reply to remove"))
    wire.call_runtime("task", args)
    assert wire.next_frame("result")["body"]["state"] == "completed"
    thread = next(t for t in service.threads.values() if t.remote_from)
    if action == "delete":
        assert client.delete(f"/api/threads/{thread.id}").status_code == 200
    else:
        assert client.post(f"/api/threads/{thread.id}/clear").status_code == 200
    for operation in ("task.status", "task"):
        wire.call_runtime(operation, args)
        assert wire.next_frame("result")["body"] == {"state": "failed", "error": "context_lost"}
    with closing(service.hub.turns._db()) as db:
        assert "reply to remove" not in str(
            db.execute("SELECT value FROM received_turns").fetchall()
        )
    assert len(llm.calls) == 1


def test_stop_before_followup_starts_keeps_previous_context(
    persistent_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    _client, service, llm, wire = persistent_server
    args = turn_args()
    llm.script.append(LLMResponse(content="retained answer"))
    wire.call_runtime("task", args)
    assert wire.next_frame("result")["body"]["state"] == "completed"
    original_send = service.send

    def send_with_queued_stop(thread_id: str, *args: Any, **kwargs: Any):
        asyncio.get_running_loop().call_soon(service.stop_thread, thread_id)
        return original_send(thread_id, *args, **kwargs)

    with monkeypatch.context() as context:
        context.setattr(service, "send", send_with_queued_stop)
        args.update(turn_id=str(uuid.uuid4()), new_conversation=False, text="cancel this input")
        wire.call_runtime("task", args)
        assert wire.next_frame("result", timeout=3)["body"] == {"state": "cancelled"}
    llm.script.append(LLMResponse(content="continued answer"))
    args.update(turn_id=str(uuid.uuid4()), text="continue previous context")
    wire.call_runtime("task", args)
    assert wire.next_frame("result")["body"] == {"state": "completed", "text": "continued answer"}
    texts = [message.content for message in llm.calls[-1]["messages"]]
    assert "retained answer" in texts and "cancel this input" not in texts
    assert len(llm.calls) == 2


@pytest.mark.parametrize("phase", ["accepted", "running"])
def test_other_endpoint_invalidation_cannot_be_overwritten_by_late_result(
    persistent_server, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    from nanomuse.hub.turns import TurnEndpoint

    client, service, llm, wire = persistent_server
    entered, release = threading.Event(), threading.Event()
    original_event, original_ask = LiveTurn.event, llm.ask

    async def pause_event(self: LiveTurn, body: dict[str, Any]) -> None:
        await original_event(self, body)
        if body.get("stage") == "accepted":
            entered.set()
            await asyncio.to_thread(release.wait, 5)

    async def pause_ask(*args: Any, **kwargs: Any) -> LLMResponse:
        entered.set()
        await asyncio.to_thread(release.wait, 5)
        return await original_ask(*args, **kwargs)

    if phase == "accepted":
        monkeypatch.setattr(LiveTurn, "event", pause_event)
    else:
        monkeypatch.setattr(llm, "ask", pause_ask)
    args = turn_args()
    llm.script.append(LLMResponse(content="must not restore this reply"))
    wire.call_runtime("task", args)
    try:
        assert entered.wait(3)
        thread = next(t for t in service.threads.values() if t.remote_from)
        other = TurnEndpoint(service.hub)
        client.portal.call(other.invalidate_thread, thread.id)
    finally:
        release.set()
    assert wire.next_frame("result")["body"] == {"state": "failed", "error": "context_lost"}
    wire.call_runtime("task.status", args)
    assert wire.next_frame("result")["body"] == {"state": "failed", "error": "context_lost"}
    if phase == "accepted":
        assert not llm.calls
