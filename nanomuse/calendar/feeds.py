"""The user's calendars, read from ``.ics`` feeds and kept in a small cache.

A feed is a URL (the private link every calendar app hands out) or a local file. Feeds
are fetched together, at most every ``refresh_minutes``; between fetches the cache
answers, so building a prompt or drawing the Feed costs nothing. The URL may be a
``{{vault:NAME}}`` placeholder — the link *is* the secret for most providers.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import tempfile
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from nanomuse.calendar.ics import Event, Occurrence, day_bounds, expand, parse_ics, unfold
from nanomuse.logger import logger
from nanomuse.private import keep_private
from nanomuse.vault.vault import VaultError

if TYPE_CHECKING:
    from nanomuse.config import CalendarSettings
    from nanomuse.vault import CredentialVault

MAX_FEED_BYTES = 8 * 1024 * 1024


def _complete_calendar(text: str) -> bool:
    """Whether every calendar component in the download has a matching end."""
    stack: list[str] = []
    calendars = 0
    for raw in unfold(text):
        line = raw.lstrip("\ufeff").strip().upper()
        if line.startswith("BEGIN:"):
            component = line[6:].strip()
            stack.append(component)
            if component == "VCALENDAR":
                calendars += 1
        elif line.startswith("END:"):
            if not stack or stack.pop() != line[4:].strip():
                return False
    return calendars > 0 and not stack


@dataclass
class FeedState:
    name: str
    events: list[Event] = field(default_factory=list)
    fetched_at: float = 0.0
    error: str = ""
    ics: str = field(default="", repr=False)
    source: str | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "events": len(self.events),
            "fetched_at": datetime.fromtimestamp(self.fetched_at)
            .astimezone()
            .isoformat(timespec="seconds")
            if self.fetched_at
            else None,
            "error": self.error,
        }


@dataclass
class Slot:
    start: datetime
    end: datetime

    @property
    def minutes(self) -> int:
        elapsed = self.end.astimezone(UTC) - self.start.astimezone(UTC)
        return int(elapsed.total_seconds() // 60)


class CalendarFeeds:
    def __init__(
        self,
        settings: CalendarSettings,
        vault: CredentialVault | None = None,
        cache_file: Path | None = None,
        tz: tzinfo | None = None,
    ):
        self.settings = settings
        self.vault = vault
        self.cache_file = cache_file
        self.tz: tzinfo = tz or datetime.now().astimezone().tzinfo or UTC
        self.states: dict[str, FeedState] = {}
        self._lock = asyncio.Lock()
        self._load_cache()

    def current_states(self) -> dict[str, FeedState]:
        """Only snapshots from the current subscriptions, even between refreshes."""
        feeds = {feed.name: feed.url for feed in self.settings.feeds}
        current = {}
        for name, state in self.states.items():
            if state.source is None:
                # Callers can supply in-memory events directly, without a subscription.
                if not feeds or name in feeds:
                    current[name] = state
            elif name in feeds and self._source(feeds[name])[1] == state.source:
                current[name] = state
        return current

    # ------------------------------------------------------------------ cache
    def _source(self, raw: str) -> tuple[str, str]:
        """Resolve the link and its cache identity together. Never persist the link."""
        try:
            url = self.vault.resolve(raw, strict=False) if self.vault else raw
            url = url.strip()
            if not url or "{{" in url:
                return "", ""
            if url.lower().startswith("webcal://"):
                url = "https://" + url[len("webcal://") :]
            return url, hashlib.sha256(url.encode("utf-8")).hexdigest()
        except (OSError, ValueError, VaultError):
            return "", ""

    def _cache_entries(self) -> dict[str, tuple[str, float, str, str]]:
        if self.cache_file is None or not self.cache_file.exists():
            return {}
        try:
            raw = json.loads(self.cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("calendar cache unreadable: {}", exc)
            return {}
        if not isinstance(raw, dict):
            logger.warning("calendar cache unreadable: expected an object")
            return {}
        entries: dict[str, tuple[str, float, str, str]] = {}
        for name, entry in raw.items():
            try:
                if not isinstance(entry, dict):
                    raise TypeError("entry is not an object")
                text = entry.get("ics", "")
                error = entry.get("error", "")
                source = entry.get("source", "")
                if not isinstance(source, str):
                    raise TypeError("source is not a string")
                stamp = entry.get("fetched_at", 0)
                if not isinstance(text, str) or not isinstance(error, str):
                    raise TypeError("entry fields have the wrong type")
                if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
                    raise TypeError("fetched_at is not a number")
                fetched_at = float(stamp)
                if not math.isfinite(fetched_at):
                    raise ValueError("fetched_at is not finite")
                # Match FeedState.to_dict so a cached timestamp cannot fail status().
                datetime.fromtimestamp(fetched_at).astimezone().isoformat(timespec="seconds")
            except (TypeError, ValueError, OverflowError, OSError) as exc:
                logger.warning("calendar cache entry '{}' unreadable: {}", name, exc)
                continue
            # Keep the snapshot after a clock rollback, but let the next read refresh it.
            entries[name] = (text, 0.0 if fetched_at > time.time() else fetched_at, error, source)
        return entries

    def _load_cache(self) -> None:
        configured = {f.name: f.url for f in self.settings.feeds}
        for name, (text, fetched_at, error, source) in self._cache_entries().items():
            if name not in configured:
                continue
            if not source or source != self._source(configured[name])[1]:
                # A cache predating source tracking cannot identify its subscription.
                if not source and not text and error:
                    self.states[name] = FeedState(name, error=error, source="")
                continue
            if not text and not error:
                continue
            if text and not _complete_calendar(text):
                logger.warning("calendar cache entry '{}' incomplete", name)
                continue
            try:
                events = parse_ics(text, self.tz, calendar=name)
            except (ValueError, OverflowError) as exc:
                logger.warning("calendar cache entry '{}' unreadable: {}", name, exc)
                continue
            self.states[name] = FeedState(name, events, fetched_at, error, ics=text, source=source)

    def _save_cache(self) -> None:
        if self.cache_file is None:
            return
        target = self.cache_file
        temporary: Path | None = None
        try:
            saved: dict[str, Any] = {}
            for name, state in self.states.items():
                entry: dict[str, Any] = {}
                if state.ics:
                    entry["ics"] = state.ics
                if state.source:
                    entry["source"] = state.source
                entry["fetched_at"] = state.fetched_at
                entry["error"] = state.error
                saved[name] = entry
            target.parent.mkdir(parents=True, exist_ok=True)
            # Complete the new snapshot beside the target, then swap it in. A failed
            # write leaves the previous complete file in place and cleans up the part.
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                keep_private(temporary)
                json.dump(saved, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
            temporary = None
        except OSError as exc:
            logger.warning("calendar cache not written: {}", exc)
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    # ------------------------------------------------------------------ fetching
    @property
    def configured(self) -> bool:
        return self.settings.enabled and bool(self.settings.feeds)

    @property
    def fetched_at(self) -> float:
        return max((s.fetched_at for s in self.current_states().values()), default=0.0)

    def stale(self) -> bool:
        return self._stale(self.current_states())

    def _stale(self, current: dict[str, FeedState]) -> bool:
        now = time.time()
        limit = self.settings.refresh_minutes * 60
        if not self.settings.feeds:
            return True
        for feed in self.settings.feeds:
            state = current.get(feed.name)
            if not state or not state.fetched_at or not 0 <= now - state.fetched_at <= limit:
                return True
        return False

    async def _read(self, url: str) -> str:
        if url.startswith(("http://", "https://")):
            async with httpx.AsyncClient(follow_redirects=True, timeout=30.0) as client:
                async with client.stream(
                    "GET", url, headers={"User-Agent": "nanoMuse calendar"}
                ) as response:
                    response.raise_for_status()
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > MAX_FEED_BYTES:
                            raise ValueError("the feed is larger than 8 MB")
                        chunks.append(chunk)
                    return b"".join(chunks).decode("utf-8", errors="replace")
        if url.startswith("file://"):
            url = url[len("file://") :]
        return await asyncio.to_thread(Path(url).expanduser().read_text, "utf-8")

    async def refresh(self, force: bool = False) -> dict[str, Any]:
        """Fetch every feed (if stale or ``force``); each feed fails on its own."""
        if not self.settings.enabled:
            return self.status()
        async with self._lock:
            self.states = self.current_states()
            if not force and not self._stale(self.states):
                return self.status()
            for feed in self.settings.feeds:
                name = feed.name
                url, source = self._source(feed.url)
                state = self.states.get(name)
                if state is None or state.source != source:
                    state = self.states[name] = FeedState(name, source=source)
                try:
                    if not url:
                        raise ValueError("the calendar link is missing or unavailable in the vault")
                    text = await self._read(url)
                    if "BEGIN:VCALENDAR" not in text[:2000].upper():
                        raise ValueError("not an iCalendar file (no BEGIN:VCALENDAR)")
                    if not _complete_calendar(text):
                        raise ValueError("incomplete iCalendar file")
                    state.events = parse_ics(text, self.tz, calendar=name)
                    state.error = ""
                    if self.cache_file is not None:
                        state.ics = text
                except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as exc:
                    state.error = self._error_text(exc, url)
                    logger.warning("calendar feed '{}' failed: {}", name, state.error)
                state.fetched_at = time.time()
            # A feed may have been replaced or removed while its read was pending.
            self.states = self.current_states()
            self._save_cache()
            return self.status()

    @staticmethod
    def _error_text(exc: Exception, url: str) -> str:
        """What the status and the log say about a failed feed. A private calendar link is
        a secret (whoever has it reads the calendar), and httpx puts the full URL into its
        status errors, so the status code stands alone and the address never appears."""
        if isinstance(exc, httpx.HTTPStatusError):
            return f"HTTP {exc.response.status_code}"
        text = f"{type(exc).__name__}: {exc}"
        if url and url in text:
            text = text.replace(url, "<the feed's address>")
        return text[:200]

    def status(self) -> dict[str, Any]:
        current = self.current_states()
        fetched_at = max((s.fetched_at for s in current.values()), default=0.0)
        return {
            "enabled": self.settings.enabled,
            "feeds": [
                current.get(f.name, FeedState(f.name)).to_dict() for f in self.settings.feeds
            ],
            "fetched_at": datetime.fromtimestamp(fetched_at)
            .astimezone()
            .isoformat(timespec="seconds")
            if fetched_at
            else None,
            "stale": self._stale(current),
        }

    # ------------------------------------------------------------------ reading
    def events(self, start: datetime, end: datetime) -> list[Occurrence]:
        """Occurrences overlapping [start, end) across every feed, sorted."""
        all_events = [ev for state in self.current_states().values() for ev in state.events]
        # in the user's zone, so the app and the model read the same clock as the user
        # (a Google feed hands out UTC; an all-day occurrence has no zone to convert)
        return [
            o
            if o.all_day
            else replace(o, start=o.start.astimezone(self.tz), end=o.end.astimezone(self.tz))
            for o in expand(all_events, start, end)
        ]

    def agenda(self, day: date, days: int = 1) -> list[Occurrence]:
        if days < 1:
            raise ValueError("an agenda needs at least one day")
        start, _ = day_bounds(day, self.tz)
        try:
            last = day + timedelta(days=days - 1)
        except OverflowError:
            raise ValueError(
                f"calendar window starting {day.isoformat()} cannot be represented: "
                f"{days} days would end after 9999-12-31"
            ) from None
        _, end = day_bounds(last, self.tz)
        return self.events(start, end)

    def search(
        self, query: str, around: date, days_back: int = 90, days_ahead: int = 180
    ) -> list[Occurrence]:
        if days_back < 0 or days_ahead < 0:
            raise ValueError("calendar search lookback and lookahead cannot be negative")
        try:
            first = around - timedelta(days=days_back)
            last = around + timedelta(days=days_ahead)
        except OverflowError:
            raise ValueError(
                f"calendar search around {around.isoformat()} cannot be represented: "
                "its rolling window runs outside the supported date range"
            ) from None
        start, _ = day_bounds(first, self.tz)
        _, end = day_bounds(last, self.tz)
        needle = query.strip().lower()
        return [
            o
            for o in self.events(start, end)
            if needle in o.summary.lower()
            or needle in o.location.lower()
            or needle in o.description.lower()
        ]

    def free_slots(
        self, day: date, min_minutes: int = 30, day_start: str = "09:00", day_end: str = "18:00"
    ) -> list[Slot]:
        """Gaps of at least ``min_minutes`` between timed events within the working hours."""
        h0, m0 = (int(p) for p in day_start.split(":"))
        h1, m1 = (int(p) for p in day_end.split(":"))
        base, _ = day_bounds(day, self.tz)
        # Compare instants, since a local hour can repeat or disappear.
        cursor = base.replace(hour=h0, minute=m0).astimezone(UTC)
        close = base.replace(hour=h1, minute=m1).astimezone(UTC)
        minimum = timedelta(minutes=min_minutes)
        busy = sorted(
            (o.start.astimezone(UTC), o.end.astimezone(UTC))
            for o in self.agenda(day)
            if not o.all_day and not o.transparent
        )
        slots: list[Slot] = []
        for b_start, b_end in busy:
            if b_start >= close:
                break
            if b_end <= cursor or b_end <= b_start:
                continue
            if b_start - cursor >= minimum:
                slots.append(Slot(cursor.astimezone(self.tz), b_start.astimezone(self.tz)))
            cursor = b_end
        if close - cursor >= minimum:
            slots.append(Slot(cursor.astimezone(self.tz), close.astimezone(self.tz)))
        return slots

    def render(self, items: list[Occurrence], today: date | None = None) -> str:
        """The agenda as the model (and the CLI) read it: grouped by day, local times."""
        if not items:
            return "(no events)"
        today = today or datetime.now(self.tz).date()
        out: list[str] = []
        current: date | None = None
        for o in items:
            local = o.start.astimezone(self.tz)
            d = local.date()
            if d != current:
                current = d
                tag = (
                    " (today)"
                    if d == today
                    else " (tomorrow)"
                    if d == today + timedelta(days=1)
                    else ""
                )
                out.append(f"{d:%a %Y-%m-%d}{tag}")
            if o.all_day:
                span = (
                    "all day"
                    if (o.end - o.start) <= timedelta(days=1)
                    else f"all day → {(o.end - timedelta(days=1)).astimezone(self.tz):%m-%d}"
                )
            else:
                end_local = o.end.astimezone(self.tz)
                end_txt = (
                    f"{end_local:%H:%M}" if end_local.date() == d else f"{end_local:%m-%d %H:%M}"
                )
                span = f"{local:%H:%M}–{end_txt}"
            bits = [f"  {span:<14} {o.summary}"]
            if o.location:
                bits.append(f"@ {o.location}")
            if o.calendar and len(self.settings.feeds) > 1:
                bits.append(f"[{o.calendar}]")
            out.append(" ".join(bits))
        return "\n".join(out)


__all__ = ["CalendarFeeds", "FeedState", "Slot"]
