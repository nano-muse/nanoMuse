"""Cached events belong to the source that produced them.

A temporary outage of the same link keeps the last valid snapshot. Changing a feed's
link under the same name invalidates the old snapshot, including after a restart.
"""

from __future__ import annotations

import json
import secrets
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import typer
from fastapi.testclient import TestClient

from nanomuse import cli
from nanomuse.calendar import CalendarFeeds
from nanomuse.config import (
    CalendarFeedSettings,
    CalendarSettings,
    Settings,
)
from nanomuse.llm import MockLLM
from nanomuse.server import create_app
from nanomuse.server.followups import fresh_busy_events
from nanomuse.server.service import MuseService
from nanomuse.vault import CredentialVault

DAY = date(2026, 6, 1)


def _ics(summary: str) -> str:
    return (
        "BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nUID:edge\n"
        f"SUMMARY:{summary}\n"
        "DTSTART;VALUE=DATE:20260601\nDTEND;VALUE=DATE:20260602\n"
        "END:VEVENT\nEND:VCALENDAR\n"
    )


def _summary(feeds: CalendarFeeds) -> list[str]:
    return [o.summary for o in feeds.agenda(DAY)]


def _settings(tmp_path: Path, url: str, cache: Path) -> CalendarSettings:
    return CalendarSettings(
        enabled=True,
        feeds=[CalendarFeedSettings(name="Work", url=url)],
        refresh_minutes=30,
    )


async def test_same_source_offline_keeps_the_last_valid_snapshot(tmp_path: Path):
    source = tmp_path / "work.ics"
    source.write_text(_ics("From A"), encoding="utf-8")
    cache = tmp_path / "calendar-cache.json"
    settings = _settings(tmp_path, str(source), cache)
    feeds = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    await feeds.refresh(force=True)
    assert _summary(feeds) == ["From A"]

    source.unlink()
    await feeds.refresh(force=True)
    assert _summary(feeds) == ["From A"]
    assert feeds.states["Work"].error

    restarted = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    assert _summary(restarted) == ["From A"]

    source.write_text(_ics("From A, refreshed"), encoding="utf-8")
    await feeds.refresh(force=True)
    assert _summary(feeds) == ["From A, refreshed"]


async def test_replacing_with_a_missing_source_isolates_and_persists_no_old_events(
    tmp_path: Path,
):
    first = tmp_path / "a.ics"
    second = tmp_path / "b.ics"
    other = tmp_path / "other.ics"
    first.write_text(_ics("Old A"), encoding="utf-8")
    other.write_text(_ics("Other"), encoding="utf-8")
    cache = tmp_path / "calendar-cache.json"
    settings = CalendarSettings(
        enabled=True,
        feeds=[
            CalendarFeedSettings(name="Work", url=str(first)),
            CalendarFeedSettings(name="Other", url=str(other)),
        ],
        refresh_minutes=30,
    )
    feeds = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    await feeds.refresh(force=True)
    assert sorted(_summary(feeds)) == ["Old A", "Other"]

    settings.feeds[0].url = str(second)
    status = await feeds.refresh(force=True)
    work = next(f for f in status["feeds"] if f["name"] == "Work")
    assert work["error"] and not work["events"]
    assert _summary(feeds) == ["Other"]
    raw = cache.read_text(encoding="utf-8")
    assert "Old A" not in raw
    assert str(second) not in raw and str(first) not in raw

    restarted = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    assert _summary(restarted) == ["Other"]

    second.write_text(_ics("New B"), encoding="utf-8")
    await restarted.refresh(force=True)
    assert sorted(_summary(restarted)) == ["New B", "Other"]
    again = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    assert sorted(_summary(again)) == ["New B", "Other"]
    assert str(second) not in cache.read_text(encoding="utf-8")


async def test_a_valid_empty_source_is_an_empty_snapshot_not_the_old_events(tmp_path: Path):
    source = tmp_path / "same.ics"
    source.write_text(_ics("Before empty"), encoding="utf-8")
    cache = tmp_path / "calendar-cache.json"
    settings = _settings(tmp_path, str(source), cache)
    feeds = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    await feeds.refresh(force=True)

    source.write_text("BEGIN:VCALENDAR\nVERSION:2.0\nEND:VCALENDAR\n", encoding="utf-8")
    status = await feeds.refresh(force=True)
    assert _summary(feeds) == []
    assert status["feeds"][0]["error"] == ""
    restarted = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    assert _summary(restarted) == []
    assert restarted.states["Work"].source


async def test_legacy_cache_without_source_identity_is_not_trusted(tmp_path: Path):
    source = tmp_path / "legacy.ics"
    source.write_text(_ics("Fresh verified"), encoding="utf-8")
    cache = tmp_path / "calendar-cache.json"
    cache.write_text(
        json.dumps(
            {
                "Work": {
                    "ics": _ics("Unverified old"),
                    "fetched_at": time.time(),
                    "error": "",
                }
            }
        ),
        encoding="utf-8",
    )
    settings = _settings(tmp_path, str(source), cache)
    feeds = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    assert _summary(feeds) == []
    assert feeds.stale()

    await feeds.refresh(force=True)
    assert _summary(feeds) == ["Fresh verified"]
    restarted = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    assert _summary(restarted) == ["Fresh verified"]


def test_cli_replacement_failure_does_not_show_the_previous_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    first = tmp_path / "a.ics"
    second = tmp_path / "b.ics"
    first.write_text(_ics("Old A"), encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "data", agent={"workspace": tmp_path / "workspace"})
    settings.ensure_dirs()
    monkeypatch.setattr(cli, "_settings", lambda _config: settings)
    cli.calendar_add("Work", str(first))
    capsys.readouterr()

    with pytest.raises(typer.Exit) as stopped:
        cli.calendar_add("Work", str(second))
    assert stopped.value.exit_code == 1
    output = capsys.readouterr().out
    assert "FileNotFoundError" in output
    assert str(second) not in output and "Old A" not in output

    feeds = CalendarFeeds(
        settings.connectors.calendar,
        cache_file=settings.calendar_cache,
        tz=UTC,
    )
    assert _summary(feeds) == []
    assert "Old A" not in settings.calendar_cache.read_text(encoding="utf-8")


def test_app_replacement_failure_does_not_return_old_events_after_restart(
    settings: Settings, tmp_path: Path
):
    settings.server.token = secrets.token_hex(16)
    service = MuseService(settings, llm=MockLLM([]))
    app = create_app(settings, service)
    today = date.today()
    first = tmp_path / "a.ics"
    second = tmp_path / "b.ics"

    def ics_on_today(summary: str) -> str:
        return (
            "BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nUID:app\n"
            f"SUMMARY:{summary}\n"
            f"DTSTART;VALUE=DATE:{today:%Y%m%d}\n"
            f"DTEND;VALUE=DATE:{today + timedelta(days=1):%Y%m%d}\n"
            "END:VEVENT\nEND:VCALENDAR\n"
        )

    first.write_text(ics_on_today("Old A"), encoding="utf-8")
    with TestClient(app) as client:
        auth = {"Authorization": f"Bearer {settings.server.token}"}
        assert (
            client.post(
                "/api/connections/calendar/feeds",
                headers=auth,
                json={"name": "Work", "url": str(first)},
            ).status_code
            == 200
        )
        assert [
            e["summary"] for e in client.get("/api/calendar", headers=auth).json()["events"]
        ] == ["Old A"]

        failed = client.post(
            "/api/connections/calendar/feeds",
            headers=auth,
            json={"name": "Work", "url": str(second)},
        )
        assert failed.status_code == 200 and failed.json().get("error")
        assert "Old A" not in [
            e["summary"] for e in client.get("/api/calendar", headers=auth).json()["events"]
        ]

        restarted = CalendarFeeds(
            settings.connectors.calendar,
            vault=service.app.vault,
            cache_file=settings.calendar_cache,
            tz=UTC,
        )
        assert [o.summary for o in restarted.agenda(today)] == []

        second.write_text(ics_on_today("New B"), encoding="utf-8")
        added = client.post(
            "/api/connections/calendar/feeds",
            headers=auth,
            json={"name": "Work", "url": str(second)},
        )
        assert added.status_code == 200 and not added.json().get("error")
        assert [
            e["summary"] for e in client.get("/api/calendar", headers=auth).json()["events"]
        ] == ["New B"]


async def test_ordinary_refresh_does_not_reuse_a_fresh_replaced_source(tmp_path: Path) -> None:
    first, second = tmp_path / "a.ics", tmp_path / "b.ics"
    first.write_text(_ics("Old"), encoding="utf-8")
    second.write_text(_ics("New"), encoding="utf-8")
    cache = tmp_path / "cache.json"
    settings = _settings(tmp_path, str(first), cache)
    feeds = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    await feeds.refresh()
    assert _summary(feeds) == ["Old"]
    settings.feeds[0].url = str(second)
    assert _summary(feeds) == [] and feeds.fetched_at == 0
    status = feeds.status()
    assert status["stale"] and status["feeds"][0]["events"] == 0
    assert status["fetched_at"] is None
    await feeds.refresh()
    assert _summary(feeds) == ["New"]


async def test_replacement_during_a_read_cannot_restore_old_calendar_or_reminders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 6, 1, 9, tzinfo=UTC)
    monkeypatch.setattr("nanomuse.calendar.feeds.time.time", now.timestamp)
    first, second = tmp_path / "a.ics", tmp_path / "b.ics"
    old = _ics("Old").replace("DTSTART;VALUE=DATE:20260601", "DTSTART:20260601T100000Z")
    old = old.replace("DTEND;VALUE=DATE:20260602", "DTEND:20260601T103000Z")
    first.write_text(old, encoding="utf-8")
    second.write_text(_ics("New"), encoding="utf-8")
    cache = tmp_path / "cache.json"
    vault = CredentialVault(tmp_path / "vault")
    vault.set("CALENDAR_WORK", str(first))
    settings = _settings(tmp_path, "{{vault:CALENDAR_WORK}}", cache)
    feeds = CalendarFeeds(settings, vault, cache, UTC)
    await feeds.refresh()
    assert [o.summary for o in fresh_busy_events(feeds, now)] == ["Old"]

    async def replace(url: str) -> str:
        assert url == str(first)
        vault.set("CALENDAR_WORK", str(second))
        assert not fresh_busy_events(feeds, now) and not _summary(feeds)
        return old

    with monkeypatch.context() as patch:
        patch.setattr(feeds, "_read", replace)
        status = await feeds.refresh(force=True)
    assert status["stale"] and status["feeds"][0]["events"] == 0
    assert "Old" not in cache.read_text(encoding="utf-8")
    assert not fresh_busy_events(feeds, now)
    await feeds.refresh()
    assert _summary(feeds) == ["New"]


async def test_other_fresh_feed_cannot_mask_a_changed_source_on_restart(tmp_path: Path) -> None:
    first, second = tmp_path / "a.ics", tmp_path / "b.ics"
    first.write_text(_ics("Old"), encoding="utf-8")
    second.write_text(_ics("New"), encoding="utf-8")
    cache = tmp_path / "cache.json"
    settings = _settings(tmp_path, str(first), cache)
    settings.feeds.append(CalendarFeedSettings(name="Other", url=str(first)))
    await CalendarFeeds(settings, cache_file=cache, tz=UTC).refresh()
    settings.feeds[0].url = str(second)
    feeds = CalendarFeeds(settings, cache_file=cache, tz=UTC)
    await feeds.refresh()
    assert sorted(_summary(feeds)) == ["New", "Old"]


def test_legacy_metadata_keeps_error_but_forces_refresh(tmp_path: Path) -> None:
    cache = tmp_path / "cache.json"
    cache.write_text(
        json.dumps({"Work": {"error": "offline", "fetched_at": time.time()}}), encoding="utf-8"
    )
    feeds = CalendarFeeds(_settings(tmp_path, "local.ics", cache), cache_file=cache, tz=UTC)
    assert feeds.states["Work"].error == "offline"
    assert feeds.stale()
