"""Calendar windows at the last representable day.

Reads stay left-closed and right-open. A window whose exclusive end would need a date
after 9999-12-31 is rejected with a user-facing error instead of leaking OverflowError
or claiming the day is full of free time.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import typer

from nanomuse import cli
from nanomuse.calendar import CalendarFeeds
from nanomuse.calendar.ics import day_bounds
from nanomuse.config import CalendarFeedSettings, CalendarSettings, Settings, apply_app_settings
from nanomuse.tools.calendar_tool import Calendar


def _ics(*days: date) -> str:
    events = []
    for i, day in enumerate(days):
        events.append(
            "BEGIN:VEVENT\n"
            f"UID:edge-{i}\nSUMMARY:Edge {i}\n"
            f"DTSTART:{day:%Y%m%d}T090000Z\nDTEND:{day:%Y%m%d}T100000Z\n"
            "END:VEVENT"
        )
    return "BEGIN:VCALENDAR\nVERSION:2.0\n" + "\n".join(events) + "\nEND:VCALENDAR\n"


def _feeds(tmp_path: Path, tz: tzinfo) -> CalendarFeeds:
    path = tmp_path / "edge.ics"
    path.write_text(_ics(date.max - timedelta(days=1), date.max), encoding="utf-8")
    settings = CalendarSettings(
        enabled=True,
        feeds=[CalendarFeedSettings(name="Edge", url=str(path))],
        refresh_minutes=30,
    )
    return CalendarFeeds(settings, cache_file=tmp_path / "cache.json", tz=tz)


@pytest.mark.parametrize("tz", [UTC, ZoneInfo("Asia/Shanghai"), ZoneInfo("America/New_York")])
async def test_agenda_accepts_the_last_complete_day_in_every_zone(tmp_path: Path, tz: tzinfo):
    feeds = _feeds(tmp_path, tz)
    await feeds.refresh(force=True)
    last_complete = date.max - timedelta(days=1)

    assert [o.summary for o in feeds.agenda(last_complete)] == ["Edge 0"]
    # The day before the maximum day is still a normal single-day read.
    assert day_bounds(last_complete, tz)[1] > day_bounds(last_complete, tz)[0]


@pytest.mark.parametrize("tz", [UTC, ZoneInfo("Asia/Shanghai"), ZoneInfo("America/New_York")])
async def test_unrepresentable_agenda_windows_raise_a_value_error(tmp_path: Path, tz: tzinfo):
    feeds = _feeds(tmp_path, tz)
    await feeds.refresh(force=True)

    with pytest.raises(ValueError, match="cannot be represented"):
        feeds.agenda(date.max)
    with pytest.raises(ValueError, match="cannot be represented"):
        feeds.agenda(date.max - timedelta(days=1), days=2)
    with pytest.raises(ValueError, match="cannot be represented"):
        day_bounds(date.max, tz)


async def test_free_time_never_turns_an_unrepresentable_day_into_an_empty_answer(
    tmp_path: Path,
):
    feeds = _feeds(tmp_path, UTC)
    await feeds.refresh(force=True)
    with pytest.raises(ValueError, match="cannot be represented"):
        feeds.free_slots(date.max)

    tool = Calendar(feeds=feeds, workspace=tmp_path / "workspace")
    result = await tool.execute(action="free", day=date.max.isoformat())
    assert not result.ok and "cannot be represented" in result.error
    result = await tool.execute(
        action="agenda", day=(date.max - timedelta(days=1)).isoformat(), days=2
    )
    assert not result.ok and "cannot be represented" in result.error


def test_cli_reports_an_unrepresentable_window_and_exits_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    ics = tmp_path / "edge.ics"
    ics.write_text(_ics(date.max - timedelta(days=1), date.max), encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "data", agent={"workspace": tmp_path / "workspace"})
    settings.ensure_dirs()
    apply_app_settings(
        settings,
        {"calendar": {"enabled": True, "feeds": [{"name": "Edge", "url": str(ics)}]}},
    )
    monkeypatch.setattr(cli, "_settings", lambda _config: settings)

    for call in (
        lambda: cli.calendar_agenda(None, date.max.isoformat()),
        lambda: cli.calendar_agenda(None, (date.max - timedelta(days=1)).isoformat(), days=2),
        lambda: cli.calendar_free(None, date.max.isoformat()),
        lambda: cli.calendar_free(None, "2026-06-01-extra"),
    ):
        with pytest.raises(typer.Exit) as stopped:
            call()
        assert stopped.value.exit_code == 1
    captured = capsys.readouterr()
    assert "cannot be represented" in captured.out
    assert "Traceback" not in captured.out and "Traceback" not in captured.err


def test_first_day_must_have_a_representable_utc_start(tmp_path: Path) -> None:
    feeds = _feeds(tmp_path, ZoneInfo("Asia/Shanghai"))
    with pytest.raises(ValueError, match="cannot be represented"):
        feeds.search("", date.min, 0, 0)
    with pytest.raises(ValueError, match="cannot be represented"):
        feeds.free_slots(date.min)


def test_day_bounds_keep_midnight_and_dst_boundaries(tmp_path: Path):
    new_york = ZoneInfo("America/New_York")
    start, end = day_bounds(date(2026, 3, 8), new_york)
    assert start == datetime(2026, 3, 8, tzinfo=new_york)
    assert start == datetime.combine(date(2026, 3, 8), time.min, tzinfo=new_york)
    assert end.astimezone(UTC) - start.astimezone(UTC) == timedelta(hours=23)

    fall_start, fall_end = day_bounds(date(2026, 11, 1), new_york)
    assert fall_end.astimezone(UTC) - fall_start.astimezone(UTC) == timedelta(hours=25)

    path = tmp_path / "midnight.ics"
    path.write_text(
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:midnight\nSUMMARY:Midnight\n"
        "DTSTART:20260308T050000Z\nDTEND:20260308T060000Z\n"
        "END:VEVENT\nEND:VCALENDAR\n",
        encoding="utf-8",
    )
    feeds = CalendarFeeds(
        CalendarSettings(
            enabled=True,
            feeds=[CalendarFeedSettings(name="Edge", url=str(path))],
            refresh_minutes=30,
        ),
        tz=new_york,
    )
    asyncio.run(feeds.refresh(force=True))
    # 05:00Z is midnight after the spring change; the previous day must not include it.
    assert feeds.agenda(date(2026, 3, 7)) == []
    assert [o.summary for o in feeds.agenda(date(2026, 3, 8))] == ["Midnight"]
