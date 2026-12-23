"""Chat timeline + real-time event bus for the nanoMuse app.

The mobile app is a messaging surface (think WhatsApp): everything the agent does
shows up as *events* in a thread's timeline — user bubbles, assistant bubbles,
tool activity chips, approval cards, questions, artifacts and notices. Events
are persisted per thread as JSON so the conversation survives restarts, and
broadcast live to every connected WebSocket client.
"""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from nanomuse.logger import logger
from nanomuse.schema import MAIN_THREAD, now_iso

# the notice a stopped run ends on; the web dictionary translates the sentence
STOPPED_NOTICE = "Stopped."
# local-only shadow goal notices; the web dictionary translates these sentences
GOAL_SHADOW_MISMATCH_NOTICE = "Marked done, but {goal} does not match its confirmed contract."
GOAL_SHADOW_UNKNOWN_NOTICE = (
    "Marked done, but {goal} could not be verified against its confirmed contract."
)


def new_id(prefix: str = "e") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


# how long a timeline waits for the next event before writing itself: a turn produces
# bursts of events (steps, chips, stream ends) and one write per burst is plenty
FLUSH_DELAY_S = 0.3


class Timeline:
    """Ordered list of events for one thread, persisted as a JSON file.

    Writes are coalesced: on an event loop, ``save()`` schedules one write shortly after
    the last change and the file is written from a worker thread, so a busy turn does not
    stall the loop on disk I/O. Off the loop (tests, scripts) it writes at once."""

    def __init__(self, thread_id: str, path: Path, max_events: int = 2000):
        self.thread_id = thread_id
        self.path = path
        self.max_events = max_events
        self.events: list[dict[str, Any]] = []
        self._index: dict[str, dict[str, Any]] = {}
        self._flush_handle: asyncio.TimerHandle | None = None
        self._writing: asyncio.Future[Any] | None = None
        self._dirty = False
        self._version = 0
        self._persisted = 0
        self._write_lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("could not load timeline {}: {}", self.path, exc)
            return
        for ev in data.get("events", []):
            if isinstance(ev, dict) and "id" in ev:
                self.events.append(ev)
                self._index[ev["id"]] = ev

    def _payload(self) -> str:
        return json.dumps(
            {"thread": self.thread_id, "events": self.events[-self.max_events :]},
            ensure_ascii=False,
        )

    def _write(self, payload: str, version: int, *, strict: bool = False) -> bool:
        try:
            with self._write_lock:
                if version < self._version:
                    # Superseded by a newer snapshot; return False so callers stay conservative.
                    return False
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(payload, "utf-8")
                tmp.replace(self.path)
                self._persisted = version
                return True
        except OSError as exc:  # pragma: no cover
            if strict:
                raise
            logger.warning("could not save timeline {}: {}", self.path, exc)
            return False

    def save(self) -> None:
        """Persist soon (on a loop) or now (off one)."""
        self._version += 1
        version = self._version
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._write(self._payload(), version)
            return
        self._dirty = True
        if self._flush_handle is None:
            self._flush_handle = loop.call_later(FLUSH_DELAY_S, self._flush_later, loop)

    def _flush_later(self, loop: asyncio.AbstractEventLoop) -> None:
        self._flush_handle = None
        if self._writing is not None and not self._writing.done():
            # the previous write is still on its way to disk; try again after it lands
            self._flush_handle = loop.call_later(FLUSH_DELAY_S, self._flush_later, loop)
            return
        if not self._dirty:
            return
        self._dirty = False
        self._writing = loop.run_in_executor(None, self._write, self._payload(), self._version)

    def checkpoint(self) -> None:
        """Persist this page before a sync cursor or a POST can outlive its messages."""
        if self._persisted < self._version:
            self._write(self._payload(), self._version, strict=True)
        self._dirty = False

    def flush(self) -> None:
        """Write now, e.g. at shutdown; a scheduled write is dropped in its favour."""
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None
        if self._dirty or self._writing is None:
            self._dirty = False
            self._write(self._payload(), self._version)

    def flush_sync(self) -> bool:
        """Write the current timeline synchronously and return True only if persisted."""
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None
        self._dirty = False
        ok = self._write(self._payload(), self._version)
        if not ok:
            self._dirty = True
        return ok

    def add(self, event: dict[str, Any]) -> dict[str, Any]:
        event.setdefault("id", new_id())
        event.setdefault("ts", now_iso())
        event["thread"] = self.thread_id
        self.events.append(event)
        self._index[event["id"]] = event
        if len(self.events) > self.max_events:
            for old in self.events[: len(self.events) - self.max_events]:
                self._index.pop(old["id"], None)
            self.events = self.events[-self.max_events :]
        self.save()
        return event

    def merge_from(self, disk_events: Sequence[dict[str, Any]]) -> None:
        """Merge newer disk events with any local events not yet persisted, preserving order."""
        disk_ids = {e.get("id") for e in disk_events}
        merged = list(disk_events)
        for local_ev in self.events:
            if local_ev.get("id") not in disk_ids:
                merged.append(local_ev)
        self.events = merged[-self.max_events :]
        self._index = {e["id"]: e for e in self.events}

    def update(self, event_id: str, **fields: Any) -> dict[str, Any] | None:
        ev = self._index.get(event_id)
        if ev is None:
            return None
        ev.update(fields)
        ev["updated_ts"] = now_iso()
        self.save()
        return ev

    def get(self, event_id: str) -> dict[str, Any] | None:
        return self._index.get(event_id)

    def remove(self, event_id: str) -> None:
        ev = self._index.pop(event_id, None)
        if ev is not None:
            self.events = [e for e in self.events if e["id"] != event_id]
            self.save()

    def tail(self, limit: int = 200, before: str | None = None) -> list[dict[str, Any]]:
        events = self.events
        if before:
            idx = next((i for i, e in enumerate(events) if e["id"] == before), None)
            if idx is not None:
                events = events[:idx]
        return list(events[-limit:])

    def clear(self) -> None:
        self.events.clear()
        self._index.clear()
        self.save()


class EventBus:
    """Fan-out of JSON events to connected WebSocket clients (asyncio queues)."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1000)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def subscribed(self, q: asyncio.Queue[dict[str, Any]]) -> bool:
        """Whether ``q`` still gets frames: a slow subscriber is dropped on a full queue,
        and a watcher that only waits would hang on a queue nobody fills any more."""
        return q in self._subscribers

    @property
    def connections(self) -> int:
        return len(self._subscribers)

    def publish(self, message: dict[str, Any]) -> None:
        for q in list(self._subscribers):
            try:
                q.put_nowait(message)
            except asyncio.QueueFull:  # slow client: drop it
                self._subscribers.discard(q)


__all__ = [
    "GOAL_SHADOW_MISMATCH_NOTICE",
    "GOAL_SHADOW_UNKNOWN_NOTICE",
    "MAIN_THREAD",
    "STOPPED_NOTICE",
    "EventBus",
    "Timeline",
    "new_id",
    "now_iso",
]
