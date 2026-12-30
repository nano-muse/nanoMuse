import asyncio
import re
import sqlite3
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from nanomuse.reminders import ReminderStore, parse_when
from nanomuse.tools import Reminders


def test_short_reminder_id_collision_retries_without_touching_the_existing_row(tmp_path: Path):
    path = tmp_path / "r.db"
    store = ReminderStore(path)
    with patch("nanomuse.reminders.store.uuid.uuid4", return_value=SimpleNamespace(hex="0" * 32)):
        old = store.create("old text", at="2099-01-01 00:00", thread="old-thread")
    same_prefix_one = SimpleNamespace(hex=old.id[2:] + "1" * 26)
    same_prefix_two = SimpleNamespace(hex=old.id[2:] + "2" * 26)
    unique = SimpleNamespace(hex="abc123" + "3" * 26)
    changes: list[int] = []
    tool = Reminders(store=store)
    tool.thread_of = lambda: "new-thread"
    tool.on_change = lambda: changes.append(1)

    with patch(
        "nanomuse.reminders.store.uuid.uuid4",
        side_effect=[same_prefix_one, same_prefix_two, unique],
    ) as uuid4:
        result = asyncio.run(tool.execute(action="create", text="new text", at="2099-01-02 00:00"))

    assert result.ok
    assert uuid4.call_count == 3
    assert store.get(old.id) == old
    active = store.list("active")
    assert len(active) == 2
    new = next(item for item in active if item.id != old.id)
    assert re.fullmatch(r"r_[0-9a-f]{6}", new.id)
    assert new.id == "r_abc123"
    assert (new.text, new.thread) == ("new text", "new-thread")
    assert new.next_at == parse_when("2099-01-02 00:00").astimezone(UTC).isoformat(
        timespec="seconds"
    )
    assert changes == [1]
    store.close()


def test_repeated_short_id_collisions_fail_bounded_and_leave_the_database_writable(
    tmp_path: Path,
):
    path = tmp_path / "r.db"
    store = ReminderStore(path)
    old = store.create("old text", at="2099-01-01 00:00")
    fixed = SimpleNamespace(hex=old.id[2:] + "f" * 26)

    with patch("nanomuse.reminders.store.uuid.uuid4", return_value=fixed) as uuid4:
        with pytest.raises(sqlite3.IntegrityError):
            store.create("never inserted", at="2099-01-02 00:00")

    assert uuid4.call_count == 5
    assert not store._conn.in_transaction
    assert [item.id for item in store.list("active")] == [old.id]
    other = ReminderStore(path)
    other._conn.execute("PRAGMA busy_timeout=0")
    created = other.create("from another connection", at="2099-01-03 00:00")
    assert other.get(created.id) == created
    other.close()
    store.close()


def test_reminder_insert_errors_other_than_an_id_collision_still_propagate(tmp_path: Path):
    store = ReminderStore(tmp_path / "r.db")
    store._conn.execute(
        "CREATE TRIGGER reject_blocked BEFORE INSERT ON reminders "
        "WHEN NEW.text = 'blocked' BEGIN SELECT RAISE(ABORT, 'rejected by test'); END"
    )
    store._conn.commit()

    with patch(
        "nanomuse.reminders.store.uuid.uuid4", return_value=SimpleNamespace(hex="a" * 32)
    ) as draw:
        with pytest.raises(sqlite3.IntegrityError, match="rejected by test"):
            store.create("blocked", at="2099-01-01 00:00")
        assert draw.call_count == 1

    assert not store._conn.in_transaction
    assert store.list(None) == []
    store.close()


def test_id_exhaustion_leaves_a_callers_transaction_intact(tmp_path: Path):
    store = ReminderStore(tmp_path / "r.db")
    old = store.create("existing", at="2099-01-01 00:00")
    store._conn.execute("BEGIN")
    store._conn.execute("UPDATE reminders SET text='pending' WHERE id=?", (old.id,))
    fixed = SimpleNamespace(hex=old.id[2:] + "e" * 26)
    with patch("nanomuse.reminders.store.uuid.uuid4", return_value=fixed):
        with pytest.raises(sqlite3.IntegrityError):
            store.create("duplicate", at="2099-01-02 00:00")
    assert store._conn.in_transaction
    assert store.get(old.id).text == "pending"
    store._conn.rollback()
    assert store.get(old.id) == old
    store.close()
