"""The rolling search window at the representable date limits.

A search window is [start, end). When either named endpoint cannot be represented,
the caller gets a clear ValueError rather than date underflow/overflow, and a valid
window at the minimum date still expands a recurring event without underflowing.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from nanomuse.calendar import CalendarFeeds
from nanomuse.calendar.feeds import FeedState
from nanomuse.calendar.ics import Event
from nanomuse.config import CalendarFeedSettings, CalendarSettings


def _feeds(tmp_path: Path, events: list[Event] | None = None) -> CalendarFeeds:
    settings = CalendarSettings(
        enabled=True,
        feeds=[CalendarFeedSettings(name="Edge", url=str(tmp_path / "edge.ics"))],
        refresh_minutes=30,
    )
    feeds = CalendarFeeds(settings, cache_file=tmp_path / "cache.json", tz=UTC)
    feeds.states["Edge"] = FeedState("Edge", events or [], 1.0, "")
    return feeds


def _event(summary: str, start: datetime, end: datetime, *, rrule: str = "") -> Event:
    return Event(
        uid=summary,
        summary=summary,
        start=start,
        end=end,
        calendar="Edge",
        rrule=rrule,
    )


def test_search_with_zero_span_includes_the_start_and_excludes_the_next_midnight(
    tmp_path: Path,
):
    day = date(2026, 6, 1)
    events = [
        _event("First", datetime(2026, 6, 1, tzinfo=UTC), datetime(2026, 6, 1, 1, tzinfo=UTC)),
        _event(
            "Next midnight",
            datetime(2026, 6, 2, tzinfo=UTC),
            datetime(2026, 6, 2, 1, tzinfo=UTC),
        ),
    ]
    feeds = _feeds(tmp_path, events)
    hits = feeds.search("", day, days_back=0, days_ahead=0)
    assert [o.summary for o in hits] == ["First"]


def test_search_valid_windows_at_both_date_limits(tmp_path: Path):
    earliest = datetime(1, 1, 1, 9, tzinfo=UTC)
    late = datetime(9999, 12, 30, 9, tzinfo=UTC)
    feeds = _feeds(
        tmp_path,
        [
            _event(
                "Early",
                earliest,
                earliest + timedelta(hours=1),
                rrule="FREQ=DAILY;COUNT=2",
            ),
            _event("Late", late, late + timedelta(hours=1)),
        ],
    )

    early_hits = feeds.search("Early", date.min + timedelta(days=90))
    assert early_hits, "the earliest search edge still finds an event at its first midnight"
    late_hits = feeds.search("Late", date.max - timedelta(days=181))
    assert [o.summary for o in late_hits] == ["Late"]

    # A zero-span read starting at the minimum date exercises duration subtraction in expand().
    same_day = feeds.search("Early", date.min, days_back=0, days_ahead=0)
    assert [o.summary for o in same_day] == ["Early"]


def test_search_rejects_windows_whose_exclusive_end_or_start_overflows(tmp_path: Path):
    feeds = _feeds(tmp_path)

    with pytest.raises(ValueError, match="cannot be represented"):
        feeds.search("x", date.min)
    with pytest.raises(ValueError, match="cannot be represented"):
        feeds.search("x", date.max - timedelta(days=180))
    with pytest.raises(ValueError, match="cannot be represented"):
        feeds.search("x", date.max - timedelta(days=179))
    with pytest.raises(ValueError, match="cannot be represented"):
        feeds.search("x", date.max)

    # The adjacent fixed samples remain valid: exactly 90 and 181 days from the edge.
    assert feeds.search("x", date.min + timedelta(days=90)) == []
    assert feeds.search("x", date.max - timedelta(days=181)) == []


def test_search_queries_still_match_title_location_and_description(tmp_path: Path):
    start = datetime(2026, 6, 1, 9, tzinfo=UTC)
    events = [
        _event("Planning", start, start + timedelta(hours=1)),
        Event(
            uid="place",
            summary="Other",
            start=start + timedelta(hours=2),
            end=start + timedelta(hours=3),
            location="The Planning Room",
            calendar="Edge",
        ),
        Event(
            uid="notes",
            summary="Another",
            start=start + timedelta(hours=4),
            end=start + timedelta(hours=5),
            description="Planning notes",
            calendar="Edge",
        ),
    ]
    feeds = _feeds(tmp_path, events)
    hits = feeds.search("planning", date(2026, 6, 1), days_back=0, days_ahead=0)
    assert [o.summary for o in hits] == ["Planning", "Other", "Another"]


def test_lookback_underflow_does_not_drop_a_meeting_already_underway(tmp_path: Path):
    start = datetime(1, 1, 1, 9, tzinfo=UTC)
    meeting = _event("Long", start, start + timedelta(days=3), rrule="FREQ=WEEKLY;COUNT=2")
    feeds = _feeds(tmp_path, [meeting])
    hits = feeds.search("Long", date(1, 1, 2), days_back=0, days_ahead=0)
    assert [o.summary for o in hits] == ["Long"]
