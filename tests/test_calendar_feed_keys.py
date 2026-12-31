"""Calendar feeds with colliding legacy vault names stay independent.

The tests go through the CLI and local app routes and assert the actual feed contents,
refresh results, stored placeholders, and which vault entries are deleted.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import typer
from fastapi.testclient import TestClient

from nanomuse import cli
from nanomuse.calendar import CalendarFeeds
from nanomuse.config import load_settings, save_app_settings
from nanomuse.llm import MockLLM
from nanomuse.server import create_app
from nanomuse.server.service import MuseService
from nanomuse.vault import CredentialVault

DAY = date(2026, 6, 1)


def _ics(summary: str, day: date = DAY) -> str:
    return (
        "BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nUID:edge\n"
        f"SUMMARY:{summary}\n"
        f"DTSTART:{day:%Y%m%d}T090000Z\nDTEND:{day:%Y%m%d}T100000Z\n"
        "END:VEVENT\nEND:VCALENDAR\n"
    )


def _file(tmp_path: Path, name: str, summary: str, day: date = DAY) -> Path:
    path = tmp_path / name
    path.write_text(_ics(summary, day), encoding="utf-8")
    return path


def _config(tmp_path: Path, extra: str = "") -> Path:
    data = tmp_path / "data"
    config = tmp_path / "config.toml"
    config.write_text(
        f'data_dir = "{data.as_posix()}"\n'
        f'[agent]\nworkspace = "{(tmp_path / "workspace").as_posix()}"\n'
        f'[server]\ntoken = "{secrets.token_hex(16)}"\n' + extra,
        encoding="utf-8",
    )
    return config


def _vault(config: Path) -> CredentialVault:
    settings = load_settings(config)
    return CredentialVault(settings.vault_file, settings.vault_key_file)


def _reader(config: Path) -> CalendarFeeds:
    settings = load_settings(config)
    return CalendarFeeds(
        settings.connectors.calendar,
        vault=CredentialVault(settings.vault_file, settings.vault_key_file),
        cache_file=settings.calendar_cache,
        tz=UTC,
    )


def _app_calendar(config: Path) -> dict:
    settings = load_settings(config)
    return json.loads((settings.data_dir / "app-settings.json").read_text(encoding="utf-8"))[
        "calendar"
    ]


def _use_cli(monkeypatch: pytest.MonkeyPatch, config: Path) -> None:
    monkeypatch.setattr(cli, "_settings", lambda _config: load_settings(config))


def _summaries(config: Path, day: date = DAY) -> list[str]:
    feeds = _reader(config)
    asyncio.run(feeds.refresh(force=True))
    return sorted(o.summary for o in feeds.agenda(day))


@pytest.mark.parametrize(
    ("order", "removed"),
    [
        (("工作", "家庭"), "家庭"),
        (("家庭", "工作"), "工作"),
        (("工作", "家庭"), "工作"),
        (("家庭", "工作"), "家庭"),
    ],
)
def test_cli_chinese_names_keep_their_own_events_and_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: tuple[str, str], removed: str
):
    first = _file(tmp_path, "first.ics", "A 日程")
    second = _file(tmp_path, "second.ics", "B 日程")
    files = {order[0]: first, order[1]: second}
    summaries = {order[0]: "A 日程", order[1]: "B 日程"}
    config = _config(tmp_path)
    _use_cli(monkeypatch, config)

    for name in order:
        cli.calendar_add(name, str(files[name]))
    kept = next(name for name in order if name != removed)

    assert _summaries(config) == sorted(summaries.values())
    urls = [f["url"] for f in _app_calendar(config)["feeds"]]
    assert len(set(urls)) == 2 and all(u.startswith("{{vault:CALENDAR_") for u in urls)

    cli.calendar_remove(removed)
    assert _summaries(config) == [summaries[kept]]
    assert _vault(config).get("CALENDAR_FEED") is None or kept == order[0]
    assert _vault(config).get("CALENDAR_FEED_2") is None or kept != order[0]


def test_cli_normalizes_english_punctuation_and_keeps_legacy_work_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    config = _config(tmp_path)
    _use_cli(monkeypatch, config)
    work = _file(tmp_path, "work.ics", "Work")
    home = _file(tmp_path, "home.ics", "Home")
    dash = _file(tmp_path, "dash.ics", "Dash")
    space = _file(tmp_path, "space.ics", "Space")
    updated = _file(tmp_path, "work2.ics", "Work updated")

    cli.calendar_add("Work", str(work))
    cli.calendar_add("Home", str(home))
    cli.calendar_add("A-B", str(dash))
    cli.calendar_add("A B", str(space))
    assert _summaries(config) == ["Dash", "Home", "Space", "Work"]
    urls = {f["name"]: f["url"] for f in _app_calendar(config)["feeds"]}
    assert urls["Work"] == "{{vault:CALENDAR_WORK}}"
    assert urls["Home"] == "{{vault:CALENDAR_HOME}}"
    assert urls["A-B"] == "{{vault:CALENDAR_A_B}}"
    assert urls["A B"] == "{{vault:CALENDAR_A_B_2}}"

    cli.calendar_add("Work", str(updated))
    assert _summaries(config) == ["Dash", "Home", "Space", "Work updated"]
    runtime = _reader(config)
    asyncio.run(runtime.refresh(force=True))
    assert sum(o.summary == "Work updated" for o in runtime.agenda(DAY)) == 1

    cli.calendar_remove("A B")
    assert _summaries(config) == ["Dash", "Home", "Work updated"]


def test_cli_whitespace_and_case_follow_the_app_name_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    config = _config(tmp_path)
    _use_cli(monkeypatch, config)
    lower = _file(tmp_path, "lower.ics", "lower work")
    upper = _file(tmp_path, "upper.ics", "Upper work")
    spaced = _file(tmp_path, "spaced.ics", "Spaced update")

    cli.calendar_add("Work", str(upper))
    cli.calendar_add("work", str(lower))
    assert _summaries(config) == ["Upper work", "lower work"]
    urls = {f["name"]: f["url"] for f in _app_calendar(config)["feeds"]}
    assert urls["Work"] == "{{vault:CALENDAR_WORK}}"
    assert urls["work"] == "{{vault:CALENDAR_WORK_2}}"

    cli.calendar_add("  Work  ", str(spaced))
    calendar = _app_calendar(config)
    assert [f["name"] for f in calendar["feeds"]].count("Work") == 1
    assert _summaries(config) == ["Spaced update", "lower work"]

    capsys.readouterr()
    with pytest.raises(typer.Exit) as stopped:
        cli.calendar_add("   ", str(spaced))
    assert stopped.value.exit_code == 1
    assert "needs a name" in capsys.readouterr().out


def test_cli_does_not_delete_a_legacy_key_still_referenced_by_another_feed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    config = _config(tmp_path)
    settings = load_settings(config)
    settings.ensure_dirs()
    shared = _file(tmp_path, "shared.ics", "Shared B")
    replacement = _file(tmp_path, "replacement.ics", "Family A")
    CredentialVault(settings.vault_file, settings.vault_key_file).set("CALENDAR_FEED", str(shared))
    save_app_settings(
        settings.data_dir,
        {
            "calendar": {
                "enabled": True,
                "feeds": [
                    {"name": "工作", "url": "{{vault:CALENDAR_FEED}}"},
                    {"name": "家庭", "url": "{{vault:CALENDAR_FEED}}"},
                ],
            }
        },
    )
    _use_cli(monkeypatch, config)

    cli.calendar_remove("家庭")
    assert _vault(config).get("CALENDAR_FEED") == str(shared)
    assert _summaries(config) == ["Shared B"]

    cli.calendar_add("家庭", str(replacement))
    assert _summaries(config) == ["Family A", "Shared B"]
    urls = {f["name"]: f["url"] for f in _app_calendar(config)["feeds"]}
    assert urls["工作"] == "{{vault:CALENDAR_FEED}}"
    assert urls["家庭"] == "{{vault:CALENDAR_FEED_2}}"


def test_toml_custom_vault_key_is_not_overwritten_or_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    custom = _file(tmp_path, "custom.ics", "Custom TOML")
    extra = (
        "[connectors.calendar]\nenabled = true\n"
        "[[connectors.calendar.feeds]]\n"
        'name = "Custom"\nurl = "{{vault:CALENDAR_FEED}}"\n'
    )
    config = _config(tmp_path, extra)
    settings = load_settings(config)
    settings.ensure_dirs()
    CredentialVault(settings.vault_file, settings.vault_key_file).set("CALENDAR_FEED", str(custom))
    app_work = _file(tmp_path, "appwork.ics", "App 工作")
    _use_cli(monkeypatch, config)

    cli.calendar_add("工作", str(app_work))
    assert _summaries(config) == ["App 工作", "Custom TOML"]
    urls = {f["name"]: f["url"] for f in _app_calendar(config)["feeds"]}
    assert urls["工作"] == "{{vault:CALENDAR_FEED_2}}"
    assert _vault(config).get("CALENDAR_FEED") == str(custom)

    cli.calendar_remove("工作")
    assert _vault(config).get("CALENDAR_FEED") == str(custom)
    assert _vault(config).get("CALENDAR_FEED_2") is None
    assert _summaries(config) == ["Custom TOML"]


def test_same_name_toml_feed_is_restored_after_removing_the_app_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_work = _file(tmp_path, "toml.ics", "TOML Work")
    extra = (
        "[connectors.calendar]\nenabled = true\n"
        "[[connectors.calendar.feeds]]\n"
        'name = "Work"\nurl = "{{vault:CALENDAR_WORK}}"\n'
    )
    config = _config(tmp_path, extra)
    settings = load_settings(config)
    settings.ensure_dirs()
    vault = CredentialVault(settings.vault_file, settings.vault_key_file)
    vault.set("CALENDAR_WORK", str(toml_work))
    app_work = _file(tmp_path, "app.ics", "App Work")
    _use_cli(monkeypatch, config)

    cli.calendar_add("Work", str(app_work))
    assert _summaries(config) == ["App Work"]
    assert {f["name"]: f["url"] for f in _app_calendar(config)["feeds"]}["Work"] == (
        "{{vault:CALENDAR_WORK_2}}"
    )
    assert vault.get("CALENDAR_WORK") == str(toml_work)

    cli.calendar_remove("Work")
    assert vault.get("CALENDAR_WORK") == str(toml_work)
    assert _vault(config).get("CALENDAR_WORK_2") is None
    assert _summaries(config) == ["TOML Work"]


def test_server_and_cli_can_add_and_remove_the_same_colliding_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    config = _config(tmp_path)
    today = datetime.now().astimezone().date()
    a = _file(tmp_path, "a.ics", "Server A", today)
    b = _file(tmp_path, "b.ics", "Server B", today)
    settings = load_settings(config)
    service = MuseService(settings, llm=MockLLM([]))
    app = create_app(settings, service)
    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {settings.server.token}"}
        for name, path in (("工作", a), ("家庭", b)):
            response = client.post(
                "/api/connections/calendar/feeds",
                headers=headers,
                json={"name": name, "url": str(path)},
            )
            assert response.status_code == 200 and not response.json().get("error")
        calendar = client.get("/api/calendar?refresh=1", headers=headers).json()
        assert sorted(e["summary"] for e in calendar["events"]) == ["Server A", "Server B"]
        feeds = client.get("/api/connections", headers=headers).json()["calendar"]["feeds"]
        assert all(f["events"] == 1 and f["error"] == "" for f in feeds)

    urls = {f["name"]: f["url"] for f in _app_calendar(config)["feeds"]}
    assert urls == {
        "工作": "{{vault:CALENDAR_FEED}}",
        "家庭": "{{vault:CALENDAR_FEED_2}}",
    }
    _use_cli(monkeypatch, config)
    cli.calendar_remove("家庭")
    assert _summaries(config, today) == ["Server A"]
    assert _vault(config).get("CALENDAR_FEED_2") is None


def test_server_restart_keeps_shadowed_toml_feed_and_reveals_it_on_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    today = datetime.now().astimezone().date()
    toml_file = _file(tmp_path, "toml.ics", "TOML Work", today)
    extra = (
        "[connectors.calendar]\nenabled = true\n"
        "[[connectors.calendar.feeds]]\n"
        'name = "Work"\nurl = "{{vault:CALENDAR_WORK}}"\n'
    )
    config = _config(tmp_path, extra)
    settings = load_settings(config)
    settings.ensure_dirs()
    CredentialVault(settings.vault_file, settings.vault_key_file).set(
        "CALENDAR_WORK", str(toml_file)
    )
    app_file = _file(tmp_path, "app.ics", "App Work", today)
    _use_cli(monkeypatch, config)
    cli.calendar_add("Work", str(app_file))

    # A fresh server loads app Work while config.toml still has the shadowed Work feed.
    settings = load_settings(config)
    service = MuseService(settings, llm=MockLLM([]))
    app = create_app(settings, service)
    with TestClient(app) as client:
        headers = {"Authorization": f"Bearer {settings.server.token}"}
        current = client.get("/api/calendar?refresh=1", headers=headers).json()
        assert [e["summary"] for e in current["events"]] == ["App Work"]
        assert (
            client.delete("/api/connections/calendar/feeds/Work", headers=headers).status_code
            == 200
        )
        revealed = client.get("/api/calendar?refresh=1", headers=headers).json()
        assert [e["summary"] for e in revealed["events"]] == ["TOML Work"]
        feeds = client.get("/api/connections", headers=headers).json()["calendar"]["feeds"]
        assert [(f["name"], f["from_app"]) for f in feeds] == [("Work", False)]

    assert _vault(config).get("CALENDAR_WORK") == str(toml_file)
    assert _vault(config).get("CALENDAR_WORK_2") is None


def test_calendar_add_respects_an_existing_vault_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    load_settings(config).ensure_dirs()
    _use_cli(monkeypatch, config)
    _vault(config).set("CALENDAR_WORK", "reserved")
    cli.calendar_add("Work", str(_file(tmp_path, "new.ics", "Work")))
    assert _vault(config).get("CALENDAR_WORK") == "reserved"
    assert _summaries(config) == ["Work"]
    cli.calendar_remove("Work")
    assert _vault(config).get("CALENDAR_WORK") == "reserved"
