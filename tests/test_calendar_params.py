"""Quoted iCalendar parameters must not truncate or steal the property value."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from nanomuse.calendar.ics import parse_ics

TZ = ZoneInfo("Asia/Shanghai")


def calendar(*body: str) -> str:
    return "\r\n".join(("BEGIN:VCALENDAR", "VERSION:2.0", *body, "END:VCALENDAR", ""))


def test_quoted_parameter_uri_keeps_the_real_description() -> None:
    text = calendar(
        "BEGIN:VEVENT",
        "UID:plan",
        "DTSTART;TZID=Asia/Shanghai:20260921T093000",
        "DTEND;TZID=Asia/Shanghai:20260921T100000",
        'DESCRIPTION;ALTREP="https://example.invalid/a:b;c,d?x=1";X-LABEL="a;b:c,d";'
        "LANGUAGE=zh-CN:Team: plan",
        "SUMMARY:会议: 计划",
        "END:VEVENT",
    )

    [event] = parse_ics(text, TZ)

    assert event.description == "Team: plan"
    assert event.summary == "会议: 计划"
    assert event.start == datetime(2026, 9, 21, 9, 30, tzinfo=TZ)
    assert event.duration == timedelta(minutes=30)


def test_unquoted_properties_and_body_colons_are_unchanged() -> None:
    text = calendar(
        "BEGIN:VEVENT",
        "UID:plain",
        "DTSTART:20260921T013000Z",
        "DTEND:20260921T020000Z",
        "SUMMARY:Team: plan",
        "DESCRIPTION:One: two; three, four",
        "END:VEVENT",
    )

    [event] = parse_ics(text, TZ)

    assert event.summary == "Team: plan"
    assert event.description == "One: two; three, four"


def test_quoted_parameters_inside_other_parameters_and_tzid_are_preserved() -> None:
    text = calendar(
        "BEGIN:VEVENT",
        "UID:tz",
        'DTSTART;X-NOTE="a:b;c,d";TZID=Asia/Shanghai:20260921T093000',
        'DTEND;ALTREP="https://example.invalid/x:y;z,w";TZID=Asia/Shanghai:20260921T100000',
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:day",
        "DTSTART;VALUE=DATE:20260922",
        "DTEND;VALUE=DATE:20260923",
        "END:VEVENT",
    )

    timed, whole = parse_ics(text, TZ)

    assert timed.start == datetime(2026, 9, 21, 9, 30, tzinfo=TZ)
    assert timed.end == datetime(2026, 9, 21, 10, 0, tzinfo=TZ)
    assert whole.all_day
    assert whole.start.date() == whole.end.date() - timedelta(days=1) == date(2026, 9, 22)


def test_folded_quoted_parameter_and_chinese_description_survive() -> None:
    text = calendar(
        "BEGIN:VEVENT",
        "UID:folded",
        "DTSTART;TZID=Asia/Shanghai:20260921T093000",
        'DESCRIPTION;ALTREP="https://example.invalid/a:b;c,',
        ' d?x=1";LANGUAGE=zh-CN:第一行\\n第二行: 细节',
        "SUMMARY:折叠后的标题",
        "END:VEVENT",
    )

    [event] = parse_ics(text, TZ)

    assert event.description == "第一行\n第二行: 细节"
    assert event.summary == "折叠后的标题"


def test_unclosed_quote_skips_only_the_bad_line() -> None:
    text = calendar(
        "BEGIN:VEVENT",
        "UID:bad",
        "DTSTART:20260921T013000Z",
        'DESCRIPTION;ALTREP="https://example.invalid/a;b:Team: plan',
        "SUMMARY:Still readable",
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:next",
        "DTSTART:20260921T023000Z",
        "SUMMARY:Next event",
        "END:VEVENT",
    )

    bad, nxt = parse_ics(text, TZ)

    assert bad.uid == "bad"
    assert bad.description == ""
    assert bad.summary == "Still readable"
    assert nxt.uid == "next" and nxt.summary == "Next event"


def test_valarm_description_is_still_ignored() -> None:
    text = calendar(
        "BEGIN:VEVENT",
        "UID:alarm",
        "DTSTART:20260921T013000Z",
        'DESCRIPTION;ALTREP="https://example.invalid/a:b;c,d":Main: body',
        "SUMMARY:Alarmed",
        "BEGIN:VALARM",
        "ACTION:DISPLAY",
        "DESCRIPTION:Reminder only",
        "END:VALARM",
        "END:VEVENT",
    )

    [event] = parse_ics(text, TZ)

    assert event.description == "Main: body"
    assert event.summary == "Alarmed"
