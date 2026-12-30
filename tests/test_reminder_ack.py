from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nanomuse.reminders import ReminderStore


@pytest.mark.parametrize("repeating", [False, True])
@pytest.mark.parametrize("action", ["cancel", "delete", "ack"])
def test_stale_ack_does_not_overwrite_another_writer(
    tmp_path: Path, monkeypatch, repeating, action
):
    path = tmp_path / "r.db"
    a = ReminderStore(path)
    b = ReminderStore(path)
    item = (
        a.create("call", repeat="daily 08:00")
        if repeating
        else a.create("call", at="2099-01-01 08:00")
    )
    slot = datetime.fromisoformat(item.next_at)
    read = a.get

    def read_then_change(key: str):
        # Pause A after its first read. B commits through a separate connection.
        snapshot = read(key)
        monkeypatch.setattr(a, "get", read)
        if action == "cancel":
            assert b.cancel(key) is not None
        elif action == "delete":
            assert b.delete(key)
        else:
            assert b.mark_fired(key, slot, occurrence=item.next_at) is not None
        return snapshot

    monkeypatch.setattr(a, "get", read_then_change)
    result = a.mark_fired(item.id, slot + timedelta(minutes=1), occurrence=item.next_at)
    saved = b.get(item.id)
    if action == "delete":
        assert result is None and saved is None
    elif action == "cancel":
        assert result is None and saved is not None
        assert (saved.status, saved.fired, saved.next_at, saved.last_fired_at) == (
            "cancelled",
            0,
            "",
            "",
        )
    else:
        assert saved is not None and saved.fired == 1
        assert datetime.fromisoformat(saved.last_fired_at) == slot.astimezone(UTC)
        assert saved.status == ("active" if repeating else "done")
        assert result == (saved if repeating else None)
        assert a.mark_fired(item.id, slot, occurrence=item.next_at) == result
        assert b.get(item.id) == saved
    a.close()
    b.close()
