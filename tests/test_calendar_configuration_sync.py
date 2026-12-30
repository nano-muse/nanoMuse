"""Calendar status, cache freshness and displayed events follow the configured feeds."""

from __future__ import annotations

from datetime import UTC, date
from pathlib import Path

import pytest

from nanomuse.calendar import CalendarFeeds
from nanomuse.config import CalendarFeedSettings, CalendarSettings

NOW = 1780272000.0


def event(uid: str, summary: str | None = None) -> str:
    return (
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\nSUMMARY:{summary or uid}\r\n"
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


def feeds_for(pairs: list[tuple[str, Path]], cache: Path) -> CalendarFeeds:
    settings = CalendarSettings(
        enabled=True,
        feeds=[CalendarFeedSettings(name=name, url=str(path)) for name, path in pairs],
        refresh_minutes=30,
    )
    return CalendarFeeds(settings, cache_file=cache, tz=UTC)


def ids(feeds: CalendarFeeds) -> list[str]:
    return [item.uid for item in feeds.agenda(date(2026, 6, 1))]


async def no_read(*args: object, **kwargs: object) -> str:
    raise AssertionError("a fresh, unchanged cache must not read a feed")


async def test_replacing_the_only_feed_uses_the_new_list_on_ordinary_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = tmp_path / "one.ics", tmp_path / "two.ics"
    one.write_text(calendar(event("one")), encoding="utf-8")
    two.write_text(calendar(event("two")), encoding="utf-8")
    cache = tmp_path / "cache.json"
    monkeypatch.setattr("nanomuse.calendar.feeds.time.time", lambda: NOW)
    await feeds_for([("A", one)], cache).refresh(force=True)

    feeds = feeds_for([("B", two)], cache)
    status = await feeds.refresh()

    assert [entry["name"] for entry in status["feeds"]] == ["B"]
    assert status["feeds"][0]["events"] == 1 and not status["feeds"][0]["error"]
    assert ids(feeds) == ["two"]


async def test_removing_a_feed_hides_it_and_keeps_the_remaining_cache_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = tmp_path / "one.ics", tmp_path / "two.ics"
    one.write_text(calendar(event("one")), encoding="utf-8")
    two.write_text(calendar(event("two")), encoding="utf-8")
    cache = tmp_path / "cache.json"
    monkeypatch.setattr("nanomuse.calendar.feeds.time.time", lambda: NOW)
    await feeds_for([("A", one), ("B", two)], cache).refresh(force=True)

    feeds = feeds_for([("B", two)], cache)
    assert ids(feeds) == ["two"]
    monkeypatch.setattr(feeds, "_read", no_read)
    status = await feeds.refresh()

    assert [entry["name"] for entry in status["feeds"]] == ["B"]
    assert ids(feeds) == ["two"] and not feeds.stale()


async def test_adding_a_feed_makes_the_new_list_stale_and_fetches_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = tmp_path / "one.ics", tmp_path / "two.ics"
    one.write_text(calendar(event("one")), encoding="utf-8")
    two.write_text(calendar(event("two")), encoding="utf-8")
    cache = tmp_path / "cache.json"
    monkeypatch.setattr("nanomuse.calendar.feeds.time.time", lambda: NOW)
    await feeds_for([("A", one)], cache).refresh(force=True)

    feeds = feeds_for([("A", one), ("B", two)], cache)
    assert feeds.stale()
    await feeds.refresh()

    assert set(ids(feeds)) == {"one", "two"}
    assert all(not entry["error"] for entry in feeds.status()["feeds"])


async def test_a_live_configuration_change_does_not_keep_showing_a_removed_feed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = tmp_path / "one.ics", tmp_path / "two.ics"
    one.write_text(calendar(event("one")), encoding="utf-8")
    two.write_text(calendar(event("two")), encoding="utf-8")
    cache = tmp_path / "cache.json"
    monkeypatch.setattr("nanomuse.calendar.feeds.time.time", lambda: NOW)
    await feeds_for([("A", one)], cache).refresh(force=True)
    feeds = feeds_for([("A", one)], cache)

    feeds.settings.feeds = [CalendarFeedSettings(name="B", url=str(two))]
    await feeds.refresh()

    assert ids(feeds) == ["two"]
    assert [entry["name"] for entry in feeds.status()["feeds"]] == ["B"]


async def test_an_unchanged_fresh_cache_is_reused_without_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, cache = tmp_path / "work.ics", tmp_path / "cache.json"
    source.write_text(calendar(event("cached")), encoding="utf-8")
    monkeypatch.setattr("nanomuse.calendar.feeds.time.time", lambda: NOW)
    await feeds_for([("Work", source)], cache).refresh(force=True)

    feeds = feeds_for([("Work", source)], cache)
    monkeypatch.setattr(feeds, "_read", no_read)
    status = await feeds.refresh()

    assert ids(feeds) == ["cached"] and not status["stale"]
    assert status["feeds"][0]["events"] == 1


async def test_the_same_url_under_two_names_stays_two_independent_feeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, cache = tmp_path / "work.ics", tmp_path / "cache.json"
    source.write_text(calendar(event("shared")), encoding="utf-8")
    monkeypatch.setattr("nanomuse.calendar.feeds.time.time", lambda: NOW)
    feeds = feeds_for([("Home", source), ("Mirror", source)], cache)
    await feeds.refresh(force=True)

    rows = feeds.agenda(date(2026, 6, 1))
    assert [row.uid for row in rows] == ["shared", "shared"]
    assert [row.calendar for row in rows] == ["Home", "Mirror"]
    assert [entry["name"] for entry in feeds.status()["feeds"]] == ["Home", "Mirror"]


async def test_removing_the_last_feed_hides_events_before_refresh(tmp_path: Path) -> None:
    source = tmp_path / "one.ics"
    source.write_text(calendar(event("one")), encoding="utf-8")
    feeds = feeds_for([("Work", source)], tmp_path / "cache.json")
    await feeds.refresh()
    assert ids(feeds) == ["one"]
    feeds.settings.feeds = []
    assert feeds.status()["feeds"] == []
    assert ids(feeds) == []
