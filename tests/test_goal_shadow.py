from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from nanomuse.config import Settings
from nanomuse.goals import GoalStore
from nanomuse.goals.evaluation import Contract, Criterion, Evidence, observation
from nanomuse.goals.shadow import GoalShadowLedger, ShadowGoalObserver

NOW = 20_000


def _contract(goal_id: str, *, revision: int = 1, tier: int = 1) -> Contract:
    return Contract(
        goal_id=goal_id,
        revision=revision,
        criteria=(
            Criterion(
                id="report_valid",
                subject="workspace://report.json",
                metric="valid",
                op="eq",
                target=True,
                unit="boolean",
                collectors=("local.file_validator.v1",),
                max_age=120,
                tier=tier,
            ),
        ),
    )


def _evidence(
    goal_id: str,
    *,
    run_id: str,
    attempt: int = 1,
    revision: int = 1,
    value: bool = True,
    observed_at: int = NOW,
) -> Evidence:
    return observation(
        id=f"ev_{run_id}_{attempt}_{revision}_{observed_at}_{int(value)}",
        goal_id=goal_id,
        revision=revision,
        run_id=run_id,
        attempt=attempt,
        call_id=f"call_{run_id}_{attempt}",
        criterion_id="report_valid",
        collector="local.file_validator.v1",
        observed_at=observed_at,
        collected_at=observed_at,
        subject="workspace://report.json",
        metric="valid",
        value=value,
        unit="boolean",
    )


def test_default_off_and_missing_contract_leave_goal_store_untouched(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    assert settings.goal_shadow_db == tmp_path / "goal-shadow.db"

    store = GoalStore(settings.goals_db)
    goal = store.create("Monthly report", steps=["Draft", "Send"])
    store.set_status(goal.id, "done")

    off = ShadowGoalObserver(settings.goal_shadow_db, enabled=False)
    assert off.begin_run("r_off", goal_id=goal.id, source="service") is None
    assert off.finish_run("r_off", 1, state="completed", now=NOW) is None
    assert not settings.goal_shadow_db.exists()
    off.close()

    on = ShadowGoalObserver(settings.goal_shadow_db, enabled=True)
    started = on.begin_run(
        "r_no_contract",
        goal_id=goal.id,
        source="cli_run",
        goal_store_status="done",
        now=NOW,
    )
    assert started is not None and started.state == "started"
    finished = on.finish_run("r_no_contract", 1, state="completed", now=NOW + 5)
    on.close()

    assert finished is not None
    assert finished.verdict == "unknown"
    assert finished.decision == "continue"
    assert finished.decision_reason == "contract_missing"
    reloaded = store.get(goal.id)
    assert reloaded is not None and reloaded.status == "done"
    store.close()


def test_duplicate_delivery_and_conflict_preservation(tmp_path: Path) -> None:
    db_path = tmp_path / "goal-shadow.db"
    ledger = GoalShadowLedger(db_path)
    contract = _contract("g_dup")

    first = ledger.begin_run(
        "run_occ_1",
        goal_id="g_dup",
        source="service",
        source_key="goal:g_dup:2026-11-29",
        contract=contract,
        goal_store_status="active",
        now=NOW,
    )
    assert first.created is True and first.conflict is False

    # Re-claiming the exact same occurrence creates 0 new attempts.
    dup_claim = ledger.begin_run(
        "run_occ_1",
        goal_id="g_dup",
        source="service",
        source_key="goal:g_dup:2026-11-29",
        contract=contract,
        goal_store_status="active",
        now=NOW + 1,
    )
    assert dup_claim.created is False and dup_claim.conflict is False
    assert dup_claim.attempt == 1

    ev_false = _evidence("g_dup", run_id="run_occ_1", attempt=1, value=False, observed_at=NOW + 2)
    done1 = ledger.finish_run(
        "run_occ_1",
        1,
        state="completed",
        stop_reason="normal",
        evidence=[ev_false],
        now=NOW + 2,
        goal_store_status="done",
    )
    assert done1.verdict == "contradicted"
    assert done1.decision == "replan"

    # Identical duplicate finish callback must be idempotent without re-evaluating or mutating.
    done_dup = ledger.finish_run(
        "run_occ_1",
        1,
        state="completed",
        stop_reason="normal",
        evidence=[ev_false],
        now=NOW + 99,
        goal_store_status="done",
    )
    assert done_dup.conflict is False
    assert done_dup.finished_at == done1.finished_at
    assert done_dup.snapshot == done1.snapshot

    # Conflicting duplicate finish with different evidence keeps first committed snapshot.
    ev_true = _evidence("g_dup", run_id="run_occ_1", attempt=1, value=True, observed_at=NOW + 3)
    done_conflict = ledger.finish_run(
        "run_occ_1",
        1,
        state="completed",
        stop_reason="normal",
        evidence=[ev_true],
        now=NOW + 3,
    )
    assert done_conflict.conflict is True
    assert done_conflict.verdict == "contradicted"
    assert len(ledger.list_conflicts("run_occ_1")) == 1

    # Explicit attempt=1 re-claim under the same source_key but a different run_id records a conflict cleanly.
    reclaim_conflict = ledger.begin_run(
        "run_occ_other",
        goal_id="g_dup",
        source="service",
        source_key="goal:g_dup:2026-11-29",
        attempt=1,
        contract=contract,
        now=NOW + 4,
    )
    assert reclaim_conflict.conflict is True
    assert reclaim_conflict.run_id == "run_occ_1"
    assert len(ledger.list_conflicts("run_occ_1")) == 2

    # Positive control: two distinct manual advances produce two separate run IDs.
    m1 = ledger.begin_run("manual_1", goal_id="g_dup", source="service", source_key="goal:g_dup:m1")
    m2 = ledger.begin_run("manual_2", goal_id="g_dup", source="service", source_key="goal:g_dup:m2")
    assert m1.run_id != m2.run_id
    assert len(ledger.list_runs("g_dup")) == 3
    ledger.close()


def test_concurrent_connections_revision_isolation_and_liveness(tmp_path: Path) -> None:
    db_path = tmp_path / "goal-shadow.db"
    # Initialize schema once before opening competing connections.
    GoalShadowLedger(db_path).close()

    c_v1 = _contract("g_conc", revision=1)
    c_v2 = _contract("g_conc", revision=2)
    barrier = threading.Barrier(2)
    errors: list[Exception] = []
    results: dict[str, str] = {}

    def worker(run_id: str, contract: Contract, host_id: str, value: bool, delay_at: int) -> None:
        conn = GoalShadowLedger(db_path, busy_timeout_ms=2000)
        try:
            barrier.wait(timeout=5)
            conn.begin_run(
                run_id,
                goal_id="g_conc",
                source="service" if "service" in host_id else "cli_run",
                host_id=host_id,
                contract=contract,
                now=NOW,
            )
            ev = _evidence(
                "g_conc",
                run_id=run_id,
                attempt=1,
                revision=contract.revision,
                value=value,
                observed_at=NOW + delay_at,
            )
            rec = conn.finish_run(
                run_id,
                1,
                state="completed",
                evidence=[ev],
                now=NOW + delay_at,
            )
            results[run_id] = rec.verdict
        except Exception as exc:  # pragma: no cover - test fails if any exception escapes
            errors.append(exc)
        finally:
            conn.close()

    t1 = threading.Thread(target=worker, args=("r_v1", c_v1, "service:live", True, 20))
    t2 = threading.Thread(target=worker, args=("r_v2", c_v2, "cli:live", False, 10))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert not errors
    assert results == {"r_v1": "verified", "r_v2": "contradicted"}

    # Competing finish calls on the same (run_id, attempt) must commit once and flag one conflict.
    race_ledger = GoalShadowLedger(db_path, busy_timeout_ms=2000)
    race_ledger.begin_run("r_race", goal_id="g_conc", source="service", contract=c_v1, now=NOW)
    race_barrier = threading.Barrier(2)
    race_outcomes: list[bool] = []
    race_lock = threading.Lock()

    def race_finish(val: bool) -> None:
        c = GoalShadowLedger(db_path, busy_timeout_ms=2000)
        try:
            race_barrier.wait(timeout=5)
            ev = _evidence("g_conc", run_id="r_race", attempt=1, value=val, observed_at=NOW + 5)
            rec = c.finish_run("r_race", 1, state="completed", evidence=[ev], now=NOW + 5)
            with race_lock:
                race_outcomes.append(rec.conflict)
        finally:
            c.close()

    rt1 = threading.Thread(target=race_finish, args=(True,))
    rt2 = threading.Thread(target=race_finish, args=(False,))
    rt1.start()
    rt2.start()
    rt1.join(timeout=10)
    rt2.join(timeout=10)
    assert sorted(race_outcomes) == [False, True]

    # Recovery must close only provably dead hosts and leave live CLI runs alone.
    race_ledger.begin_run(
        "r_cli_alive", goal_id="g_other", source="cli_run", host_id="cli:alive", now=NOW
    )
    race_ledger.begin_run(
        "r_srv_dead", goal_id="g_other", source="service", host_id="service:dead", now=NOW
    )
    recovered = race_ledger.recover_stale_runs(
        is_host_alive=lambda host, _rec: host == "cli:alive",
        now=NOW + 50,
    )
    assert [(r.run_id, r.state, r.stop_reason) for r in recovered] == [
        ("r_srv_dead", "interrupted", "stale_host")
    ]
    alive_rec = race_ledger.get_run("r_cli_alive", 1)
    assert alive_rec is not None and alive_rec.state == "started"

    # If a run finishes concurrently after recover_stale_runs selected candidates, recovery must not log a false conflict.
    race_ledger.begin_run(
        "r_racing_done", goal_id="g_other", source="service", host_id="service:race", now=NOW
    )
    competing = GoalShadowLedger(db_path, busy_timeout_ms=2000)

    def complete_during_liveness_check(_host: str, rec: object) -> bool:
        if getattr(rec, "run_id", "") == "r_racing_done":
            competing.finish_run("r_racing_done", 1, state="completed", now=NOW + 60)
            return False
        return True

    raced_recovered = race_ledger.recover_stale_runs(
        is_host_alive=complete_during_liveness_check,
        now=NOW + 65,
    )
    assert raced_recovered == []
    assert race_ledger.list_conflicts("r_racing_done") == []
    final_raced = race_ledger.get_run("r_racing_done", 1)
    assert final_raced is not None and final_raced.state == "completed"
    competing.close()
    race_ledger.close()


def test_restart_recovery_and_attempt_isolation(tmp_path: Path) -> None:
    db_path = tmp_path / "goal-shadow.db"
    contract = _contract("g_restart")

    # Process 1 starts a run and crashes before finish_run.
    p1 = GoalShadowLedger(db_path)
    p1.begin_run(
        "r_crash",
        goal_id="g_restart",
        source="service",
        source_key="goal:g_restart:occ1",
        attempt=1,
        host_id="service:old",
        contract=contract,
        now=NOW,
    )
    p1.close()

    # Process 2 reopens DB, closes the dead host's run, and replays attempt=2.
    p2 = GoalShadowLedger(db_path)
    recovered = p2.recover_stale_runs(is_host_alive=lambda _h, _r: False, now=NOW + 10)
    assert len(recovered) == 1 and recovered[0].state == "interrupted"

    next_attempt = p2.next_attempt("r_crash")
    assert next_attempt == 2
    p2.begin_run(
        "r_crash",
        goal_id="g_restart",
        source="service",
        source_key="goal:g_restart:occ1",
        attempt=next_attempt,
        host_id="service:new",
        contract=contract,
        now=NOW + 15,
    )
    # Evidence from attempt=1 must NOT verify attempt=2.
    stale_attempt_ev = _evidence("g_restart", run_id="r_crash", attempt=1, observed_at=NOW + 20)
    r_bad = p2.finish_run(
        "r_crash",
        2,
        state="completed",
        evidence=[stale_attempt_ev],
        now=NOW + 20,
    )
    assert r_bad.verdict == "unknown"
    assert r_bad.snapshot is not None and stale_attempt_ev.id in r_bad.snapshot["rejected"]

    # Attempt 3 with valid attempt=3 evidence verifies cleanly.
    p2.begin_run(
        "r_crash",
        goal_id="g_restart",
        source="service",
        source_key="goal:g_restart:occ1",
        attempt=3,
        host_id="service:new",
        contract=contract,
        now=NOW + 25,
    )
    good_ev = _evidence("g_restart", run_id="r_crash", attempt=3, observed_at=NOW + 30)
    r_ok = p2.finish_run("r_crash", 3, state="completed", evidence=[good_ev], now=NOW + 30)
    assert r_ok.verdict == "verified"
    assert r_ok.decision == "escalate"
    assert len(p2.list_runs("g_restart")) == 3
    p2.close()


def test_cancellation_budget_stop_and_unknown_streak_persistence(tmp_path: Path) -> None:
    db_path = tmp_path / "goal-shadow.db"
    ledger = GoalShadowLedger(db_path)
    contract = _contract("g_cancel", tier=2)

    for idx, (run_id, outcome, reason) in enumerate(
        (
            ("r_stop", "interrupted", "user_stop"),
            ("r_cli_int", "interrupted", "cli_interrupt"),
            ("r_budget", "failed", "budget"),
        ),
        start=1,
    ):
        ledger.begin_run(
            run_id, goal_id="g_cancel", source="cli_daemon", contract=contract, now=NOW
        )
        rec = ledger.finish_run(
            run_id,
            1,
            state=outcome,  # type: ignore[arg-type]
            stop_reason=reason,
            evidence=(),
            now=NOW + idx,
        )
        assert rec.state == outcome
        assert rec.stop_reason == reason
        assert rec.verdict == "unknown"
        assert rec.unknown_streak == idx

    # Reopening DB preserves unknown_streak and escalates at streak >= 3 when missing evidence.
    ledger.close()
    reopened = GoalShadowLedger(db_path)
    last = reopened.get_run("r_budget", 1)
    assert last is not None
    assert last.unknown_streak == 3
    assert last.decision == "escalate"
    assert last.decision_reason == "verification_budget_exhausted"

    # Same-second finishes out of start order must still advance unknown_streak by completion order.
    reopened.begin_run(
        "same_a", goal_id="g_tie", source="service", contract=_contract("g_tie", tier=2), now=NOW
    )
    reopened.begin_run(
        "same_b", goal_id="g_tie", source="service", contract=_contract("g_tie", tier=2), now=NOW
    )
    reopened.begin_run(
        "same_c", goal_id="g_tie", source="service", contract=_contract("g_tie", tier=2), now=NOW
    )
    tie_b = reopened.finish_run("same_b", 1, state="completed", now=NOW + 10)
    tie_a = reopened.finish_run("same_a", 1, state="completed", now=NOW + 10)
    tie_c = reopened.finish_run("same_c", 1, state="completed", now=NOW + 10)
    assert [tie_b.unknown_streak, tie_a.unknown_streak, tie_c.unknown_streak] == [1, 2, 3]
    assert tie_c.decision == "escalate"

    table = reopened.export_run_table()
    assert len(table) == 6
    assert [row["stop_reason"] for row in table[:3]] == ["user_stop", "cli_interrupt", "budget"]
    reopened.close()


def test_storage_failures_are_isolated_and_do_not_block_or_leak(tmp_path: Path) -> None:
    # 1. Path whose parent is a file -> open fails cleanly without raising.
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    broken_observer = ShadowGoalObserver(blocker / "goal-shadow.db", enabled=True)
    assert broken_observer.begin_run("r_fail", goal_id="g1", source="service") is None
    assert broken_observer.finish_run("r_fail", 1, state="completed") is None
    assert broken_observer.loss_count == 2
    assert broken_observer.last_loss_error

    # 2. Second SQLite connection holding an exclusive write lock -> fails fast inside timeout.
    locked_db = tmp_path / "locked-shadow.db"
    GoalShadowLedger(locked_db).close()
    holder = sqlite3.connect(str(locked_db), isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    observer = ShadowGoalObserver(locked_db, enabled=True, busy_timeout_ms=25)
    try:
        t0 = time.monotonic()
        res = observer.begin_run("r_locked", goal_id="g_lock", source="service", now=NOW)
        elapsed = time.monotonic() - t0
        assert res is None
        assert observer.loss_count == 1
        assert elapsed < 0.5
    finally:
        holder.execute("ROLLBACK")
        holder.close()

    # Reuse the same observer after lock release; pending loss flushes without manual seeding.
    ok_rec = observer.begin_run("r_after_lock", goal_id="g_lock", source="service", now=NOW)
    assert ok_rec is not None and ok_rec.created is True
    diag = (
        observer._get_ledger()
        ._conn.execute("SELECT value FROM shadow_diagnostics WHERE key='observation_loss'")
        .fetchone()
    )
    assert diag is not None and diag["value"] == 1
    observer.close()


def test_atomic_allocate_attempt(tmp_path: Path) -> None:
    db_path = tmp_path / "atomic.db"
    GoalShadowLedger(db_path).close()
    barrier = threading.Barrier(2)
    allocated: list[int] = []
    alloc_lock = threading.Lock()

    def claim_worker(host: str) -> None:
        conn = GoalShadowLedger(db_path, busy_timeout_ms=2000)
        try:
            barrier.wait(timeout=5)
            rec = conn.begin_run(
                "shared_run",
                goal_id="g_atomic",
                source="service",
                allocate_attempt=True,
                host_id=host,
                now=NOW,
            )
            with alloc_lock:
                allocated.append(rec.attempt)
        finally:
            conn.close()

    t1 = threading.Thread(target=claim_worker, args=("service:1:a",))
    t2 = threading.Thread(target=claim_worker, args=("service:1:b",))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert sorted(allocated) == [1, 2]


@pytest.mark.parametrize(
    ("open_error", "query_ok", "exit_code", "expected"),
    [
        (None, True, 259, True),
        (None, True, 0, False),
        (None, False, 0, True),
        (5, False, 0, True),
        (8, False, 0, True),
        (0, False, 0, True),
        (87, False, 0, False),
    ],
)
def test_windows_pid_query_preserves_unproven_owners(
    tmp_path: Path,
    monkeypatch: Any,
    open_error: int | None,
    query_ok: bool,
    exit_code: int,
    expected: bool,
) -> None:
    import ctypes
    from types import SimpleNamespace
    from unittest.mock import Mock

    import nanomuse.goals.shadow as shadow_mod

    def get_exit_code(handle: int, code_ptr: Any) -> int:
        code_ptr._obj.value = exit_code
        return int(query_ok)

    k32 = SimpleNamespace(
        OpenProcess=Mock(return_value=42 if open_error is None else 0),
        GetExitCodeProcess=Mock(side_effect=get_exit_code),
        CloseHandle=Mock(return_value=1),
    )
    loader = Mock(return_value=k32)
    ledger = GoalShadowLedger(tmp_path / "win-liveness.db")
    # Keep the owner different from the test process so recovery queries the OS.
    pid = shadow_mod.os.getpid() + 1
    ledger.begin_run("run", goal_id="goal", source="service", host_id=f"service:{pid}:test")
    with monkeypatch.context() as patch:
        patch.setattr(shadow_mod.os, "name", "nt")
        patch.setattr(shadow_mod.os, "kill", Mock(side_effect=AssertionError("no Windows kill")))
        patch.setattr(ctypes, "WinDLL", loader, raising=False)
        patch.setattr(ctypes, "set_last_error", Mock(), raising=False)
        patch.setattr(ctypes, "get_last_error", lambda: open_error or 0, raising=False)
        alive = shadow_mod._pid_alive(pid)
        recovered = ledger.recover_stale_runs(is_host_alive=shadow_mod.is_host_alive)
    assert alive is expected
    assert len(recovered) == (0 if expected else 1)
    record = ledger.get_run("run", 1)
    assert record is not None and record.state == ("started" if expected else "interrupted")
    assert all(
        call.args == ("kernel32",) and call.kwargs == {"use_last_error": True}
        for call in loader.call_args_list
    )
    if open_error is None:
        assert k32.CloseHandle.call_count == 2
        k32.CloseHandle.assert_called_with(42)
    else:
        k32.CloseHandle.assert_not_called()
    ledger.close()


def test_windows_pid_query_uses_pointer_width_handles(monkeypatch: Any) -> None:
    import ctypes
    from ctypes import wintypes
    from types import SimpleNamespace
    from unittest.mock import Mock

    import nanomuse.goals.shadow as shadow_mod

    # Real ctypes calls, with a pointer-width return initially interpreted as the
    # default c_int. This catches truncated handles without a Windows-only fixture.
    handle = (1 << (ctypes.sizeof(ctypes.c_void_p) * 8 - 2)) + 42
    queried: list[int] = []
    closed: list[int] = []

    def query(actual: int, code: Any) -> int:
        queried.append(actual)
        code[0] = 259
        return 1

    def close(actual: int) -> int:
        closed.append(actual)
        return 1

    open_process = ctypes.CFUNCTYPE(wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)(
        lambda *_args: handle
    )
    open_process.restype = ctypes.c_int
    k32 = SimpleNamespace(
        OpenProcess=open_process,
        GetExitCodeProcess=ctypes.CFUNCTYPE(
            wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)
        )(query),
        CloseHandle=ctypes.CFUNCTYPE(wintypes.BOOL, wintypes.HANDLE)(close),
    )
    with monkeypatch.context() as patch:
        patch.setattr(shadow_mod.os, "name", "nt")
        patch.setattr(ctypes, "WinDLL", Mock(return_value=k32), raising=False)
        alive = shadow_mod._pid_alive(12345)
    assert alive is True
    assert queried == [handle]
    assert closed == [handle]


def test_windows_pid_query_unavailable_preserves_owner(monkeypatch: Any) -> None:
    import ctypes

    import nanomuse.goals.shadow as shadow_mod

    with monkeypatch.context() as patch:
        patch.setattr(shadow_mod.os, "name", "nt")
        patch.setattr(ctypes, "WinDLL", None, raising=False)
        alive = shadow_mod._pid_alive(12345)
    assert alive is True


def test_legacy_schema_upgrade_clock_rollback_and_status_conflict(tmp_path: Path) -> None:
    import sqlite3

    # Seed a v1 DB without finish_seq (matching 80d75fdb schema) with an open run.
    db_path = tmp_path / "legacy-shadow.db"
    raw = sqlite3.connect(db_path)
    raw.execute(
        """
        CREATE TABLE shadow_runs (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            attempt INTEGER NOT NULL,
            host_id TEXT NOT NULL,
            source TEXT NOT NULL,
            source_key TEXT NOT NULL DEFAULT '',
            goal_id TEXT NOT NULL,
            contract_revision INTEGER NOT NULL DEFAULT 0,
            contract_hash TEXT NOT NULL DEFAULT '',
            contract_json TEXT NOT NULL DEFAULT '',
            goal_store_status TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL,
            stop_reason TEXT NOT NULL DEFAULT '',
            started_at INTEGER NOT NULL,
            finished_at INTEGER,
            verdict TEXT NOT NULL DEFAULT '',
            decision TEXT NOT NULL DEFAULT '',
            decision_reason TEXT NOT NULL DEFAULT '',
            stalled_streak INTEGER NOT NULL DEFAULT 0,
            unknown_streak INTEGER NOT NULL DEFAULT 0,
            tier1_failed_json TEXT NOT NULL DEFAULT '[]',
            key_calls_json TEXT NOT NULL DEFAULT '[]',
            evidence_json TEXT NOT NULL DEFAULT '[]',
            finish_digest TEXT NOT NULL DEFAULT '',
            snapshot_json TEXT NOT NULL DEFAULT '',
            updated_at INTEGER NOT NULL,
            UNIQUE (run_id, attempt)
        )
        """
    )
    raw.execute(
        "CREATE TABLE shadow_conflicts (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "run_id TEXT NOT NULL, attempt INTEGER NOT NULL, phase TEXT NOT NULL, "
        "reason TEXT NOT NULL, payload_json TEXT NOT NULL, created_at INTEGER NOT NULL)"
    )
    raw.execute(
        "CREATE TABLE shadow_diagnostics (key TEXT PRIMARY KEY, value INTEGER NOT NULL DEFAULT 0)"
    )
    raw.execute(
        "INSERT INTO shadow_runs (run_id, attempt, host_id, source, goal_id, goal_store_status, "
        "state, started_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("legacy_r1", 1, "cli:1", "cli_run", "g_legacy", "active", "started", 100, 100),
    )
    raw.commit()
    raw.close()

    ledger = GoalShadowLedger(db_path)
    try:
        cols = {
            r["name"] for r in ledger._conn.execute("PRAGMA table_info(shadow_runs)").fetchall()
        }
        assert "finish_seq" in cols
        finished = ledger.finish_run(
            "legacy_r1", 1, state="completed", stop_reason="normal", now=105
        )
        assert finished.state == "completed"

        # Conflict check on finish: different goal_store_status must record duplicate_finish_mismatch.
        dup = ledger.finish_run(
            "legacy_r1",
            1,
            state="completed",
            stop_reason="normal",
            goal_store_status="done",
            now=106,
        )
        assert dup.conflict is True
        assert dup.goal_store_status == "active"

        # Clock rollback must preserve streak order via commit sequence, not wall-clock <=.
        contract = _contract("g_rb")
        ledger.begin_run("rb_1", goal_id="g_rb", source="cli_run", contract=contract, now=110)
        r1 = ledger.finish_run("rb_1", 1, state="completed", stop_reason="normal", now=110)
        assert r1.unknown_streak == 1
        ledger.begin_run("rb_2", goal_id="g_rb", source="cli_run", contract=contract, now=105)
        r2 = ledger.finish_run("rb_2", 1, state="completed", stop_reason="normal", now=105)
        assert r2.unknown_streak == 2
        assert r2.finished_at is not None and r2.finished_at >= 110
    finally:
        ledger.close()
