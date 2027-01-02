"""What one person's agent may say to another's.

A ``note`` is words. The Sentinel asks about each one, and :meth:`PeerService.send_note`
then sends it to the fingerprint that was on the card or to nobody. Nothing a peer sends
starts the model or a tool: it is stored, and read when the owner's agent next looks.
"""

from __future__ import annotations

import json
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from nanomuse.config import PeersSettings
from nanomuse.logger import logger
from nanomuse.peers.store import Peer, PeerStore, invite_id
from nanomuse.peers.wire import MAX_BYTES, Identity, Message, b64, fingerprint, unb64
from nanomuse.peers.wire import verify as verify_signature

MAX_NOTE = 2000
PER_MINUTE = 30
_LOOPBACK = ("127.0.0.1", "localhost", "::1")


class PeerError(ValueError):
    """Something the owner should read: a refusal, an unknown name, a peer that is away."""


class PeerChanged(PeerError):
    """Removed or reconnected while a message to them was on its way out."""


class PeerAway(PeerError):
    """No answer: they may or may not have the message."""


class RateLimited(PeerError):
    pass


class PeerService:
    def __init__(
        self,
        settings: PeersSettings,
        data_dir: Path,
        own_url: str,
        redact: Callable[[str], str],
        audit: Callable[..., Any],
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.settings = settings
        self.own_url = (settings.url or own_url).rstrip("/")
        self.store = PeerStore(data_dir / "peers.db")
        self.identity = Identity.load(data_dir / "peers.key")
        self._redact = redact
        self._audit = audit
        self._transport = transport
        self._recent: dict[str, deque[float]] = {}

    # ------------------------------------------------------------------ pairing
    def invite(self) -> str:
        """A code for one person, good once and for a day."""
        card = {**self._card(), "token": self.store.new_invite(), "scoped": True}
        return b64(json.dumps(card).encode("utf-8"))

    async def accept(self, code: str) -> Peer:
        """Answer an invitation. The other person still has to approve."""
        peer, token = self.read_invite(code)
        known = self.store.get(peer.id)
        if known is None:
            peer = self.store.put(peer)
        elif known.status == "active":
            raise PeerError(f"already connected to {known.name}")
        elif (
            known.status == "waiting"
            and peer.pairing
            and known.pairing == peer.pairing
            and known.url == peer.url
        ):
            peer = known  # retry the same request, never replace a pending approval
        else:
            raise PeerError(f"request pending; cancel with nanomuse peers remove {known.id}")
        try:
            card: dict[str, Any] = {**self._card(), "token": token}
            if peer.pairing:
                card["scoped"] = True
            reply = await self._post(peer, "hello", card)
            if reply.kind != "ok":
                raise PeerError(f"{peer.name} refused the connection")
        except PeerAway as exc:
            # They may already have used the invitation. Keep our half cancellable.
            retry = "retry the same invitation or " if peer.pairing else ""
            raise PeerAway(f"{exc}; {retry}cancel with nanomuse peers remove {peer.id}") from exc
        except PeerChanged:
            raise
        except PeerError:
            # Approval can arrive while a retry is in flight. Never roll it back.
            if self.store.remove(peer.id, pairing=peer.pairing, status="waiting"):
                raise
        current = self.store.get(peer.id)
        if current == peer or current == replace(peer, status="active"):
            return current
        raise PeerChanged(f"the connection to {peer.name} changed while waiting for a reply")

    async def approve(self, peer: Peer) -> Peer:
        """Say yes to someone who used our invitation: the peer the owner was shown, not
        whoever has the name by now. Connected only once they answer ``ok``."""
        if peer.status != "asked" or self.store.get(peer.id) != peer:
            raise PeerChanged(f"not connected: {peer.name} changed, look again before approving")
        try:
            reply = await self._post(peer, "approved", {})
            if reply.kind != "ok":
                raise PeerError(f"{peer.name} refused the connection")
        except (PeerChanged, PeerAway):
            raise  # nothing was sent, or no answer came: the request stays, to try again
        except PeerError:
            self.store.remove(peer.id, pairing=peer.pairing)
            await self._hang_up(peer)
            raise
        if not self._connect(peer):
            await self._hang_up(peer)
            raise PeerChanged(f"not connected: {peer.name} changed before they answered")
        return self.peer(peer.id)

    async def remove(self, name: str) -> tuple[Peer, bool]:
        """Disconnect here at once, then tell them. False if they could not be told."""
        peer = self.peer(name, status=None)
        self._forget(peer)
        return peer, await self._hang_up(peer)

    def _connect(self, peer: Peer) -> bool:
        """Whether exactly this peer is connected now. An approval that is repeated, because
        the answer to the first was lost, is the same connection and is recorded once."""
        if self.store.activate(peer):
            self._audit("peer_permission", peer=peer.name, id=peer.id, change="connected")
            return True
        return self.store.get(peer.id) == replace(peer, status="active")

    def _forget(self, peer: Peer) -> None:
        if self.store.remove(peer.id, pairing=peer.pairing):
            self._audit("peer_permission", peer=peer.name, id=peer.id, change="removed")

    async def _hang_up(self, peer: Peer) -> bool:
        """They may count us as connected when we do not."""
        try:
            return (await self._post(peer, "bye", {})).kind == "ok"
        except PeerError as exc:
            logger.debug("peers: could not tell {} that we are not connected: {}", peer.name, exc)
            return False

    def peer(self, key: str, status: str | None = "active") -> Peer:
        """A peer by fingerprint or by name."""
        key = key.strip()
        return _ready(self.store.get(key) or self.store.named(key), key, status)

    # ------------------------------------------------------------------ telling
    async def send_note(self, peer_id: str, text: str) -> None:
        """Send words the owner approved, unchanged, to the peer they approved: by
        fingerprint, since the next person of that name is somebody else."""
        peer = _ready(self.store.get(peer_id), peer_id)
        if not text.strip() or len(text) > MAX_NOTE:
            raise PeerError(f"a note is 1 to {MAX_NOTE} characters")
        if self._redact(text) != text:
            self._log(peer, "out", "note", {"text": text}, "blocked")
            raise PeerError("not sent: it contains a secret from the vault")
        try:
            reply = await self._post(peer, "note", {"text": text})
        except PeerChanged:
            self._log(peer, "out", "note", {"text": text}, "blocked")
            raise
        except PeerError:
            # they may have it even so: the answer is what went missing
            self._log(peer, "out", "note", {"text": text}, "unconfirmed")
            raise
        if reply.kind != "ok":
            self._log(peer, "out", "note", {"text": text}, "refused")
            raise PeerError(f"{peer.name} did not take the note")
        self._log(peer, "out", "note", {"text": text}, "sent")

    # ------------------------------------------------------------------ receiving
    async def receive(self, envelope: Any) -> dict[str, Any]:
        """One envelope in, one sealed answer out. Raises for anyone we do not know."""
        sender = envelope.get("from") if isinstance(envelope, dict) else None
        peer = self.store.get(sender) if isinstance(sender, str) else None
        try:
            # a stranger's is checked too, against a key it cannot match, for equal work
            verify_signature(envelope, peer.sign if peer else self.identity.sign_public)
        except ValueError:
            # naming a peer proves nothing: until the signature fits, anyone is a stranger,
            # with the strangers' limit, or the limit would tell who is a peer
            peer = None
        if peer is None:
            self._limit("strangers")
            return self._hello(envelope)
        self._limit(peer.id)
        message = self.identity.decrypt(envelope)
        if not self.store.first_time(message.sender, message.id):
            raise PeerError("already received")
        if message.kind == "hello":
            return self._hello(envelope)
        return self.identity.seal(peer.id, peer.box, self._answer(peer, message), {}, re=message.id)

    def _hello(self, envelope: Any) -> dict[str, Any]:
        """Someone holding one of our invitations. They wait for our approval."""
        message = self.identity.decrypt(envelope)
        peer = _from_card(message.body, status="asked")
        if message.kind != "hello" or peer.id != message.sender:
            raise PeerError("unknown sender")
        verify_signature(envelope, peer.sign)
        known = self.store.get(peer.id)
        if (
            known is not None
            and known.status == "asked"
            and peer.pairing
            and known.pairing == peer.pairing
            and known.url == peer.url
        ):
            # A lost acknowledgement. Neither consume another invitation nor create
            # or approve a request: acknowledge the one that is still on screen.
            return self.identity.seal(peer.id, peer.box, "ok", {}, re=message.id)
        if not self.store.use_invite(str(message.body.get("token") or "")):
            raise PeerError("unknown invitation")
        if known is not None and known.status == "active":
            self._forget(known)  # they start over, so the old connection is over
        peer = self.store.put(peer)
        logger.info("peers: {} used an invitation and waits for approval", peer.name)
        return self.identity.seal(peer.id, peer.box, "ok", {}, re=message.id)

    def _answer(self, peer: Peer, message: Message) -> str:
        if message.body.get("pairing", "") != peer.pairing:
            # A previous connection is already gone. Acknowledge its removal only.
            return "ok" if message.kind == "bye" else "refused"
        if message.kind == "approved" and peer.status in ("waiting", "active"):
            return "ok" if self._connect(peer) else "refused"
        if message.kind == "bye":
            self._forget(peer)
            return "ok"
        text = message.body.get("text")
        if peer.status != "active" or message.kind != "note":
            return "refused"
        if not isinstance(text, str) or not 0 < len(text) <= MAX_NOTE:
            return "refused"
        self._log(peer, "in", "note", {"text": text}, "received")
        return "ok"

    # ------------------------------------------------------------------ transport
    async def _post(self, peer: Peer, kind: str, body: dict[str, Any]) -> Message:
        if kind != "hello" and peer.pairing:
            body = {**body, "pairing": peer.pairing}
        sealed = self.identity.seal(peer.id, peer.box, kind, body)
        data = json.dumps(sealed).encode("utf-8")

        async def outgoing() -> AsyncIterator[bytes]:
            # runs once the connection is open: the last moment before the words leave
            if kind != "bye" and self.store.get(peer.id) != peer:
                raise PeerChanged(f"not sent: the connection to {peer.name} changed")
            yield data

        # our own machine is never reached through a proxy (nanomuse/local_http.py)
        remote = urlsplit(peer.url).hostname not in _LOOPBACK
        raw = b""
        try:
            async with (
                httpx.AsyncClient(
                    timeout=20, transport=self._transport, trust_env=remote, follow_redirects=False
                ) as client,
                client.stream(
                    "POST",
                    f"{peer.url}/api/peers/inbox",
                    content=outgoing(),
                    headers={"Content-Type": "application/json", "Content-Length": str(len(data))},
                ) as response,
            ):
                if response.status_code != 200:
                    raise PeerError(f"{peer.name} refused the message ({response.status_code})")
                async for chunk in response.aiter_bytes():
                    raw += chunk
                    if len(raw) > MAX_BYTES:
                        raise PeerError(f"{peer.name} sent too long an answer")
        except httpx.HTTPError as exc:
            raise PeerAway(f"cannot reach {peer.name} ({type(exc).__name__})") from exc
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
    token = str(card.get("token") or "")
    return Peer(
        id=fingerprint(sign, box),
        name=" ".join(name.split())[:40].strip() or "peer",
        url=url,
        sign=sign,
        box=box,
        status=status,
        pairing=invite_id(token) if token and card.get("scoped") is True else "",
    )


def _ready(peer: Peer | None, key: str, status: str | None = "active") -> Peer:
    if peer is None:
        raise PeerError(f"no peer {key!r}")
    if status is not None and peer.status != status:
        state = {
            "waiting": "has not approved the connection yet",
            "asked": "is waiting for your approval: nanomuse peers approve",
            "active": "is already connected",
        }[peer.status]
        raise PeerError(f"{peer.name} {state}")
    return peer


__all__ = ["PeerChanged", "PeerError", "PeerService", "RateLimited"]
