from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from nanomuse.server.outbox import DeliveryOutbox


def _claim(store: DeliveryOutbox, key: str = "reminder:r_1:2026-10-23T09:00:00+00:00"):
    return store.claim(
        key,
        kind="reminder",
        source_id="r_1",
        occurrence="2026-10-23T09:00:00+00:00",
        thread="main",
        text="run it",
        label="Reminder: run it",
    )


def test_pending_delivery_recovers_from_a_crash_before_the_ack(tmp_path: Path):
    """Queue insertion and execution are deliberately outside SQLite: a crash after the
    claim, after the enqueue or during the run leaves the same durable pending row, and
    the next start replays it once."""
    path = tmp_path / "outbox.db"
    store = DeliveryOutbox(path)
    claimed = _claim(store)
    assert claimed is not None
    store.close()

    recovered = DeliveryOutbox(path)
    assert recovered.pending() == [claimed]
    assert _claim(recovered) is None, "the occurrence idempotency key is stable"
    recovered.close()


def test_completed_delivery_is_not_replayed_and_source_ack_can_resume(tmp_path: Path):
    path = tmp_path / "outbox.db"
    store = DeliveryOutbox(path)
    claimed = _claim(store)
    assert claimed is not None
    assert store.complete(claimed.id) == claimed
    store.close()

    recovered = DeliveryOutbox(path)
    assert recovered.pending() == []
    assert recovered.unfinalized() == [claimed]
    recovered.finalized(claimed.id)
    assert recovered.unfinalized() == []
    recovered.close()


def test_duplicate_claim_releases_the_write_lock(tmp_path: Path):
    path = tmp_path / "outbox.db"
    first = DeliveryOutbox(path)
    other = DeliveryOutbox(path)
    other._conn.execute("PRAGMA busy_timeout = 0")
    claimed = _claim(first, "reminder:r_1:first")
    assert claimed is not None

    assert _claim(first, "reminder:r_1:first") is None
    assert not first._conn.in_transaction, "a duplicate claim must not leave its INSERT open"

    second = _claim(other, "reminder:r_1:second")
    assert second is not None, "another connection can persist a different delivery immediately"
    assert first.get(claimed.id) == claimed
    row = first._conn.execute(
        "SELECT status, finalized FROM scheduled_deliveries WHERE id=?", (claimed.id,)
    ).fetchone()
    assert tuple(row) == ("pending", 0)
    assert {item.id for item in first.pending()} == {claimed.id, second.id}

    assert first.complete(claimed.id) == claimed
    assert _claim(first, "reminder:r_1:first") is None
    assert not first._conn.in_transaction, "a duplicate completed key must not leave a transaction"
    third = _claim(other, "reminder:r_1:third")
    assert third is not None
    row = first._conn.execute(
        "SELECT status, finalized FROM scheduled_deliveries WHERE id=?", (claimed.id,)
    ).fetchone()
    assert tuple(row) == ("done", 0)
    first.close()
    other.close()


def test_claim_only_rolls_back_its_own_transaction(tmp_path: Path):
    store = DeliveryOutbox(tmp_path / "outbox.db")
    store._conn.execute("BEGIN")
    store._conn.execute(
        "INSERT INTO pending_shadow_notices (run_id,thread,payload_json,created_at) "
        "VALUES ('run-1','main','{}','2026-01-01T00:00:00+00:00')"
    )

    claimed = _claim(store, "reminder:r_1:inside-caller")
    assert claimed is not None
    assert _claim(store, "reminder:r_1:inside-caller") is None
    assert store._conn.in_transaction, "claim must leave a caller-owned transaction open"
    store._conn.rollback()
    assert store.get(claimed.id) is None
    assert store.pending_shadow_notices() == []
    store.close()


def test_claim_propagates_integrity_errors_other_than_the_source_key(tmp_path: Path):
    store = DeliveryOutbox(tmp_path / "outbox.db")
    fixed_id = SimpleNamespace(hex="a" * 32)
    with patch("nanomuse.server.outbox.uuid.uuid4", return_value=fixed_id):
        first = _claim(store, "reminder:r_1:first")
        assert first is not None and first.id == "d_" + "a" * 32
        with pytest.raises(sqlite3.IntegrityError, match="scheduled_deliveries.id"):
            _claim(store, "reminder:r_1:different-key")
    assert not store._conn.in_transaction
    assert store.pending() == [first]
    store.close()
