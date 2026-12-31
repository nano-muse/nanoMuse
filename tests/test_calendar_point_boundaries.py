"""Zero-duration calendar events belong to the half-open day that contains their instant."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from nanomuse.calendar.feeds import CalendarFeeds
from nanomuse.calendar.ics import Occurrence
from nanomuse.config import CalendarFeedSettings, CalendarSettings


def wrap(*components: str) -> str:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Example//Test//EN\r\n"
        + "".join(components)
        + "END:VCALENDAR\r\n"
    )


def vevent(uid: str, *lines: str) -> str:
    return (
        "BEGIN:VEVENT\r\n"
        f"UID:{uid}\r\nSUMMARY:{uid}\r\nDTSTAMP:20260101T000000Z\r\n"
        + "\r\n".join(lines)
        + "\r\nEND:VEVENT\r\n"
    )


async def feeds_for(tmp_path: Path, text: str, tz: tzinfo) -> CalendarFeeds:
    source = tmp_path / "work.ics"
    source.write_text(text, encoding="utf-8")
    settings = CalendarSettings(
        enabled=True,
        feeds=[CalendarFeedSettings(name="Work", url=str(source))],
        refresh_minutes=30,
    )
    feeds = CalendarFeeds(settings, tz=tz)
    await feeds.refresh(force=True)
    return feeds


def ids(items: list[Occurrence]) -> list[str]:
    return [item.uid for item in items]


async def test_midnight_point_events_are_visible_but_midnight_ends_are_not(
    tmp_path: Path,
) -> None:
    text = wrap(
        vevent(
            "carry-in",
            "DTSTART:20260531T220000Z",
            "DTEND:20260601T010000Z",
        ),
        vevent(
            "ends-at-midnight",
            "DTSTART:20260531T220000Z",
            "DTEND:20260601T000000Z",
        ),
        vevent("point-at-midnight", "DTSTART:20260601T000000Z"),
        vevent("point-one-second-later", "DTSTART:20260601T000001Z"),
        vevent("next-midnight", "DTSTART:20260602T000000Z"),
        vevent(
            "all-day-june-1",
            "DTSTART;VALUE=DATE:20260601",
            "DTEND;VALUE=DATE:20260602",
        ),
        vevent(
            "all-day-may-31",
            "DTSTART;VALUE=DATE:20260531",
            "DTEND;VALUE=DATE:20260601",
        ),
        vevent("later-that-day", "DTSTART:20260601T010000Z", "DTEND:20260601T020000Z"),
    )
    feeds = await feeds_for(tmp_path, text, UTC)

    rows = feeds.agenda(date(2026, 6, 1))

    assert set(ids(rows)) == {
        "carry-in",
        "point-at-midnight",
        "point-one-second-later",
        "all-day-june-1",
        "later-that-day",
    }
    [point] = [row for row in rows if row.uid == "point-at-midnight"]
    assert point.start == point.end == datetime(2026, 6, 1, tzinfo=UTC)


async def test_a_multi_day_window_shows_each_crossing_and_point_event_once(
    tmp_path: Path,
) -> None:
    text = wrap(
        vevent("point-june-1", "DTSTART:20260601T000000Z"),
        vevent("crosses-midnight", "DTSTART:20260601T230000Z", "DTEND:20260602T020000Z"),
        vevent("point-june-2", "DTSTART:20260602T000000Z"),
        vevent("june-2-day", "DTSTART:20260602T100000Z", "DTEND:20260602T110000Z"),
    )
    feeds = await feeds_for(tmp_path, text, UTC)

    one_day = ids(feeds.agenda(date(2026, 6, 1)))
    two_days = ids(feeds.agenda(date(2026, 6, 1), days=2))

    assert one_day == ["point-june-1", "crosses-midnight"]
    assert set(two_days) == {"point-june-1", "crosses-midnight", "point-june-2", "june-2-day"}
    assert len(two_days) == len(set(two_days))


async def test_search_windows_include_a_point_at_the_left_edge_and_exclude_the_right_edge(
    tmp_path: Path,
) -> None:
    text = wrap(
        vevent(
            "previous-ends-at-left-edge",
            "DTSTART:20260302T220000Z",
            "DTEND:20260303T000000Z",
        ),
        vevent("Boundary left-point", "DTSTART:20260303T000000Z"),
        vevent("previous ends at day", "DTSTART:20260531T220000Z", "DTEND:20260601T000000Z"),
        vevent("Boundary day-point", "DTSTART:20260601T000000Z"),
        vevent("Boundary far-point", "DTSTART:20261128T000000Z"),
        vevent("Boundary right-point", "DTSTART:20261129T000000Z"),
    )
    feeds = await feeds_for(tmp_path, text, UTC)

    default_hits = ids(feeds.search("Boundary", date(2026, 6, 1)))
    one_day_hits = ids(feeds.search("Boundary", date(2026, 6, 1), days_back=0, days_ahead=0))

    assert set(default_hits) == {"Boundary left-point", "Boundary day-point", "Boundary far-point"}
    assert len(default_hits) == 3
    assert set(one_day_hits) == {"Boundary day-point"}


async def test_a_recurring_zero_duration_event_appears_on_the_midnight_it_occurs(
    tmp_path: Path,
) -> None:
    text = wrap(
        vevent(
            "daily-zero",
            "DTSTART:20260531T000000Z",
            "RRULE:FREQ=DAILY;COUNT=3",
        )
    )
    feeds = await feeds_for(tmp_path, text, UTC)

    one_day = ids(feeds.agenda(date(2026, 6, 1)))
    two_days = ids(feeds.agenda(date(2026, 6, 1), days=2))

    assert one_day == ["daily-zero"]
    assert two_days == ["daily-zero", "daily-zero"]


async def test_a_recurrence_exception_moved_to_midnight_is_visible_once(
    tmp_path: Path,
) -> None:
    text = wrap(
        vevent(
            "series",
            "DTSTART:20260531T090000Z",
            "DTEND:20260531T100000Z",
            "RRULE:FREQ=DAILY;COUNT=3",
        ),
        vevent(
            "series",
            "RECURRENCE-ID:20260601T090000Z",
            "DTSTART:20260601T000000Z",
        ),
    )
    feeds = await feeds_for(tmp_path, text, UTC)

    rows = feeds.agenda(date(2026, 6, 1))

    assert [(row.uid, row.start, row.end) for row in rows] == [
        ("series", datetime(2026, 6, 1, tzinfo=UTC), datetime(2026, 6, 1, tzinfo=UTC))
    ]


@pytest.mark.parametrize(
    ("day", "previous", "midnight"),
    [
        (date(2026, 3, 8), "20260307T220000", "20260308T000000"),
        (date(2026, 11, 1), "20261031T220000", "20261101T000000"),
    ],
)
async def test_midnight_points_and_previous_day_ends_follow_dst_days(
    tmp_path: Path,
    day: date,
    previous: str,
    midnight: str,
) -> None:
    tz = ZoneInfo("America/New_York")
    next_second = (datetime.strptime(midnight, "%Y%m%dT%H%M%S") + timedelta(seconds=1)).strftime(
        "%Y%m%dT%H%M%S"
    )
    text = wrap(
        vevent(
            "ends-at-midnight",
            f"DTSTART;TZID=America/New_York:{previous}",
            f"DTEND;TZID=America/New_York:{midnight}",
        ),
        vevent("point", f"DTSTART;TZID=America/New_York:{midnight}"),
        vevent("after", f"DTSTART;TZID=America/New_York:{next_second}"),
    )
    feeds = await feeds_for(tmp_path, text, tz)

    rows = feeds.agenda(day)

    assert [row.uid for row in rows] == ["point", "after"]
    point = rows[0]
    assert point.start == point.end
    assert point.start.astimezone(tz).replace(tzinfo=None) == datetime.combine(
        day, datetime.min.time()
    )
