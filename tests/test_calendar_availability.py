"""Availability ignores entries that do not reserve any time."""

from datetime import UTC, date

import pytest

from nanomuse.calendar import CalendarFeeds, FeedState, parse_ics
from nanomuse.config import CalendarSettings


@pytest.mark.parametrize(
    "properties, expected",
    [
        ("DTEND:20260601T103000Z\nTRANSP:TRANSPARENT", [180]),
        ("", [180]),
        ("DTEND:20260601T103000Z", [90]),
        ("DTEND:20260601T103000Z\nTRANSP:OPAQUE", [90]),
    ],
)
def test_only_busy_intervals_split_free_time(properties: str, expected: list[int]) -> None:
    day = date(2026, 6, 1)
    feeds = CalendarFeeds(CalendarSettings(), tz=UTC)
    events = parse_ics(
        f"BEGIN:VEVENT\nUID:note\nDTSTART:20260601T100000Z\n{properties}\nEND:VEVENT",
        UTC,
    )
    feeds.states["work"] = FeedState("work", events)
    assert [event.uid for event in feeds.agenda(day)] == ["note"]
    slots = feeds.free_slots(day, 90, "09:00", "12:00")
    assert [slot.minutes for slot in slots] == expected
    assert slots[0].start.hour == (9 if expected == [180] else 10)
