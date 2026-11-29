"""Durable receiver for the phone apps' task/turn protocol (docs/hub.md)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from nanomuse.cloud import CloudClient, CloudError
from nanomuse.hub.client import HubClient, HubError, IncomingCall
from nanomuse.llm.factory import llm_ready

if TYPE_CHECKING:
    from nanomuse.hub.service import HubService
    from nanomuse.server.service import Thread

TurnKey = tuple[str, str, str, str]


@dataclass
class LiveTurn:
    thread: Thread
    call: IncomingCall
    worker: asyncio.Task[None] | None = None
    cancelled: bool = False
    answer: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)
    approvals: dict[str, tuple[float, dict[str, Any]]] = field(default_factory=dict)

    @property
    def sender_id(self) -> str:
        return self.call.sender_id

    async def event(self, body: dict[str, Any]) -> None:
        stage = body.get("stage")
        aid = body.get("approval_id")
        if stage == "approval" and isinstance(aid, str):
            self.approvals[aid] = (time.monotonic() + body["timeout"], body)
        elif stage == "approval_result" and isinstance(aid, str):
            self.approvals.pop(aid, None)
        elif stage not in ("accepted", "image", "file"):
            self.events.append(body)
            del self.events[:-32]
        with contextlib.suppress(HubError, OSError):
            await self.call.event(body)

    def snapshot(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        return self.events + [
            {**body, "timeout": max(1, int(deadline - now))}
            for deadline, body in self.approvals.values()
            if deadline > now
        ]


class TurnEndpoint:
    def __init__(self, hub: HubService):
        self.hub = hub
        self.live: dict[TurnKey, LiveTurn] = {}
        self.instance = uuid.uuid4().hex
        self.identity: tuple[HubClient, int, str] | None = None
        self.dispatching: LiveTurn | None = None

    def owns_input(self, thread_id: str) -> bool:
        """A second local message could be folded into the remote agent's active input."""
        return any(
            live.thread.id == thread_id and live is not self.dispatching
            for live in self.live.values()
        )

    def worker_finished(self, thread: Thread, final: str) -> None:
        for live in self.live.values():
            if live.thread is thread and live.worker is asyncio.current_task():
                live.answer = final
                return

    def stop_worker(self, live: LiveTurn) -> bool:
        if live.worker is None:
            return True  # accepted, still sending the acceptance frame
        if live.worker is not live.thread.worker or live.worker.done():
            return False
        return self.hub.svc.stop_thread(live.thread.id)

    async def handle(self, call: IncomingCall) -> None:
        try:
            result = await self._handle(call)
        except HubError as exc:
            await call.fail(exc.code, exc.message)
        else:
            await call.result(result)

    async def _account(self, call: IncomingCall) -> str:
        hub, client = self.hub, call._client
        epoch = hub.account_epoch
        if client is not hub.client or not call.sender_id or client.api_key != hub._key():
            raise HubError("not_ready", "The device session is no longer current")
        if self.identity is not None and self.identity[:2] == (client, epoch):
            return self.identity[2]
        # Authenticate the socket's own credential. The last account shown in the
        # local profile can belong to the previous occupant of this data directory.
        probe = CloudClient(hub.cloud.base_url, client.api_key)
        try:
            data = await probe.me()
        except CloudError:
            raise HubError("not_ready", "Could not confirm the device account") from None
        finally:
            await probe.close()
        account = (data.get("account") or {}).get("id")
        if (
            not isinstance(account, str)
            or not account
            or hub.account_epoch != epoch
            or hub.client is not client
            or hub._key() != client.api_key
        ):
            raise HubError("not_ready", "The account changed")
        self.identity = (client, epoch, account)
        return account

    async def _handle(self, call: IncomingCall) -> dict[str, Any]:
        hub, svc = self.hub, self.hub.svc
        account = await self._account(call)
        if not hub.settings.hub.remote_control:
            raise HubError("not_allowed", "This computer's remote control is off")
        try:
            conversation, turn = (
                str(uuid.UUID(call.args[name])) for name in ("conversation", "turn_id")
            )
        except (ValueError, AttributeError, KeyError, TypeError):
            raise HubError("usage", "conversation and turn_id must be UUIDs") from None
        key = (account, call.sender_id, conversation, turn)
        current = self.live.get(key)
        if call.action == "stop":
            stopped = False
            if current is not None:
                stopped = current.cancelled or self.stop_worker(current)
                current.cancelled |= stopped
            return {"stopped": stopped}

        with contextlib.closing(self._db()) as db, db:
            row = db.execute(
                "SELECT state, value, instance FROM turns WHERE account=? AND sender=? AND chat=? AND turn=?",
                key,
            ).fetchone()
            if row:
                state, value, instance = row
                if state == "accepted":
                    if instance != self.instance or current is None:
                        return {"state": "interrupted"}
                    return {"state": state, "events": current.snapshot()}
                return {"state": state, **json.loads(value)}
            if call.action == "task.status":
                return {"state": "unknown"}
            text = call.args.get("text")
            if not isinstance(text, str) or not text.strip():
                raise HubError("usage", "text is required")
            if not llm_ready(hub.settings.llm, svc.app.vault, svc.data_dir):
                raise HubError("no_model", "Set a model on this device first")
            if any(k[:3] == key[:3] for k in self.live):
                raise HubError("busy", "This conversation has an active turn")
            bound = db.execute(
                "SELECT thread FROM turns WHERE account=? AND sender=? AND chat=? LIMIT 1", key[:3]
            ).fetchone()
            if bound:
                thread = svc.threads.get(bound[0])
                if (
                    not thread
                    or not thread.agent.messages
                    or (thread.remote_from or {}).get("account") != account
                ):
                    raise HubError("context_lost", "The original conversation is no longer here")
            elif call.args.get("new_conversation") is True:
                thread = hub._incoming_thread(call, conversation, account)
            else:
                raise HubError("context_lost", "Start a new conversation")
            if thread.busy or thread.device or not thread.inbox.empty():
                raise HubError("busy", "The original conversation is busy")
            db.execute(
                "INSERT INTO turns VALUES (?,?,?,?,?,?,?,?)",
                (*key, thread.id, self.instance, "accepted", "{}"),
            )
        live = LiveTurn(thread, call)
        self.live[key] = live
        task = asyncio.create_task(self._execute(key, live, text))
        hub._tasks.add(task)
        task.add_done_callback(hub._tasks.discard)
        return await asyncio.shield(task)

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.hub.svc.data_dir / "hub-turns.sqlite")
        db.execute("""CREATE TABLE IF NOT EXISTS turns (
            account TEXT, sender TEXT, chat TEXT, turn TEXT, thread TEXT, instance TEXT,
            state TEXT, value TEXT, PRIMARY KEY (account,sender,chat,turn))""")
        return db

    async def _execute(self, key: TurnKey, live: LiveTurn, text: str) -> dict[str, Any]:
        from nanomuse.hub.service import TASK_TIMEOUT_S, _RunStopped

        hub, svc = self.hub, self.hub.svc
        queue = svc.bus.subscribe()
        result = {"state": "interrupted"}
        try:
            await live.event({"stage": "accepted", "turn_id": key[-1]})
            if live.cancelled:
                result = {"state": "cancelled"}
            elif not hub.settings.hub.remote_control:
                result = {"state": "failed", "error": "not_allowed"}
            else:
                self.dispatching = live
                try:
                    svc.send(
                        live.thread.id,
                        text,
                        source="device",
                        label=live.call.sender_name,
                        language=str(live.call.args.get("language") or "")[:20],
                    )
                    live.worker = live.thread.worker
                finally:
                    self.dispatching = None
                if live.worker is None:
                    raise HubError("not_ready", "The task did not start")
                await asyncio.wait_for(hub._relay_run(live.thread, live, queue), TASK_TIMEOUT_S)
                result = (
                    {"state": "completed", "text": live.answer}
                    if live.answer
                    else {"state": "failed", "error": "empty_reply"}
                )
        except _RunStopped:
            result = {"state": "cancelled"}
        except TimeoutError:
            self.stop_worker(live)
            result = {"state": "failed", "error": "timeout"}
        except asyncio.CancelledError:
            self.stop_worker(live)
            raise
        except HubError as exc:
            result = {"state": "failed", "error": exc.code}
        except Exception:
            result = {"state": "failed", "error": "failed"}
        finally:
            if live.cancelled:
                result = {"state": "cancelled"}
            svc.bus.unsubscribe(queue)
            self.live.pop(key, None)
            for aid in live.approvals:
                hub._relayed_approvals.pop(aid, None)
            with contextlib.closing(self._db()) as db, db:
                db.execute(
                    "UPDATE turns SET state=?,value=? WHERE account=? AND sender=? AND chat=? AND turn=?",
                    (
                        result["state"],
                        json.dumps({k: v for k, v in result.items() if k != "state"}),
                        *key,
                    ),
                )
        return result
