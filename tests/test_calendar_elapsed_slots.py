"""A gap must fit the requested elapsed minutes across clock changes."""

from datetime import date
from zoneinfo import ZoneInfo

import pytest

from nanomuse.calendar import CalendarFeeds, FeedState, parse_ics
from nanomuse.config import CalendarSettings

NY = ZoneInfo("America/New_York")


@pytest.mark.parametrize(
    "day, minutes", [(date(2026, 3, 8), 180), (date(2026, 11, 1), 300), (date(2026, 3, 9), 240)]
)
def test_gap_threshold_and_reported_minutes(day: date, minutes: int) -> None:
    feeds = CalendarFeeds(CalendarSettings(), tz=NY)
    (slot,) = feeds.free_slots(day, minutes, "00:00", "04:00")
    assert slot.minutes == minutes
    assert slot.start.hour == 0 and slot.end.hour == 4
    assert not feeds.free_slots(day, minutes + 1, "00:00", "04:00")


def test_busy_meeting_across_the_repeated_hour() -> None:
    feeds = CalendarFeeds(CalendarSettings(), tz=NY)
    events = parse_ics(
        "BEGIN:VEVENT\nUID:meeting\nDTSTART:20261101T054500Z\nDTEND:20261101T061500Z\nEND:VEVENT",
        NY,
    )
    feeds.states["work"] = FeedState("work", events)
    slots = feeds.free_slots(date(2026, 11, 1), 30, "00:00", "03:00")
    assert [slot.minutes for slot in slots] == [105, 105]
    assert slots[0].end.fold == 0 and slots[1].start.fold == 1
