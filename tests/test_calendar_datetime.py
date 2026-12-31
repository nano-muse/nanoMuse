"""DATE-TIME values must match the full value instead of being silently truncated."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nanomuse.calendar.ics import expand, parse_dt, parse_ics

TZ = ZoneInfo("Asia/Shanghai")


def calendar(*body: str) -> str:
    return "\r\n".join(("BEGIN:VCALENDAR", "VERSION:2.0", *body, "END:VCALENDAR", ""))


def test_parse_dt_rejects_trailing_text_and_invalid_shapes() -> None:
    bad = [
        "20260308T100000junk",
        "20260308T100000Zjunk",
        "20260308T100000zfoo",
        "20260308T100000+0800",
        "20260308T100000-0800",
        "20260308T100000+08:00",
        "20260308T1000",
        "20260308T100000.5Z",
        "20260308T100000ZZ",
        "2026030",
        "20260230T100000Z",
    ]

    for value in bad:
        with pytest.raises(ValueError):
            parse_dt(value, {}, TZ)


def test_parse_dt_accepts_supported_forms_and_lowercase_designators() -> None:
    floating, floating_day = parse_dt("20260308T100000", {}, TZ)
    assert floating == datetime(2026, 3, 8, 10, 0, tzinfo=TZ) and not floating_day

    upper_utc, _ = parse_dt("20260308T100000Z", {}, TZ)
    lower_utc, _ = parse_dt(" 20260308T100000z ", {}, TZ)
    assert upper_utc == lower_utc == datetime(2026, 3, 8, 10, 0, tzinfo=UTC)

    lower_t, _ = parse_dt("20260308t100000", {}, TZ)
    assert lower_t == datetime(2026, 3, 8, 10, 0, tzinfo=TZ)

    zoned, _ = parse_dt("20260308T100000", {"TZID": "Asia/Tokyo"}, TZ)
    assert zoned == datetime(2026, 3, 8, 10, 0, tzinfo=ZoneInfo("Asia/Tokyo"))

    day, is_day = parse_dt("20260308", {}, TZ)
    explicit_day, explicit_is_day = parse_dt("20260308", {"VALUE": "DATE"}, TZ)
    assert day == explicit_day == datetime(2026, 3, 8, tzinfo=TZ)
    assert is_day and explicit_is_day


def test_bad_rdate_is_skipped_in_either_list_order() -> None:
    text = calendar(
        "BEGIN:VEVENT",
        "UID:first",
        "DTSTART:20260308T100000Z",
        "DTEND:20260308T110000Z",
        "RDATE:20260309T100000Z,20260310T100000junk",
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:second",
        "DTSTART:20260308T100000Z",
        "DTEND:20260308T110000Z",
        "RDATE:20260311T100000junk,20260312T100000Z",
        "END:VEVENT",
    )

    events = parse_ics(text, TZ)
    rows = expand(events, datetime(2026, 3, 8, tzinfo=UTC), datetime(2026, 3, 20, tzinfo=UTC))
    dates = [(row.uid, row.start.astimezone(UTC).date()) for row in rows]

    assert dates == [
        ("first", date(2026, 3, 8)),
        ("second", date(2026, 3, 8)),
        ("first", date(2026, 3, 9)),
        ("second", date(2026, 3, 12)),
    ]


def test_a_malformed_exdate_does_not_remove_the_valid_occurrence() -> None:
    text = calendar(
        "BEGIN:VEVENT",
        "UID:bad-only",
        "DTSTART:20260308T100000Z",
        "DTEND:20260308T110000Z",
        "EXDATE:20260308T100000junk",
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:valid-and-bad",
        "DTSTART:20260308T100000Z",
        "DTEND:20260308T110000Z",
        "EXDATE:20260308T100000Z,20260308T100000junk",
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:bad-and-valid",
        "DTSTART:20260308T100000Z",
        "DTEND:20260308T110000Z",
        "EXDATE:20260308T100000junk,20260308T100000Z",
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:control",
        "DTSTART:20260308T100000Z",
        "DTEND:20260308T110000Z",
        "END:VEVENT",
    )

    rows = expand(
        parse_ics(text, UTC),
        datetime(2026, 3, 8, tzinfo=UTC),
        datetime(2026, 3, 9, tzinfo=UTC),
    )

    assert [row.uid for row in rows] == ["bad-only", "control"]


def test_invalid_dtstart_skips_only_that_event() -> None:
    text = calendar(
        "BEGIN:VEVENT",
        "UID:bad",
        "DTSTART:20260308T100000junk",
        "SUMMARY:Skipped",
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:good",
        "DTSTART:20260308T100000Z",
        "SUMMARY:Kept",
        "END:VEVENT",
    )

    [event] = parse_ics(text, TZ)
    assert event.uid == "good" and event.summary == "Kept"


def test_rdate_period_is_still_skipped() -> None:
    text = calendar(
        "BEGIN:VEVENT",
        "UID:rent",
        "DTSTART;VALUE=DATE:20260308",
        "RDATE;VALUE=DATE:20260309",
        "RDATE;VALUE=PERIOD:20260310T100000Z/PT1H",
        "END:VEVENT",
    )

    events = parse_ics(text, TZ)
    rows = expand(events, datetime(2026, 3, 8, tzinfo=UTC), datetime(2026, 3, 15, tzinfo=UTC))
    assert [row.start.date() for row in rows] == [date(2026, 3, 8), date(2026, 3, 9)]
    assert all(row.end - row.start == timedelta(days=1) for row in rows)
