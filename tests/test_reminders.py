from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from nanomuse.reminders import ReminderStore, parse_when
from nanomuse.schema import RiskLevel
from nanomuse.tools import Reminders


def test_parse_when_reads_what_the_model_writes():
    assert parse_when("2026-09-23 18:00") == datetime(2026, 9, 23, 18, 0).astimezone()
    assert parse_when("2026-09-23T18:00") == datetime(2026, 9, 23, 18, 0).astimezone()
    assert parse_when("2026-09-23 18:00:30") == datetime(2026, 9, 23, 18, 0, 30).astimezone()
    # an explicit offset is kept
    assert parse_when("2026-09-23T18:00:00+02:00").utcoffset() == timedelta(hours=2)
    assert parse_when("tomorrow at six") is None
    assert parse_when("") is None


def test_reminders_fire_once_and_routines_repeat(tmp_path: Path):
    store = ReminderStore(tmp_path / "r.db")
    with pytest.raises(ValueError):
        store.create("call mum", at="yesterday")
    with pytest.raises(ValueError):
        store.create("call mum", at="2020-01-01 10:00")  # in the past
    with pytest.raises(ValueError):
        store.create("standup", repeat="every other tuesday")
    with pytest.raises(ValueError):
        store.create("   ", at="2999-01-01 10:00")

    soon = (datetime.now().astimezone() + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M")
    once = store.create("call mum", at=soon, thread="t_1")
    assert once.kind == "remind" and once.status == "active" and not once.repeating
    assert once.thread == "t_1"
    assert datetime.fromisoformat(once.next_at) > datetime.now(UTC)
    assert store.due() == []
    later = datetime.now(UTC) + timedelta(minutes=10)
    assert [r.id for r in store.due(later)] == [once.id]
    fired = store.mark_fired(once.id, later)
    assert fired.status == "done" and fired.next_at == "" and fired.fired == 1
    assert store.due(later + timedelta(days=1)) == []
    # a finished one-off shows in the full list, not the active one
    assert store.list("active") == []
    assert [r.id for r in store.list(None)] == [once.id]
    assert store.mark_fired(once.id) is None  # already done

    routine = store.create("summarise unread email", repeat="daily 08:00", kind="task")
    assert routine.repeating and routine.kind == "task"
    first = datetime.fromisoformat(routine.next_at)
    fired = store.mark_fired(routine.id, first + timedelta(seconds=30), occurrence=routine.next_at)
    assert fired.status == "active" and fired.fired == 1
    following = datetime.fromisoformat(fired.next_at).astimezone()
    assert following.date() == first.astimezone().date() + timedelta(days=1)
    assert (following.hour, following.minute) == (8, 0)
    # A crash after the source update but before the outbox acknowledgement replays this
    # call. The occurrence key keeps the cadence and count from advancing a second time.
    replayed = store.mark_fired(
        routine.id, first + timedelta(seconds=30), occurrence=routine.next_at
    )
    assert replayed.next_at == fired.next_at and replayed.fired == 1
    # "at" is ignored for routines: the cadence decides
    weekly = store.create("weekly review", at="2020-01-01 10:00", repeat="weekly mon 09:00")
    assert datetime.fromisoformat(weekly.next_at).astimezone().weekday() == 0

    # cancel: only active items, and never twice
    cancelled = store.cancel(routine.id)
    assert cancelled.status == "cancelled" and cancelled.next_at == ""
    assert store.cancel(routine.id) is None
    assert store.cancel("r_nope") is None
    assert [r.id for r in store.list("active")] == [weekly.id]
    assert store.delete(weekly.id) and store.get(weekly.id) is None
    assert store.list("active") == []
    assert once.render().startswith(f"[{once.id}] ") and "call mum" in once.render()
    store.close()


def test_reminders_tool(tmp_path: Path):
    store = ReminderStore(tmp_path / "r.db")
    changes: list[int] = []
    tool = Reminders(store=store)
    tool.thread_of = lambda: "t_9"
    tool.on_change = lambda: changes.append(1)

    run = asyncio.run
    r = run(tool.execute(action="create", text="call mum"))
    assert not r.ok and "at" in (r.error or "")
    r = run(tool.execute(action="create", text="call mum", at="not a time"))
    assert not r.ok and "could not read" in (r.error or "")

    soon = (datetime.now().astimezone() + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
    r = run(tool.execute(action="create", text="call mum", at=soon))
    assert r.ok and r.output.startswith("Reminder set.") and changes == [1]
    item = store.list("active")[0]
    assert item.thread == "t_9" and item.kind == "remind"

    r = run(
        tool.execute(action="create", text="check the weather", repeat="daily 07:00", kind="task")
    )
    assert r.ok and r.output.startswith("Routine set.")
    r = run(tool.execute(action="list"))
    assert "call mum" in r.output and "daily 07:00" in r.output
    r = run(tool.execute(action="cancel", reminder_id=item.id))
    assert r.ok and r.output.startswith("Cancelled.") and len(changes) == 3
    r = run(tool.execute(action="cancel", reminder_id=item.id))
    assert not r.ok
    create = tool.assess({"action": "create", "text": "call mum", "at": soon})
    assert create.summary.startswith(f"reminders create: {soon}")
    # creating standing work is a change of state; listing and cancelling are not
    assert create.risk == RiskLevel.MODERATE
    assert tool.assess({"action": "list"}).risk == RiskLevel.SAFE
    assert tool.assess({"action": "cancel", "reminder_id": "r_x"}).risk == RiskLevel.MODERATE
    store.close()


def test_date_that_cannot_be_stored_in_utc_is_rejected_before_insert(tmp_path: Path):
    store = ReminderStore(tmp_path / "r.db")
    at = "9999-12-31T23:59:59-01:00"
    assert parse_when(at) is not None, "the input is valid ISO time; UTC is the limit"
    with pytest.raises(ValueError, match="UTC"):
        store.create("new year", at=at)
    assert store.list(None) == []
    assert store._conn.execute("SELECT count(*) FROM reminders").fetchone()[0] == 0

    for value, stored in (
        ("9999-12-31T23:59:59+00:00", "9999-12-31T23:59:59+00:00"),
        ("9999-12-31T22:59:59-01:00", "9999-12-31T23:59:59+00:00"),
        ("9999-12-31T23:59:59+01:00", "9999-12-31T22:59:59+00:00"),
    ):
        item = store.create("near the edge", at=value)
        assert item.next_at == stored
    store.close()


def test_unrelated_date_validation_and_repeat_precedence_are_unchanged(tmp_path: Path):
    fixed = datetime(2026, 9, 23, 12, 0, tzinfo=UTC)
    store = ReminderStore(tmp_path / "r.db")
    with patch("nanomuse.reminders.store._now", return_value=fixed):
        with pytest.raises(ValueError, match="could not read"):
            store.create("empty", at="")
        with pytest.raises(ValueError, match="could not read"):
            store.create("bad day", at="2026-02-30 12:00")
        with pytest.raises(ValueError, match="in the past"):
            store.create("one minute late", at="2026-09-23T11:59:00+00:00")
        within = store.create("within tolerance", at="2026-09-23T11:59:01+00:00")
        assert within.next_at == "2026-09-23T11:59:01+00:00"
        routine = store.create(
            "repeat wins",
            at="9999-12-31T23:59:59-01:00",
            repeat="daily 08:00",
        )
        assert routine.repeat == "daily 08:00"
        assert routine.next_at
    store.close()


def test_reminder_tool_reports_an_unstorable_utc_date_without_side_effects(tmp_path: Path):
    store = ReminderStore(tmp_path / "r.db")
    changes: list[int] = []
    tool = Reminders(store=store)
    tool.on_change = lambda: changes.append(1)

    result = asyncio.run(
        tool.execute(action="create", text="new year", at="9999-12-31T23:59:59-01:00")
    )

    assert not result.ok and "UTC" in (result.error or "")
    assert changes == []
    assert store.list(None) == []
    store.close()
