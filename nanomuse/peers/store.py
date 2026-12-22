"""Who we are connected to, what each may learn, and every message in both directions."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nanomuse.peers.wire import MAX_SKEW_S
from nanomuse.private import keep_private

INVITE_TTL_S = 24 * 3600

_SCHEMA = """
CREATE TABLE IF NOT EXISTS peers (
    id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, url TEXT NOT NULL,
    sign TEXT NOT NULL, box TEXT NOT NULL, status TEXT NOT NULL,
    free_time INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (token TEXT PRIMARY KEY, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS seen (id TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS messages (
    n INTEGER PRIMARY KEY AUTOINCREMENT, peer TEXT NOT NULL,
    at TEXT NOT NULL, direction TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL,
    status TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Peer:
    id: str
    name: str
    url: str
    sign: str
    box: str
    #: ``waiting`` for their approval, ``asked`` for ours, or ``active``
    status: str
    #: whether they may ask when the owner is free; only the owner turns it on
    free_time: bool = False


@dataclass(frozen=True)
class Entry:
    at: str
    direction: str
    kind: str
    body: dict[str, Any]
    status: str


class PeerStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        keep_private(path)
        with self._db() as db:
            db.executescript(_SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        # a connection per call: the CLI and the server share this file
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    # ------------------------------------------------------------------ peers
    def peers(self) -> list[Peer]:
        with self._db() as db:
            return [_peer(r) for r in db.execute("SELECT * FROM peers ORDER BY name")]

    def get(self, key: str) -> Peer | None:
        """A peer by fingerprint or by name."""
        with self._db() as db:
            row = db.execute("SELECT * FROM peers WHERE id = ? OR name = ?", (key, key)).fetchone()
        return _peer(row) if row else None

    def put(self, peer: Peer) -> Peer:
        """Add or replace a peer; a name that is taken by someone else gets a number."""
        taken = {p.name.lower() for p in self.peers() if p.id != peer.id}
        name, n = peer.name, 2
        while name.lower() in taken:
            name, n = f"{peer.name} {n}", n + 1
        with self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO peers (id, name, url, sign, box, status, free_time)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (peer.id, name, peer.url, peer.sign, peer.box, peer.status, peer.free_time),
            )
        found = self.get(peer.id)
        assert found is not None
        return found

    def activate(self, peer_id: str) -> None:
        with self._db() as db:
            db.execute("UPDATE peers SET status = 'active' WHERE id = ?", (peer_id,))

    def share_free_time(self, peer_id: str, on: bool) -> None:
        with self._db() as db:
            db.execute("UPDATE peers SET free_time = ? WHERE id = ?", (on, peer_id))

    def remove(self, peer_id: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM peers WHERE id = ?", (peer_id,))

    # ------------------------------------------------------------------ invites and replay
    def new_invite(self) -> str:
        token = secrets.token_urlsafe(24)
        with self._db() as db:
            db.execute("DELETE FROM invites WHERE expires < ?", (time.time(),))
            db.execute(
                "INSERT INTO invites VALUES (?, ?)", (_hash(token), time.time() + INVITE_TTL_S)
            )
        return token

    def use_invite(self, token: str) -> bool:
        """True once per invitation, and only before it expires."""
        with self._db() as db:
            return (
                db.execute(
                    "DELETE FROM invites WHERE token = ? AND expires >= ?",
                    (_hash(token), time.time()),
                ).rowcount
                == 1
            )

    def first_time(self, sender: str, message_id: str) -> bool:
        """False for a message id this sender already used. Ids are kept until the envelope
        would be refused for its age."""
        now = time.time()
        with self._db() as db:
            db.execute("DELETE FROM seen WHERE at < ?", (now - 3 * MAX_SKEW_S,))
            return (
                db.execute(
                    "INSERT OR IGNORE INTO seen VALUES (?, ?)", (f"{sender}:{message_id}", now)
                ).rowcount
                == 1
            )

    # ------------------------------------------------------------------ transcript
    def log(self, peer: Peer, direction: str, kind: str, body: dict[str, Any], status: str) -> None:
        with self._db() as db:
            db.execute(
                "INSERT INTO messages (peer, at, direction, kind, body, status)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    peer.id,
                    datetime.now(UTC).isoformat(timespec="seconds"),
                    direction,
                    kind,
                    json.dumps(body, ensure_ascii=False),
                    status,
                ),
            )

    def transcript(self, peer_id: str, limit: int = 50) -> list[Entry]:
        with self._db() as db:
            rows = db.execute(
                "SELECT at, direction, kind, body, status FROM messages"
                " WHERE peer = ? ORDER BY n DESC LIMIT ?",
                (peer_id, limit),
            ).fetchall()
        return [Entry(**{**dict(r), "body": json.loads(r["body"])}) for r in reversed(rows)]


def _peer(row: sqlite3.Row) -> Peer:
    return Peer(**{**dict(row), "free_time": bool(row["free_time"])})


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


__all__ = ["Entry", "Peer", "PeerStore"]
