"""Calendar cache writes keep the last complete snapshot.

The failure injectors below write real bytes and then raise OSError. They do not replace
_save_cache, so the production path is exercised from snapshot to temporary file or target.
"""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from nanomuse.calendar import CalendarFeeds
from nanomuse.calendar import feeds as feeds_module
from nanomuse.config import CalendarFeedSettings, CalendarSettings


def _ics(uid: str, pad: int = 0) -> str:
    return (
        "BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\n"
        f"UID:{uid}\nSUMMARY:{uid}\nDESCRIPTION:{'x' * pad}\n"
        "DTSTART;VALUE=DATE:20260601\nDTEND;VALUE=DATE:20260602\n"
        "END:VEVENT\nEND:VCALENDAR\n"
    )


async def _initial(tmp_path: Path) -> tuple[CalendarFeeds, CalendarSettings, Path, Path, Path]:
    first = tmp_path / "A.ics"
    second = tmp_path / "B.ics"
    first.write_text(_ics("A"), encoding="utf-8")
    second.write_text(_ics("B"), encoding="utf-8")
    cache = tmp_path / "calendar-cache.json"
    settings = CalendarSettings(
        enabled=True,
        feeds=[
            CalendarFeedSettings(name="A", url=str(first)),
            CalendarFeedSettings(name="B", url=str(second)),
        ],
        refresh_minutes=30,
    )
    feeds = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    await feeds.refresh(force=True)
    return feeds, settings, first, second, cache


def _names(feeds: CalendarFeeds) -> list[tuple[str, str]]:
    return [(o.calendar, o.summary) for o in feeds.agenda(date(2026, 6, 1))]


async def test_partial_write_failure_keeps_the_previous_bytes_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    feeds, settings, _first, second, cache = await _initial(tmp_path)
    before = cache.read_bytes()
    second.write_text(_ics("B2", 32_000), encoding="utf-8")

    def partial_write_text(path: Path, data: str, *args, **kwargs):  # type: ignore[no-untyped-def]
        with path.open("w", encoding="utf-8") as handle:
            handle.write(data[:4096])
            handle.flush()
        raise OSError("simulated file-size limit after partial write")

    def partial_dump(obj, handle, *args, **kwargs):  # type: ignore[no-untyped-def]
        payload = json.dumps(obj)
        handle.write(payload[:4096])
        handle.flush()
        raise OSError("simulated file-size limit after partial write")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", partial_write_text)
        patch.setattr(feeds_module.json, "dump", partial_dump)
        await feeds.refresh(force=True)

    assert cache.read_bytes() == before, "the target is still the last complete A/B snapshot"
    assert _names(feeds) == [("A", "A"), ("B", "B2")]
    assert [p.name for p in tmp_path.glob(".calendar-cache.json.*.tmp")] == []

    restarted = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    assert _names(restarted) == [("A", "A"), ("B", "B")]
    await restarted.refresh(force=True)
    assert _names(restarted) == [("A", "A"), ("B", "B2")]
    json.loads(cache.read_text(encoding="utf-8"))


async def test_replace_failure_keeps_the_target_and_cleans_the_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    feeds, settings, _first, second, cache = await _initial(tmp_path)
    before = cache.read_bytes()
    second.write_text(_ics("B2", 32_000), encoding="utf-8")

    def refuse_replace(source, destination):  # type: ignore[no-untyped-def]
        raise PermissionError("simulated replace failure")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", refuse_replace)
        await feeds.refresh(force=True)

    assert cache.read_bytes() == before
    assert [p.name for p in tmp_path.glob(".calendar-cache.json.*.tmp")] == []
    restarted = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    assert _names(restarted) == [("A", "A"), ("B", "B")]

    await feeds.refresh(force=True)
    assert _names(CalendarFeeds(settings, cache_file=cache, tz=UTC)) == [
        ("A", "A"),
        ("B", "B2"),
    ]


async def test_first_write_is_private_json_and_rewrites_are_complete(tmp_path: Path):
    only = tmp_path / "only.ics"
    only.write_text(_ics("Only"), encoding="utf-8")
    cache = tmp_path / "calendar-cache.json"
    settings = CalendarSettings(
        enabled=True,
        feeds=[CalendarFeedSettings(name="Only", url=str(only))],
        refresh_minutes=30,
    )
    feeds = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    await feeds.refresh(force=True)

    raw = json.loads(cache.read_text(encoding="utf-8"))
    assert raw["Only"]["ics"].startswith("BEGIN:VCALENDAR")
    if os.name != "nt":
        assert stat.S_IMODE(cache.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.glob(".calendar-cache.json.*.tmp")] == []

    only.write_text(_ics("Only 2"), encoding="utf-8")
    await feeds.refresh(force=True)
    assert [o.summary for o in feeds.agenda(date(2026, 6, 1))] == ["Only 2"]
    assert not any(
        (o.start - datetime(2026, 6, 1, tzinfo=UTC)) == timedelta(0) and o.summary == "Only"
        for o in feeds.agenda(date(2026, 6, 1))
    )


async def test_privacy_failure_does_not_replace_a_valid_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feeds, _, _, second, cache = await _initial(tmp_path)
    before = cache.read_bytes()
    second.write_text(_ics("B2"), encoding="utf-8")

    def refuse(path: Path) -> None:
        raise PermissionError("could not restrict cache permissions")

    monkeypatch.setattr(feeds_module, "keep_private", refuse)
    await feeds.refresh(force=True)
    assert cache.read_bytes() == before
    assert not list(tmp_path.glob(".calendar-cache.json.*.tmp"))
