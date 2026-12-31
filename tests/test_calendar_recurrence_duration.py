"""Explicit DTEND durations stay exact while DURATION keeps RFC 5545 nominal days."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from nanomuse.calendar.ics import Event, expand, parse_ics

NY = ZoneInfo("America/New_York")


def calendar(*body: str) -> str:
    return "\r\n".join(("BEGIN:VCALENDAR", "VERSION:2.0", *body, "END:VCALENDAR", ""))


def event(uid: str, *properties: str) -> str:
    return "\r\n".join(("BEGIN:VEVENT", f"UID:{uid}", *properties, f"SUMMARY:{uid}", "END:VEVENT"))


def expand_text(text: str, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    events = parse_ics(text, UTC)
    return [(row.start, row.end) for row in expand(events, start, end)]


def utc_delta(pair: tuple[datetime, datetime]) -> timedelta:
    start, end = pair
    return end.astimezone(UTC) - start.astimezone(UTC)


def test_repeated_hour_is_not_a_point_when_local_start_and_end_match() -> None:
    text = calendar(
        event("repeat", "DTSTART;TZID=America/New_York:20261101T013000", "DURATION:PT1H")
    )
    [row] = expand_text(
        text, datetime(2026, 11, 1, 6, tzinfo=UTC), datetime(2026, 11, 1, 6, 15, tzinfo=UTC)
    )
    assert utc_delta(row) == timedelta(hours=1)
    assert row[0].fold == 0 and row[1].fold == 1


def test_explicit_dtend_keeps_exact_two_hours_across_spring_forward() -> None:
    text = calendar(
        event(
            "spring",
            "DTSTART;TZID=America/New_York:20260307T013000",
            "DTEND;TZID=America/New_York:20260307T033000",
            "RRULE:FREQ=DAILY;COUNT=3",
        )
    )
    rows = expand_text(
        text,
        datetime(2026, 3, 7, tzinfo=UTC),
        datetime(2026, 3, 10, 12, tzinfo=UTC),
    )

    assert [utc_delta(row) for row in rows] == [timedelta(hours=2)] * 3
    assert [row[0].astimezone(NY).strftime("%m-%d %H:%M") for row in rows] == [
        "03-07 01:30",
        "03-08 01:30",
        "03-09 01:30",
    ]
    assert rows[1][1].astimezone(NY).strftime("%m-%d %H:%M") == "03-08 04:30"


def test_explicit_dtend_keeps_exact_two_hours_across_fall_back() -> None:
    text = calendar(
        event(
            "fall",
            "DTSTART;TZID=America/New_York:20261031T013000",
            "DTEND;TZID=America/New_York:20261031T033000",
            "RRULE:FREQ=DAILY;COUNT=3",
        )
    )
    rows = expand_text(
        text,
        datetime(2026, 10, 31, tzinfo=UTC),
        datetime(2026, 11, 3, 12, tzinfo=UTC),
    )

    assert [utc_delta(row) for row in rows] == [timedelta(hours=2)] * 3
    assert rows[1][1].astimezone(NY).strftime("%m-%d %H:%M") == "11-01 02:30"


def test_first_occurrence_itself_crossing_fall_back_keeps_its_exact_duration() -> None:
    text = calendar(
        event(
            "crossing",
            "DTSTART;TZID=America/New_York:20261101T003000",
            "DTEND;TZID=America/New_York:20261101T033000",
            "RRULE:FREQ=DAILY;COUNT=2",
        )
    )
    rows = expand_text(
        text,
        datetime(2026, 10, 31, tzinfo=UTC),
        datetime(2026, 11, 4, tzinfo=UTC),
    )

    assert [utc_delta(row) for row in rows] == [timedelta(hours=4)] * 2
    assert rows[1][1].astimezone(NY).strftime("%m-%d %H:%M") == "11-02 04:30"


def test_window_covering_only_the_extended_tail_keeps_the_occurrence() -> None:
    text = calendar(
        event(
            "tail",
            "DTSTART;TZID=America/New_York:20261101T003000",
            "DTEND;TZID=America/New_York:20261101T033000",
            "RRULE:FREQ=DAILY;COUNT=2",
        )
    )
    rows = expand_text(
        text,
        datetime(2026, 11, 1, 7, 45, tzinfo=UTC),
        datetime(2026, 11, 1, 8, 15, tzinfo=UTC),
    )

    assert len(rows) == 1
    start, end = rows[0]
    assert start == datetime(2026, 11, 1, 0, 30, tzinfo=NY)
    assert end == datetime(2026, 11, 1, 3, 30, tzinfo=NY)
    assert utc_delta(rows[0]) == timedelta(hours=4)


def test_duration_pt2h_stays_exact_across_spring_and_fall() -> None:
    text = calendar(
        event(
            "spring",
            "DTSTART;TZID=America/New_York:20260307T013000",
            "DURATION:PT2H",
            "RRULE:FREQ=DAILY;COUNT=3",
        ),
        event(
            "fall",
            "DTSTART;TZID=America/New_York:20261031T013000",
            "DURATION:PT2H",
            "RRULE:FREQ=DAILY;COUNT=3",
        ),
    )
    events = parse_ics(text, UTC)
    spring = expand(
        [ev for ev in events if ev.uid == "spring"],
        datetime(2026, 3, 7, tzinfo=UTC),
        datetime(2026, 3, 10, 12, tzinfo=UTC),
    )
    fall = expand(
        [ev for ev in events if ev.uid == "fall"],
        datetime(2026, 10, 31, tzinfo=UTC),
        datetime(2026, 11, 3, 12, tzinfo=UTC),
    )

    assert [utc_delta((row.start, row.end)) for row in spring] == [timedelta(hours=2)] * 3
    assert [utc_delta((row.start, row.end)) for row in fall] == [timedelta(hours=2)] * 3
    assert spring[1].end.astimezone(NY).strftime("%m-%d %H:%M") == "03-08 04:30"
    assert fall[1].end.astimezone(NY).strftime("%m-%d %H:%M") == "11-01 02:30"


def test_duration_p1d_is_nominal_across_spring_and_fall() -> None:
    text = calendar(
        event(
            "spring",
            "DTSTART;TZID=America/New_York:20260307T013000",
            "DURATION:P1D",
            "RRULE:FREQ=DAILY;COUNT=3",
        ),
        event(
            "fall",
            "DTSTART;TZID=America/New_York:20261031T013000",
            "DURATION:P1D",
            "RRULE:FREQ=DAILY;COUNT=3",
        ),
    )
    events = parse_ics(text, UTC)
    spring = expand(
        [ev for ev in events if ev.uid == "spring"],
        datetime(2026, 3, 7, tzinfo=UTC),
        datetime(2026, 3, 12, tzinfo=UTC),
    )
    fall = expand(
        [ev for ev in events if ev.uid == "fall"],
        datetime(2026, 10, 31, tzinfo=UTC),
        datetime(2026, 11, 4, tzinfo=UTC),
    )

    assert [utc_delta((row.start, row.end)) for row in spring] == [
        timedelta(hours=24),
        timedelta(hours=23),
        timedelta(hours=24),
    ]
    assert [utc_delta((row.start, row.end)) for row in fall] == [
        timedelta(hours=24),
        timedelta(hours=25),
        timedelta(hours=24),
    ]
    assert all(row.end.astimezone(NY).strftime("%H:%M") == "01:30" for row in [*spring, *fall])


def test_duration_days_are_nominal_then_hours_are_exact() -> None:
    text = calendar(
        event(
            "split",
            "DTSTART;TZID=America/New_York:20260307T013000",
            "DURATION:P1DT2H",
            "RRULE:FREQ=DAILY;COUNT=2",
        )
    )
    rows = expand_text(
        text,
        datetime(2026, 3, 7, tzinfo=UTC),
        datetime(2026, 3, 10, 12, tzinfo=UTC),
    )

    assert [utc_delta(row) for row in rows] == [timedelta(hours=26), timedelta(hours=25)]
    assert rows[0][1].astimezone(NY).strftime("%m-%d %H:%M") == "03-08 04:30"
    assert rows[1][1].astimezone(NY).strftime("%m-%d %H:%M") == "03-09 03:30"


def test_duration_p1d_tail_window_is_found_after_fall_back() -> None:
    text = calendar(
        event(
            "nominal-tail",
            "DTSTART;TZID=America/New_York:20261031T000000",
            "DURATION:P1D",
            "RRULE:FREQ=DAILY;COUNT=2",
        )
    )
    rows = expand_text(
        text,
        datetime(2026, 11, 2, 4, 45, tzinfo=UTC),
        datetime(2026, 11, 2, 5, 15, tzinfo=UTC),
    )

    assert len(rows) == 1
    start, end = rows[0]
    assert start == datetime(2026, 11, 1, 0, 0, tzinfo=NY)
    assert end == datetime(2026, 11, 2, 0, 0, tzinfo=NY)
    assert utc_delta(rows[0]) == timedelta(hours=25)


def test_all_day_recurrence_keeps_calendar_day_lengths_across_dst() -> None:
    text = calendar(
        event(
            "allday",
            "DTSTART;VALUE=DATE:20261031",
            "DTEND;VALUE=DATE:20261102",
            "RRULE:FREQ=DAILY;COUNT=3",
        )
    )
    rows = expand_text(
        text,
        datetime(2026, 10, 31, tzinfo=UTC),
        datetime(2026, 11, 5, tzinfo=UTC),
    )

    assert [row[0].date() for row in rows] == [
        date(2026, 10, 31),
        date(2026, 11, 1),
        date(2026, 11, 2),
    ]
    assert [row[1].date() for row in rows] == [
        date(2026, 11, 2),
        date(2026, 11, 3),
        date(2026, 11, 4),
    ]
    assert all(utc_delta(row) >= timedelta(days=2) for row in rows)


def test_recurring_event_without_an_end_stays_zero_length() -> None:
    text = calendar(
        event(
            "instant",
            "DTSTART;TZID=America/New_York:20260307T013000",
            "RRULE:FREQ=DAILY;COUNT=2",
        )
    )
    rows = expand_text(
        text,
        datetime(2026, 3, 7, tzinfo=UTC),
        datetime(2026, 3, 10, tzinfo=UTC),
    )
    assert len(rows) == 2
    assert all(start == end for start, end in rows)


def test_cross_zone_dtend_keeps_exact_duration_for_each_occurrence() -> None:
    text = calendar(
        event(
            "cross-zone",
            "DTSTART;TZID=America/New_York:20260307T013000",
            "DTEND:20260307T083000Z",
            "RRULE:FREQ=DAILY;COUNT=2",
        )
    )
    rows = expand_text(
        text,
        datetime(2026, 3, 7, tzinfo=UTC),
        datetime(2026, 3, 10, tzinfo=UTC),
    )

    assert [utc_delta(row) for row in rows] == [timedelta(hours=2)] * 2
    assert rows[1][1].astimezone(UTC) == datetime(2026, 3, 8, 8, 30, tzinfo=UTC)
    assert rows[1][1].astimezone(NY).strftime("%m-%d %H:%M") == "03-08 04:30"


def test_exception_replacement_keeps_its_own_end() -> None:
    text = calendar(
        event(
            "series",
            "DTSTART;TZID=America/New_York:20260307T013000",
            "DTEND;TZID=America/New_York:20260307T033000",
            "RRULE:FREQ=DAILY;COUNT=3",
        ),
        event(
            "series",
            "RECURRENCE-ID;TZID=America/New_York:20260308T013000",
            "DTSTART;TZID=America/New_York:20260308T100000",
            "DTEND;TZID=America/New_York:20260308T113000",
        ),
    )
    rows = expand_text(
        text,
        datetime(2026, 3, 7, tzinfo=UTC),
        datetime(2026, 3, 10, 12, tzinfo=UTC),
    )

    assert len(rows) == 3
    assert [utc_delta(row) for row in rows] == [
        timedelta(hours=2),
        timedelta(minutes=90),
        timedelta(hours=2),
    ]
    assert rows[1][0].astimezone(NY).strftime("%m-%d %H:%M") == "03-08 10:00"


def test_event_constructor_default_and_manual_recurrence_are_compatible() -> None:
    start = datetime(2026, 3, 7, 1, 30, tzinfo=NY)
    end = datetime(2026, 3, 7, 3, 30, tzinfo=NY)
    manual = Event("manual", "Manual", start, end, False, "Room", "Notes")
    recurring = replace(manual, rrule="FREQ=DAILY;COUNT=3")
    rows = expand(
        [recurring],
        datetime(2026, 3, 7, tzinfo=UTC),
        datetime(2026, 3, 10, 12, tzinfo=UTC),
    )
    assert [utc_delta((row.start, row.end)) for row in rows] == [timedelta(hours=2)] * 3


def test_fall_back_short_events_end_in_second_hour() -> None:
    for prop in ("DURATION:PT30M", "DTEND;TZID=America/New_York:20261031T021500"):
        text = calendar(
            event(
                "short",
                "DTSTART;TZID=America/New_York:20261031T014500",
                prop,
                "RRULE:FREQ=DAILY;COUNT=2",
            )
        )
        rows = expand_text(
            text,
            datetime(2026, 11, 1, 1, 0, tzinfo=NY, fold=1),
            datetime(2026, 11, 1, 1, 10, tzinfo=NY, fold=1),
        )
        assert len(rows) == 1
        assert utc_delta(rows[0]) == timedelta(minutes=30)
        assert rows[0][1].fold == 1
        assert not expand_text(
            text,
            datetime(2026, 11, 1, 1, 15, tzinfo=NY, fold=1),
            datetime(2026, 11, 1, 2, tzinfo=NY),
        )


def test_local_window_catches_spring_tail() -> None:
    text = calendar(
        event(
            "spring",
            "DTSTART;TZID=America/New_York:20260307T013000",
            "DTEND;TZID=America/New_York:20260307T033000",
            "RRULE:FREQ=DAILY;COUNT=2",
        )
    )
    rows = expand_text(text, datetime(2026, 3, 8, 4, tzinfo=NY), datetime(2026, 3, 8, 5, tzinfo=NY))
    assert len(rows) == 1
    assert rows[0][1] == datetime(2026, 3, 8, 4, 30, tzinfo=NY)


def test_first_duration_can_finish_earlier_on_the_wall_clock() -> None:
    text = calendar(
        event("first", "DTSTART;TZID=America/New_York:20261101T014500", "DURATION:PT30M")
    )
    rows = expand_text(text, datetime(2026, 11, 1, tzinfo=NY), datetime(2026, 11, 2, tzinfo=NY))
    assert len(rows) == 1
    assert utc_delta(rows[0]) == timedelta(minutes=30)
