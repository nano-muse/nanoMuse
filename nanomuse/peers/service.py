"""What one person's agent may say to another's.

There are two kinds of message. A ``free_time`` question is answered here, by code, with
gaps of time and nothing else, and only while the owner shares free time with that peer. A
``note`` is words: the Sentinel asks about each one, and :meth:`PeerService.send_note` then
refuses those that quote the calendar or the vault. Nothing a peer sends starts the model
or a tool: it is stored, and read when the owner's agent next looks.
"""

from __future__ import annotations

import json
import re
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from nanomuse.calendar import CalendarFeeds
from nanomuse.config import PeersSettings
from nanomuse.logger import logger
from nanomuse.peers.store import Peer, PeerStore
from nanomuse.peers.wire import MAX_BYTES, Identity, Message, b64, fingerprint, unb64
from nanomuse.peers.wire import verify as verify_signature

MAX_NOTE = 2000
MAX_WINDOW = timedelta(days=7)
MAX_AHEAD = timedelta(days=60)
PER_MINUTE = 30
#: the part of a day free time is looked for in, local time
DAY_START, DAY_END = "08:00", "22:00"
_LOOPBACK = ("127.0.0.1", "localhost", "::1")

Slots = list[tuple[datetime, datetime]]


class PeerError(ValueError):
    """Something the owner should read: a refusal, an unknown name, a peer that is away."""


class RateLimited(PeerError):
    pass


class PeerService:
    def __init__(
        self,
        settings: PeersSettings,
        data_dir: Path,
        calendar: CalendarFeeds,
        own_url: str,
        redact: Callable[[str], str],
        audit: Callable[..., Any],
        permit: Callable[[Peer], bool] = lambda peer: False,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.settings = settings
        self.calendar = calendar
        self.own_url = (settings.url or own_url).rstrip("/")
        self.store = PeerStore(data_dir / "peers.db")
        self.identity = Identity.load(data_dir / "peers.key")
        self._redact = redact
        self._audit = audit
        # asked before free time is worked out for a peer; without a Sentinel, never
        self._permit = permit
        self._transport = transport
        self._recent: dict[str, deque[float]] = {}

    # ------------------------------------------------------------------ pairing
    def invite(self) -> str:
        """A code for one person, good once and for a day."""
        return b64(json.dumps({**self._card(), "token": self.store.new_invite()}).encode("utf-8"))

    async def accept(self, code: str) -> Peer:
        """Answer an invitation. The other person still has to approve."""
        peer, token = self.read_invite(code)
        known = self.store.get(peer.id)
        if known is not None and known.status == "active":
            raise PeerError(f"already connected to {known.name}")
        peer = self.store.put(peer)
        try:
            await self._post(peer, "hello", {**self._card(), "token": token})
        except PeerError:
            self.store.remove(peer.id)
            raise
        return peer

    async def approve(self, name: str) -> Peer:
        """Say yes to someone who used our invitation. This shares nothing yet."""
        peer = self.peer(name, status="asked")
        await self._post(peer, "approved", {})
        self.store.activate(peer.id)
        self._audit("peer_permission", peer=peer.name, id=peer.id, change="connected")
        return self.peer(peer.id)

    def share_free_time(self, name: str, on: bool) -> Peer:
        """The owner's standing permission for one peer, read again for every question."""
        peer = self.peer(name)
        self.store.share_free_time(peer.id, on)
        change = "free time on" if on else "free time off"
        self._audit("peer_permission", peer=peer.name, id=peer.id, change=change)
        return self.peer(peer.id)

    def remove(self, name: str) -> Peer:
        peer = self.peer(name, status=None)
        self.store.remove(peer.id)
        self._audit("peer_permission", peer=peer.name, id=peer.id, change="removed")
        return peer

    def peer(self, name: str, status: str | None = "active") -> Peer:
        found = self.store.get(str(name or "").strip())
        if found is None:
            raise PeerError(f"no peer called {name!r}")
        if status is not None and found.status != status:
            state = {
                "waiting": "has not approved the connection yet",
                "asked": "is waiting for your approval: nanomuse peers approve",
                "active": "is already connected",
            }[found.status]
            raise PeerError(f"{found.name} {state}")
        return found

    # ------------------------------------------------------------------ asking and telling
    async def ask_free(self, name: str, start: datetime, end: datetime, minutes: int) -> Slots:
        """When ``name`` is free between two moments."""
        peer = self.peer(name)
        body = {"start": start.isoformat(), "end": end.isoformat(), "minutes": minutes}
        _window(body)
        reply = await self._exchange(peer, "free_time", body)
        if reply.kind == "refused":
            raise PeerError(f"{peer.name} did not share free time")
        if reply.kind != "slots":
            raise PeerError(f"{peer.name} sent an answer this version does not understand")
        return _slots(reply.body, start, end)

    async def own_free(self, start: datetime, end: datetime, minutes: int) -> Slots | None:
        """Our own gaps, by the rule peers get; None when the calendar cannot say."""
        feeds = self.calendar
        if not feeds.configured:
            return None
        await feeds.refresh()
        if any(state.error for state in feeds.states.values()):
            # a calendar that failed to load looks empty, and empty would read as free
            return None
        out: Slots = []
        day, last = start.astimezone(feeds.tz).date(), end.astimezone(feeds.tz).date()
        while day <= last:
            # an all-day event may be a holiday or a birthday: not offered as free
            if not any(o.all_day for o in feeds.agenda(day)):
                for slot in feeds.free_slots(day, minutes, DAY_START, DAY_END):
                    a, b = max(slot.start, start), min(slot.end, end)
                    if b - a >= timedelta(minutes=minutes):
                        out.append((a, b))
            day += timedelta(days=1)
        return out

    async def send_note(self, name: str, text: str) -> None:
        """Send words the owner approved, unless they break the rules approval cannot lift."""
        peer = self.peer(name)
        text = text.strip()
        if not text or len(text) > MAX_NOTE:
            raise PeerError(f"a note is 1 to {MAX_NOTE} characters")
        if reason := await self._why_not(text):
            self._log(peer, "out", "note", {"text": text}, "blocked")
            raise PeerError(f"not sent: {reason}")
        reply = await self._exchange(peer, "note", {"text": text})
        if reply.kind != "ok":
            raise PeerError(f"{peer.name} did not take the note")

    async def _why_not(self, text: str) -> str:
        if self._redact(text) != text:
            return "it contains a secret from the vault"
        if self.calendar.configured:
            await self.calendar.refresh()
            now = datetime.now(self.calendar.tz)
            said = _plain(text)
            for event in self.calendar.events(now - timedelta(days=90), now + timedelta(days=180)):
                if any(
                    _telling(detail) and _plain(detail) in said
                    for detail in (event.summary, event.location)
                ):
                    return "it quotes the title or place of an event in your calendar"
        return ""

    # ------------------------------------------------------------------ receiving
    async def receive(self, envelope: Any) -> dict[str, Any]:
        """One envelope in, one sealed answer out. Raises for anyone we do not know."""
        sender = envelope.get("from") if isinstance(envelope, dict) else None
        peer = self.store.get(sender) if isinstance(sender, str) else None
        if peer is not None and peer.id != sender:
            peer = None  # matched by name: only a fingerprint identifies a sender
        if peer is None:
            self._limit("strangers")
            return self._hello(envelope)
        verify_signature(envelope, peer.sign)
        self._limit(peer.id)
        message = self.identity.decrypt(envelope)
        if not self.store.first_time(message.sender, message.id):
            raise PeerError("already received")
        if message.kind == "hello":
            return self._hello(envelope)
        kind, body = await self._answer(peer, message)
        return self.identity.seal(peer.id, peer.box, kind, body, re=message.id)

    def _hello(self, envelope: Any) -> dict[str, Any]:
        """Someone holding one of our invitations. They wait for our approval."""
        message = self.identity.decrypt(envelope)
        peer = _from_card(message.body, status="asked")
        if message.kind != "hello" or peer.id != message.sender:
            raise PeerError("unknown sender")
        verify_signature(envelope, peer.sign)
        if not self.store.use_invite(str(message.body.get("token") or "")):
            raise PeerError("unknown invitation")
        peer = self.store.put(peer)
        logger.info("peers: {} used an invitation and waits for approval", peer.name)
        return self.identity.seal(peer.id, peer.box, "ok", {}, re=message.id)

    async def _answer(self, peer: Peer, message: Message) -> tuple[str, dict[str, Any]]:
        if message.kind == "approved" and peer.status in ("waiting", "active"):
            self.store.activate(peer.id)
            return "ok", {}
        if peer.status != "active":
            return "refused", {}
        if message.kind == "note":
            text = message.body.get("text")
            if not isinstance(text, str) or not 0 < len(text) <= MAX_NOTE:
                return "refused", {}
            self._log(peer, "in", "note", {"text": text}, "received")
            return "ok", {}
        if message.kind == "free_time":
            try:
                start, end, minutes = _window(message.body)
            except PeerError:
                return "refused", {}
            asked = {"start": start.isoformat(), "end": end.isoformat(), "minutes": minutes}
            self._log(peer, "in", "free_time", asked, "received")
            may = peer.free_time and self._permit(peer)
            slots = await self.own_free(start, end, minutes) if may else None
            if slots is None:
                self._log(peer, "out", "refused", {}, "sent")
                return "refused", {}
            body = {"slots": [[a.isoformat(), b.isoformat()] for a, b in slots]}
            self._log(peer, "out", "slots", body, "sent")
            return "slots", body
        return "refused", {}

    # ------------------------------------------------------------------ transport
    async def _exchange(self, peer: Peer, kind: str, body: dict[str, Any]) -> Message:
        """A logged message and its logged answer."""
        try:
            reply = await self._post(peer, kind, body)
        except PeerError:
            # they may have it even so: the answer is what went missing
            self._log(peer, "out", kind, body, "unconfirmed")
            raise
        self._log(peer, "out", kind, body, "sent")
        if reply.kind != "ok":
            self._log(peer, "in", reply.kind, reply.body, "received")
        return reply

    async def _post(self, peer: Peer, kind: str, body: dict[str, Any]) -> Message:
        sealed = self.identity.seal(peer.id, peer.box, kind, body)
        # our own machine is never reached through a proxy (nanomuse/local_http.py)
        remote = urlsplit(peer.url).hostname not in _LOOPBACK
        raw = b""
        try:
            async with (
                httpx.AsyncClient(
                    timeout=20, transport=self._transport, trust_env=remote, follow_redirects=False
                ) as client,
                client.stream("POST", f"{peer.url}/api/peers/inbox", json=sealed) as response,
            ):
                if response.status_code != 200:
                    raise PeerError(f"{peer.name} refused the message ({response.status_code})")
                async for chunk in response.aiter_bytes():
                    raw += chunk
                    if len(raw) > MAX_BYTES:
                        raise PeerError(f"{peer.name} sent too long an answer")
        except httpx.HTTPError as exc:
            raise PeerError(f"cannot reach {peer.name} ({type(exc).__name__})") from exc
        try:
            envelope = json.loads(raw)
            verify_signature(envelope, peer.sign)
            reply = self.identity.decrypt(envelope)
        except ValueError as exc:
            raise PeerError(f"the answer was not from {peer.name}") from exc
        if reply.sender != peer.id or reply.re != sealed["id"]:
            raise PeerError(f"the answer was not {peer.name}'s to this message")
        return reply

    # ------------------------------------------------------------------ helpers
    def _card(self) -> dict[str, str]:
        return {
            "name": self.settings.name or "nanoMuse",
            "url": self.own_url,
            "sign": self.identity.sign_public,
            "box": self.identity.box_public,
        }

    def read_invite(self, code: str) -> tuple[Peer, str]:
        """Who an invitation is from and its token, before anything is sent."""
        try:
            card = json.loads(unb64("".join(code.split())))
            peer = _from_card(card, status="waiting")
        except ValueError as exc:
            raise PeerError("that is not an invitation") from exc
        if peer.id == self.identity.id:
            raise PeerError("that is your own invitation")
        return peer, str(card.get("token") or "")

    def _limit(self, key: str) -> None:
        now = time.monotonic()
        recent = self._recent.setdefault(key, deque())
        while recent and now - recent[0] > 60:
            recent.popleft()
        if len(recent) >= PER_MINUTE:
            raise RateLimited("too many messages")
        recent.append(now)

    def _log(
        self, peer: Peer, direction: str, kind: str, body: dict[str, Any], status: str
    ) -> None:
        self.store.log(peer, direction, kind, body, status)
        self._audit("peer_message", peer=peer.name, way=direction, kind=kind, status=status)


def _from_card(card: Any, status: str) -> Peer:
    if not isinstance(card, dict):
        raise PeerError("malformed card")
    url = str(card.get("url") or "").rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.query:
        raise PeerError("malformed address")
    # the name is the other side's text and is shown in a terminal and to the model
    name = "".join(c for c in str(card.get("name") or "") if c.isalnum() or c in " .'-_")
    sign, box = str(card.get("sign") or ""), str(card.get("box") or "")
    return Peer(
        id=fingerprint(sign, box),
        name=" ".join(name.split())[:40].strip() or "peer",
        url=url,
        sign=sign,
        box=box,
        status=status,
    )


def _moment(value: Any) -> datetime:
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise PeerError("malformed time") from exc
    if moment.tzinfo is None:
        raise PeerError("a time needs its zone")
    return moment


def _window(body: dict[str, Any]) -> tuple[datetime, datetime, int]:
    start, end, minutes = _moment(body.get("start")), _moment(body.get("end")), body.get("minutes")
    now = datetime.now(UTC)
    if type(minutes) is not int or not 15 <= minutes <= 480:
        raise PeerError("minutes is 15 to 480")
    if not timedelta(0) < end - start <= MAX_WINDOW:
        raise PeerError("ask about at most seven days")
    if end < now or start > now + MAX_AHEAD:
        raise PeerError("ask about the next sixty days")
    return start, end, minutes


def _slots(body: dict[str, Any], start: datetime, end: datetime) -> Slots:
    raw = body.get("slots")
    if not isinstance(raw, list) or len(raw) > 200:
        raise PeerError("malformed answer")
    out: Slots = []
    for pair in raw:
        if not isinstance(pair, list) or len(pair) != 2:
            raise PeerError("malformed answer")
        a, b = max(_moment(pair[0]), start), min(_moment(pair[1]), end)
        if a < b:
            out.append((a, b))
    return sorted(out)


def common(ours: Slots, theirs: Slots, minutes: int) -> Slots:
    """The stretches of at least ``minutes`` that are in both."""
    out = [(max(a, c), min(b, d)) for a, b in ours for c, d in theirs]
    return sorted((a, b) for a, b in out if b - a >= timedelta(minutes=minutes))


def day_window(day: date, tz: Any) -> tuple[datetime, datetime]:
    start = datetime.combine(day, datetime.min.time(), tzinfo=tz)
    return start, start + timedelta(days=1)


def _plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def _telling(detail: str) -> bool:
    """Whether a title says enough to give an event away. "Dinner" alone does not, and
    refusing the word would make planning one impossible."""
    plain = _plain(detail)
    return " " in plain or (len(plain) >= 4 and not plain.isascii())


__all__ = ["PeerError", "PeerService", "RateLimited", "common", "day_window"]
