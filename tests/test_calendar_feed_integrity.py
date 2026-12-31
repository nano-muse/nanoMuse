"""Incomplete calendar downloads must not replace the last complete snapshot."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from nanomuse.calendar import CalendarFeeds
from nanomuse.config import CalendarFeedSettings, CalendarSettings
from nanomuse.server.followups import fresh_busy_events


def event(uid: str, start: str = "20260601T090000Z", end: str = "20260601T100000Z") -> str:
    return (
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\n"
        f"SUMMARY:Plan {uid}\r\n"
        "DTSTAMP:20260501T000000Z\r\n"
        f"DTSTART:{start}\r\n"
        f"DTEND:{end}\r\n"
        "END:VEVENT\r\n"
    )


def calendar(*events: str) -> str:
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "PRODID:-//Example//Test//EN\r\n" + "".join(events) + "END:VCALENDAR\r\n"
    )


def feeds_for(*paths: Path, cache: Path | None = None) -> CalendarFeeds:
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


@pytest.mark.parametrize("cut", ["END:VEVENT", "END:VCALENDAR"])
async def test_a_truncated_feed_keeps_the_last_complete_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    source, cache = tmp_path / "work.ics", tmp_path / "cache.json"
    source.write_bytes(calendar(event("old")).encode())
    monkeypatch.setattr("nanomuse.calendar.feeds.time.time", lambda: 1780272000.0)
    feeds = feeds_for(source, cache=cache)
    await feeds.refresh(force=True)
    assert ids(feeds) == ["old"] and not feeds.states["Cal0"].error

    source.write_text(calendar(event("new")).split(cut, 1)[0], encoding="utf-8")
    await feeds.refresh(force=True)

    assert feeds.states["Cal0"].error
    assert ids(feeds) == ["old"]
    assert fresh_busy_events(feeds, datetime(2026, 6, 1, 8, 45, tzinfo=UTC)) == []
    restarted = feeds_for(source, cache=cache)
    assert ids(restarted) == ["old"]
    assert restarted.states["Cal0"].error
    assert "BEGIN:VEVENT" in cache.read_text(encoding="utf-8")


async def test_complete_empty_and_cancellation_documents_replace_the_snapshot(
    tmp_path: Path,
) -> None:
    source = tmp_path / "work.ics"
    feeds = feeds_for(source)

    source.write_text(calendar(event("old")), encoding="utf-8")
    await feeds.refresh(force=True)
    source.write_text(calendar(), encoding="utf-8")
    await feeds.refresh(force=True)
    assert ids(feeds) == [] and not feeds.states["Cal0"].error

    notice = (
        "BEGIN:VCALENDAR\r\nMETHOD:CANCEL\r\nBEGIN:VEVENT\r\n"
        "UID:cancelled\r\nRECURRENCE-ID:20260601T090000Z\r\nEND:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    source.write_text(notice, encoding="utf-8")
    await feeds.refresh(force=True)
    assert ids(feeds) == [] and not feeds.states["Cal0"].error


async def test_complete_documents_allow_partial_invalid_events_case_and_crlf(
    tmp_path: Path,
) -> None:
    source, cache = tmp_path / "work.ics", tmp_path / "cache.json"
    feeds = feeds_for(source, cache=cache)
    bad = "BEGIN:VEVENT\r\nUID:bad\r\nDTSTART:not-a-date\r\nSUMMARY:Bad\r\nEND:VEVENT\r\n"
    mixed_case = (
        calendar(bad, event("good"))
        .replace("\r\n", "\n")
        .replace("BEGIN:VCALENDAR", "begin:vcalendar")
        .replace("END:VCALENDAR", "end:vcalendar")
        .replace("BEGIN:VEVENT", "Begin:VEvent")
        .replace("END:VEVENT", "End:VEvent")
    )
    source.write_bytes(mixed_case.encode())

    await feeds.refresh(force=True)

    assert not feeds.states["Cal0"].error
    assert ids(feeds) == ["good"]
    restarted = feeds_for(source, cache=cache)
    assert ids(restarted) == ["good"] and not restarted.states["Cal0"].error


async def test_multiple_calendars_must_all_be_complete(tmp_path: Path) -> None:
    source = tmp_path / "work.ics"
    feeds = feeds_for(source)
    first = calendar(event("first"))
    second = calendar(event("second"))
    source.write_text(first + second, encoding="utf-8")
    await feeds.refresh(force=True)
    assert ids(feeds) == ["first", "second"]

    source.write_text(first + second + calendar(event("cut")).split("END:VEVENT", 1)[0])
    await feeds.refresh(force=True)
    assert feeds.states["Cal0"].error
    assert ids(feeds) == ["first", "second"]


async def test_a_truncated_feed_does_not_block_another_feed(tmp_path: Path) -> None:
    one, two = tmp_path / "one.ics", tmp_path / "two.ics"
    one.write_text(calendar(event("one")), encoding="utf-8")
    two.write_text(calendar(event("two")), encoding="utf-8")
    feeds = feeds_for(one, two)
    await feeds.refresh(force=True)
    assert ids(feeds) == ["one", "two"]

    one.write_text(calendar(event("one")).split("END:VEVENT", 1)[0], encoding="utf-8")
    two.write_text(calendar(event("updated")), encoding="utf-8")
    await feeds.refresh(force=True)

    assert feeds.states["Cal0"].error and not feeds.states["Cal1"].error
    assert ids(feeds) == ["one", "updated"]
