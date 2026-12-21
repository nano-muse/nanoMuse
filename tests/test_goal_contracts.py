from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from urllib.error import URLError

import pytest
from typer.testing import CliRunner

from nanomuse.app import NanoMuseApp
from nanomuse.cli import app as cli_app
from nanomuse.config import Settings
from nanomuse.goals import GoalStore
from nanomuse.goals.contracts import (
    _read_sha256,
    collect_workspace_evidence,
    serialize_contract,
)
from nanomuse.goals.evaluation import Contract, Criterion, Run, evaluate
from nanomuse.goals.shadow import GoalShadowLedger
from nanomuse.llm import MockLLM
from nanomuse.schema import Function, LLMResponse, ToolCall
from nanomuse.tools.goal_tools import Goals
from nanomuse.ui import HeadlessUI


def _tc(name: str, **args: object) -> ToolCall:
    return ToolCall(id=f"call_{name}", function=Function(name=name, arguments=json.dumps(args)))


def _make_contract(
    goal_id: str,
    *,
    revision: int = 1,
    subject: str = "workspace://report.md",
    collector: str = "file.bytes.v1",
    metric: str = "size_bytes",
    op: str = "gte",
    target: bool | int | str = 1,
    unit: str = "bytes",
) -> Contract:
    return Contract(
        goal_id=goal_id,
        revision=revision,
        criteria=(
            Criterion(
                id="artifact_ready",
                subject=subject,
                metric=metric,
                op=op,  # type: ignore[arg-type]
                target=target,
                unit=unit,
                collectors=(collector,),
                tier=1,
            ),
        ),
    )


def test_goal_store_contract_lifecycle_and_monotonic_revision(tmp_path: Path) -> None:
    store = GoalStore(tmp_path / "goals.db")
    goal = store.create("Ship release notes")
    assert store.get_contract(goal.id) is None

    c1 = _make_contract(goal.id, revision=1)
    store.set_contract(goal.id, c1)
    assert store.get_contract(goal.id) == c1

    with pytest.raises(ValueError, match="revision"):
        store.set_contract(goal.id, _make_contract(goal.id, revision=1))

    c2 = _make_contract(goal.id, revision=2, target=10)
    store.set_contract(goal.id, c2)
    assert store.get_contract(goal.id) == c2

    with pytest.raises(ValueError, match="goal_id"):
        store.set_contract(goal.id, _make_contract("g_other", revision=3))

    with pytest.raises(ValueError, match="no goal"):
        store.set_contract("g_missing", _make_contract("g_missing", revision=1))

    assert store.delete_contract(goal.id) is True
    assert store.delete_contract(goal.id) is False
    assert store.get_contract(goal.id) is None
    assert store.get_highest_contract_revision(goal.id) == 2
    assert store.get(goal.id) is not None

    # Clearing must not allow reusing an old revision number.
    with pytest.raises(ValueError, match="revision"):
        store.set_contract(goal.id, _make_contract(goal.id, revision=1))
    with pytest.raises(ValueError, match="revision"):
        store.set_contract(goal.id, _make_contract(goal.id, revision=2))

    store.set_contract(goal.id, _make_contract(goal.id, revision=3))
    assert store.delete(goal.id) is True
    row = store._conn.execute(
        "SELECT 1 FROM goal_contracts WHERE goal_id = ?", (goal.id,)
    ).fetchone()
    assert row is None
    store.close()


def test_goal_store_concurrent_set_contract_rejects_same_revision(tmp_path: Path) -> None:
    db_path = tmp_path / "goals.db"
    store_a = GoalStore(db_path)
    store_b = GoalStore(db_path)
    goal = store_a.create("Concurrent revision guard")
    store_a.set_contract(goal.id, _make_contract(goal.id, revision=1, target=1))

    # Read rev 1 on store_b before store_a commits rev 2, then prove store_b fails to overwrite.
    assert store_b.get_contract(goal.id) is not None
    c2_a = _make_contract(goal.id, revision=2, target=20)
    c2_b = _make_contract(goal.id, revision=2, target=99)
    store_a.set_contract(goal.id, c2_a)
    with pytest.raises(ValueError, match="revision"):
        store_b.set_contract(goal.id, c2_b)

    assert store_b.get_contract(goal.id) == c2_a
    store_a.close()
    store_b.close()

    # True threaded barrier race writing the same revision: exactly 1 succeeds.
    barrier = threading.Barrier(4)

    def _compete(worker_idx: int) -> bool:
        s = GoalStore(db_path)
        try:
            barrier.wait(timeout=5)
            s.set_contract(goal.id, _make_contract(goal.id, revision=3, target=worker_idx))
            return True
        except ValueError:
            return False
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(_compete, range(4)))
    assert outcomes.count(True) == 1
    assert outcomes.count(False) == 3


def test_goal_store_uncommitted_contract_rejected_until_commit(tmp_path: Path) -> None:
    store = GoalStore(tmp_path / "goals.db")
    goal = store.create("Uncommitted guard")
    c1 = _make_contract(goal.id, revision=1)
    store._conn.execute(
        "INSERT INTO goal_contracts (goal_id, revision, contract_json, updated_at) VALUES (?, ?, ?, ?)",
        (goal.id, 1, serialize_contract(c1), "2026-12-04T00:00:00+00:00"),
    )
    assert store._conn.in_transaction is True
    with pytest.raises(sqlite3.OperationalError, match="uncommitted"):
        store.get_contract(goal.id)
    with pytest.raises(sqlite3.OperationalError, match="uncommitted"):
        store.get_highest_contract_revision(goal.id)
    store._conn.rollback()
    assert store.get_contract(goal.id) is None
    store.close()


def test_goal_store_get_contract_fails_closed_on_corrupt_row(tmp_path: Path) -> None:
    store = GoalStore(tmp_path / "goals.db")
    goal = store.create("Corrupt contract guard")
    store._conn.execute(
        "INSERT INTO goal_contracts (goal_id, revision, contract_json, updated_at) VALUES (?, ?, ?, ?)",
        (goal.id, 1, "{not-json", "2026-12-03T00:00:00+00:00"),
    )
    store._conn.commit()
    assert store.get_contract(goal.id) is None

    goal2 = store.create("Non-int revision guard")
    c2 = _make_contract(goal2.id, revision=1)
    store.set_contract(goal2.id, c2)
    store._conn.execute(
        "UPDATE goal_contracts SET revision = 'bad-int' WHERE goal_id = ?",
        (goal2.id,),
    )
    store._conn.commit()
    assert store.get_contract(goal2.id) is None
    store.close()


@pytest.mark.asyncio
async def test_llm_goals_tool_cannot_set_contracts(tmp_path: Path) -> None:
    store = GoalStore(tmp_path / "goals.db")
    goal = store.create("Protected goal")
    tool = Goals(store=store)
    actions = tool.parameters["properties"]["action"]["enum"]
    assert "set_contract" not in actions
    assert "contract" not in actions

    result = await tool.execute(action="set_contract", goal_id=goal.id)
    assert result.ok is False
    assert store.get_contract(goal.id) is None
    store.close()


def test_collect_workspace_evidence_handles_bytes_sha256_and_missing(tmp_path: Path) -> None:
    store = GoalStore(tmp_path / "goals.db")
    goal = store.create("Produce briefing")
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    # Missing file yields no evidence -> criterion remains unknown.
    bytes_contract = _make_contract(goal.id, subject="workspace://brief.md")
    assert (
        collect_workspace_evidence(goal, bytes_contract, "run-1", 1, workspace=workspace, now=100)
        == []
    )

    report = workspace / "brief.md"
    content = b"executive brief\n"
    report.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()

    ev_bytes = collect_workspace_evidence(
        goal, bytes_contract, "run-1", 1, workspace=workspace, now=100
    )
    snap_bytes = evaluate(bytes_contract, Run(id="run-1", attempt=1), ev_bytes, now=100)
    assert snap_bytes["status"] == "verified"

    sha_contract = _make_contract(
        goal.id,
        revision=2,
        subject=report.as_uri(),
        collector="file.sha256.v1",
        metric="sha256",
        op="eq",
        target=digest,
        unit="digest",
    )
    ev_sha = collect_workspace_evidence(
        goal, sha_contract, "run-2", 1, workspace=workspace, now=200
    )
    snap_sha = evaluate(sha_contract, Run(id="run-2", attempt=1), ev_sha, now=200)
    assert snap_sha["status"] == "verified"

    pct_file = workspace / "100%20done.txt"
    pct_file.write_bytes(b"percent-ok")
    pct_contract = _make_contract(
        goal.id,
        revision=3,
        subject=pct_file.as_uri(),
        target=1,
    )
    ev_pct = collect_workspace_evidence(
        goal, pct_contract, "run-3", 1, workspace=workspace, now=300
    )
    snap_pct = evaluate(pct_contract, Run(id="run-3", attempt=1), ev_pct, now=300)
    assert snap_pct["status"] == "verified"
    store.close()


def test_collect_workspace_evidence_blocks_escapes_and_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = GoalStore(tmp_path / "goals.db")
    goal = store.create("Security boundary")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    secret = tmp_path / "outside_secret.txt"
    secret.write_text("top-secret", encoding="utf-8")

    escape_link = workspace / "escape.txt"
    escape_link.symlink_to(secret)
    subdir = workspace / "folder"
    subdir.mkdir()

    valid_file = workspace / "good.txt"
    valid_file.write_bytes(b"ok")
    inside_link = workspace / "inside_link.txt"
    inside_link.symlink_to(valid_file)
    sub_real = workspace / "sub_real"
    sub_real.mkdir()
    nested_real = sub_real / "nested.txt"
    nested_real.write_bytes(b"nested")
    dir_link = workspace / "dir_link"
    dir_link.symlink_to(sub_real)

    for bad_subject in (
        "workspace://../outside_secret.txt",
        "workspace://escape.txt",
        "workspace://inside_link.txt",
        "workspace://dir_link/nested.txt",
        "workspace://folder",
        "workspace://",
        "workspace://a\x00b",
        "workspace://C:/outside.txt",
        "workspace://D:foo",
        secret.resolve().as_uri(),
        escape_link.as_uri(),
        f"{workspace.resolve().as_uri()}/inside_link.txt",
        f"{workspace.resolve().as_uri()}/dir_link/nested.txt",
        f"{valid_file.resolve().as_uri()}?x=1",
        f"{valid_file.resolve().as_uri()}#frag",
        f"{valid_file.resolve().as_uri()}%00x",
        "file:////evil-host/share/file",
        "file:///%5c%5cevil-host/share/file",
        "file://remote-host/etc/passwd",
        "https://example.com/secret.txt",
        "workspace://[draft] report.md",
    ):
        contract = _make_contract(goal.id, subject=bad_subject)
        collected = collect_workspace_evidence(
            goal, contract, "run-sec", 1, workspace=workspace, now=100
        )
        assert collected == [], f"expected no evidence for {bad_subject}"

    # Repeated directory targets must not leak open file descriptors on POSIX.
    def _peek_next_fd() -> int:
        probe = os.dup(0)
        os.close(probe)
        return probe

    dir_contract = _make_contract(goal.id, subject="workspace://folder")
    assert (
        collect_workspace_evidence(goal, dir_contract, "run-fd-warm", 1, workspace=workspace) == []
    )
    before_fd = _peek_next_fd()
    for idx in range(5):
        assert (
            collect_workspace_evidence(goal, dir_contract, f"run-fd-{idx}", 1, workspace=workspace)
            == []
        )
    assert _peek_next_fd() == before_fd

    # Fallback path (platforms without os.supports_dir_fd) still rejects symlinks and dirs cleanly.
    monkeypatch.setattr(os, "supports_dir_fd", set())
    assert (
        collect_workspace_evidence(goal, dir_contract, "run-fb-dir", 1, workspace=workspace) == []
    )
    assert (
        collect_workspace_evidence(
            goal,
            _make_contract(goal.id, subject="workspace://inside_link.txt"),
            "run-fb-lnk",
            1,
            workspace=workspace,
        )
        == []
    )
    assert [
        e.value
        for e in collect_workspace_evidence(
            goal,
            _make_contract(goal.id, subject="workspace://good.txt"),
            "run-fb-ok",
            1,
            workspace=workspace,
        )
    ] == [2]
    monkeypatch.undo()

    # Invalid sibling criterion (including bad bracket URLs) must not drop valid criteria.
    mixed = Contract(
        goal_id=goal.id,
        revision=1,
        criteria=(
            Criterion(
                id="bad_null",
                subject="workspace://a\x00b",
                metric="size_bytes",
                op="gte",
                target=1,
                unit="bytes",
                collectors=("file.bytes.v1",),
            ),
            Criterion(
                id="bad_brackets",
                subject="workspace://[draft] report.md",
                metric="size_bytes",
                op="gte",
                target=1,
                unit="bytes",
                collectors=("file.bytes.v1",),
            ),
            Criterion(
                id="good_file",
                subject="workspace://good.txt",
                metric="size_bytes",
                op="gte",
                target=1,
                unit="bytes",
                collectors=("file.bytes.v1",),
            ),
        ),
    )
    mixed_ev = collect_workspace_evidence(goal, mixed, "run-mix", 1, workspace=workspace, now=100)
    assert [e.criterion_id for e in mixed_ev] == ["good_file"]

    # Oversized files above max_file_bytes are skipped safely (both stat check and streaming read).
    big = workspace / "oversized.txt"
    big.write_bytes(b"0123456789")
    big_contract = _make_contract(goal.id, subject="workspace://oversized.txt")
    assert (
        collect_workspace_evidence(
            goal, big_contract, "run-big", 1, workspace=workspace, now=100, max_file_bytes=4
        )
        == []
    )
    sha_big_contract = _make_contract(
        goal.id,
        revision=2,
        subject="workspace://oversized.txt",
        collector="file.sha256.v1",
        metric="sha256",
        op="eq",
        target="0" * 64,
        unit="digest",
    )
    assert (
        collect_workspace_evidence(
            goal, sha_big_contract, "run-big-sha", 1, workspace=workspace, now=100, max_file_bytes=4
        )
        == []
    )

    # Streaming reader rejects streams that grow past max_bytes mid-read.
    dummy_stat = big.stat()
    assert _read_sha256(io.BytesIO(b"0123456789"), dummy_stat, 4) is None

    # Named pipe (FIFO) must fail closed immediately without blocking.
    if hasattr(os, "mkfifo"):
        fifo_path = workspace / "pipe.fifo"
        os.mkfifo(fifo_path)
        fifo_contract = _make_contract(goal.id, subject="workspace://pipe.fifo")
        assert (
            collect_workspace_evidence(
                goal, fifo_contract, "run-fifo", 1, workspace=workspace, now=100
            )
            == []
        )
    store.close()


@pytest.mark.parametrize(
    "subject",
    (
        "file:////evil-host/share/file",
        "file://///evil-host/share/file",
        "file:///%5c%5cevil-host/share/file",
    ),
)
def test_collect_workspace_evidence_refuses_a_file_url_with_a_hidden_authority(
    tmp_path: Path, subject: str
) -> None:
    store = GoalStore(tmp_path / "goals.db")
    goal = store.create("Security boundary")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    contract = _make_contract(goal.id, subject=subject)

    assert (
        collect_workspace_evidence(
            goal, contract, "run-hidden-host", 1, workspace=workspace, now=100
        )
        == []
    )
    store.close()


@pytest.mark.parametrize(
    "error",
    (
        URLError("file:// scheme is supported only on localhost"),
        ValueError("bad path"),
    ),
)
def test_collect_workspace_evidence_treats_a_url_conversion_failure_as_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: OSError | ValueError
) -> None:
    store = GoalStore(tmp_path / "goals.db")
    goal = store.create("Security boundary")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    contract = _make_contract(goal.id, subject="file:///workspace/<draft>.md")

    def fail(_path: str) -> str:
        raise error

    monkeypatch.setattr("nanomuse.goals.contracts.url2pathname", fail)
    assert (
        collect_workspace_evidence(
            goal, contract, "run-conversion-failure", 1, workspace=workspace, now=100
        )
        == []
    )
    store.close()


@pytest.mark.asyncio
async def test_default_app_wiring_verifies_contract_end_to_end(tmp_path: Path) -> None:
    settings = Settings()
    settings.data_dir = tmp_path / "data"
    settings.agent.workspace = tmp_path / "workspace"
    settings.agent.goal_shadow_eval = True

    llm = MockLLM(
        [
            LLMResponse(
                tool_calls=[
                    _tc(
                        "files",
                        action="write",
                        path="deliverable.md",
                        content="final report body",
                    ),
                ]
            ),
            LLMResponse(tool_calls=[_tc("terminate", status="success", summary="Wrote report.")]),
            LLMResponse(tool_calls=[_tc("terminate", status="success", summary="Done.")]),
        ]
    )
    muse = NanoMuseApp(settings, HeadlessUI(), llm=llm, session_id="s1")
    try:
        goal_verified = muse.goals.create("Deliver report", steps=["Write deliverable"])
        muse.goals.set_contract(
            goal_verified.id,
            _make_contract(goal_verified.id, subject="workspace://deliverable.md"),
        )
        goal_uncontracted = muse.goals.create("No contract yet", steps=["Explore"])

        await muse.advance_goal(goal_verified.id, source="cli_run")
        await muse.advance_goal(goal_uncontracted.id, source="cli_run")

        # Cross-goal contract returned by a buggy provider fails closed to None.
        muse.goal_contract_provider = lambda _g: _make_contract("g_wrong")
        assert muse.resolve_goal_contract(goal_verified) is None

        ledger = GoalShadowLedger(settings.goal_shadow_db)
        try:
            runs_verified = ledger.list_runs(goal_verified.id)
            runs_plain = ledger.list_runs(goal_uncontracted.id)
        finally:
            ledger.close()

        assert len(runs_verified) == 1
        assert runs_verified[0].verdict == "verified"
        assert muse.goals.get(goal_verified.id).status == "active"

        assert len(runs_plain) == 1
        assert runs_plain[0].verdict == "unknown"
        assert runs_plain[0].decision_reason == "contract_missing"
    finally:
        await muse.close()


def test_cli_goals_contract_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings()
    settings.data_dir = tmp_path / "data"
    settings.agent.workspace = tmp_path / "workspace"
    settings.ensure_dirs()
    store = GoalStore(settings.goals_db)
    goal = store.create("CLI contract test")
    store.close()

    monkeypatch.setattr("nanomuse.cli._settings", MagicMock(return_value=settings))

    spec_file = tmp_path / "contract.json"
    spec_file.write_text(
        json.dumps(
            {
                "criteria": [
                    {
                        "id": "report_ready",
                        "subject": "workspace://report.md",
                        "metric": "size_bytes",
                        "op": "gte",
                        "target": 1,
                        "unit": "bytes",
                        "collectors": ["file.bytes.v1"],
                        "tier": 1,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    runner = CliRunner()
    r1 = runner.invoke(cli_app, ["goals", "contract", "set", goal.id, "--file", str(spec_file)])
    assert r1.exit_code == 0, r1.output

    r_show = runner.invoke(cli_app, ["goals", "contract", "show", goal.id])
    assert r_show.exit_code == 0, r_show.output
    shown = json.loads(r_show.stdout)
    assert shown["goal_id"] == goal.id
    assert shown["revision"] == 1

    # Re-applying without revision bumps revision automatically.
    r2 = runner.invoke(cli_app, ["goals", "contract", "set", goal.id, "--file", str(spec_file)])
    assert r2.exit_code == 0, r2.output
    shown2 = json.loads(runner.invoke(cli_app, ["goals", "contract", "show", goal.id]).stdout)
    assert shown2["revision"] == 2

    r_clear = runner.invoke(cli_app, ["goals", "contract", "clear", goal.id])
    assert r_clear.exit_code == 0, r_clear.output
    r_show_after = runner.invoke(cli_app, ["goals", "contract", "show", goal.id])
    assert r_show_after.exit_code == 1

    # Re-applying via CLI after clear continues monotonically to revision 3.
    r3 = runner.invoke(cli_app, ["goals", "contract", "set", goal.id, "--file", str(spec_file)])
    assert r3.exit_code == 0, r3.output
    shown3 = json.loads(runner.invoke(cli_app, ["goals", "contract", "show", goal.id]).stdout)
    assert shown3["revision"] == 3

    # Corrupt database or SQLite integer overflow fails cleanly with non-zero exit code.
    overflow_file = tmp_path / "overflow.json"
    overflow_file.write_text(
        json.dumps(
            {
                "revision": 2**63,
                "criteria": [
                    {
                        "id": "report_size",
                        "subject": "workspace://report.txt",
                        "metric": "size_bytes",
                        "op": "gte",
                        "target": 1,
                        "unit": "bytes",
                        "collectors": ["file.bytes.v1"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    overflow_res = runner.invoke(
        cli_app, ["goals", "contract", "set", goal.id, "--file", str(overflow_file)]
    )
    assert overflow_res.exit_code == 1
    assert overflow_res.exception is None or isinstance(overflow_res.exception, SystemExit)

    settings.goals_db.write_text("not-a-sqlite-db", encoding="utf-8")
    for argv in (
        ["goals", "contract", "show", goal.id],
        ["goals", "contract", "set", goal.id, "--file", str(spec_file)],
        ["goals", "contract", "clear", goal.id],
    ):
        err_res = runner.invoke(cli_app, argv)
        assert err_res.exit_code == 1
        assert err_res.exception is None or isinstance(err_res.exception, SystemExit)


def test_collect_workspace_evidence_rejects_mid_read_file_modification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = GoalStore(tmp_path / "goals.db")
    goal = store.create("Concurrent edit")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "report.txt"
    target.write_bytes(b"initial")
    digest = hashlib.sha256(b"initial").hexdigest()
    contract = _make_contract(
        goal.id,
        subject="workspace://report.txt",
        collector="file.sha256.v1",
        metric="sha256",
        unit="digest",
        op="eq",
        target=digest,
    )

    real_read_sha256 = _read_sha256

    def mutating_reader(fh: Any, st: os.stat_result, max_bytes: int) -> str | None:
        # Simulate another process appending after the file descriptor was opened and stated.
        with target.open("ab") as writer:
            writer.write(b"-mutated")
        return real_read_sha256(fh, st, max_bytes)

    monkeypatch.setattr("nanomuse.goals.contracts._read_sha256", mutating_reader)
    monkeypatch.setitem(
        __import__("nanomuse.goals.contracts", fromlist=["_COLLECTORS"])._COLLECTORS,
        "file.sha256.v1",
        ("sha256", "digest", mutating_reader),
    )

    collected = collect_workspace_evidence(
        goal, contract, "run-race-edit", 1, workspace=workspace, now=100
    )
    assert collected == []
    snap = evaluate(contract, Run(id="run-race-edit", attempt=1), collected, now=100)
    assert snap["status"] == "unknown"
    store.close()


@pytest.mark.parametrize("fallback", [False, True])
def test_collect_workspace_evidence_rejects_external_hardlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fallback: bool
) -> None:
    if fallback:
        monkeypatch.setattr(os, "supports_dir_fd", set())
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"outside the workspace")
    try:
        os.link(outside, workspace / "report.txt")
    except OSError as exc:
        pytest.skip(f"hardlinks unavailable: {exc}")
    store = GoalStore(tmp_path / "goals.db")
    try:
        goal = store.create("Check workspace artifact")
        contract = _make_contract(goal.id, subject="workspace://report.txt")
        evidence = collect_workspace_evidence(
            goal, contract, "run-hardlink", 1, workspace=workspace, now=100
        )
        assert evidence == []
        assert evaluate(contract, Run(id="run-hardlink"), evidence, now=100)["status"] == "unknown"
    finally:
        store.close()


@pytest.mark.skipif(os.name != "posix", reason="requires renaming an open file's directory")
@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("replacement", ["different_file", "symlink", "missing"])
def test_collect_workspace_evidence_rejects_replaced_parent_after_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fallback: bool,
    replacement: str,
) -> None:
    from nanomuse.goals import contracts

    if fallback:
        monkeypatch.setattr(os, "supports_dir_fd", set())
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    parent = workspace / "reports"
    parent.mkdir()
    original = b"expected report"
    (parent / "report.txt").write_bytes(original)
    moved = tmp_path / "moved"

    def replacing_reader(fh: Any, st: os.stat_result, max_bytes: int) -> str | None:
        result = _read_sha256(fh, st, max_bytes)
        parent.rename(moved)
        if replacement == "different_file":
            parent.mkdir()
            (parent / "report.txt").write_bytes(b"different data!")
        elif replacement == "symlink":
            parent.symlink_to(moved, target_is_directory=True)
        # Moving the parent leaves the opened file's fstat unchanged.
        assert os.fstat(fh.fileno()).st_ctime_ns == st.st_ctime_ns
        return result

    monkeypatch.setitem(
        contracts._COLLECTORS, "file.sha256.v1", ("sha256", "digest", replacing_reader)
    )
    store = GoalStore(tmp_path / "goals.db")
    try:
        goal = store.create("Verify current report")
        contract = _make_contract(
            goal.id,
            subject="workspace://reports/report.txt",
            collector="file.sha256.v1",
            metric="sha256",
            unit="digest",
            op="eq",
            target=hashlib.sha256(original).hexdigest(),
        )
        evidence = collect_workspace_evidence(
            goal, contract, "run-swap", 1, workspace=workspace, now=100
        )
        assert evidence == []
        assert evaluate(contract, Run(id="run-swap"), evidence, now=100)["status"] == "unknown"
    finally:
        store.close()


async def test_goal_contract_indirect_tool_boundaries(tmp_path: Path) -> None:
    from nanomuse.config import SentinelSettings
    from nanomuse.sentinel import Decision, Policy
    from nanomuse.tools.files import Files
    from nanomuse.tools.shell import PythonExecute, Shell

    data_dir = tmp_path / "data"
    workspace = tmp_path / "workspace"
    data_dir.mkdir()
    workspace.mkdir()
    settings = Settings(data_dir=data_dir)
    settings.agent.workspace = workspace

    store = GoalStore(settings.goals_db)
    goal = store.create("Protect contracts", steps=["Step 1"])

    # 1. LLM goals tool has no contract write actions.
    goals_tool = Goals(store=store)
    assert not any("contract" in a for a in goals_tool.parameters["properties"]["action"]["enum"])
    store.close()

    # 2. Files tool cannot read or tamper with goals.db / goal-shadow.db outside workspace.
    files_tool = Files(workspace=workspace)
    for target_db in (settings.goals_db, settings.goal_shadow_db):
        for action, extra in (
            ("read", {}),
            ("write", {"content": "corrupt"}),
            ("append", {"content": "corrupt"}),
        ):
            res = await files_tool.execute(action=action, path=str(target_db), **extra)
            assert res.error is not None and "outside the workspace" in res.error
        assert (
            Policy(SentinelSettings(mode="ask"))
            .evaluate(
                "files",
                {"action": "write", "path": str(target_db), "content": "corrupt"},
                files_tool.assess(
                    {"action": "write", "path": str(target_db), "content": "corrupt"}
                ),
            )
            .decision
            == Decision.ASK
        )

    # 3. Indirect shell / python_execute paths require Sentinel approval under ask/strict modes.
    shell_tool = Shell(workspace=workspace)
    python_tool = PythonExecute(workspace=workspace)
    shell_args = {"command": f"nanomuse goals contract set {goal.id} --file contract.json"}
    python_args = {"code": f"import sqlite3; sqlite3.connect({str(settings.goals_db)!r})"}
    shell_assess = shell_tool.assess(shell_args)
    python_assess = python_tool.assess(python_args)
    for mode in ("ask", "strict"):
        policy = Policy(SentinelSettings(mode=mode))
        assert policy.evaluate("shell", shell_args, shell_assess).decision == Decision.ASK
        assert (
            policy.evaluate("python_execute", python_args, python_assess).decision == Decision.ASK
        )
