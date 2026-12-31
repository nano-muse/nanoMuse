"""Equivalent uppercase and lowercase RRULE values must expand to the same dates."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from nanomuse.calendar import parse_ics
from nanomuse.calendar.ics import expand

TZ = ZoneInfo("Asia/Shanghai")


def all_day(rule: str, *extra: str, start: str = "20260306") -> str:
    return "\r\n".join(
        (
            "BEGIN:VCALENDAR",
            "BEGIN:VEVENT",
            "UID:series",
            f"DTSTART;VALUE=DATE:{start}",
            f"RRULE:{rule}",
            *extra,
            "SUMMARY:Series",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        )
    )


def dates(text: str) -> list[date]:
    events = parse_ics(text, UTC)
    rows = expand(events, datetime(2026, 3, 1, tzinfo=UTC), datetime(2026, 3, 20, tzinfo=UTC))
    return [row.start.astimezone(UTC).date() for row in rows]


def test_uppercase_date_until_is_inclusive_control() -> None:
    assert dates(all_day("FREQ=DAILY;UNTIL=20260308")) == [
        date(2026, 3, 6),
        date(2026, 3, 7),
        date(2026, 3, 8),
    ]


@pytest.mark.parametrize(
    "rule",
    [
        "FREQ=DAILY;until=20260308",
        "FREQ=DAILY;Until=20260308",
        "freq=daily;until=20260308",
        "Freq=Daily;Until=20260308",
        "FREQ=daily;UNTIL=20260308",
    ],
)
def test_until_and_rule_keywords_are_case_insensitive(rule: str) -> None:
    assert dates(all_day(rule)) == [
        date(2026, 3, 6),
        date(2026, 3, 7),
        date(2026, 3, 8),
    ]


def test_lowercase_z_until_is_utc_and_can_include_the_last_occurrence() -> None:
    text = "\r\n".join(
        (
            "BEGIN:VCALENDAR",
            "BEGIN:VEVENT",
            "UID:zoned",
            "DTSTART;TZID=Asia/Shanghai:20260306T100000",
            "DTEND;TZID=Asia/Shanghai:20260306T110000",
            "RRULE:FREQ=DAILY;UNTIL=20260308T020000z",
            "END:VEVENT",
            "END:VCALENDAR",
        )
    )
    events = parse_ics(text, UTC)
    rows = expand(events, datetime(2026, 3, 5, tzinfo=UTC), datetime(2026, 3, 10, tzinfo=UTC))
    assert [row.start.astimezone(TZ).isoformat() for row in rows] == [
        "2026-03-06T10:00:00+08:00",
        "2026-03-07T10:00:00+08:00",
        "2026-03-08T10:00:00+08:00",
    ]


def test_count_still_limits_and_rdate_is_deduplicated() -> None:
    assert dates(all_day("freq=daily;count=3")) == [
        date(2026, 3, 6),
        date(2026, 3, 7),
        date(2026, 3, 8),
    ]
    assert dates(
        all_day(
            "freq=daily;until=20260308",
            "RDATE;VALUE=DATE:20260307,20260310",
        )
    ) == [date(2026, 3, 6), date(2026, 3, 7), date(2026, 3, 8), date(2026, 3, 10)]


def test_exdate_can_still_remove_the_lowercase_until_day() -> None:
    assert dates(all_day("freq=daily;until=20260308", "EXDATE;VALUE=DATE:20260308")) == [
        date(2026, 3, 6),
        date(2026, 3, 7),
    ]


def test_window_right_edge_at_an_occurrence_start_is_exclusive() -> None:
    events = parse_ics(all_day("freq=daily;count=3"), UTC)
    rows = expand(events, datetime(2026, 3, 6, tzinfo=UTC), datetime(2026, 3, 7, tzinfo=UTC))
    assert [row.start.date() for row in rows] == [date(2026, 3, 6)]


def test_invalid_lowercase_rule_falls_back_to_the_original_event() -> None:
    assert dates(all_day("freq=daily;bogus=1;until=20260308")) == [date(2026, 3, 6)]


def test_lowercase_fixed_interval_still_fast_forwards() -> None:
    text = "\r\n".join(
        (
            "BEGIN:VCALENDAR",
            "BEGIN:VEVENT",
            "UID:slots",
            "DTSTART:20181101T091700Z",
            "DTEND:20181101T093700Z",
            "RRULE:freq=minutely;interval=30;until=20261123T094500z",
            "END:VEVENT",
            "END:VCALENDAR",
        )
    )
    events = parse_ics(text, UTC)
    rows = expand(
        events,
        datetime(2026, 11, 23, 9, 0, tzinfo=UTC),
        datetime(2026, 11, 23, 10, 0, tzinfo=UTC),
    )
    assert [row.start.strftime("%H:%M") for row in rows] == ["08:47", "09:17"]
