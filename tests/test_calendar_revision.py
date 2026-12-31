"""An unrepresentable revision timestamp must not abort the rest of a calendar."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from nanomuse.calendar import CalendarFeeds, FeedState, expand, parse_ics
from nanomuse.config import CalendarFeedSettings, CalendarSettings
from nanomuse.tools.calendar_tool import Calendar

EXTREME = "LAST-MODIFIED;TZID=Asia/Shanghai:00010101T000000"


def calendar(*body: str) -> str:
    return "\r\n".join(("BEGIN:VCALENDAR", "VERSION:2.0", *body, "END:VCALENDAR", ""))


def event(uid: str, hour: int, *properties: str) -> str:
    return "\r\n".join(
        (
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTART:20261101T{hour:02d}0000Z",
            f"DTEND:20261101T{hour + 1:02d}0000Z",
            f"SUMMARY:{uid}",
            *properties,
            "END:VEVENT",
        )
    )


def mixed_feed() -> str:
    return calendar(
        event("before", 10, "LAST-MODIFIED:20261001T100000Z"),
        event("extreme", 11, EXTREME),
        event("after", 12, "DTSTAMP:20261002T100000Z"),
    )


def test_valid_and_missing_revision_times_keep_their_existing_values() -> None:
    text = calendar(
        event("valid", 10, "LAST-MODIFIED:20261001T100000Z", "DTSTAMP:20260901T100000Z"),
        event("stamp", 11, "DTSTAMP:20261002T100000Z"),
        event("invalid", 12, "LAST-MODIFIED:not-a-date", "DTSTAMP:20261002T100000Z"),
        event("none", 13),
    )

    events = parse_ics(text, UTC)

    assert [item.uid for item in events] == ["valid", "stamp", "invalid", "none"]
    assert events[0].revision_time == datetime(2026, 10, 1, 10, tzinfo=UTC)
    assert events[1].revision_time == datetime(2026, 10, 2, 10, tzinfo=UTC)
    assert events[2].revision_time is None
    assert events[3].revision_time is None


def test_extreme_revision_timestamp_is_ignored_without_hiding_other_events() -> None:
    events = parse_ics(mixed_feed(), UTC)

    assert [item.uid for item in events] == ["before", "extreme", "after"]
    assert events[0].revision_time == datetime(2026, 10, 1, 10, tzinfo=UTC)
    assert events[1].revision_time is None
    assert events[2].revision_time == datetime(2026, 10, 2, 10, tzinfo=UTC)
    rows = expand(events, datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 2, tzinfo=UTC))
    assert [row.uid for row in rows] == ["before", "extreme", "after"]


def test_negative_offset_overflow_and_invalid_revision_degrade_to_no_time() -> None:
    text = calendar(
        event("end", 10, "LAST-MODIFIED;TZID=America/Los_Angeles:99991231T233000"),
        event("garbage", 11, "LAST-MODIFIED:not-a-date", "DTSTAMP:20261002T100000Z"),
        event("none", 12),
    )

    events = parse_ics(text, UTC)

    assert [item.uid for item in events] == ["end", "garbage", "none"]
    assert all(item.revision_time is None for item in events)


def test_cancellation_still_wins_with_an_extreme_revision() -> None:
    text = calendar(
        event("series", 10, "SEQUENCE:1", "LAST-MODIFIED:20261001T100000Z"),
        event("series", 11, "SEQUENCE:2", "STATUS:CANCELLED", EXTREME),
        event("tie", 12, "SEQUENCE:1", "LAST-MODIFIED:20261001T100000Z"),
        event(
            "tie",
            13,
            "SEQUENCE:1",
            "LAST-MODIFIED:20261001T100000Z",
            "STATUS:CANCELLED",
        ),
    )

    events = parse_ics(text, UTC)
    rows = expand(events, datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 2, tzinfo=UTC))
    assert rows == []


async def test_cache_with_an_extreme_revision_is_readable(tmp_path: Path) -> None:
    cache = tmp_path / "cache.json"
    path = tmp_path / "work.ics"
    path.write_text(mixed_feed(), encoding="utf-8")
    settings = CalendarSettings(
        enabled=True, feeds=[CalendarFeedSettings(name="Work", url=str(path))]
    )
    await CalendarFeeds(settings, cache_file=cache, tz=UTC).refresh()
    path.unlink()

    feeds = CalendarFeeds(settings, cache_file=cache, tz=UTC)

    assert [item.uid for item in feeds.states["Work"].events] == ["before", "extreme", "after"]
    assert not feeds.states["Work"].error


def test_extreme_recurrence_dates_do_not_hide_other_events() -> None:
    text = calendar(
        event("override", 8, "RECURRENCE-ID;TZID=Asia/Shanghai:00010101T000000"),
        event("normal", 9, "RDATE;TZID=Asia/Shanghai:00010101T000000,20261101T180000"),
        event("after", 11),
    )
    rows = expand(
        parse_ics(text, UTC), datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 2, tzinfo=UTC)
    )
    assert [row.uid for row in rows] == ["normal", "normal", "after"]


async def test_refresh_keeps_the_feed_usable_and_writes_its_cache(tmp_path: Path) -> None:
    source = tmp_path / "work.ics"
    source.write_text(mixed_feed(), encoding="utf-8")
    cache = tmp_path / "cache.json"
    settings = CalendarSettings(
        enabled=True, feeds=[CalendarFeedSettings(name="Work", url=str(source))]
    )
    feeds = CalendarFeeds(settings, cache_file=cache, tz=UTC)

    status = await feeds.refresh(force=True)

    [reported] = status["feeds"]
    assert reported["name"] == "Work" and reported["events"] == 3 and not reported["error"]
    assert cache.exists()
    again = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    assert [item.uid for item in again.states["Work"].events] == ["before", "extreme", "after"]

    tool = Calendar(feeds=feeds, workspace=tmp_path / "workspace")
    result = await tool.execute(action="agenda", day="2026-11-01")
    assert result.ok
    assert all(name in result.output for name in ("before", "extreme", "after"))


def test_existing_state_can_still_be_populated_directly() -> None:
    feeds = CalendarFeeds(
        CalendarSettings(enabled=True, feeds=[CalendarFeedSettings(name="Work", url="unused")]),
        tz=UTC,
    )
    feeds.states["Work"] = FeedState("Work", parse_ics(mixed_feed(), UTC), 100.0)
    rows = feeds.events(datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 2, tzinfo=UTC))
    assert [row.uid for row in rows] == ["before", "extreme", "after"]
