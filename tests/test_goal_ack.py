from pathlib import Path

import pytest

from nanomuse.goals import Goal, GoalStore


@pytest.mark.parametrize("cadence", ["weekly mon 09:00", ""])
def test_stale_check_in_ack_does_not_overwrite_a_cadence_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cadence: str
) -> None:
    path = tmp_path / "goals.db"
    a = GoalStore(path)
    b = GoalStore(path)
    goal = a.create("Walk every day", check_in="daily 08:00")
    occurrence = goal.next_check_in
    assert occurrence
    read = a.get
    expected: dict[str, str] = {}

    def read_then_change(key: str) -> Goal | None:
        # Pause A after its read. B commits a new cadence through its own connection.
        snapshot = read(key)
        monkeypatch.setattr(a, "get", read)
        changed = b.update(key, check_in=cadence)
        assert changed is not None
        expected["next"] = changed.next_check_in
        return snapshot

    monkeypatch.setattr(a, "get", read_then_change)
    result = a.mark_checked_in(goal.id, occurrence=occurrence)
    saved = b.get(goal.id)
    assert saved is not None and result == saved
    assert saved.check_in == cadence
    assert saved.next_check_in == expected["next"]
    a.close()
    b.close()
