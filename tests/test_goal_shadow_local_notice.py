"""Local-only shadow completion notice tests (For #979)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from nanomuse.cli import app as cli_app
from nanomuse.config import Settings
from nanomuse.goals import GoalStore
from nanomuse.goals.evaluation import Contract, Criterion, Evidence, observation
from nanomuse.goals.shadow import GoalShadowLedger
from nanomuse.llm import MockLLM
from nanomuse.schema import Function, LLMResponse, ToolCall
from nanomuse.server import create_app
from nanomuse.server.events import (
    GOAL_SHADOW_MISMATCH_NOTICE,
    GOAL_SHADOW_UNKNOWN_NOTICE,
    MAIN_THREAD,
    Timeline,
)
from nanomuse.server.service import MuseService
from nanomuse.sync.engine import ConversationSync


def _tc(name: str, **args: Any) -> ToolCall:
    return ToolCall(function=Function(name=name, arguments=json.dumps(args)))


def _wait_for(pred: Any, timeout: float = 5.0, interval: float = 0.02) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = pred()
        if val:
            return val
        time.sleep(interval)
    raise AssertionError("condition not met in time")


def _wait_idle(service: MuseService, thread: str = MAIN_THREAD) -> None:
    t = service.threads[thread]
    _wait_for(
        lambda: not service.deliveries.pending() and not t.busy and t.inbox.empty(),
        timeout=10,
    )


def _contract(goal_id: str, *, partial: bool = False) -> Contract:
    criteria = [
        Criterion(
            id="report_valid",
            subject="workspace://report.json",
            metric="valid",
            op="eq",
            target=True,
            unit="boolean",
            collectors=("local.file_validator.v1",),
            max_age=3600,
            tier=1,
        )
    ]
    if partial:
        criteria.append(
            Criterion(
                id="extra_valid",
                subject="workspace://extra.json",
                metric="valid",
                op="eq",
                target=True,
                unit="boolean",
                collectors=("local.file_validator.v1",),
                max_age=3600,
                tier=2,
            )
        )
    return Contract(goal_id=goal_id, revision=1, criteria=tuple(criteria))


def _evidence_for(
    goal_id: str, run_id: str, attempt: int, value: bool, criterion_id: str = "report_valid"
) -> Evidence:
    now = int(time.time())
    return observation(
        id=f"ev_{run_id}_{attempt}_{criterion_id}_{int(value)}",
        goal_id=goal_id,
        revision=1,
        run_id=run_id,
        attempt=attempt,
        call_id=f"call_{run_id}_{attempt}",
        criterion_id=criterion_id,
        collector="local.file_validator.v1",
        observed_at=now,
        collected_at=now,
        subject=f"workspace://{criterion_id.replace('_valid', '')}.json",
        metric="valid",
        value=value,
        unit="boolean",
    )


def _notices(service: MuseService) -> list[dict[str, Any]]:
    return [
        ev
        for ev in service.threads[MAIN_THREAD].timeline.events
        if ev.get("code") == "goal_shadow_notice"
    ]


def _make_service(
    settings: Settings,
    *,
    enabled: bool = True,
    contract: Contract | str | None = "default",
    responses: list[LLMResponse] | None = None,
) -> tuple[MuseService, Any]:
    settings.server.token = "secret-token"
    settings.agent.goal_shadow_eval = enabled
    script = responses or [
        LLMResponse(tool_calls=[_tc("terminate", status="success", summary="Report ready.")])
    ]
    service = MuseService(settings, llm=MockLLM(script))
    goal = service.app.goals.create("Monthly report", steps=["Draft"])
    if contract == "default":
        service.app.goals.set_contract(goal.id, _contract(goal.id))
    elif contract == "partial":
        service.app.goals.set_contract(goal.id, _contract(goal.id, partial=True))
    elif contract is not None:
        service.app.goals.set_contract(goal.id, contract)
    return service, goal


def _run_advance(
    settings: Settings,
    service: MuseService,
    goal: Any,
    *,
    check: Any = None,
) -> None:
    app = create_app(settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        _wait_idle(service)
        # Flush one event-loop turn so post-settlement call_soon notices have executed.
        if client.portal is not None:
            client.portal.call(asyncio.sleep, 0)
        if check is not None:
            check(service)


def _assert_no_pending(service: MuseService) -> None:
    assert service.deliveries.pending() == []


def _ledger_run(settings: Settings, goal_id: str) -> Any:
    ledger = GoalShadowLedger(settings.goal_shadow_db)
    try:
        runs = ledger.list_runs(goal_id)
    finally:
        ledger.close()
    assert len(runs) == 1
    return runs[0]


def test_done_contradicted_emits_one_persisted_mismatch_notice(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)
    _run_advance(settings, service, goal)

    notices = _notices(service)
    assert len(notices) == 1
    ev = notices[0]
    assert ev["type"] == "notice"
    assert ev["level"] == "warn"
    assert ev["text"] == GOAL_SHADOW_MISMATCH_NOTICE
    assert ev["vars"] == {"goal": "Monthly report"}
    assert ev["code"] == "goal_shadow_notice"
    assert ev["source"] == "goal_shadow"
    assert ev["shadow_run_id"].startswith("service:")
    assert ev["shadow_attempt"] == 1
    assert ev["shadow_verdict"] == "contradicted"
    assert ev["thread"] == MAIN_THREAD
    assert ev["id"] and ev["ts"]
    assert _ledger_run(settings, goal.id).verdict == "contradicted"


def test_done_partial_missing_evidence_emits_unknown_notice(settings: Settings) -> None:
    service, goal = _make_service(settings, contract="partial")
    _set_evidence(service, goal, value=True)
    _run_advance(settings, service, goal)

    notices = _notices(service)
    assert len(notices) == 1
    assert notices[0]["text"] == GOAL_SHADOW_UNKNOWN_NOTICE
    assert notices[0]["shadow_verdict"] == "partial"
    rec = _ledger_run(settings, goal.id)
    assert rec.verdict == "partial"
    assert rec.snapshot is not None
    assert rec.snapshot["criteria"] == {"report_valid": "met", "extra_valid": "unknown"}


def test_done_partial_tier2_not_met_emits_mismatch_notice(settings: Settings) -> None:
    service, goal = _make_service(settings, contract="partial")

    async def collect(_goal: Any, _contract: Any, run_id: str, attempt: int) -> list[Evidence]:
        return [
            _evidence_for(goal.id, run_id, attempt, True, criterion_id="report_valid"),
            _evidence_for(goal.id, run_id, attempt, False, criterion_id="extra_valid"),
        ]

    original_run = service.threads[MAIN_THREAD].agent.run

    async def run_and_mark_done(*args: Any, **kwargs: Any) -> str:
        out = await original_run(*args, **kwargs)
        service.app.goals.set_status(goal.id, "done")
        return out

    service.threads[MAIN_THREAD].agent.run = run_and_mark_done  # type: ignore[method-assign]
    service.app.collect_goal_evidence_async = collect  # type: ignore[method-assign]
    _run_advance(settings, service, goal)

    notices = _notices(service)
    assert len(notices) == 1
    assert notices[0]["text"] == GOAL_SHADOW_MISMATCH_NOTICE
    assert notices[0]["shadow_verdict"] == "partial"
    rec = _ledger_run(settings, goal.id)
    assert rec.verdict == "partial"
    assert rec.snapshot is not None
    assert rec.snapshot["criteria"] == {"report_valid": "met", "extra_valid": "not_met"}


def test_done_unknown_emits_distinct_missing_evidence_notice(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=None)
    _run_advance(settings, service, goal)

    notices = _notices(service)
    assert len(notices) == 1
    assert notices[0]["text"] == GOAL_SHADOW_UNKNOWN_NOTICE
    assert notices[0]["text"] != GOAL_SHADOW_MISMATCH_NOTICE
    assert notices[0]["shadow_verdict"] == "unknown"
    assert _ledger_run(settings, goal.id).verdict == "unknown"


def test_done_verified_is_silent(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=True)
    _run_advance(settings, service, goal)

    assert _notices(service) == []
    assert _ledger_run(settings, goal.id).verdict == "verified"


def test_mid_run_active_contradicted_is_silent(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False, mark_done=False)
    _run_advance(settings, service, goal)

    rec = _ledger_run(settings, goal.id)
    assert rec.verdict == "contradicted" and rec.goal_store_status == "active"
    assert _notices(service) == []


def test_no_confirmed_contract_is_silent(settings: Settings) -> None:
    service, goal = _make_service(settings, contract=None)
    _run_advance(settings, service, goal)

    rec = _ledger_run(settings, goal.id)
    assert rec.verdict == "unknown" and not rec.contract_hash
    assert _notices(service) == []


def _mark_done_in_agent_run(service: MuseService, goal: Any) -> None:
    original_run = service.threads[MAIN_THREAD].agent.run

    async def run_and_mark_done(*args: Any, **kwargs: Any) -> str:
        out = await original_run(*args, **kwargs)
        service.app.goals.set_status(goal.id, "done")
        return out

    service.threads[MAIN_THREAD].agent.run = run_and_mark_done  # type: ignore[method-assign]


def test_collection_cancelled_is_silent(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _mark_done_in_agent_run(service, goal)

    async def cancel_collect(
        _goal: Any, _contract: Any, run_id: str, attempt: int
    ) -> list[Evidence]:
        # Even if evidence was prepared before cancellation, it must not be committed.
        _ = _evidence_for(goal.id, run_id, attempt, True)
        raise asyncio.CancelledError

    service.app.collect_goal_evidence_async = cancel_collect  # type: ignore[method-assign]
    _run_advance(settings, service, goal)

    rec = _ledger_run(settings, goal.id)
    assert rec.state == "completed"
    assert rec.goal_store_status == "done"
    assert rec.verdict == "unknown"
    assert _notices(service) == []


@pytest.mark.parametrize("cancel_kind", ["user_stop", "service_stop"])
def test_worker_cancelled_during_collection_is_silent(settings: Settings, cancel_kind: str) -> None:
    service, goal = _make_service(settings)
    _mark_done_in_agent_run(service, goal)
    collect_entered = threading.Event()
    loop_holder: list[asyncio.AbstractEventLoop] = []

    async def block_collect(
        _goal: Any, _contract: Any, run_id: str, attempt: int
    ) -> list[Evidence]:
        loop_holder.append(asyncio.get_running_loop())
        # Seeded evidence would mark the run verified if cancellation did not drop it.
        seeded = [_evidence_for(goal.id, run_id, attempt, True)]
        collect_entered.set()
        await asyncio.Future()
        return seeded

    service.app.collect_goal_evidence_async = block_collect  # type: ignore[method-assign]
    app = create_app(settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        assert collect_entered.wait(timeout=5)
        if cancel_kind == "user_stop":
            assert client.post("/api/threads/main/stop").status_code == 200
            _wait_idle(service)
            assert service.deliveries.pending() == []
        else:
            fut = asyncio.run_coroutine_threadsafe(service.stop(), loop_holder[0])
            fut.result(timeout=5)
            from nanomuse.server.outbox import DeliveryOutbox

            fresh_outbox = DeliveryOutbox(service.data_dir / "scheduled-deliveries.db")
            try:
                assert fresh_outbox.pending() == []
            finally:
                fresh_outbox.close()

    rec = _ledger_run(settings, goal.id)
    assert rec.state == "completed"
    assert rec.goal_store_status == "done"
    assert rec.verdict == "unknown"
    assert rec.conflict is False
    assert _notices(service) == []


def test_shadow_finish_none_emits_unknown_notice(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)
    service.app.shadow_goals.finish_run = lambda *_args, **_kwargs: None  # type: ignore[method-assign]
    _run_advance(settings, service, goal, check=_assert_no_pending)

    notices = _notices(service)
    assert len(notices) == 1
    assert notices[0]["text"] == GOAL_SHADOW_UNKNOWN_NOTICE
    assert notices[0]["shadow_verdict"] == "unknown"


def test_goal_already_done_before_run_is_silent(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)
    original_advance = service.advance_goal

    def advance_from_done(goal_id: str, occurrence: str = "") -> Any:
        result = original_advance(goal_id, occurrence)
        service.app.goals.set_status(goal_id, "done")
        return result

    service.advance_goal = advance_from_done  # type: ignore[method-assign]
    _run_advance(settings, service, goal)

    rec = _ledger_run(settings, goal.id)
    assert rec.verdict == "contradicted" and rec.goal_store_status == "done"
    assert _notices(service) == []


def test_once_per_run_dedupe_and_conflict_isolation(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)
    _run_advance(settings, service, goal)

    notices = _notices(service)
    assert len(notices) == 1
    run_id = notices[0]["shadow_run_id"]
    rec = _ledger_run(settings, goal.id)
    # Re-open a fresh service after TestClient closed the first service's outbox DB.
    restarted, _ = _make_service(settings)
    thread = restarted.threads[MAIN_THREAD]
    contract = _contract(goal.id)
    # Same run_id with a simulated attempt=2 must not add a second notice.
    staged = restarted._build_shadow_goal_notice(
        thread, goal, contract, run_id, 2, "active", "done", rec
    )
    assert staged is not None
    assert restarted._flush_shadow_notice(*staged) is True
    assert len(_notices(restarted)) == 1
    # A conflicting record builds nothing, even for a new run_id.
    conflict_rec = SimpleNamespace(**{**vars(rec), "conflict": True})
    assert (
        restarted._build_shadow_goal_notice(
            thread, goal, contract, "service:conflict-run", 1, "active", "done", conflict_rec
        )
        is None
    )
    assert len(_notices(restarted)) == 1
    # A partial verdict with a criterion in conflict (and record.conflict False) reports mismatch.
    criterion_conflict_rec = SimpleNamespace(
        **{
            **vars(rec),
            "conflict": False,
            "verdict": "partial",
            "snapshot": {"criteria": {"report_valid": "met", "extra_valid": "conflict"}},
        }
    )
    conflict_staged = restarted._build_shadow_goal_notice(
        thread,
        goal,
        contract,
        "service:criterion-conflict-run",
        1,
        "active",
        "done",
        criterion_conflict_rec,
    )
    assert conflict_staged is not None
    # Stage via the real outbox claim/complete path before flushing.
    delivery = restarted.deliveries.claim(
        "goal:criterion-conflict-test",
        kind="goal",
        source_id=goal.id,
        occurrence="1",
        thread=MAIN_THREAD,
        text="check",
        label="check",
    )
    assert delivery is not None
    restarted.deliveries.complete(delivery.id, shadow_notice=conflict_staged)
    assert restarted._flush_shadow_notice(*conflict_staged) is True
    notices = _notices(restarted)
    assert len(notices) == 2
    assert notices[-1]["shadow_run_id"] == "service:criterion-conflict-run"
    assert notices[-1]["text"] == GOAL_SHADOW_MISMATCH_NOTICE
    assert notices[-1]["shadow_verdict"] == "partial"
    restarted.deliveries.close()
    restarted.app.shadow_goals.close()


def test_external_done_during_collection_is_silent(settings: Settings) -> None:
    service, goal = _make_service(settings)

    async def external_done_collect(
        _goal: Any, _contract: Any, run_id: str, attempt: int
    ) -> list[Evidence]:
        # Simulate another actor marking the goal done while evidence is collected.
        service.app.goals.set_status(goal.id, "done")
        return [_evidence_for(goal.id, run_id, attempt, False)]

    service.app.collect_goal_evidence_async = external_done_collect  # type: ignore[method-assign]
    _run_advance(settings, service, goal)

    rec = _ledger_run(settings, goal.id)
    assert rec.goal_store_status == "done" and rec.verdict == "contradicted"
    assert _notices(service) == []


def test_reopened_during_collection_still_emits_snapshot_notice(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _mark_done_in_agent_run(service, goal)

    async def reopen_collect(
        _goal: Any, _contract: Any, run_id: str, attempt: int
    ) -> list[Evidence]:
        # Pre/post-run snapshots already captured active -> done for this run.
        service.app.goals.set_status(goal.id, "active")
        return [_evidence_for(goal.id, run_id, attempt, False)]

    service.app.collect_goal_evidence_async = reopen_collect  # type: ignore[method-assign]
    _run_advance(settings, service, goal)

    rec = _ledger_run(settings, goal.id)
    assert rec.goal_store_status == "active" and rec.verdict == "contradicted"
    notices = _notices(service)
    assert len(notices) == 1
    assert notices[0]["text"] == GOAL_SHADOW_MISMATCH_NOTICE


def test_delivery_settlement_failure_suppresses_notice(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)
    complete_called = False

    def failing_complete(_delivery_id: str, **_kwargs: Any) -> None:
        nonlocal complete_called
        complete_called = True
        raise RuntimeError("outbox failure")

    service._complete_delivery = failing_complete  # type: ignore[method-assign]
    app = create_app(settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        _wait_for(lambda: complete_called and not service.threads[MAIN_THREAD].busy, timeout=5)
        if client.portal is not None:
            client.portal.call(asyncio.sleep, 0)
        assert service.deliveries.pending() != []
        assert service.deliveries.pending_shadow_notices() == []
        assert _notices(service) == []


def test_crash_after_delivery_commit_recovers_notice_once(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)
    # Simulate a crash right after outbox commit, before the call_soon emitter runs.
    service._flush_shadow_notice = lambda *_args, **_kwargs: False  # type: ignore[method-assign]
    _run_advance(settings, service, goal, check=_assert_no_pending)

    assert _notices(service) == []
    restarted, _ = _make_service(settings)
    pending_before = restarted.deliveries.pending_shadow_notices()
    assert len(pending_before) == 1
    run_id = pending_before[0][0]
    restarted._recover_deliveries()
    restarted._recover_deliveries()
    notices = _notices(restarted)
    assert len(notices) == 1
    assert notices[0]["shadow_run_id"] == run_id
    assert notices[0]["text"] == GOAL_SHADOW_MISMATCH_NOTICE
    assert restarted.deliveries.pending_shadow_notices() == []
    reloaded = Timeline(MAIN_THREAD, restarted.ui.get_timeline(MAIN_THREAD).path)
    assert sum(1 for ev in reloaded.events if ev.get("shadow_run_id") == run_id) == 1
    restarted.deliveries.close()
    restarted.app.shadow_goals.close()


def test_corrupt_pending_shadow_notice_is_cleared(settings: Settings) -> None:
    service, _ = _make_service(settings)
    service.deliveries._conn.execute(
        "INSERT INTO pending_shadow_notices (run_id, thread, payload_json, created_at) "
        "VALUES (?,?,?,?)",
        ("service:bad-json", MAIN_THREAD, "{not-json", "2026-12-21T00:00:00+00:00"),
    )
    service.deliveries._conn.execute(
        "INSERT INTO pending_shadow_notices (run_id, thread, payload_json, created_at) "
        "VALUES (?,?,?,?)",
        ("service:non-dict", MAIN_THREAD, "[1,2,3]", "2026-12-21T00:00:01+00:00"),
    )
    service.deliveries._conn.commit()

    assert service.deliveries.pending_shadow_notices() == []
    remaining = service.deliveries._conn.execute(
        "SELECT run_id FROM pending_shadow_notices"
    ).fetchall()
    assert remaining == []
    service.deliveries.close()
    service.app.shadow_goals.close()


def test_crash_after_timeline_flush_before_clear_does_not_duplicate(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)

    def failing_clear(_run_id: str, **_kwargs: Any) -> None:
        raise RuntimeError("crash before clear")

    service.deliveries.clear_shadow_notice = failing_clear  # type: ignore[method-assign]
    _run_advance(settings, service, goal, check=_assert_no_pending)

    assert len(_notices(service)) == 1
    restarted, _ = _make_service(settings)
    assert len(restarted.deliveries.pending_shadow_notices()) == 1
    restarted._recover_deliveries()
    assert len(_notices(restarted)) == 1
    assert restarted.deliveries.pending_shadow_notices() == []
    restarted.deliveries.close()
    restarted.app.shadow_goals.close()


def test_timeline_write_failure_keeps_pending_notice_for_recovery(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)
    timeline = service.ui.get_timeline(MAIN_THREAD)
    original_write = timeline._write

    def failing_write(_payload: str, _version: int) -> bool:
        return False

    timeline._write = failing_write  # type: ignore[method-assign]
    _run_advance(settings, service, goal, check=_assert_no_pending)

    restarted, _ = _make_service(settings)
    assert len(restarted.deliveries.pending_shadow_notices()) == 1
    timeline._write = original_write  # type: ignore[method-assign]
    restarted._recover_deliveries()
    assert len(_notices(restarted)) == 1
    assert restarted.deliveries.pending_shadow_notices() == []
    restarted.deliveries.close()
    restarted.app.shadow_goals.close()


def test_one_shot_notice_insert_failure_retries_with_staged_notice(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)
    inserts = 0

    def first_insert() -> bool:
        nonlocal inserts
        inserts += 1
        return inserts == 1

    service.deliveries._conn.create_function("first_insert", 0, first_insert)
    service.deliveries._conn.execute(
        "CREATE TRIGGER reject_first_notice BEFORE INSERT ON pending_shadow_notices "
        "WHEN first_insert() BEGIN SELECT RAISE(ROLLBACK, 'transient insert error'); END"
    )
    _run_advance(settings, service, goal, check=_assert_no_pending)

    assert inserts == 2
    notices = _notices(service)
    assert len(notices) == 1
    assert notices[0]["text"] == GOAL_SHADOW_MISMATCH_NOTICE


@pytest.mark.parametrize("failure", ["ABORT", "ROLLBACK"])
def test_failed_notice_storage_cannot_replay_a_completed_goal(
    settings: Settings, failure: str
) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)
    service.deliveries._conn.execute(
        "CREATE TRIGGER reject_notice BEFORE INSERT ON pending_shadow_notices "
        f"BEGIN SELECT RAISE({failure}, 'notice storage unavailable'); END"
    )
    with TestClient(create_app(settings, service)) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        thread = service.threads[MAIN_THREAD]
        _wait_for(lambda: thread.worker is not None and thread.worker.done())
        finished = service.app.goals.get(goal.id)
        assert finished is not None and finished.status == "done"
        assert not _notices(service)

    restarted, _ = _make_service(settings)
    try:
        replayed: list[Any] = []
        restarted._queue_delivery = replayed.append  # type: ignore[method-assign]
        restarted._recover_deliveries()
        assert not replayed
        assert not restarted.deliveries.pending()
    finally:
        restarted.deliveries.close()
        restarted.app.shadow_goals.close()


def test_unreadable_notices_do_not_block_other_deliveries(settings: Settings) -> None:
    service, _ = _make_service(settings)
    try:
        reminder = service.deliveries.claim(
            "reminder:pending",
            kind="reminder",
            source_id="pending",
            occurrence="once",
            thread=MAIN_THREAD,
            text="Check the report",
            label="Reminder",
        )
        assert reminder is not None
        service.deliveries._conn.execute("DROP TABLE pending_shadow_notices")
        replayed: list[Any] = []
        service._queue_delivery = replayed.append  # type: ignore[method-assign]
        service._recover_deliveries()
        assert replayed == [reminder]
    finally:
        service.deliveries.close()
        service.app.shadow_goals.close()


def test_concurrent_recovery_emits_notice_only_once(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)
    service._flush_shadow_notice = lambda *_args, **_kwargs: False  # type: ignore[method-assign]
    _run_advance(settings, service, goal, check=_assert_no_pending)

    svc_a, _ = _make_service(settings)
    svc_b, _ = _make_service(settings)
    # Preload B's timeline before A writes a newer chat event and the notice.
    tl_b = svc_b.ui.get_timeline(MAIN_THREAD)
    assert len(svc_a.deliveries.pending_shadow_notices()) == 1
    assert _notices(svc_b) == []
    svc_a.ui.emit(
        {"type": "assistant", "text": "A chat reply.", "thread": MAIN_THREAD}, persist=True
    )
    assert svc_a.ui.get_timeline(MAIN_THREAD).flush_sync() is True

    # Fail A right after Timeline flush (before clearing pending row).
    def failing_clear(_run_id: str, **_kwargs: Any) -> None:
        raise RuntimeError("crash before clear")

    svc_a.deliveries.clear_shadow_notice = failing_clear  # type: ignore[method-assign]
    svc_a._recover_deliveries()
    assert len(_notices(svc_a)) == 1
    assert len(svc_b.deliveries.pending_shadow_notices()) == 1

    # B recovers with a stale cache: it must preserve both A's chat event and the notice
    # even after B flushes its timeline.
    svc_b._recover_deliveries()
    assert len(_notices(svc_b)) == 1
    assert svc_b.deliveries.pending_shadow_notices() == []
    assert tl_b.flush_sync() is True
    reloaded = Timeline(MAIN_THREAD, tl_b.path)
    assert sum(1 for ev in reloaded.events if ev.get("code") == "goal_shadow_notice") == 1
    assert any(ev.get("text") == "A chat reply." for ev in reloaded.events)
    svc_a.deliveries.close()
    svc_b.deliveries.close()
    svc_a.app.shadow_goals.close()
    svc_b.app.shadow_goals.close()


def test_feed_ignores_goal_shadow_notice_before_background_event(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)
    _run_advance(settings, service, goal)

    assert len(_notices(service)) == 1
    thread = service.threads[MAIN_THREAD]
    service.ui.emit(
        {
            "type": "assistant",
            "source": "background",
            "about": "Reminder: check mail",
            "text": "You have 2 unread emails.",
            "thread": MAIN_THREAD,
        },
        persist=True,
    )
    feed = service._feed_of(thread)
    assert len(feed) == 1
    assert feed[0]["title"] == "Working on your goal: Monthly report"
    assert feed[0]["text"] == "You have 2 unread emails."
    assert all("{goal}" not in str(entry.get("title", "")) for entry in feed)
    assert all(GOAL_SHADOW_MISMATCH_NOTICE not in str(entry.get("title", "")) for entry in feed)
    # Also verify a shadow notice after a user turn does not start a fake background run.
    service.ui.emit({"type": "user", "text": "thanks", "thread": MAIN_THREAD}, persist=True)
    service.ui.emit(
        {
            "type": "notice",
            "level": "warn",
            "text": GOAL_SHADOW_MISMATCH_NOTICE,
            "vars": {"goal": "Monthly report"},
            "code": "goal_shadow_notice",
            "source": "goal_shadow",
            "shadow_run_id": "service:after-user",
            "thread": MAIN_THREAD,
        },
        persist=True,
    )
    service.ui.emit(
        {
            "type": "assistant",
            "source": "background",
            "about": "Reminder: check mail",
            "text": "Second background note.",
            "thread": MAIN_THREAD,
        },
        persist=True,
    )
    feed_after = service._feed_of(thread)
    assert len(feed_after) == 2
    assert feed_after[1]["title"] == "Reminder: check mail"
    assert feed_after[1]["text"] == "Second background note."
    assert all("{goal}" not in str(entry.get("title", "")) for entry in feed_after)


def test_external_done_during_agent_run_triggers_snapshot_notice(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Documented M4-1 limitation: without GoalStore run attribution, an external done
    written while agent.run is still executing is captured by the pre/post status snapshot."""
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False, mark_done=False)
    original_run = service.threads[MAIN_THREAD].agent.run

    async def run_with_external_done(*args: Any, **kwargs: Any) -> str:
        with closing(GoalStore(settings.goals_db)) as external:
            external.set_status(goal.id, "done")
        return await original_run(*args, **kwargs)

    service.threads[MAIN_THREAD].agent.run = run_with_external_done  # type: ignore[method-assign]
    _run_advance(settings, service, goal)

    notices = _notices(service)
    assert len(notices) == 1
    assert notices[0]["text"] == GOAL_SHADOW_MISMATCH_NOTICE

    # The mismatch is real, but this run did not mark the goal done.
    monkeypatch.setattr("nanomuse.cli._settings", lambda _: settings)
    runner = CliRunner()
    report = runner.invoke(cli_app, ["goals", "shadow"])
    assert report.exit_code == 0, report.output
    assert "False completions" not in report.stdout
    assert "who marked the goal done" in " ".join(report.stdout.split())
    raw = runner.invoke(cli_app, ["goals", "shadow", "--json"])
    assert raw.exit_code == 0, raw.output
    data = json.loads(raw.stdout)
    assert data["false_completions"] == 1
    assert data["recent_discrepancies"][0]["verdict"] == "contradicted"


def test_goal_shadow_eval_disabled_is_silent(settings: Settings) -> None:
    service, goal = _make_service(settings, enabled=False)
    _run_advance(settings, service, goal)

    assert _notices(service) == []
    assert not settings.goal_shadow_db.exists()


def test_notice_is_local_persisted_and_not_in_model_history_or_sync(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)
    _run_advance(settings, service, goal)

    notices = _notices(service)
    assert len(notices) == 1
    text = notices[0]["text"]
    timeline = service.ui.get_timeline(MAIN_THREAD)
    timeline.flush()
    reloaded = Timeline(MAIN_THREAD, timeline.path)
    assert any(
        ev.get("code") == "goal_shadow_notice" and ev.get("text") == text for ev in reloaded.events
    )
    thread = service.threads[MAIN_THREAD]
    assert all(text not in str(msg.content) for msg in thread.agent.messages)
    sync = ConversationSync(service)
    assert not any(
        ev.get("code") == "goal_shadow_notice" or ev.get("text") == text
        for ev, _wire in sync._unsynced(thread, "cid-test")
    )
    fresh_store = GoalStore(settings.goals_db)
    try:
        assert fresh_store.get(goal.id).status == "done"
    finally:
        fresh_store.close()


def test_ui_emit_failure_is_isolated_from_delivery(settings: Settings) -> None:
    service, goal = _make_service(
        settings,
        responses=[
            LLMResponse(tool_calls=[_tc("terminate", status="success", summary="Report ready.")]),
            LLMResponse(content="Next turn ok."),
        ],
    )
    _set_evidence(service, goal, value=False)
    original_emit = service.ui.emit
    emit_failed = False

    def failing_emit(event: dict[str, Any], persist: bool = True) -> dict[str, Any]:
        nonlocal emit_failed
        if event.get("code") == "goal_shadow_notice":
            emit_failed = True
            raise RuntimeError("emit down")
        return original_emit(event, persist=persist)

    service.ui.emit = failing_emit  # type: ignore[method-assign]
    app = create_app(settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        _wait_idle(service)
        if client.portal is not None:
            client.portal.call(asyncio.sleep, 0)
        assert emit_failed is True
        assert service.deliveries.pending() == []
        # Follow-up turn on the same thread must still complete cleanly.
        assert client.post("/api/threads/main/send", json={"text": "ping"}).status_code == 200
        _wait_for(
            lambda: any(
                ev.get("type") == "assistant" and ev.get("text") == "Next turn ok."
                for ev in service.threads[MAIN_THREAD].timeline.events
            ),
            timeout=5,
        )

    assert _notices(service) == []
    restarted, _ = _make_service(settings)
    assert len(restarted.deliveries.pending_shadow_notices()) == 1
    # Once emit recovers, startup replay flushes the durable pending notice once.
    restarted._recover_deliveries()
    assert len(_notices(restarted)) == 1
    assert restarted.deliveries.pending_shadow_notices() == []
    restarted.deliveries.close()
    restarted.app.shadow_goals.close()
    assert _ledger_run(settings, goal.id).verdict == "contradicted"


def test_delivery_settles_before_notice_emission_runs(settings: Settings) -> None:
    service, goal = _make_service(settings)
    _set_evidence(service, goal, value=False)
    emit_entered = threading.Event()
    settled_at_emit: dict[str, bool] = {}
    original_emit = service.ui.emit

    def recording_emit(event: dict[str, Any], persist: bool = True) -> dict[str, Any]:
        if event.get("code") == "goal_shadow_notice":
            settled_at_emit["no_pending"] = service.deliveries.pending() == []
            settled_at_emit["not_busy"] = not service.threads[MAIN_THREAD].busy
            emit_entered.set()
        return original_emit(event, persist=persist)

    service.ui.emit = recording_emit  # type: ignore[method-assign]
    app = create_app(settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        assert emit_entered.wait(timeout=5)
        assert settled_at_emit == {"no_pending": True, "not_busy": True}

    assert len(_notices(service)) == 1


def test_zh_cn_dictionary_has_both_exact_notice_entries() -> None:
    import re

    from nanomuse.server import events

    assert set(events.__all__) >= {
        "GOAL_SHADOW_MISMATCH_NOTICE",
        "GOAL_SHADOW_UNKNOWN_NOTICE",
    }
    source = (Path(__file__).resolve().parents[1] / "web" / "src" / "i18n" / "zh-CN.ts").read_text(
        "utf-8"
    )
    index_src = (
        Path(__file__).resolve().parents[1] / "web" / "src" / "i18n" / "index.ts"
    ).read_text("utf-8")
    # web/src/i18n/index.ts uses English source strings as keys directly (`en: {}`).
    assert "en: {}" in index_src
    assert GOAL_SHADOW_MISMATCH_NOTICE != GOAL_SHADOW_UNKNOWN_NOTICE
    for key in (GOAL_SHADOW_MISMATCH_NOTICE, GOAL_SHADOW_UNKNOWN_NOTICE):
        m = re.search(rf'"{re.escape(key)}":\s*"([^"]+)",', source)
        assert m is not None, f"missing zh-CN entry for {key!r}"
        zh_val = m.group(1)
        assert zh_val.strip()
        assert sorted(re.findall(r"\{(\w+)\}", key)) == sorted(re.findall(r"\{(\w+)\}", zh_val))
        assert sorted(re.findall(r"\{(\w+)\}", key)) == ["goal"]


def _set_evidence(
    service: MuseService, goal: Any, *, value: bool | None, mark_done: bool = True
) -> None:
    # Transition the goal inside agent.run (before post-run evidence collection),
    # matching how a real run updates goal state.
    if mark_done:
        original_run = service.threads[MAIN_THREAD].agent.run

        async def run_and_mark_done(*args: Any, **kwargs: Any) -> str:
            out = await original_run(*args, **kwargs)
            service.app.goals.set_status(goal.id, "done")
            return out

        service.threads[MAIN_THREAD].agent.run = run_and_mark_done  # type: ignore[method-assign]

    async def collect(_goal: Any, _contract: Any, run_id: str, attempt: int) -> list[Evidence]:
        return [] if value is None else [_evidence_for(goal.id, run_id, attempt, value)]

    service.app.collect_goal_evidence_async = collect  # type: ignore[method-assign]
