from datetime import datetime, timedelta
from pathlib import Path

import pytest

from nanomuse.reminders import ReminderStore


@pytest.mark.parametrize(
    ("elapsed", "days"),
    [
        (timedelta(minutes=-5), 1),
        (timedelta(), 1),
        (timedelta(minutes=30), 1),
        (timedelta(days=3, hours=1), 4),
    ],
)
def test_routine_advances_past_both_the_slot_and_completion(tmp_path: Path, elapsed, days):
    store = ReminderStore(tmp_path / "r.db")
    item = store.create("stretch", repeat="daily 08:00")
    slot = datetime.fromisoformat(item.next_at)
    finished = slot + elapsed
    fired = store.mark_fired(item.id, finished, occurrence=item.next_at)
    assert fired is not None and fired.status == "active" and fired.fired == 1
    assert datetime.fromisoformat(fired.last_fired_at) == finished
    following = datetime.fromisoformat(fired.next_at).astimezone()
    assert following.date() == slot.astimezone().date() + timedelta(days=days)
    assert (following.hour, following.minute) == (8, 0)
    assert store.due(slot) == []
    assert store.due(following) == [fired]
    assert store.mark_fired(item.id, finished, occurrence=item.next_at) == fired
    store.close()


def test_without_a_slot_the_schedule_still_starts_at_completion(tmp_path: Path):
    store = ReminderStore(tmp_path / "r.db")
    item = store.create("stretch", repeat="daily 08:00")
    early = datetime.fromisoformat(item.next_at) - timedelta(minutes=5)
    fired = store.mark_fired(item.id, early)
    assert fired is not None and fired.next_at == item.next_at
    store.close()
