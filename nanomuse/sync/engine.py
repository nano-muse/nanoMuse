"""Conversation sync (contracts C7 and C8): the runtime's chats are the same on every device
of the account.

The relay (``/v1/sync/*``, relay 0.19) keeps the text of the account's conversations —
user and final assistant messages, attachment names and sizes — and a change counter per
account. This engine:

* **pushes** the person's message the moment it is sent, the assistant's final text when
  the turn ends (debounced two seconds), a chat's title when it is created or renamed, a
  tombstone when it is deleted — and the **whole eligible history** of this runtime,
  oldest first in pages of 200, on sign-in and when sync is turned on again (every event
  is unmarked, so the first conversation goes up along with the rest);
* **pulls** on start, on sign-in, on the hub's ``sync`` frame and every 60 seconds, and
  applies what came in ``seq`` order: new conversations become threads (title, the device
  that started them), new messages become timeline events sorted into time order and
  history for the agent, tombstones remove messages and threads.

Every synced thread has a ``cid`` (kept in ``data_dir/sync.json`` next to the cursor);
every synced event carries a ``mid`` and ``synced: true`` in the timeline. The main chat
is ``kind: main`` and **one conversation for the whole account** (C8): the first device to
push it names its cid, every other device adopts that cid on its first pull (``main_exists``
says which when two race), and the local main chat shows the union of its own turns and the
other devices' — merged by ``created_at``, local first on a tie, deduplicated by ``mid``.
A pulled message this device wrote (the echo of its own push) is never added twice. Chats
addressed to another device (``Thread.device``) and chats another device opened here
(``Thread.remote_from``) are not synced — the other device has the same conversation as
its own.

**Side chats** (C9, relay 0.20). Devices sync main and side chats by default
(``scope=all``). Turning off *Settings → Data controls → Also sync side chats* limits
pushes and pulls to the main conversation (``scope=main``) and keeps existing copies.
Turning it back on pulls ``since=0&scope=all&tail=300`` once, deduplicated by mid and cid.
A fresh device's first pull asks for the **tail** — the newest 300
messages and their conversations — so the chat is on screen in seconds; older history stays
on the devices that wrote it. **Presence**: a turn that starts on a synced conversation
posts ``working: true`` to the relay right after the person's message went up, and
``working: false`` after the assistant's text; the hub's ``working`` frames from the other
devices land in a small map (:meth:`working_view`) the web app reads, and leave it when the
reply arrives, when the device says done, or ten minutes after ``at``. Presence is best
effort: never retried, never awaited on the turn's path, errors at debug.

**Whose conversations** (C10). Every local conversation that was ever pushed to, or pulled
from, an account carries that account's ``id`` (``GET /v1/me`` → ``account.id``) as its
``owner`` in ``sync.json``; one created while signed out and never synced has none. Signed
in as B, the list shows B's and the ownerless ones; A's stay on disk, hidden, and are never
pushed into B's account — an ownerless one becomes B's on its first push. Signed out,
everything local is shown. When the signed-in account changes, the account-scoped state
starts over: the cursor goes to 0 (a fresh ``tail`` pull), the presence map and the hub's
device list are cleared, and the main chat — one conversation per account on the relay — is
re-homed: the old account's main chat is kept as a hidden thread (``main_of``) and the new
account's own comes back when it has one, else a fresh one begins. Mappings are kept, so
switching back shows everything again. Sign-out alone clears nothing but the key.

Nothing here reaches the network when the account is signed out; ``sync_off`` from the
relay flips the local switch, ``bad_key`` pauses until the next sign-in."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from nanomuse.cloud import CloudError
from nanomuse.logger import logger
from nanomuse.schema import MAIN_THREAD, Message, now_iso
from nanomuse.sync.client import SyncClient
from nanomuse.sync.views import SharedViews

if TYPE_CHECKING:
    from nanomuse.server.service import MuseService, Thread

PUSH_DELAY_S = 2.0
PULL_EVERY_S = 60.0
BATCH = 200
PAGE = 500
# the first pull of a fresh device: the newest messages of the scope, not the whole store (C9)
TAIL = 300
# a `working: true` without a `false` stands this long (the device may have lost its network)
WORKING_TTL_S = 10 * 60
# how many POSTs one push may make before it lets go (a brand-new device with a long history)
MAX_ROUNDS = 50
# the quietest gap between two presence posts of one run (0.31): a step that changes
# every second still reads on the other devices as one moving line, not a stream
PRESENCE_INTERVAL_S = 2.0
# how often the status watcher checks it was not dropped for slowness (a full queue in
# EventBus.publish discards the subscriber; the watcher notices and subscribes again)
WATCH_POLL_S = 30.0


def new_cid() -> str:
    return str(uuid.uuid4())


def _unix(ts: str | None) -> int:
    """A timeline ``ts`` (ISO) → Unix seconds; now when unreadable."""
    if ts:
        try:
            return int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())
        except ValueError:
            pass
    return int(time.time())


def _iso(unix: int | float | None) -> str:
    try:
        return datetime.fromtimestamp(float(unix or 0), UTC).isoformat(timespec="milliseconds")
    except (OverflowError, OSError, ValueError):
        return now_iso()


class ConversationSync:
    def __init__(self, svc: MuseService):
        self.svc = svc
        self.path = svc.data_dir / "sync.json"
        self.state: dict[str, Any] = {
            "account_id": "",
            "cursor": 0,
            "enabled": bool(svc.settings.cloud.sync),
            # C9: this device's side chats too (and the other devices'); off = main only
            "side_chats": bool(svc.settings.sync.side_chats),
            "cids": {},  # thread id → cid
            "titles": {},  # last local title accounted for, not necessarily the relay's title
            # C10: thread id → the account (`account.id`) it was synced with; absent = none
            "owners": {},
            # C10: account id → the thread that holds that account's main chat while another
            # account is signed in (hidden; restored as `main` when the account comes back)
            "mains": {},
        }
        self._load()
        self.client = SyncClient(svc.hub.cloud)
        self._push_task: asyncio.Task[None] | None = None
        self._pull_task: asyncio.Task[int] | None = None
        self._timer: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[Any]] = set()
        # set by stop(): nothing of this engine talks to the relay after that
        self._stopped = False
        # 0.31: what this device last announced per thread — (state, detail) of the run
        # under way — so a step change re-posts only when there is something new to say
        self._announced: dict[str, tuple[str, str]] = {}
        self._presence_scheduled: set[str] = set()
        self._status_queue: asyncio.Queue[dict[str, Any]] | None = None
        # presence (C9): cid → {thread, device, device_name, state, detail, at} for the other
        # devices' turns under way; a frame says so, a reply or ten minutes clears it
        self.working: dict[str, dict[str, Any]] = {}
        # Requests that raced a sign-in or a change of scope cannot commit their replies.
        self._revision = 0
        self._pull_again = False
        self._retry_push = False
        # a 401 from the relay: nothing more until the next sign-in
        self._paused = False
        self._applying = False
        # the scheduled push is still waiting out its delay (it may be rescheduled); once it
        # is on the wire a new request queues a second round behind it instead
        self._push_waiting = False
        self._push_again: float | None = None
        self.last_pull_at: str | None = None
        self.last_push_at: str | None = None
        self.last_error = ""
        self.views = SharedViews(self)

    # ------------------------------------------------------------------ what this device keeps
    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            for key in (
                "account_id",
                "cursor",
                "enabled",
                "side_chats",
                "refresh_sides",
                "side_cursor",
            ):
                if key in data:
                    self.state[key] = data[key]
            for key in ("cids", "titles", "owners", "mains"):
                if isinstance(data.get(key), dict):
                    self.state[key] = {str(k): str(v) for k, v in data[key].items()}

            # A legacy cursor may have advanced with only main chat changes.
            if "side_chats" not in data and self.side_chats and self.cursor > 0:
                self._prepare_side_refresh()

    def _save(self) -> None:
        try:
            # written aside and moved on, like every other state file here: a device losing
            # power mid-write would otherwise leave half a JSON file, and `_load` reads that
            # as no state at all — the cursor, the thread↔cid map and the hidden main chats
            # gone, so the next pull starts from nothing
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), "utf-8")
            tmp.replace(self.path)
        except OSError as exc:  # pragma: no cover
            logger.warning("could not save sync state: {}", exc)

    @property
    def enabled(self) -> bool:
        return bool(self.state.get("enabled", True))

    @property
    def side_chats(self) -> bool:
        return bool(self.state["side_chats"])

    @property
    def scope(self) -> str:
        return "all" if self.side_chats else "main"

    @property
    def cursor(self) -> int:
        return int(self.state.get("cursor") or 0)

    @property
    def active(self) -> bool:
        """Signed in, switched on, not paused by a refused key."""
        return self.enabled and self.svc.hub.signed_in and not self._paused

    def _session(self) -> tuple[int, int]:
        return self.svc.hub.account_epoch, self._revision

    def _same_account(self, epoch: int) -> bool:
        return self.svc.hub.account_epoch == epoch and not self.svc.hub.account_transition.locked()

    def _current(self, session: tuple[int, int]) -> bool:
        return (
            self._same_account(session[0])
            and self._revision == session[1]
            and self.active
            and not self._stopped
        )

    def cid_of(self, thread_id: str) -> str | None:
        v = self.state["cids"].get(thread_id)
        return str(v) if v else None

    def thread_of(self, cid: str) -> Thread | None:
        for tid, c in self.state["cids"].items():
            if c == cid:
                return self.svc.threads.get(tid)
        return None

    # ------------------------------------------------------------------ whose (C10)
    @property
    def account_id(self) -> str:
        """The account the last sign-in named (``account.id``); "" before any."""
        return str(self.state.get("account_id") or "")

    def owner_of(self, thread_id: str) -> str:
        """The account a conversation was synced with, "" when none (never synced)."""
        return str(self.state["owners"].get(thread_id) or "")

    def visible(self, thread: Thread) -> bool:
        """Shown in the list (C10): signed in, the current account's and the ownerless ones;
        signed out, everything. Another account's main chat (``main_of``) is that account's."""
        if not self.svc.hub.signed_in or not self.account_id:
            return True
        if thread.main_of:
            return thread.main_of == self.account_id
        owner = self.owner_of(thread.id)
        return not owner or owner == self.account_id

    def _mine(self, thread: Thread) -> bool:
        """May move for the signed-in account: its own, or not yet anyone's (C10 rule 3)."""
        if thread.main_of and thread.main_of != self.account_id:
            return False
        owner = self.owner_of(thread.id)
        return not owner or not self.account_id or owner == self.account_id

    def _adopt(self, thread_id: str) -> None:
        """The conversation is the signed-in account's from now on (first push or pull)."""
        if self.account_id and self.state["owners"].get(thread_id) != self.account_id:
            self.state["owners"][thread_id] = self.account_id
            self._save()

    def _eligible(self, thread: Thread) -> bool:
        """Synced from here: not a chat for or from another device, the signed-in account's
        or nobody's yet (C10), and — with side chats off (C9) — the main chat only."""
        if thread.device or thread.remote_from or thread.main_of:
            return False
        if not self._mine(thread):
            return False
        return self.side_chats or thread.id == MAIN_THREAD

    def view(self) -> dict[str, Any]:
        """What the Data controls page shows: the switch, whether it can be used, the cursor."""
        return {
            "enabled": self.enabled,
            "side_chats": self.side_chats,
            "available": self.svc.hub.signed_in,
            "paused": self._paused,
            "cursor": self.cursor,
            "last_pull_at": self.last_pull_at,
            "last_push_at": self.last_push_at,
            "error": self.last_error,
            "working": self.working_view(),
        }

    def working_view(self) -> list[dict[str, Any]]:
        """The other devices' turns under way (C9): ``[{thread, cid, device, device_name,
        state, detail, at}]``, ``at`` in Unix seconds, entries older than ten minutes
        dropped. ``state``/``detail`` (0.31) say what the run is doing right now."""
        cutoff = int(time.time()) - WORKING_TTL_S
        for cid in [c for c, w in self.working.items() if int(w.get("at") or 0) < cutoff]:
            del self.working[cid]
        return [dict(w) for w in self.working.values()]

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        """After the hub is up: a first pull, a push of what is new, and the minute timer."""
        self._stopped = False
        if self._timer is None or self._timer.done():
            self._timer = asyncio.create_task(self._tick(), name="sync-timer")
        if self._status_queue is None:
            self._status_queue = self.svc.bus.subscribe()
            self._keep(asyncio.create_task(self._watch_status(), name="sync-status"))
        if self.active:
            self.views.soon()
            self.pull_soon()
            self.push_soon(delay=PUSH_DELAY_S)

    async def stop(self) -> None:
        """Cancel every task of the engine — the timer, the push and the pull, and the one-off
        presence and delete requests — and wait until each has ended, so that no request to
        the relay is still open (or about to open) when the cloud client closes after this.
        A task created on the way out (a turn ending as the server stops) is refused."""
        self._stopped = True
        tasks = [
            t
            for t in (self._timer, self._push_task, self._pull_task, *self._tasks)
            if t is not None and not t.done()
        ]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks)

    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(PULL_EVERY_S)
            if self.active:
                self.views.soon()
                self.pull_soon()
                if self._retry_push:
                    self.push_soon(delay=0)

    def reconnected(self) -> None:
        """A welcome can follow lost sync frames and an interrupted POST."""
        self.views.soon()
        self.pull_soon()
        self.push_soon(delay=0)

    def account_changed(self, account_id: str) -> None:
        """Signed in (again). A different account (C10 rule 4) starts from cursor 0 — a fresh
        tail pull — with the presence map and the hub's device list cleared and the main chat
        re-homed; the mappings of the account that was here before are kept, so switching
        back shows its conversations again."""
        self._paused = False
        self.last_error = ""
        self._revision += 1
        self._retry_push = False
        self.views.reset()
        previous = self.account_id
        if account_id and account_id != previous:
            self.state.pop("side_cursor", None)
            self.state.update(account_id=account_id, cursor=0, refresh_sides=False)
            self.working.clear()
            self._announced.clear()
            self._presence_scheduled.clear()
            self._save()
            self._rehome_main(previous, account_id)
            if previous:
                logger.info("sync: a different account signed in; its conversations are shown")
        if self.active:
            self.views.soon()
            self.pull_soon()
            self.push_soon()

    def _rehome_main(self, previous: str, account_id: str) -> None:
        """The main chat is one conversation per account (C8), so a new account cannot keep
        the old one's: the old main chat becomes a hidden thread marked ``main_of`` and the
        new account's own comes back when it has one, else a fresh one begins. A main chat
        nobody has synced yet stays — it is nobody's and joins the account on its first push."""
        main = self.svc.threads.get(MAIN_THREAD)
        if main is None:
            return
        owner = self.owner_of(MAIN_THREAD)
        restore = str(self.state["mains"].get(account_id) or "")
        if restore not in self.svc.threads:
            restore = ""
        if not restore and (not owner or owner == account_id):
            # the main chat is this account's, or nobody's yet (it joins on its first push)
            return
        if not owner:
            # text written under the previous account and never synced: it stays with that
            # account rather than landing in the new one's main chat
            owner = previous
        has_text = any(ev.get("type") in ("user", "assistant") for ev in main.timeline.events)
        archived = self.svc.rehome_main(owner, restore or None, keep=bool(owner and has_text))
        if archived is not None:
            # the mappings follow the threads: the old main chat keeps its cid and owner
            # under its new id, the restored one takes `main` back
            for key in ("cids", "titles", "owners"):
                value = self.state[key].pop(MAIN_THREAD, None)
                if value is not None:
                    self.state[key][archived.id] = value
            self.state["owners"][archived.id] = owner
            self.state["mains"][owner] = archived.id
        else:
            for key in ("cids", "titles", "owners"):
                self.state[key].pop(MAIN_THREAD, None)
        if restore:
            self.state["mains"].pop(account_id, None)
            for key in ("cids", "titles", "owners"):
                value = self.state[key].pop(restore, None)
                if value is not None:
                    self.state[key][MAIN_THREAD] = value
            self.state["owners"][MAIN_THREAD] = account_id
        self._save()

    def signed_out(self) -> None:
        """The key is gone: nothing more until the next sign-in; what is local stays."""
        self.views.reset()
        self._revision += 1
        for t in (self._push_task, self._pull_task):
            if t is not None and not t.done():
                t.cancel()
        self._pull_task = self._push_task = None
        self._paused = False

    def _clear_marks(self) -> None:
        """Explicitly turning sync back on requests a backfill of our local messages.
        Another account's rows are left alone (C10)."""
        for thread in self.svc.threads.values():
            if self._mine(thread):
                self._clear_thread_marks(thread)

    @staticmethod
    def _clear_thread_marks(thread: Thread) -> None:
        changed = False
        for ev in thread.timeline.events:
            # another device's row is that device's to send again, not ours (C8)
            if ev.get("synced") and not ev.get("via_device"):
                ev["synced"] = False
                changed = True
        if changed:
            thread.timeline.save()

    # ------------------------------------------------------------------ the switch
    async def set_enabled(self, enabled: bool) -> dict[str, Any]:
        """Data controls: off tells the relay (which deletes) and stops; on re-pushes this
        device's conversations and pulls the others'."""
        enabled = bool(enabled)
        relay: dict[str, Any] | None = None
        if self.svc.hub.signed_in:
            self.client.cloud.api_key = self.svc.hub._key()
            epoch = self.svc.hub.account_epoch
            relay = await self.client.set_enabled(enabled)
            if not self._same_account(epoch):
                return self.view()
        self._revision += 1
        self.state["enabled"] = enabled
        self._save()
        self.views.reset(wipe=not enabled)
        if enabled:
            self._paused = False
            self.views.soon()
            self.state["titles"] = {}
            self._clear_marks()
            if self.svc.hub.signed_in:
                self.pull_soon()
                self.push_soon()
        else:
            for t in (self._push_task, self._pull_task):
                if t is not None and not t.done():
                    t.cancel()
        return {**self.view(), "relay": relay}

    def _prepare_side_refresh(self) -> None:
        self.state["refresh_sides"] = True
        # Persist before scheduling. An offline toggle, interrupted first request or
        # restart must not leave a main-only cursor masquerading as an all-chat cursor.
        if "side_cursor" not in self.state and any(
            tid != MAIN_THREAD and self.owner_of(tid) == self.account_id
            for tid in self.state["cids"]
        ):
            # A snapshot from before we saved the last all-chat cursor.
            self.state["side_cursor"] = 0

    def set_side_chats(self, on: bool) -> dict[str, Any]:
        """Data controls → *Also sync side chats* (C9). On: this device's side chats go up
        (oldest first, with the next push) and one pull from zero with ``scope=all&tail=300``
        brings the other devices'. Off: they stop moving; what was synced stays."""
        on = bool(on)
        if on == self.side_chats:
            return self.view()
        self._revision += 1
        self.state["side_chats"] = on
        if on:
            self._prepare_side_refresh()
        else:
            self.state.pop("refresh_sides", None)
        self._save()
        if self.active:
            self.pull_soon()
            self.push_soon(delay=0.5)
        return self.view()

    async def relay_state(self) -> dict[str, Any] | None:
        """The relay's own view (counts, limits), or None when it cannot be asked."""
        if not self.svc.hub.signed_in:
            return None
        self.client.cloud.api_key = self.svc.hub._key()
        epoch = self.svc.hub.account_epoch
        try:
            result = await self.client.state()
            return result if self._same_account(epoch) else None
        except CloudError as exc:
            if self._same_account(epoch):
                self._note_error(exc)
            return None

    async def delete_remote(self) -> dict[str, Any] | None:
        """“Delete synced conversations”: the relay's store emptied, the switch kept, local
        chats untouched."""
        if not self.svc.hub.signed_in:
            return None
        self.client.cloud.api_key = self.svc.hub._key()
        epoch = self.svc.hub.account_epoch
        out = await self.client.wipe()
        if not self._same_account(epoch):
            return None
        self.state.pop("side_cursor", None)
        self.state["cursor"] = int(out.get("cursor") or self.cursor)
        self._save()
        self.views.reset(wipe=True)
        self.views.soon()
        return out

    # ------------------------------------------------------------------ hooks from the service
    def message_sent(self, thread: Thread) -> None:
        """The person's message is on the timeline: it goes up now (C8, real time), not
        when the turn ends — and right after it, ``working: true`` (C9)."""
        if self.active and self._eligible(thread):
            self.push_soon(delay=0.0)
            self._working_soon(thread, True)

    def turn_finished(self, thread: Thread) -> None:
        if self.active and self._eligible(thread):
            self.push_soon(delay=PUSH_DELAY_S)
            self._working_soon(thread, False)

    def _working_soon(self, thread: Thread, working: bool) -> None:
        """Presence to the relay once the push it belongs to is through — so the
        conversation exists there and carries the id it ended up with. Off the turn's path,
        never retried, errors at debug."""
        if self._stopped:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._keep(
            loop.create_task(
                self._send_working(thread, working, self._session()), name="sync-working"
            )
        )

    async def _send_working(self, thread: Thread, working: bool, session: tuple[int, int]) -> None:
        for _ in range(3):  # a push rescheduled under us: wait for the one that replaced it
            push = self._push_task
            if push is None or push.done():
                break
            # wait for the push without taking on its fate: a cancelled push (rescheduled, or
            # stop() on the way) must not read as this task being cancelled — and when this
            # task is the one cancelled, that ends it here rather than letting it go on to
            # open a connection to the relay while the engine is stopping
            await asyncio.wait({push})
        cid = self.cid_of(thread.id)
        if (
            not cid
            or not self._current(session)
            or self.svc.threads.get(thread.id) is not thread
            or not self._eligible(thread)
        ):
            return
        status = self.svc.ui.status.get(thread.id) or {}
        state = str(status.get("state") or "working")
        detail = str(status.get("detail") or "")
        if working:
            self._announced[thread.id] = (state, detail)
        else:
            self._announced.pop(thread.id, None)
        self.client.cloud.api_key = self.svc.hub._key()
        try:
            await self.client.working(
                cid, working, self.svc.hub.device_id, state=state, detail=detail
            )
        except Exception as exc:  # noqa: BLE001 — presence is a hint, never worth a retry
            logger.debug("sync: working={} not delivered: {}", working, exc)

    def status_changed(self, thread_id: str, state: str, detail: str) -> None:
        """The run's step moved on (0.31): presence again with the new state and step.
        Throttled to one post per interval — the task sleeps, then reads the newest status
        and sends only what is still true and still new."""
        if self._stopped or state not in ("working", "waiting"):
            return
        thread = self.svc.threads.get(thread_id)
        if thread is None or not self.active or not self._eligible(thread):
            return
        if self._announced.get(thread_id) == (state, detail):
            return
        if thread_id in self._presence_scheduled:
            return
        self._presence_scheduled.add(thread_id)
        self._keep(
            asyncio.create_task(self._presence_later(thread, self._session()), name="sync-presence")
        )

    async def _presence_later(self, thread: Thread, session: tuple[int, int]) -> None:
        """One post per interval, until what is announced is what the run is doing: a step
        that lands while a post is under way is caught by the next round, not lost."""
        try:
            while self._current(session):
                await asyncio.sleep(PRESENCE_INTERVAL_S)
                status = self.svc.ui.status.get(thread.id) or {}
                state = str(status.get("state") or "")
                if state not in ("working", "waiting"):
                    return  # the run ended while we waited; turn_finished owns the goodbye
                detail = str(status.get("detail") or "")
                if self._announced.get(thread.id) == (state, detail):
                    return
                await self._send_working(thread, True, session)
        finally:
            self._presence_scheduled.discard(thread.id)

    async def _watch_status(self) -> None:
        """The bus's status frames (the local run's steps), feeding presence (0.31). The
        bus drops a subscriber whose queue filled (a burst of stream frames while this
        task waited its turn), so the wait is bounded: a dropped watcher subscribes
        itself again rather than hanging on a queue nobody fills."""
        try:
            while not self._stopped:
                q = self._status_queue
                if q is None or not self.svc.bus.subscribed(q):
                    if q is not None:
                        self.svc.bus.unsubscribe(q)  # a discard is idempotent either way
                    q = self.svc.bus.subscribe()
                    self._status_queue = q
                    # the frames the drop ate are gone; the runs' own status is the
                    # catch-up, so a step that landed while this healed is not lost
                    for tid, st in (getattr(self.svc.ui, "status", {}) or {}).items():
                        self.status_changed(
                            str(tid), str(st.get("state") or ""), str(st.get("detail") or "")
                        )
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=WATCH_POLL_S)
                except TimeoutError:
                    continue
                if msg.get("kind") == "goals":
                    self.views.soon()
                if msg.get("kind") != "status":
                    continue
                status = msg.get("status") or {}
                self.status_changed(
                    str(status.get("thread") or ""),
                    str(status.get("state") or ""),
                    str(status.get("detail") or ""),
                )
        finally:
            q = self._status_queue
            if q is not None:
                self.svc.bus.unsubscribe(q)
                if self._status_queue is q:
                    self._status_queue = None

    def thread_changed(self, thread: Thread) -> None:
        """Created or renamed: push now (a rename is one small request)."""
        if self.active and self._eligible(thread):
            self.push_soon(delay=0.2)

    def thread_deleted(self, thread_id: str) -> None:
        self.views.thread_deleted(thread_id)
        cid = self.state["cids"].pop(thread_id, None)
        self.state["titles"].pop(thread_id, None)
        owner = self.state["owners"].pop(thread_id, None)
        if owner and self.state["mains"].get(owner) == thread_id:
            del self.state["mains"][owner]
        self._save()
        for c in [c for c, w in self.working.items() if w.get("thread") == thread_id]:
            del self.working[c]
        self._announced.pop(thread_id, None)
        # a side chat with side chats off: nothing of it moves any more, its copy elsewhere stays
        if (
            cid
            and self.active
            and not self._stopped
            and not self._applying
            and (not owner or owner == self.account_id)
            and (self.side_chats or thread_id == MAIN_THREAD)
        ):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._keep(
                loop.create_task(
                    self._delete_remote_conversation(cid, self._session()), name="sync-delete"
                )
            )

    def on_frame(self, frame: dict[str, Any]) -> None:
        """The hub says another device pushed: pull when our cursor is behind. Or (C9) that
        a turn started or ended there: the presence map and the web app hear it."""
        if str(frame.get("from") or "") == self.svc.hub.device_id:
            return
        if frame.get("type") == "working":
            self._apply_working(frame)
            return
        if frame.get("what") in ("feed", "goals"):
            self.views.soon()
            return
        if int(frame.get("cursor") or 0) > self.cursor and self.active:
            self.pull_soon()

    def _apply_working(self, frame: dict[str, Any]) -> None:
        cid = str(frame.get("cid") or "")
        if not cid:
            return
        thread = self.thread_of(cid)
        if thread is None or not self._eligible(thread):
            return
        device = str(frame.get("from") or "")
        at = int(frame.get("at") or time.time())
        if frame.get("working"):
            self.working[cid] = {
                "thread": thread.id,
                "cid": cid,
                "device": device,
                "device_name": str(frame.get("device_name") or ""),
                "state": str(frame.get("state") or "working"),
                "detail": str(frame.get("detail") or ""),
                "at": at,
            }
        else:
            current = self.working.get(cid)
            # another device's `true` stands: the one that finished is not the one working
            if current is None or (device and current.get("device") != device):
                return
            del self.working[cid]
        self.svc.bus.publish(
            {
                "kind": "working",
                "thread": thread.id,
                "cid": cid,
                "device": device,
                "device_name": str(frame.get("device_name") or ""),
                "state": str(frame.get("state") or "working"),
                "detail": str(frame.get("detail") or ""),
                "working": bool(frame.get("working")),
                "at": at,
            }
        )

    def _clear_working(self, cid: str, device: str) -> None:
        """The reply from that device arrived: its line goes."""
        current = self.working.get(cid)
        if current is None or current.get("device") != device:
            return
        self._apply_working({"cid": cid, "from": device, "working": False, "at": time.time()})

    def _keep(self, task: asyncio.Task[Any]) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _delete_remote_conversation(self, cid: str, session: tuple[int, int]) -> None:
        if not self._current(session):
            return
        self.client.cloud.api_key = self.svc.hub._key()
        try:
            await self.client.delete_conversation(cid)
        except CloudError as exc:
            if self._current(session) and exc.code != "no_conversation":
                self._note_error(exc)

    # ------------------------------------------------------------------ scheduling
    def push_soon(self, delay: float | None = None) -> None:
        """Schedule a push ``delay`` seconds from now (``PUSH_DELAY_S`` by default, read when
        the push is scheduled so a test can shorten it)."""
        if delay is None:
            delay = PUSH_DELAY_S
        if not self.active or self._stopped:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._push_task is not None and not self._push_task.done():
            if not self._push_waiting:
                # on the wire already: one more round once it is through (the shorter wait wins)
                self._push_again = (
                    min(self._push_again, delay) if self._push_again is not None else delay
                )
                return
            self._push_task.cancel()
        self._push_task = loop.create_task(self._push_later(delay), name="sync-push")

    async def _push_later(self, delay: float) -> None:
        while True:
            self._push_waiting = True
            try:
                await asyncio.sleep(delay)
            finally:
                self._push_waiting = False
            try:
                await self.push()
            except CloudError:
                pass  # noted by push(); rule 7: nothing is shown, the next trigger tries again
            except Exception:  # noqa: BLE001
                logger.exception("sync push")
            if self._push_again is None:
                return
            delay, self._push_again = self._push_again, None

    def pull_soon(self) -> None:
        if not self.active or self._stopped:
            return
        if self._pull_task is not None and not self._pull_task.done():
            self._pull_again = True
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._pull_task = loop.create_task(self._pull_quietly(), name="sync-pull")

    async def _pull_quietly(self) -> int:
        # A second device may finish its reply after the page was read at the relay
        # but before this task receives it. Coalesce wake-ups, never drop the last one.
        total = 0
        while True:
            self._pull_again = False
            try:
                total += await self.pull()
            except CloudError:
                pass  # noted by pull()
            except Exception:  # noqa: BLE001
                logger.exception("sync pull")
            if not self._pull_again or not self.active or self._stopped:
                return total

    def _note_error(self, exc: CloudError) -> None:
        """Rule 7: network errors are silent (the next trigger tries again); ``sync_off`` flips
        the switch here; a refused key pauses until the next sign-in."""
        if exc.code == "sync_off":
            self.state["enabled"] = False
            self.views.reset(wipe=True)
            self._save()
            self.last_error = ""
            logger.info("sync: turned off on another device; off here too")
            return
        if exc.status == 401:
            self._paused = True
            self.last_error = "signed_out"
            return
        self.last_error = exc.code
        logger.debug("sync: {}", exc.describe())

    # ------------------------------------------------------------------ push
    def _attachments(self, ev: dict[str, Any]) -> list[dict[str, Any]]:
        out = []
        for f in ev.get("files") or []:
            if isinstance(f, dict):
                out.append(
                    {
                        "name": str(f.get("name") or "")[:200],
                        "mime": str(f.get("mime") or "")[:100],
                        "size": int(f.get("size") or 0),
                    }
                )
        return out

    def _unsynced(self, thread: Thread, cid: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """(event, wire message) for every user / final assistant text not yet on the relay."""
        out: list[tuple[dict[str, Any], dict[str, Any]]] = []
        share_token: str | None = None
        for ev in thread.timeline.events:
            kind = ev.get("type")
            if kind not in ("user", "assistant") or ev.get("synced") or ev.get("quiet"):
                continue
            # Background source consent covers this runtime. Keep its excerpts and file
            # metadata local on live pushes as well as full-history backfills.
            if ev.get("source") == "connected_context":
                continue
            if ev.get("source") == "shared_public_watch":
                # Revoking sharing (or switching accounts) invalidates unsent public notices,
                # including a full-history backfill after a later sign-in or re-enablement.
                if share_token is None:
                    scope = self.svc._chat_followup_scope()
                    share_token = self.svc.context_watch.watches.sharing_token(scope)
                if (
                    thread.id != MAIN_THREAD
                    or kind != "assistant"
                    or not share_token
                    or ev.get("share_generation") != share_token
                ):
                    continue
            if ev.get("via_device"):
                # written on another device: shown here, never pushed as ours
                continue
            if kind == "assistant" and not ev.get("final"):
                continue
            text = str(ev.get("text") or "")
            attachments = [] if ev.get("source") == "shared_public_watch" else self._attachments(ev)
            if not text.strip() and not attachments:
                continue
            mid = str(ev.get("mid") or "")
            if not mid:
                mid = new_cid()
                ev["mid"] = mid
            wire = {
                "mid": mid,
                "cid": cid,
                "role": kind,
                "text": text,
                "created_at": _unix(ev.get("ts")),
            }
            if attachments:
                wire["attachments"] = attachments
            out.append((ev, wire))
        return out

    @staticmethod
    def _checkpoint(thread: Thread) -> None:
        try:
            thread.timeline.checkpoint()
        except OSError as exc:
            raise CloudError(503, "sync_storage", "Could not save the conversation.") from exc

    async def push(self) -> dict[str, Any]:
        """Everything new on this device to the relay, in batches of 200 messages."""
        session = self._session()
        async with self._lock:
            if not self._current(session):
                return {"pushed": 0}
            try:
                self._retry_push = False
                return await self._push_locked(session)
            except CloudError as exc:
                if self._current(session):
                    self._note_error(exc)
                    self._retry_push = True
                raise

    async def _push_locked(self, session: tuple[int, int]) -> dict[str, Any]:
        self.client.cloud.api_key = self.svc.hub._key()
        device = self.svc.hub.device_id
        pushed = 0
        sent = False
        # A previously synced chat might have been deleted remotely while this
        # device was opted out. Reconcile tombstones before offering old titles.
        defer_sides = self.side_chats and (
            self.state.get("refresh_sides")
            or int(self.state.get("side_cursor", self.cursor)) < self.cursor
        )
        # A brand new local chat has no existing remote copy to reconcile.
        deferred = set(self.state["cids"]) - {MAIN_THREAD} if defer_sides else set()
        if deferred:
            self._retry_push = True
        refused_cids: set[str] = set()
        restore_headers: set[str] = set()
        for _round in range(MAX_ROUNDS):
            conversations: list[dict[str, Any]] = []
            local_titles: dict[str, tuple[str, str]] = {}
            messages: list[dict[str, Any]] = []
            pending: list[tuple[Thread, dict[str, Any]]] = []
            for thread in list(self.svc.threads.values()):
                if len(messages) >= BATCH:
                    break
                if not self._eligible(thread) or thread.id in deferred:
                    continue
                previous = self.cid_of(thread.id)
                cid = previous or new_cid()
                if cid in refused_cids:
                    continue
                rows = self._unsynced(thread, cid)
                known_title = self.state["titles"].get(thread.id)
                # A main with a title receipt but no id was explicitly deleted. Keep
                # it local until the next send, even after a restart or a rename.
                restore = cid in restore_headers or (
                    thread.id == MAIN_THREAD and previous is None and known_title is not None
                )
                if restore and not rows:
                    continue
                if restore or known_title != thread.title:
                    if len(conversations) >= BATCH:
                        # Never send a message ahead of the row that creates its chat.
                        break
                    local_titles[cid] = (thread.id, thread.title)
                    conversations.append(
                        {
                            "cid": cid,
                            "kind": "main" if thread.id == MAIN_THREAD else "side",
                            "title": "" if restore else thread.title,
                            "created_at": _unix(thread.created_at),
                            "updated_at": _unix(thread.updated_at),
                        }
                    )
                if previous is None:
                    self.state["cids"][thread.id] = cid
                    self._save()
                self._adopt(thread.id)
                for ev, wire in rows:
                    if len(messages) >= BATCH:
                        break
                    messages.append(wire)
                    pending.append((thread, ev))
            if not conversations and not messages:
                break
            sent = True
            # Keep stable message IDs even if the server commits and its reply is lost.
            for thread in {t.id: t for t, _ in pending}.values():
                thread.timeline.save()
                self._checkpoint(thread)
            out = await self.client.push(device, conversations, messages)
            if not self._current(session):
                return {"pushed": pushed}
            # the cursor only moves on a pull: the relay's cursor after our POST would skip
            # whatever the other devices pushed in between
            rejected = [r for r in out.get("rejected") or [] if isinstance(r, dict)]
            redirect: dict[str, str] = {}
            for r in rejected:
                if r.get("reason") == "main_exists" and r.get("cid") and r.get("cid_main"):
                    redirect[str(r["cid"])] = str(r["cid_main"])
                elif r.get("cid"):
                    refused_cids.add(str(r["cid"]))
            for cid, (tid, title) in local_titles.items():
                if cid in refused_cids or self.cid_of(tid) != cid:
                    continue
                if cid in redirect:
                    self.state["cids"][tid] = redirect[cid]
                    logger.info("sync: the main chat adopts the account's conversation id")
                # Neither recovering a missing header nor adopting another device's
                # main is a rename. Only send a title if it changes after this request.
                self.state["titles"][tid] = title
            refused_mids = {
                str(r.get("mid")): str(r.get("reason") or "")
                for r in rejected
                if r.get("mid") and r.get("reason") != "main_exists"
            }
            restore_headers.difference_update(local_titles)
            for thread, ev in pending:
                mid = str(ev.get("mid") or "")
                parent = self.cid_of(thread.id)
                if not parent or parent in refused_cids:
                    continue
                if refused_mids.get(mid) == "unknown_cid":
                    # Another device may have cleared the relay while we were offline.
                    # Retry pending messages once with their parent, never the old history.
                    if parent in local_titles:
                        refused_cids.add(parent)
                    else:
                        restore_headers.add(parent)
                    continue
                if mid in refused_mids:
                    # a bad row stays bad: do not send it again and again
                    ev["synced"] = True
                    ev["sync_refused"] = refused_mids[mid]
                elif not any(
                    r.get("mid") == mid and r.get("reason") == "main_exists" for r in rejected
                ):
                    ev["synced"] = True
                    pushed += 1
                thread.timeline.save()
            self._save()
            if (
                len(conversations) < BATCH
                and len(messages) < BATCH
                and not redirect
                and not restore_headers
            ):
                break
        else:
            self._retry_push = True
        if pushed:
            self.last_push_at = now_iso()
            logger.debug("sync: {} message(s) pushed", pushed)
        if sent:
            # our rows come back on the next pull (known ids, no change) and the cursor catches up
            self.pull_soon()
        return {"pushed": pushed, "cursor": self.cursor}

    # ------------------------------------------------------------------ pull
    async def pull(self) -> int:
        """What the other devices pushed since our cursor, applied in order. Returns how many
        rows were applied."""
        session = self._session()
        async with self._lock:
            if not self._current(session):
                return 0
            try:
                return await self._pull_locked(session)
            except CloudError as exc:
                if self._current(session):
                    self._note_error(exc)
                raise

    async def _pull_locked(self, session: tuple[int, int]) -> int:
        self.client.cloud.api_key = self.svc.hub._key()
        applied = 0
        # C9: a fresh device (cursor 0) asks for the tail of its scope, not the whole store;
        # side chats just turned on ask once more from zero, for everything, as a tail too
        from_zero = bool(self.state.get("refresh_sides")) or self.cursor == 0
        for _page in range(MAX_ROUNDS):
            # A tail may omit main messages or tombstones that arrived since the
            # previous cursor. Catch up from that cursor too when expanding scope.
            replay = from_zero and self.cursor > 0
            if from_zero:
                out = await self.client.changes(0, PAGE, scope=self.scope, tail=TAIL)
                from_zero = False
                skipped = int(out.get("skipped") or 0)
                if skipped:
                    logger.info(
                        "sync: the newest {} messages pulled; {} older stay on the relay",
                        TAIL,
                        skipped,
                    )
            else:
                since = self.cursor
                if self.side_chats:
                    # Main-only pulls may have advanced past deletions in a side chat.
                    since = min(since, int(self.state.get("side_cursor", since)))
                out = await self.client.changes(since, PAGE, scope=self.scope)
            if not self._current(session):
                return applied
            # The page's conversations first, then its messages, each in seq order: a rename
            # puts a conversation's seq above its messages, and the relay sends every
            # message's conversation along with the page so none of them is an orphan.
            convs = [c for c in out.get("conversations") or [] if isinstance(c, dict)]
            msgs = [m for m in out.get("messages") or [] if isinstance(m, dict)]
            if not self.cursor and self.side_chats and int(out.get("skipped") or 0) > 0:
                # A busy side chat can fill the entire tail. Fetch main once and keep
                # the earlier all-chat cursor for changes racing the second request.
                main_cids = {c.get("cid") for c in convs if c.get("kind") == "main"}
                if not any(m.get("cid") in main_cids for m in msgs):
                    extra = await self.client.changes(0, PAGE, scope="main", tail=TAIL)
                    if not self._current(session):
                        return applied
                    through = int(out.get("cursor") or 0)
                    convs.extend(
                        c
                        for c in extra.get("conversations") or []
                        if c.get("kind") == "main"
                        and c.get("cid") not in main_cids
                        and int(c.get("seq") or 0) <= through
                    )
                    msgs.extend(
                        m for m in extra.get("messages") or [] if int(m.get("seq") or 0) <= through
                    )
            convs.sort(key=lambda c: int(c.get("seq") or 0))
            msgs.sort(key=lambda m: int(m.get("seq") or 0))
            self._applying = True
            try:
                for row in convs:
                    self._apply_conversation(row)
                    applied += 1
                for row in msgs:
                    self._apply_message(row)
                    applied += 1
            finally:
                self._applying = False
            for cid in {str(m.get("cid") or "") for m in msgs}:
                thread = self.thread_of(cid)
                if thread is not None and self._eligible(thread):
                    self.restore_pending_history(thread)
                    self._checkpoint(thread)
            self.state.pop("refresh_sides", None)
            if not replay:
                cursor = int(out.get("cursor") or 0)
                self.state["cursor"] = max(self.cursor, cursor)
                if self.side_chats:
                    self.state["side_cursor"] = cursor
            self._save()
            if replay:
                continue
            if not out.get("more"):
                break
        self.last_pull_at = now_iso()
        self.last_error = ""
        if applied:
            logger.info("sync: {} change(s) from the account's other devices", applied)
        if applied or self._retry_push:
            # what adoption or a tombstone left unsynced goes up now
            self.push_soon(delay=0.5)
        return applied

    def _apply_conversation(self, row: dict[str, Any]) -> None:
        cid = str(row.get("cid") or "")
        if not cid:
            return
        kind = str(row.get("kind") or "side")
        if kind != "main" and not self.side_chats:
            # C9: side chats stay where they were written; a row that still arrives (an
            # older relay without `scope`) is left alone, as is a copy already here
            return
        thread = self.thread_of(cid)
        if thread is not None and not self._mine(thread):
            # another account's conversation happens to carry this id: not ours to touch
            return
        if row.get("deleted"):
            if thread is None:
                return
            if thread.id == MAIN_THREAD:
                # Keep the local history and its acknowledgements when a main is removed.
                self.views.thread_deleted(thread.id)
                self.state["cids"].pop(thread.id, None)
                self.state["titles"][thread.id] = thread.title
                self._save()
                return
            self.svc.delete_thread(thread.id)
            return
        title = str(row.get("title") or "").strip()
        if kind == "main":
            main = self.svc.threads.get(MAIN_THREAD)
            if main is None:
                return
            if thread is None or thread.id != MAIN_THREAD:
                # Only unsent messages follow the new id. Another device can create a
                # replacement main after clearing the synced copy while we were offline.
                if thread is not None:
                    # a side chat of ours carried that cid: it is the main chat elsewhere
                    self.state["cids"].pop(thread.id, None)
                self.state["cids"][MAIN_THREAD] = cid
                self.state["titles"][MAIN_THREAD] = main.title
                self._save()
                self._adopt(MAIN_THREAD)
            return
        if thread is not None:
            if title and title != thread.title:
                self.state["titles"][thread.id] = title
                self.svc.rename_thread(thread.id, title)
            return
        device = str(row.get("device") or "")
        if device and device == self.svc.hub.device_id:
            # ours, but the mapping was lost (a reset): no second copy
            return
        created = self.svc.create_thread(title or "Side chat")
        created.origin_device = device
        created.origin_device_name = str(row.get("device_name") or "")
        created.created_at = _iso(row.get("created_at"))
        created.updated_at = _iso(row.get("updated_at"))
        self.state["cids"][created.id] = cid
        self.state["titles"][created.id] = created.title
        self._save()
        self._adopt(created.id)
        self.svc._save_index()
        self.svc.bus.publish({"kind": "thread", "thread": created.meta()})

    def _find_event(self, thread: Thread, mid: str) -> dict[str, Any] | None:
        for ev in thread.timeline.events:
            if ev.get("mid") == mid:
                return ev
        return None

    def _apply_message(self, row: dict[str, Any]) -> None:
        cid = str(row.get("cid") or "")
        mid = str(row.get("mid") or "")
        if not cid or not mid:
            return
        thread = self.thread_of(cid)
        if thread is None or not self._eligible(thread):
            return
        existing = self._find_event(thread, mid)
        if row.get("deleted"):
            if existing is not None:
                thread.timeline.remove(existing["id"])
                self.svc.bus.publish(
                    {"kind": "event_removed", "thread": thread.id, "id": existing["id"]}
                )
            return
        if existing is not None:
            return
        device = str(row.get("device") or "")
        if device and device == self.svc.hub.device_id:
            # the echo of our own push (or a row of ours the timeline no longer holds):
            # never a second bubble (C8)
            return
        role = str(row.get("role") or "")
        if role not in ("user", "assistant"):
            return
        text = str(row.get("text") or "")
        event: dict[str, Any] = {
            "type": role,
            "text": text,
            "mid": mid,
            "synced": True,
            "ts": _iso(row.get("created_at")),
        }
        if device:
            event["via_device"] = device
            event["via_device_name"] = str(row.get("device_name") or "")
        if role == "assistant":
            event["final"] = True
        if row.get("truncated"):
            event["truncated"] = True
        attachments = row.get("attachments")
        if isinstance(attachments, list) and attachments:
            # names and sizes only: the files stayed on the device they were made on
            event["files"] = [
                {
                    "name": str(a.get("name") or ""),
                    "size": int(a.get("size") or 0),
                    "mime": str(a.get("mime") or ""),
                    "path": "",
                    "kind": "remote",
                }
                for a in attachments
                if isinstance(a, dict)
            ]
        ev = thread.timeline.add(event)
        # in time order with what is here already (add() appends; the sort is stable, so a
        # local event with the same second stays in front — C8: ties, local first)
        thread.timeline.events.sort(key=lambda e: str(e.get("ts") or ""))
        thread.updated_at = max(thread.updated_at, ev["ts"])
        if role == "assistant" and device:
            # the reply is here: that device's "working…" line goes (C9)
            self._clear_working(cid, device)
        # Show the bubble now, but do not mutate a running model's history.
        # A restart before the turn finishes must not lose this pending merge.
        ev["sync_pending_history"] = True
        self.svc.bus.publish({"kind": "event", "event": ev})
        self.svc.bus.publish({"kind": "thread", "thread": thread.meta()})

    def restore_pending_history(self, thread: Thread) -> None:
        """Merge a received page once, after the current turn and before the next."""
        if thread.busy or not self._mine(thread) or self.svc.threads.get(thread.id) is not thread:
            return
        pending = [ev for ev in thread.timeline.events if ev.get("sync_pending_history")]
        if not pending:
            return
        known = {m.meta.get("mid") for m in thread.agent.messages}
        for ev in pending:
            mid = ev["mid"]
            if mid not in known:
                msg = (
                    Message.user(ev["text"])
                    if ev["type"] == "user"
                    else Message.assistant(ev["text"])
                )
                msg.meta["mid"] = mid
                thread.agent.messages.append(msg)
                known.add(mid)
        thread.agent._save_session()
        for ev in pending:
            del ev["sync_pending_history"]
        thread.timeline.save()
