"""Durable hand-off of scheduled work to the in-memory thread queues."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nanomuse.logger import logger


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Delivery:
    id: str
    source_key: str
    kind: str
    source_id: str
    occurrence: str
    thread: str
    text: str
    label: str


class DeliveryOutbox:
    """A claimed occurrence stays pending until its agent run completes.

    Completed rows are retained as the idempotency key. ``finalized`` only means the
    source store's fired/check-in counters were advanced; recovery can finish that step.
    """

    def __init__(self, path: Path | str):
        self._conn = sqlite3.connect(str(path), timeout=5.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS scheduled_deliveries (
                id TEXT PRIMARY KEY,
                source_key TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL,
                source_id TEXT NOT NULL,
                occurrence TEXT NOT NULL,
                thread TEXT NOT NULL,
                text TEXT NOT NULL,
                label TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                finalized INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                completed_at TEXT NOT NULL DEFAULT ''
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pending_shadow_notices (
                run_id TEXT PRIMARY KEY,
                thread TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        self._conn.commit()

    def claim(
        self,
        source_key: str,
        *,
        kind: str,
        source_id: str,
        occurrence: str,
        thread: str,
        text: str,
        label: str,
    ) -> Delivery | None:
        delivery_id = "d_" + uuid.uuid4().hex
        # End our own write transaction even on a duplicate. Leave an enclosing
        # transaction under the caller's control.
        with nullcontext() if self._conn.in_transaction else self._conn:
            cur = self._conn.execute(
                "INSERT INTO scheduled_deliveries "
                "(id,source_key,kind,source_id,occurrence,thread,text,label,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(source_key) DO NOTHING",
                (
                    delivery_id,
                    source_key,
                    kind,
                    source_id,
                    occurrence,
                    thread,
                    text,
                    label,
                    _now(),
                ),
            )
        return self.get(delivery_id) if cur.rowcount else None

    def get(self, delivery_id: str) -> Delivery | None:
        row = self._conn.execute(
            "SELECT * FROM scheduled_deliveries WHERE id=?", (delivery_id,)
        ).fetchone()
        return self._delivery(row) if row else None

    def pending(self) -> list[Delivery]:
        rows = self._conn.execute(
            "SELECT * FROM scheduled_deliveries WHERE status='pending' ORDER BY created_at"
        ).fetchall()
        return [self._delivery(row) for row in rows]

    def _mark_done(self, delivery_id: str) -> bool:
        cur = self._conn.execute(
            "UPDATE scheduled_deliveries SET status='done', completed_at=? "
            "WHERE id=? AND status='pending'",
            (_now(), delivery_id),
        )
        return cur.rowcount == 1

    def complete(
        self,
        delivery_id: str,
        *,
        shadow_notice: tuple[str, str, dict[str, Any]] | None = None,
    ) -> Delivery | None:
        with self._conn:
            if self._mark_done(delivery_id) and shadow_notice is not None:
                run_id, thread_id, payload = shadow_notice
                # Retry the optional insert once. Never replay completed work just
                # because a notice could not be stored. Real delivery errors propagate.
                for _ in range(2):
                    try:
                        self._conn.execute(
                            "INSERT OR IGNORE INTO pending_shadow_notices "
                            "(run_id, thread, payload_json, created_at) VALUES (?,?,?,?)",
                            (run_id, thread_id, json.dumps(payload, ensure_ascii=False), _now()),
                        )
                        break
                    except (sqlite3.Error, TypeError, ValueError) as exc:
                        logger.warning("could not store goal shadow notice {}: {}", run_id, exc)
                        # SQLite can roll back the entire transaction on a write error.
                        if not self._conn.in_transaction and not self._mark_done(delivery_id):
                            break
        return self.get(delivery_id)

    def pending_shadow_notices(self) -> list[tuple[str, str, dict[str, Any]]]:
        rows = self._conn.execute(
            "SELECT run_id, thread, payload_json FROM pending_shadow_notices ORDER BY created_at"
        ).fetchall()
        out: list[tuple[str, str, dict[str, Any]]] = []
        corrupt_ids: list[str] = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except (ValueError, TypeError, RecursionError) as exc:
                logger.warning("dropping corrupt pending shadow notice {}: {}", row["run_id"], exc)
                corrupt_ids.append(row["run_id"])
                continue
            if isinstance(payload, dict):
                out.append((row["run_id"], row["thread"], payload))
            else:
                logger.warning("dropping non-object pending shadow notice {}", row["run_id"])
                corrupt_ids.append(row["run_id"])
        if corrupt_ids:
            with self._conn:
                self._conn.executemany(
                    "DELETE FROM pending_shadow_notices WHERE run_id=?",
                    [(rid,) for rid in corrupt_ids],
                )
        return out

    @contextmanager
    def shadow_notice_tx(self, run_id: str) -> Iterator[bool]:
        """Serialize shadow notice flush across instances sharing this outbox DB."""
        if self._conn.in_transaction:
            self._conn.commit()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT 1 FROM pending_shadow_notices WHERE run_id=?", (run_id,)
            ).fetchone()
            yield row is not None
            if self._conn.in_transaction:
                self._conn.execute("COMMIT")
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK")
            raise

    def clear_shadow_notice(self, run_id: str, *, commit: bool = True) -> None:
        self._conn.execute("DELETE FROM pending_shadow_notices WHERE run_id=?", (run_id,))
        if commit:
            self._conn.commit()

    def unfinalized(self) -> list[Delivery]:
        rows = self._conn.execute(
            "SELECT * FROM scheduled_deliveries WHERE status='done' AND finalized=0 "
            "ORDER BY completed_at"
        ).fetchall()
        return [self._delivery(row) for row in rows]

    def finalized(self, delivery_id: str) -> None:
        self._conn.execute(
            "UPDATE scheduled_deliveries SET finalized=1 WHERE id=? AND status='done'",
            (delivery_id,),
        )
        self._conn.commit()

    def was_finalized(self, source_key: str, *, since: str) -> bool:
        """Ignore earlier deliveries if a deleted source's short ID has been reused."""
        row = self._conn.execute(
            "SELECT 1 FROM scheduled_deliveries WHERE source_key=? AND created_at>=? "
            "AND status='done' AND finalized=1",
            (source_key, since),
        ).fetchone()
        return row is not None

    def close(self) -> None:
        self._conn.close()

    @staticmethod
    def _delivery(row: sqlite3.Row) -> Delivery:
        return Delivery(
            id=row["id"],
            source_key=row["source_key"],
            kind=row["kind"],
            source_id=row["source_id"],
            occurrence=row["occurrence"],
            thread=row["thread"],
            text=row["text"],
            label=row["label"],
        )


__all__ = ["Delivery", "DeliveryOutbox"]
