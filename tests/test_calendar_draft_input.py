"""Calendar drafts validate their full date/time inputs before writing an .ics file."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from nanomuse.calendar.feeds import CalendarFeeds
from nanomuse.calendar.ics import parse_ics
from nanomuse.config import CalendarSettings
from nanomuse.tools.calendar_tool import Calendar

TZ = ZoneInfo("Asia/Shanghai")


@pytest.fixture()
def calendar(tmp_path: Path) -> Calendar:
    feeds = CalendarFeeds(settings=CalendarSettings(), tz=TZ)
    return Calendar(feeds=feeds, workspace=tmp_path / "ws")


def files(calendar: Calendar) -> list[Path]:
    return sorted((calendar.workspace / "calendar").glob("*.ics"))


async def test_a_suffix_after_the_minutes_is_rejected_without_writing(
    calendar: Calendar,
) -> None:
    result = await calendar.execute(
        action="draft", title="Bad", start="2026-06-01 09:00junk", duration_minutes=30
    )

    assert result.error
    assert files(calendar) == []


async def test_an_explicit_offset_is_not_silently_treated_as_local_time(
    calendar: Calendar,
) -> None:
    result = await calendar.execute(
        action="draft", title="Bad", start="2026-06-01T09:00+08:00", duration_minutes=30
    )

    assert result.error
    assert files(calendar) == []


async def test_mixing_an_all_day_start_with_a_timed_end_is_rejected(
    calendar: Calendar,
) -> None:
    result = await calendar.execute(
        action="draft", title="Mixed", start="2026-06-01", end="2026-06-01 10:00"
    )

    assert result.error
    assert files(calendar) == []


async def test_mixing_a_timed_start_with_an_all_day_end_is_rejected(
    calendar: Calendar,
) -> None:
    result = await calendar.execute(
        action="draft", title="Mixed", start="2026-06-01 09:00", end="2026-06-02"
    )

    assert result.error
    assert files(calendar) == []


async def test_an_all_day_event_that_would_pass_the_last_supported_date_fails_as_a_tool_error(
    calendar: Calendar,
) -> None:
    result = await calendar.execute(action="draft", title="Last", start="9999-12-31")

    assert result.error
    assert files(calendar) == []


async def test_an_explicit_all_day_end_at_the_last_supported_date_also_fails_cleanly(
    calendar: Calendar,
) -> None:
    result = await calendar.execute(
        action="draft", title="Last", start="9999-12-30", end="9999-12-31"
    )

    assert result.error
    assert files(calendar) == []


async def test_an_invalid_draft_leaves_an_existing_proposal_byte_for_byte(
    calendar: Calendar,
) -> None:
    first = await calendar.execute(
        action="draft", title="Plan", start="2026-06-01 09:00", duration_minutes=30
    )
    assert first.ok
    existing = files(calendar)[0]
    before = existing.read_bytes()

    result = await calendar.execute(
        action="draft", title="Plan", start="2026-06-01 09:00junk", duration_minutes=30
    )

    assert result.error
    assert files(calendar) == [existing]
    assert existing.read_bytes() == before


async def test_supported_local_dates_t_and_inclusive_all_day_ranges_still_work(
    calendar: Calendar,
) -> None:
    timed = await calendar.execute(
        action="draft", title="Local", start=" 2026-06-01T09:15 ", duration_minutes=45
    )
    assert timed.ok
    [event] = parse_ics(files(calendar)[0].read_text(encoding="utf-8"), TZ)
    assert event.start == datetime(2026, 6, 1, 9, 15, tzinfo=TZ)
    assert event.duration == timedelta(minutes=45)

    all_day = await calendar.execute(
        action="draft", title="Trip", start="2026-06-02", end="2026-06-04"
    )
    assert all_day.ok
    [event] = parse_ics(files(calendar)[1].read_text(encoding="utf-8"), TZ)
    assert event.all_day and event.duration == timedelta(days=3)


@pytest.mark.parametrize(
    ("zone", "start"),
    [("Asia/Shanghai", "0001-01-01 01:00"), ("America/New_York", "9999-12-31 21:00")],
)
async def test_draft_outside_utc_range_writes_nothing(
    calendar: Calendar, zone: str, start: str
) -> None:
    calendar.feeds.tz = ZoneInfo(zone)
    result = await calendar.execute(action="draft", title="Edge", start=start)
    assert result.error
    assert not files(calendar)
