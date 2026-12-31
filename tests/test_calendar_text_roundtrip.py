"""Drafted iCalendar text escapes all user line endings before UTF-8 folding."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from nanomuse.calendar.feeds import CalendarFeeds
from nanomuse.calendar.ics import make_ics, parse_ics
from nanomuse.config import CalendarSettings
from nanomuse.tools.calendar_tool import Calendar

START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
END = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)


def written_event(
    *,
    summary: str = "Planning",
    location: str = "",
    description: str = "",
) -> tuple[str, str, bytes]:
    text = make_ics(
        summary,
        START,
        END,
        location=location,
        description=description,
        uid="roundtrip@nanomuse",
    )
    events = parse_ics(text, UTC)
    assert len(events) == 1
    return events[0].summary, events[0].location, text.encode("utf-8")


def assert_physical_lines(payload: bytes) -> list[bytes]:
    assert payload.endswith(b"\r\n")
    without_breaks = payload.replace(b"\r\n", b"")
    assert b"\r" not in without_breaks, "raw carriage return inside a content line"
    assert b"\n" not in without_breaks, "bare line feed inside a content line"
    lines = payload[: -len(b"\r\n")].split(b"\r\n")
    assert lines
    assert all(0 < len(line) <= 75 for line in lines)
    # Each physical line must be valid on its own, including folded continuations.
    for line in lines:
        line.decode("utf-8")
    return lines


def test_lf_multiline_description_roundtrip_control() -> None:
    summary, location, payload = written_event(
        summary="First\nSecond",
        location="Room 1\nRoom 2",
        description="first\nsecond\nthird",
    )
    assert summary == "First\nSecond"
    assert location == "Room 1\nRoom 2"
    assert parse_ics(payload.decode("utf-8"), UTC)[0].description == "first\nsecond\nthird"
    lines = assert_physical_lines(payload)
    assert any(line.startswith(b"DESCRIPTION:first\\nsecond\\nthird") for line in lines)


def test_literal_backslash_sequences_stay_literal_control() -> None:
    summary, location, payload = written_event(
        summary=r"keep \n literal",
        location=r"path\room, desk; 1",
        description="literal \\n then\nreal break",
    )
    event = parse_ics(payload.decode("utf-8"), UTC)[0]
    assert summary == r"keep \n literal"
    assert location == r"path\room, desk; 1"
    assert event.description == "literal \\n then\nreal break"
    assert_physical_lines(payload)


def test_crlf_description_roundtrip() -> None:
    summary, _, payload = written_event(
        summary="Planning\r\nReview",
        description="first\r\nsecond\r\nthird",
    )
    event = parse_ics(payload.decode("utf-8"), UTC)[0]
    assert summary == "Planning\nReview"
    assert event.description == "first\nsecond\nthird"
    assert_physical_lines(payload)


def test_cr_description_roundtrip() -> None:
    _, location, payload = written_event(
        location="Room 1\rRoom 2",
        description="first\rsecond\rthird",
    )
    event = parse_ics(payload.decode("utf-8"), UTC)[0]
    assert location == "Room 1\nRoom 2"
    assert event.description == "first\nsecond\nthird"
    assert_physical_lines(payload)


def test_mixed_line_endings_in_all_text_fields_normalize() -> None:
    summary, location, payload = written_event(
        summary="One\r\nTwo\rThree\nFour",
        location="Room 1\r\n  indented\rline",
        description="keep \\n literal; then\r\nsecond\rthird\nfourth, end",
    )
    event = parse_ics(payload.decode("utf-8"), UTC)[0]
    assert summary == "One\nTwo\nThree\nFour"
    assert location == "Room 1\n  indented\nline"
    assert event.description == "keep \\n literal; then\nsecond\nthird\nfourth, end"
    assert_physical_lines(payload)


def test_crlf_long_unicode_text_folds_without_losing_text() -> None:
    summary = "周会安排\r\n" + "确认会议室与参会人员" * 5 + "😀"
    description = "第一行\r\n" + "记录每一项决定与负责人" * 4 + "\r最后一行"
    got_summary, _, payload = written_event(summary=summary, description=description)
    event = parse_ics(payload.decode("utf-8"), UTC)[0]
    assert got_summary == "周会安排\n" + "确认会议室与参会人员" * 5 + "😀"
    assert event.description == "第一行\n" + "记录每一项决定与负责人" * 4 + "\n最后一行"
    assert_physical_lines(payload)


async def draft_calendar(tmp_path: Path) -> Calendar:
    feeds = CalendarFeeds(settings=CalendarSettings(), tz=ZoneInfo("UTC"))
    return Calendar(feeds=feeds, workspace=tmp_path)


def draft_bytes(calendar: Calendar) -> bytes:
    files = list((calendar.workspace / "calendar").glob("*.ics"))
    assert len(files) == 1
    return files[0].read_bytes()


async def test_draft_lf_notes_control(tmp_path: Path) -> None:
    calendar = await draft_calendar(tmp_path)
    result = await calendar.execute(
        action="draft",
        title="Planning",
        start="2026-03-02 09:00",
        duration_minutes=60,
        notes="first\nsecond\nthird",
    )
    assert result.ok
    payload = draft_bytes(calendar)
    assert parse_ics(payload.decode("utf-8"), UTC)[0].description == "first\nsecond\nthird"
    assert_physical_lines(payload)


async def test_draft_writes_valid_ics_for_crlf_and_cr_notes(tmp_path: Path) -> None:
    calendar = await draft_calendar(tmp_path)
    result = await calendar.execute(
        action="draft",
        title="Planning",
        start="2026-03-02 09:00",
        duration_minutes=60,
        location="Room 1\r2nd floor",
        notes="first\r\nsecond\rthird\nfourth",
    )
    assert result.ok
    payload = draft_bytes(calendar)
    event = parse_ics(payload.decode("utf-8"), UTC)[0]
    assert event.location == "Room 1\n2nd floor"
    assert event.description == "first\nsecond\nthird\nfourth"
    assert_physical_lines(payload)
