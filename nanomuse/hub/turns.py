"""Durable receiver for the phone apps' task/turn protocol (docs/hub.md)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from nanomuse.cloud import CloudClient, CloudError
from nanomuse.hub.client import HubClient, HubError, IncomingCall
from nanomuse.llm.factory import llm_ready
from nanomuse.logger import logger

if TYPE_CHECKING:
    from nanomuse.hub.service import HubService
    from nanomuse.server.service import Thread

TurnKey = tuple[str, str, str, str, str]


@dataclass
class LiveTurn:
    thread: Thread
    call: IncomingCall
    worker: asyncio.Task[None] | None = None
    cancelled: bool = False
    answer: str = ""
    saved: bool = False
    started: bool = False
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
        except sqlite3.OperationalError as exc:
            code = "busy" if "locked" in str(exc).lower() else "storage"
            await call.fail(code, "Could not access the device conversation record")
        except (sqlite3.Error, OSError):
            await call.fail("storage", "Could not save the device conversation record")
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

    @staticmethod
    def _digest(value: dict[str, Any]) -> str:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @classmethod
    def _context(cls, thread: Thread) -> str:
        return cls._digest(
            {
                "turns": thread.agent.turns,
                "messages": [message.model_dump(mode="json") for message in thread.agent.messages],
            }
        )

    @classmethod
    def _saved_context(cls, thread: Thread) -> str | None:
        try:
            path = thread.agent.session_file
            if path is None:
                return None
            data = json.loads(path.read_text("utf-8"))
            return cls._digest({"turns": data["turns"], "messages": data["messages"]})
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def worker_started(self, thread: Thread) -> None:
        if not (thread.remote_from or {}).get("relay"):
            return
        for live in self.live.values():
            if live.thread is thread and live.worker is asyncio.current_task():
                live.started = True
        # A local follow-up also changes this remote context. Clear the old
        # checkpoint before running, so a crash or double storage failure cannot
        # make an old, intact session file look like the latest conversation.
        with contextlib.closing(self._db()) as db, db:
            changed = db.execute(
                "UPDATE received_conversations SET checkpoint=NULL WHERE thread=? AND usable=1",
                (thread.id,),
            ).rowcount
            if not changed:
                raise HubError("context_lost", "The original conversation was cleared or deleted")

    def worker_settled(self, thread: Thread) -> None:
        """Bind recovery to the history actually saved, including local follow-ups.

        Session writes can fail without raising. Persist the expected checkpoint so
        a restart cannot resume from an older, still nonempty session file.
        """
        if not (thread.remote_from or {}).get("relay"):
            return
        active = next((live for live in self.live.values() if live.thread is thread), None)
        try:
            with contextlib.closing(self._db()) as db, db:
                bound = db.execute(
                    "SELECT 1 FROM received_conversations WHERE thread=? AND usable=1",
                    (thread.id,),
                ).fetchone()
                if bound is None:
                    return
                checkpoint = self._context(thread)
                db.execute(
                    "UPDATE received_conversations SET checkpoint=? WHERE thread=? AND usable=1",
                    (checkpoint, thread.id),
                )
            if active is not None:
                active.saved = self._saved_context(thread) == checkpoint
        except (sqlite3.Error, OSError):
            logger.warning("Could not save device conversation checkpoint")

    def stop_pending(self, thread_id: str) -> bool:
        stopped = False
        for live in self.live.values():
            scheduled = (
                live.worker is not None
                and live.worker is live.thread.worker
                and not live.worker.done()
                and not live.thread.busy
            )
            if live.thread.id == thread_id and (live.worker is None or scheduled):
                live.cancelled = True
                if scheduled and live.worker is not None:
                    while not live.thread.inbox.empty():
                        live.thread.inbox.get_nowait()
                    live.worker.cancel()
                stopped = True
        return stopped

    def invalidate_thread(self, thread_id: str) -> None:
        thread = self.hub.svc.threads.get(thread_id)
        if thread is None or not (thread.remote_from or {}).get("relay"):
            return
        for live in self.live.values():
            if live.thread.id == thread_id:
                live.cancelled = True
        with contextlib.closing(self._db()) as db, db:
            db.execute("UPDATE received_conversations SET usable=0 WHERE thread=?", (thread_id,))
            db.execute(
                "UPDATE received_turns SET state='failed', value=? "
                "WHERE (relay,account,sender,chat) IN "
                "(SELECT relay,account,sender,chat FROM received_conversations WHERE thread=?)",
                (json.dumps({"error": "context_lost"}), thread_id),
            )

    async def _handle(self, call: IncomingCall) -> dict[str, Any]:
        hub, svc = self.hub, self.hub.svc
        account = await self._account(call)
        relay = hub.cloud.base_url.rstrip("/")
        if not hub.settings.hub.remote_control:
            raise HubError("not_allowed", "This computer's remote control is off")
        try:
            conversation, turn = (
                str(uuid.UUID(call.args[name])) for name in ("conversation", "turn_id")
            )
        except (ValueError, AttributeError, KeyError, TypeError):
            raise HubError("usage", "conversation and turn_id must be UUIDs") from None
        key = (relay, account, call.sender_id, conversation, turn)
        current = self.live.get(key)
        if call.action == "stop":
            stopped = False
            if current is not None:
                stopped = current.cancelled or self.stop_worker(current)
                current.cancelled |= stopped
            return {"stopped": stopped}
        text = call.args.get("text")
        request = ""
        if call.action == "task":
            if not isinstance(text, str) or not text.strip():
                raise HubError("usage", "text is required")
            request = self._digest(
                {
                    "text": text,
                    "language": str(call.args.get("language") or "")[:20],
                    "new_conversation": call.args.get("new_conversation") is True,
                }
            )

        with contextlib.closing(self._db()) as db, db:
            # Reserve the conversation before another process sharing this profile
            # can accept a different turn in it. No await occurs inside this transaction.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT state, value, instance, request FROM received_turns "
                "WHERE relay=? AND account=? AND sender=? AND chat=? AND turn=?",
                key,
            ).fetchone()
            if row:
                state, value, instance, original = row
                if call.action == "task" and request != original:
                    raise HubError("conflict", "This turn ID belongs to a different request")
                if state == "accepted":
                    if instance != self.instance or current is None:
                        return {"state": "interrupted"}
                    return {"state": state, "events": current.snapshot()}
                return {"state": state, **json.loads(value)}
            if call.action == "task.status":
                return {"state": "unknown"}
            if not llm_ready(hub.settings.llm, svc.app.vault, svc.data_dir):
                raise HubError("no_model", "Set a model on this device first")
            if any(k[:4] == key[:4] for k in self.live):
                raise HubError("busy", "This conversation has an active turn")
            bound = db.execute(
                "SELECT thread, checkpoint, usable, active FROM received_conversations "
                "WHERE relay=? AND account=? AND sender=? AND chat=?",
                key[:4],
            ).fetchone()
            if bound:
                tid, checkpoint, usable, pending = bound
                thread = svc.threads.get(tid)
                if thread and (thread.busy or thread.device or not thread.inbox.empty()):
                    raise HubError("busy", "The original conversation is busy")
                if (
                    not thread
                    or not usable
                    or pending
                    or not checkpoint
                    or not thread.agent.messages
                    or (thread.remote_from or {}).get("account") != account
                    or (thread.remote_from or {}).get("relay") != relay
                    or self._context(thread) != checkpoint
                    or self._saved_context(thread) != checkpoint
                ):
                    raise HubError("context_lost", "The original conversation is no longer here")
            elif call.args.get("new_conversation") is True:
                thread = hub._incoming_thread(call, conversation, account, relay)
                db.execute(
                    "INSERT INTO received_conversations VALUES (?,?,?,?,?,?,?,?)",
                    (*key[:4], thread.id, None, 1, None),
                )
            else:
                raise HubError("context_lost", "Start a new conversation")
            if thread.busy or thread.device or not thread.inbox.empty():
                raise HubError("busy", "The original conversation is busy")
            db.execute(
                "INSERT INTO received_turns VALUES (?,?,?,?,?,?,?,?,?)",
                (*key, self.instance, "accepted", "{}", request),
            )
            db.execute(
                "UPDATE received_conversations SET active=? "
                "WHERE relay=? AND account=? AND sender=? AND chat=?",
                (turn, *key[:4]),
            )
        assert isinstance(text, str)
        live = LiveTurn(thread, call)
        self.live[key] = live
        task = asyncio.create_task(self._execute(key, live, text))
        hub._tasks.add(task)
        task.add_done_callback(hub._tasks.discard)
        return await asyncio.shield(task)

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.hub.svc.data_dir / "hub-turns.sqlite", timeout=0.1)
        # The original experimental `turns` table did not record the relay identity.
        # Leave it intact, but never recover unscoped results into an authenticated account.
        db.execute("""CREATE TABLE IF NOT EXISTS received_turns (
            relay TEXT, account TEXT, sender TEXT, chat TEXT, turn TEXT, instance TEXT,
            state TEXT, value TEXT, request TEXT,
            PRIMARY KEY (relay,account,sender,chat,turn))""")
        db.execute("""CREATE TABLE IF NOT EXISTS received_conversations (
            relay TEXT, account TEXT, sender TEXT, chat TEXT, thread TEXT,
            checkpoint TEXT, usable INTEGER, active TEXT,
            PRIMARY KEY (relay,account,sender,chat))""")
        return db

    async def _execute(self, key: TurnKey, live: LiveTurn, text: str) -> dict[str, Any]:
        from nanomuse.hub.service import TASK_TIMEOUT_S, _RunStopped

        hub, svc = self.hub, self.hub.svc
        queue = svc.bus.subscribe()
        result = {"state": "interrupted"}
        deadline = time.monotonic() + TASK_TIMEOUT_S
        try:
            async with asyncio.timeout(TASK_TIMEOUT_S):
                await live.event({"stage": "accepted", "turn_id": key[-1]})
            if live.cancelled or svc.threads.get(live.thread.id) is not live.thread:
                result = {"state": "cancelled"}
            elif live.call._client is not hub.client or hub.cloud.base_url.rstrip("/") != key[0]:
                result = {"state": "failed", "error": "not_ready"}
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
                forward = asyncio.create_task(hub._relay_run(live.thread, live, queue))
                try:
                    async with asyncio.timeout(max(0, deadline - time.monotonic())):
                        await asyncio.wait(
                            (forward, live.worker), return_when=asyncio.FIRST_COMPLETED
                        )
                        # A worker cancelled before its first tick emits no busy/idle
                        # events. Do not leave the caller waiting for the full timeout.
                        if live.worker.cancelled():
                            raise _RunStopped
                        await forward
                finally:
                    if not forward.done():
                        forward.cancel()
                    await asyncio.gather(forward, return_exceptions=True)
                result = (
                    {"state": "completed", "text": live.answer}
                    if live.answer and live.saved
                    else {
                        "state": "failed",
                        "error": "storage" if not live.saved else "empty_reply",
                    }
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
            if live.worker is not None and not live.worker.done():
                self.stop_worker(live)
                await asyncio.gather(live.worker, return_exceptions=True)
            if live.cancelled:
                result = {"state": "cancelled"}
            svc.bus.unsubscribe(queue)
            self.live.pop(key, None)
            for aid in live.approvals:
                hub._relayed_approvals.pop(aid, None)
            with contextlib.closing(self._db()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                bound = db.execute(
                    "SELECT usable FROM received_conversations "
                    "WHERE relay=? AND account=? AND sender=? AND chat=?",
                    key[:4],
                ).fetchone()
                if not bound or not bound[0]:
                    # Another process can clear the same profile while this worker
                    # finishes. Never restore reply text over its deletion tombstone.
                    result = (
                        {"state": "cancelled"}
                        if live.cancelled
                        else {"state": "failed", "error": "context_lost"}
                    )
                db.execute(
                    "UPDATE received_turns SET state=?,value=? "
                    "WHERE relay=? AND account=? AND sender=? AND chat=? AND turn=?",
                    (
                        result["state"],
                        json.dumps({k: v for k, v in result.items() if k != "state"}),
                        *key,
                    ),
                )
                db.execute(
                    "UPDATE received_conversations SET active=NULL, "
                    "usable=CASE WHEN ? THEN 0 ELSE usable END "
                    "WHERE relay=? AND account=? AND sender=? AND chat=? AND active=?",
                    (live.started and not live.saved, *key),
                )
        return result
