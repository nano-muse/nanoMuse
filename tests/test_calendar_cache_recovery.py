"""A damaged calendar cache must not block construction or a successful refresh."""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, date
from pathlib import Path

import pytest

from nanomuse.calendar import CalendarFeeds
from nanomuse.config import CalendarFeedSettings, CalendarSettings

NOW = 1780272000.0


def event(uid: str) -> str:
    return (
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\nSUMMARY:Plan {uid}\r\n"
        "DTSTAMP:20260501T000000Z\r\n"
        "DTSTART:20260601T090000Z\r\nDTEND:20260601T100000Z\r\n"
        "END:VEVENT\r\n"
    )


def calendar(*events: str) -> str:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Example//Test//EN\r\n"
        + "".join(events)
        + "END:VCALENDAR\r\n"
    )


def feeds_for(*paths: Path, cache: Path) -> CalendarFeeds:
    settings = CalendarSettings(
        enabled=True,
        feeds=[
            CalendarFeedSettings(name=f"Cal{index}", url=str(path))
            for index, path in enumerate(paths)
        ],
        refresh_minutes=30,
    )
    return CalendarFeeds(settings, cache_file=cache, tz=UTC)


def ids(feeds: CalendarFeeds) -> list[str]:
    return [item.uid for item in feeds.agenda(date(2026, 6, 1))]


@pytest.mark.parametrize(
    "shape",
    [
        "broken-json",
        "top-level-array",
        "entry-array",
        "null-time",
        "infinite-time",
        "unrepresentable-time",
        "non-string-error",
    ],
)
async def test_a_damaged_cache_is_replaced_by_a_successful_refresh(
    tmp_path: Path, shape: str
) -> None:
    source, cache = tmp_path / "work.ics", tmp_path / "cache.json"
    source.write_text(calendar(event("recovered")), encoding="utf-8")
    good = calendar(event("cached"))
    if shape == "broken-json":
        raw = "{"
    elif shape == "top-level-array":
        raw = json.dumps([{"ics": good, "fetched_at": NOW, "error": ""}])
    elif shape == "entry-array":
        raw = json.dumps({"Cal0": [good]})
    elif shape == "null-time":
        raw = json.dumps({"Cal0": {"ics": good, "fetched_at": None, "error": ""}})
    elif shape == "infinite-time":
        raw = json.dumps({"Cal0": {"ics": good, "fetched_at": float("inf"), "error": ""}})
    elif shape == "unrepresentable-time":
        raw = json.dumps({"Cal0": {"ics": good, "fetched_at": 1e100, "error": ""}})
    else:
        raw = json.dumps({"Cal0": {"ics": good, "fetched_at": NOW, "error": None}})
    cache.write_text(raw, encoding="utf-8")

    feeds = feeds_for(source, cache=cache)
    assert ids(feeds) == []

    status = await feeds.refresh(force=True)

    assert not status["feeds"][0]["error"]
    assert ids(feeds) == ["recovered"]
    saved = json.loads(cache.read_text(encoding="utf-8"))
    assert isinstance(saved, dict) and saved["Cal0"]["fetched_at"] > 0
    assert "recovered" in saved["Cal0"]["ics"]
    restarted = feeds_for(source, cache=cache)
    assert ids(restarted) == ["recovered"] and not restarted.states["Cal0"].error
    if os.name == "posix":
        assert stat.S_IMODE(cache.stat().st_mode) == 0o600


async def test_a_bad_entry_does_not_hide_other_valid_entries(tmp_path: Path) -> None:
    one, two, three = tmp_path / "one.ics", tmp_path / "two.ics", tmp_path / "three.ics"
    cache = tmp_path / "cache.json"
    for source in (one, two, three):
        source.write_text(calendar(event(f"{source.stem}-old")), encoding="utf-8")
    await feeds_for(one, two, three, cache=cache).refresh()
    saved = json.loads(cache.read_text(encoding="utf-8"))
    saved["Cal1"]["ics"] = 17
    cache.write_text(json.dumps(saved), encoding="utf-8")
    one.write_text(calendar(event("one-new")), encoding="utf-8")
    two.write_text(calendar(event("two-recovered")), encoding="utf-8")
    three.write_text(calendar(event("three-new")), encoding="utf-8")

    feeds = feeds_for(one, two, three, cache=cache)

    assert ids(feeds) == ["one-old", "three-old"]
    status = await feeds.refresh(force=True)

    assert [entry["error"] for entry in status["feeds"]] == ["", "", ""]
    assert set(ids(feeds)) == {"one-new", "two-recovered", "three-new"}
    restarted = feeds_for(one, two, three, cache=cache)
    assert set(ids(restarted)) == {"one-new", "two-recovered", "three-new"}


async def test_network_failure_keeps_a_valid_cached_feed_across_save_and_restart(
    tmp_path: Path,
) -> None:
    one, two = tmp_path / "one.ics", tmp_path / "two.ics"
    one.write_text(calendar(event("one-old")), encoding="utf-8")
    two.write_text(calendar(event("two-old")), encoding="utf-8")
    cache = tmp_path / "cache.json"
    original = feeds_for(one, two, cache=cache)
    await original.refresh(force=True)

    one.write_text(calendar(event("one-new")), encoding="utf-8")
    two.unlink()
    feeds = feeds_for(one, two, cache=cache)
    await feeds.refresh(force=True)

    assert ids(feeds) == ["one-new", "two-old"]
    assert not feeds.states["Cal0"].error and feeds.states["Cal1"].error
    restarted = feeds_for(one, two, cache=cache)
    assert ids(restarted) == ["one-new", "two-old"]
    assert not restarted.states["Cal0"].error and restarted.states["Cal1"].error

    two.write_text(calendar(event("two-new")), encoding="utf-8")
    await restarted.refresh(force=True)
    assert ids(restarted) == ["one-new", "two-new"] and not restarted.states["Cal1"].error
    assert ids(feeds_for(one, two, cache=cache)) == ["one-new", "two-new"]


async def test_a_metadata_only_legacy_entry_still_loads_and_can_be_replaced(
    tmp_path: Path,
) -> None:
    source, cache = tmp_path / "work.ics", tmp_path / "cache.json"
    source.write_text(calendar(event("new")), encoding="utf-8")
    cache.write_text(
        json.dumps({"Cal0": {"fetched_at": NOW, "error": "old failure"}}), encoding="utf-8"
    )

    feeds = feeds_for(source, cache=cache)
    assert ids(feeds) == [] and feeds.states["Cal0"].error == "old failure"

    await feeds.refresh(force=True)
    assert ids(feeds) == ["new"] and not feeds.states["Cal0"].error
    assert ids(feeds_for(source, cache=cache)) == ["new"]


async def test_future_timestamp_does_not_prevent_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("nanomuse.calendar.feeds.time.time", lambda: NOW)
    source, cache = tmp_path / "work.ics", tmp_path / "cache.json"
    source.write_text(calendar(event("old")), encoding="utf-8")
    await feeds_for(source, cache=cache).refresh()
    saved = json.loads(cache.read_text(encoding="utf-8"))
    saved["Cal0"]["fetched_at"] = NOW + 86400
    cache.write_text(json.dumps(saved), encoding="utf-8")
    source.write_text(calendar(event("updated")), encoding="utf-8")
    feeds = feeds_for(source, cache=cache)
    assert ids(feeds) == ["old"]
    await feeds.refresh()
    assert ids(feeds) == ["updated"]


@pytest.mark.parametrize("damage", ["missing", "truncated"])
async def test_damaged_fresh_snapshot_requires_read(tmp_path: Path, damage: str) -> None:
    source, cache = tmp_path / "work.ics", tmp_path / "cache.json"
    source.write_text(calendar(event("old")), encoding="utf-8")
    await feeds_for(source, cache=cache).refresh()
    saved = json.loads(cache.read_text(encoding="utf-8"))
    if damage == "missing":
        del saved["Cal0"]["ics"]
    else:
        saved["Cal0"]["ics"] = saved["Cal0"]["ics"].split("END:VCALENDAR")[0]
    cache.write_text(json.dumps(saved), encoding="utf-8")
    source.write_text(calendar(event("recovered")), encoding="utf-8")
    restarted = feeds_for(source, cache=cache)
    assert restarted.stale() and not ids(restarted)
    await restarted.refresh()
    assert ids(restarted) == ["recovered"]
