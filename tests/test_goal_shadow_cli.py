from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from nanomuse.cli import app as cli_app
from nanomuse.config import Settings
from nanomuse.goals.evaluation import Contract, Criterion, Evidence, observation
from nanomuse.goals.shadow import GoalShadowLedger, summarize_shadow_runs

NOW = 40_000


def _settings_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db_path: Path) -> Settings:
    settings = Settings()
    settings.data_dir = db_path.parent
    settings.agent.workspace = tmp_path / "workspace"
    monkeypatch.setattr("nanomuse.cli._settings", MagicMock(return_value=settings))
    return settings


def _contract(
    goal_id: str,
    *,
    criterion_id: str = "c1",
    metric: str = "sha256",
    op: str = "eq",
    target: Any = "abc",
    unit: str = "digest",
    collector: str = "file.sha256.v1",
    subject: str = "workspace://artifact.txt",
    tier: int = 1,
) -> Contract:
    return Contract(
        goal_id=goal_id,
        revision=1,
        criteria=(
            Criterion(
                id=criterion_id,
                subject=subject,
                metric=metric,
                op=op,  # type: ignore[arg-type]
                target=target,
                unit=unit,
                collectors=(collector,),
                max_age=3600,
                tier=tier,
            ),
        ),
    )


def _evidence(contract: Contract, run_id: str, value: Any, *, observed_at: int = NOW) -> Evidence:
    criterion = contract.criteria[0]
    return observation(
        id=f"ev-{run_id}",
        goal_id=contract.goal_id,
        revision=contract.revision,
        run_id=run_id,
        attempt=1,
        call_id=f"call-{run_id}",
        criterion_id=criterion.id,
        collector=criterion.collectors[0],
        observed_at=observed_at,
        collected_at=observed_at,
        subject=criterion.subject,
        metric=criterion.metric,
        value=value,
        unit=criterion.unit,
    )


def _seed_finished_run(
    ledger: GoalShadowLedger,
    *,
    run_id: str,
    goal_id: str,
    store_status: str,
    contract: Contract | None = None,
    evidence: list[Evidence] | None = None,
) -> None:
    ledger.begin_run(
        run_id,
        goal_id=goal_id,
        source="test",
        contract=contract,
        goal_store_status=store_status,
        now=NOW,
    )
    ledger.finish_run(
        run_id,
        1,
        state="completed",
        evidence=evidence or [],
        now=NOW + 1,
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _aux_files(directory: Path) -> set[str]:
    return {path.name for path in directory.iterdir() if path.name.endswith(("-wal", "-shm"))}


def test_missing_database_reports_zero_and_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "not-created"
    db_path = data_dir / "goal-shadow.db"
    _settings_for(tmp_path, monkeypatch, db_path)

    summary = summarize_shadow_runs(db_path)
    assert summary == {
        "exists": False,
        "total_runs": 0,
        "by_verdict": {},
        "false_completions": 0,
        "unknown_runs": 0,
        "evidence_kinds": {"file.sha256.v1": 0, "file.bytes.v1": 0},
        "conflicts": 0,
        "observation_loss": 0,
        "skipped_records": 0,
        "recent_discrepancies": [],
    }
    assert not data_dir.exists()

    runner = CliRunner()
    result = runner.invoke(cli_app, ["goals", "shadow"])
    assert result.exit_code == 0, result.output
    assert "No shadow ledger" in result.stdout
    assert not db_path.exists()
    assert not data_dir.exists()

    as_json = runner.invoke(cli_app, ["goals", "shadow", "--json"])
    assert as_json.exit_code == 0, as_json.output
    assert json.loads(as_json.stdout)["exists"] is False
    assert not data_dir.exists()


def test_summary_and_cli_keep_ledger_bytes_and_mtime_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "data" / "goal-shadow.db"
    db_path.parent.mkdir()
    _settings_for(tmp_path, monkeypatch, db_path)
    ledger = GoalShadowLedger(db_path)
    try:
        contract = _contract("g_readonly")
        _seed_finished_run(
            ledger,
            run_id="r_readonly",
            goal_id=contract.goal_id,
            store_status="done",
            contract=contract,
            evidence=[_evidence(contract, "r_readonly", "def")],
        )

        # A live ledger keeps WAL sidecars in place; reading it must not disturb them.
        before_hash = _sha256(db_path)
        before_mtime = db_path.stat().st_mtime_ns
        before_aux = _aux_files(db_path.parent)
        assert before_aux == {"goal-shadow.db-wal", "goal-shadow.db-shm"}

        summary = summarize_shadow_runs(db_path)
        assert summary["exists"] is True
        assert summary["total_runs"] == 1
        assert summary["false_completions"] == 1

        runner = CliRunner()
        result = runner.invoke(cli_app, ["goals", "shadow", "--json"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["total_runs"] == 1

        assert _sha256(db_path) == before_hash
        assert db_path.stat().st_mtime_ns == before_mtime
        assert _aux_files(db_path.parent) == before_aux
    finally:
        ledger.close()

    # A cleanly closed ledger has no sidecars. Opening it must not recreate them.
    before_hash = _sha256(db_path)
    before_mtime = db_path.stat().st_mtime_ns
    before_aux = _aux_files(db_path.parent)
    assert before_aux == set()

    summary = summarize_shadow_runs(db_path)
    assert summary["total_runs"] == 1
    result = CliRunner().invoke(cli_app, ["goals", "shadow"])
    assert result.exit_code == 0, result.output

    assert _sha256(db_path) == before_hash
    assert db_path.stat().st_mtime_ns == before_mtime
    assert _aux_files(db_path.parent) == before_aux


def test_discrepancy_counts_exclude_unknown_and_split_evidence_kinds(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "goal-shadow.db"
    ledger = GoalShadowLedger(db_path)
    try:
        replan = _contract("g_replan")
        _seed_finished_run(
            ledger,
            run_id="r_replan",
            goal_id=replan.goal_id,
            store_status="done",
            contract=replan,
            evidence=[_evidence(replan, "r_replan", "def")],
        )

        _seed_finished_run(
            ledger,
            run_id="r_unknown",
            goal_id="g_unknown",
            store_status="done",
        )

        verified = _contract(
            "g_verified",
            criterion_id="c_bytes",
            metric="size_bytes",
            op="gte",
            target=2,
            unit="bytes",
            collector="file.bytes.v1",
        )
        _seed_finished_run(
            ledger,
            run_id="r_verified",
            goal_id=verified.goal_id,
            store_status="done",
            contract=verified,
            evidence=[_evidence(verified, "r_verified", 2)],
        )

        active = _contract(
            "g_active",
            criterion_id="c_active",
            metric="size_bytes",
            op="gte",
            target=1,
            unit="bytes",
            collector="file.bytes.v1",
        )
        _seed_finished_run(
            ledger,
            run_id="r_active",
            goal_id=active.goal_id,
            store_status="active",
            contract=active,
        )

        # Re-claiming r_replan under a different goal records one conflict row.
        other = _contract("g_other")
        ledger.begin_run(
            "r_replan",
            goal_id=other.goal_id,
            source="test",
            contract=other,
            goal_store_status="done",
            now=NOW + 2,
        )
        ledger.record_observation_loss(3)
    finally:
        ledger.close()

    summary = summarize_shadow_runs(db_path)
    assert summary["total_runs"] == 4
    assert summary["by_verdict"] == {"contradicted": 1, "unknown": 2, "verified": 1}
    assert summary["false_completions"] == 1
    assert summary["unknown_runs"] == 2
    assert summary["evidence_kinds"] == {"file.sha256.v1": 1, "file.bytes.v1": 1}
    assert summary["conflicts"] == 1
    assert summary["observation_loss"] == 3
    assert summary["skipped_records"] == 0
    assert [item["run_id"] for item in summary["recent_discrepancies"]] == [
        "r_unknown",
        "r_replan",
    ]
    assert summary["recent_discrepancies"][0]["verdict"] == "unknown"
    assert summary["recent_discrepancies"][1]["decision"] == "replan"

    filtered = summarize_shadow_runs(db_path, goal_id="g_replan")
    assert filtered["total_runs"] == 1
    assert filtered["false_completions"] == 1
    assert filtered["unknown_runs"] == 0
    assert filtered["evidence_kinds"] == {"file.sha256.v1": 1, "file.bytes.v1": 0}
    assert filtered["conflicts"] == 1
    assert filtered["recent_discrepancies"][0]["run_id"] == "r_replan"

    no_conflict = summarize_shadow_runs(db_path, goal_id="g_verified")
    assert no_conflict["conflicts"] == 0


def test_corrupted_snapshot_is_skipped_without_failing(tmp_path: Path) -> None:
    db_path = tmp_path / "goal-shadow.db"
    ledger = GoalShadowLedger(db_path)
    try:
        contract = _contract("g_corrupt")
        _seed_finished_run(
            ledger,
            run_id="r_corrupt",
            goal_id=contract.goal_id,
            store_status="done",
            contract=contract,
            evidence=[_evidence(contract, "r_corrupt", "def")],
        )
    finally:
        ledger.close()

    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE shadow_runs SET snapshot_json=? WHERE run_id='r_corrupt'",
            ("{not-json",),
        )
        conn.commit()
    finally:
        conn.close()

    summary = summarize_shadow_runs(db_path)
    assert summary["exists"] is True
    assert summary["total_runs"] == 1
    assert summary["skipped_records"] == 1
    assert summary["false_completions"] == 1


def test_non_dict_snapshot_shape_counts_as_skipped(tmp_path: Path) -> None:
    db_path = tmp_path / "goal-shadow.db"
    ledger = GoalShadowLedger(db_path)
    try:
        contract = _contract("g_shape")
        _seed_finished_run(
            ledger,
            run_id="r_shape",
            goal_id=contract.goal_id,
            store_status="done",
            contract=contract,
            evidence=[_evidence(contract, "r_shape", "def")],
        )
    finally:
        ledger.close()

    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE shadow_runs SET snapshot_json=? WHERE run_id='r_shape'",
            ("[]",),
        )
        conn.commit()
    finally:
        conn.close()

    summary = summarize_shadow_runs(db_path)
    assert summary["skipped_records"] == 1
    assert summary["total_runs"] == 1


def test_empty_database_without_tables_reports_zeroes(tmp_path: Path) -> None:
    db_path = tmp_path / "empty.db"
    conn = sqlite3.connect(db_path)
    conn.close()

    summary = summarize_shadow_runs(db_path)
    assert summary["exists"] is True
    assert summary["total_runs"] == 0
    assert summary["by_verdict"] == {}
    assert summary["evidence_kinds"] == {"file.sha256.v1": 0, "file.bytes.v1": 0}
    assert summary["recent_discrepancies"] == []


def test_cli_rejects_zero_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "goal-shadow.db"
    _settings_for(tmp_path, monkeypatch, db_path)

    result = CliRunner().invoke(cli_app, ["goals", "shadow", "--limit", "0"])
    assert result.exit_code != 0
    assert "limit" in result.output.lower()


def test_cli_reports_unreadable_database_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "goal-shadow.db"
    db_path.write_text("not a sqlite database", encoding="utf-8")
    _settings_for(tmp_path, monkeypatch, db_path)

    result = CliRunner().invoke(cli_app, ["goals", "shadow"])
    assert result.exit_code == 1
    assert "cannot read shadow ledger" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)


def test_special_chars_in_db_path_are_uri_encoded(tmp_path: Path) -> None:
    import os

    # '?' is invalid in Windows filenames; '#' and '%' still require URI encoding on Windows.
    name = "ledger#1%20with space.db" if os.name == "nt" else "ledger?copy#1 with space.db"
    db_path = tmp_path / name
    ledger = GoalShadowLedger(db_path)
    try:
        contract = _contract("g_uri")
        _seed_finished_run(
            ledger,
            run_id="r_uri",
            goal_id=contract.goal_id,
            store_status="done",
            contract=contract,
            evidence=[_evidence(contract, "r_uri", "abc")],
        )
    finally:
        ledger.close()

    summary = summarize_shadow_runs(db_path)
    assert summary["exists"] is True
    assert summary["total_runs"] == 1
    assert summary["false_completions"] == 0


def test_wal_without_shm_fails_closed_instead_of_ignoring_wal(tmp_path: Path) -> None:
    import shutil

    source = tmp_path / "source.db"
    writer = sqlite3.connect(source)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE shadow_runs (seq INTEGER PRIMARY KEY)")
        writer.commit()

        target = tmp_path / "copy.db"
        shutil.copyfile(source, target)
        shutil.copyfile(f"{source}-wal", f"{target}-wal")

        with pytest.raises(sqlite3.OperationalError, match="uncheckpointed -wal"):
            summarize_shadow_runs(target)
    finally:
        writer.close()


def test_live_writer_concurrent_read_sees_committed_wal_without_blocking(tmp_path: Path) -> None:
    db_path = tmp_path / "goal-shadow.db"
    writer = GoalShadowLedger(db_path)
    try:
        c1 = _contract("g_live_1")
        _seed_finished_run(
            writer,
            run_id="r_live_1",
            goal_id=c1.goal_id,
            store_status="done",
            contract=c1,
            evidence=[_evidence(c1, "r_live_1", "def")],
        )
        wal = db_path.with_name(f"{db_path.name}-wal")
        shm = db_path.with_name(f"{db_path.name}-shm")
        assert wal.is_file() and shm.is_file()

        first = summarize_shadow_runs(db_path)
        assert first["total_runs"] == 1
        assert first["false_completions"] == 1

        # Writer stays open and commits a second run while diagnostics reads again.
        c2 = _contract("g_live_2")
        _seed_finished_run(
            writer,
            run_id="r_live_2",
            goal_id=c2.goal_id,
            store_status="done",
            contract=c2,
            evidence=[_evidence(c2, "r_live_2", "abc")],
        )
        second = summarize_shadow_runs(db_path)
        assert second["total_runs"] == 2
        assert second["false_completions"] == 1
    finally:
        writer.close()


def test_corrupted_integer_fields_degrade_to_skipped_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "goal-shadow.db"
    ledger = GoalShadowLedger(db_path)
    try:
        contract = _contract("g_bad_int")
        _seed_finished_run(
            ledger,
            run_id="r_bad_int",
            goal_id=contract.goal_id,
            store_status="done",
            contract=contract,
            evidence=[_evidence(contract, "r_bad_int", "def")],
        )
        ledger.record_observation_loss(1)
    finally:
        ledger.close()

    # Corrupt integer columns directly via SQLite's dynamic typing.
    raw = sqlite3.connect(db_path)
    try:
        raw.execute(
            "UPDATE shadow_runs SET attempt='bad', started_at='nan' WHERE run_id='r_bad_int'"
        )
        raw.execute("UPDATE shadow_diagnostics SET value='corrupt' WHERE key='observation_loss'")
        raw.commit()
    finally:
        raw.close()

    summary = summarize_shadow_runs(db_path)
    assert summary["total_runs"] == 1
    assert summary["false_completions"] == 1
    assert summary["observation_loss"] == 0
    assert summary["skipped_records"] == 2
    assert summary["recent_discrepancies"] == []

    _settings_for(tmp_path, monkeypatch, db_path)
    result = CliRunner().invoke(cli_app, ["goals", "shadow", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["skipped_records"] == 2
    assert payload["observation_loss"] == 0
