"""End-to-end wiring tests for Goal Shadow Observer across MuseService, App and CLI (For #979)."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from nanomuse.app import NanoMuseApp
from nanomuse.cli import app as cli_app
from nanomuse.config import Settings
from nanomuse.goals.evaluation import Contract, Criterion, Evidence, observation
from nanomuse.goals.shadow import (
    GoalShadowLedger,
    register_live_host,
    unregister_live_host,
)
from nanomuse.llm import MockLLM
from nanomuse.schema import Function, LLMResponse, ToolCall
from nanomuse.server import create_app
from nanomuse.server.service import MuseService
from nanomuse.ui import HeadlessUI


def _tc(name: str, **args: Any) -> ToolCall:
    return ToolCall(function=Function(name=name, arguments=json.dumps(args)))


def _wait_for(pred: Any, timeout: float = 5.0, interval: float = 0.03) -> Any:
    deadline = time.time() + timeout
    while time.time() < deadline:
        val = pred()
        if val:
            return val
        time.sleep(interval)
    raise AssertionError("condition not met in time")


def _wait_idle(service: MuseService, thread: str = "main") -> None:
    t = service.threads[thread]
    _wait_for(lambda: not t.busy and t.inbox.empty(), timeout=10)


def _contract(goal_id: str) -> Contract:
    return Contract(
        goal_id=goal_id,
        revision=1,
        criteria=(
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
            ),
        ),
    )


def _evidence_for(goal_id: str, run_id: str, attempt: int, value: bool) -> Evidence:
    now = int(time.time())
    return observation(
        id=f"ev_{run_id}_{attempt}_{int(value)}",
        goal_id=goal_id,
        revision=1,
        run_id=run_id,
        attempt=attempt,
        call_id=f"call_{run_id}_{attempt}",
        criterion_id="report_valid",
        collector="local.file_validator.v1",
        observed_at=now,
        collected_at=now,
        subject="workspace://report.json",
        metric="valid",
        value=value,
        unit="boolean",
    )


def _make_server(settings: Settings, script: list[LLMResponse]) -> tuple[MuseService, MockLLM]:
    settings.server.token = "secret-token"
    llm = MockLLM(script)
    service = MuseService(settings, llm=llm)
    return service, llm


def test_default_off_service_advance_creates_no_shadow_db(settings: Settings) -> None:
    assert settings.agent.goal_shadow_eval is False
    service, _ = _make_server(
        settings,
        [LLMResponse(tool_calls=[_tc("terminate", status="success", summary="Step done.")])],
    )
    goal = service.app.goals.create("Write report", steps=["Draft"])
    app = create_app(settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        resp = client.post(f"/api/goals/{goal.id}/advance")
        assert resp.status_code == 200
        _wait_idle(service)

    assert not settings.goal_shadow_db.exists()


def test_service_advance_records_shadow_and_excludes_chat_and_check_in(settings: Settings) -> None:
    settings.agent.goal_shadow_eval = True
    service, _ = _make_server(
        settings,
        [
            LLMResponse(content="Hi there!"),
            LLMResponse(tool_calls=[_tc("terminate", status="success", summary="Checking in.")]),
            LLMResponse(tool_calls=[_tc("terminate", status="success", summary="Report ready.")]),
        ],
    )
    goal = service.app.goals.create("Monthly report", steps=["Draft", "Review"])
    service.app.goal_contract_provider = lambda g: _contract(g.id)
    service.app.goal_evidence_collector = lambda g, _c, run_id, attempt: [
        _evidence_for(g.id, run_id, attempt, True)
    ]

    app = create_app(settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        # 1. Ordinary chat must not enter goal-shadow.db.
        assert client.post("/api/threads/main/send", json={"text": "hello"}).status_code == 200
        _wait_idle(service)
        # 2. goal_check check-in must not enter goal-shadow.db.
        assert client.post(f"/api/goals/{goal.id}/check-in").status_code == 200
        _wait_idle(service)
        # 3. Real goal advance records run, contract, evidence and verified verdict.
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        _wait_idle(service)

    ledger = GoalShadowLedger(settings.goal_shadow_db)
    runs = ledger.list_runs()
    ledger.close()
    assert len(runs) == 1
    rec = runs[0]
    assert rec.source == "service"
    assert rec.goal_id == goal.id
    assert rec.state == "completed"
    assert rec.stop_reason == "normal"
    assert rec.verdict == "verified"
    assert rec.decision == "escalate"
    # GoalStore status remains unchanged by the observer.
    fresh_store = GoalShadowLedger(settings.goal_shadow_db)
    fresh_store.close()
    from nanomuse.goals import GoalStore

    goals_reopened = GoalStore(settings.goals_db)
    reloaded = goals_reopened.get(goal.id)
    goals_reopened.close()
    assert reloaded is not None and reloaded.status == "active"


def test_service_stop_thread_vs_shutdown_and_restart_replay(settings: Settings) -> None:
    settings.server.token = "secret-token"
    settings.agent.goal_shadow_eval = True

    class BlockingLLM(MockLLM):
        def __init__(self) -> None:
            super().__init__([])
            self.entered = asyncio.Event()

        async def ask(self, messages: Any, tools: Any = None, **kwargs: Any) -> LLMResponse:
            self.entered.set()
            await asyncio.sleep(10)
            return LLMResponse(content="unreachable")

    # 1. User stop cancels active run (interrupted/user_stop) and drops queued unstarted item (0 attempts).
    blocking = BlockingLLM()
    service = MuseService(settings, llm=blocking)
    goal = service.app.goals.create("Goal A", steps=["Step 1"])
    app = create_app(settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        _wait_for(lambda: blocking.entered.is_set())
        # Queue a second advance behind the active one; stop_thread discards it unstarted.
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        assert client.post("/api/threads/main/stop").status_code == 200
        _wait_idle(service)

    ledger = GoalShadowLedger(settings.goal_shadow_db)
    runs = ledger.list_runs(goal.id)
    assert len(runs) == 1
    assert runs[0].source_key == f"goal:{goal.id}:{runs[0].source_key.split(':')[-1]}"
    assert runs[0].state == "interrupted"
    assert runs[0].stop_reason == "user_stop"
    ledger.close()
    # Observation preserves the existing outbox policy: an unstarted delivery is pending.
    from nanomuse.server.outbox import DeliveryOutbox

    outbox = DeliveryOutbox(settings.data_dir / "scheduled-deliveries.db")
    pending = outbox.pending()
    assert len(pending) == 1 and pending[0].kind == "goal"
    outbox.close()

    # 2. Service shutdown preserves delivery pending -> restart replays with attempt=2;
    #    simulated dead started run is recovered while an alive external host stays intact.
    settings2 = Settings(data_dir=settings.data_dir / "shutdown_replay")
    settings2.server.token = "secret-token"
    settings2.agent.goal_shadow_eval = True
    blocking2 = BlockingLLM()
    svc2 = MuseService(settings2, llm=blocking2)
    goal2 = svc2.app.goals.create("Goal B", steps=["Step 1"])
    app2 = create_app(settings2, svc2)
    with TestClient(app2) as client2:
        client2.headers["Authorization"] = "Bearer secret-token"
        assert client2.post(f"/api/goals/{goal2.id}/advance").status_code == 200
        _wait_for(lambda: blocking2.entered.is_set())

    ledger2 = GoalShadowLedger(settings2.goal_shadow_db)
    b_runs = ledger2.list_runs(goal2.id)
    assert len(b_runs) == 1
    assert b_runs[0].state == "interrupted"
    assert b_runs[0].stop_reason == "shutdown"
    first_run_id = b_runs[0].run_id

    # Seed one crashed started run and one live CLI started run.
    ledger2.begin_run("dead_srv_run", goal_id=goal2.id, source="service", host_id="service:dead:1")
    ledger2.begin_run("live_cli_run", goal_id=goal2.id, source="cli_run", host_id="cli:live:1")
    ledger2.close()

    register_live_host("cli:live:1")
    try:
        svc3, _ = _make_server(
            settings2,
            [LLMResponse(tool_calls=[_tc("terminate", status="success", summary="Recovered.")])],
        )
        app3 = create_app(settings2, svc3)
        with TestClient(app3):
            _wait_idle(svc3)
    finally:
        unregister_live_host("cli:live:1")

    ledger3 = GoalShadowLedger(settings2.goal_shadow_db)
    replayed = [r for r in ledger3.list_runs(goal2.id) if r.run_id == first_run_id]
    assert [(r.attempt, r.state) for r in replayed] == [
        (1, "interrupted"),
        (2, "completed"),
    ]
    dead_rec = ledger3.get_run("dead_srv_run", 1)
    live_rec = ledger3.get_run("live_cli_run", 1)
    ledger3.close()
    assert dead_rec is not None and dead_rec.state == "interrupted"
    assert dead_rec.stop_reason == "stale_host"
    assert live_rec is not None and live_rec.state == "started"


def test_service_exception_and_budget_stop_record_failed(settings: Settings) -> None:
    settings.server.token = "secret-token"
    settings.agent.goal_shadow_eval = True

    class BoomLLM(MockLLM):
        async def ask(self, messages: Any, tools: Any = None, **kwargs: Any) -> LLMResponse:
            raise RuntimeError("upstream down")

    service = MuseService(settings, llm=BoomLLM([]))
    goal = service.app.goals.create("Failing goal", steps=["Run"])
    app = create_app(settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        service.threads["main"].stopping = True
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        _wait_idle(service)
        assert service.threads["main"].stopping is False

    # Budget-stopped run (e.g., max_seconds exceeded) must record failed/budget:*, not completed.
    settings.agent.budget.max_seconds = 0.001

    class SlowBudgetLLM(MockLLM):
        async def ask(self, messages: Any, tools: Any = None, **kwargs: Any) -> LLMResponse:
            await asyncio.sleep(0.05)
            return LLMResponse(content="too late")

    service2 = MuseService(settings, llm=SlowBudgetLLM([]))
    goal2 = service2.app.goals.create("Budget goal", steps=["Run"])
    app2 = create_app(settings, service2)
    with TestClient(app2) as client2:
        client2.headers["Authorization"] = "Bearer secret-token"
        assert client2.post(f"/api/goals/{goal2.id}/advance").status_code == 200
        _wait_idle(service2)

    ledger = GoalShadowLedger(settings.goal_shadow_db)
    err_runs = ledger.list_runs(goal.id)
    budget_runs = ledger.list_runs(goal2.id)
    ledger.close()
    assert len(err_runs) == 1
    assert err_runs[0].state == "failed" and err_runs[0].stop_reason == "RuntimeError"
    assert len(budget_runs) == 1
    assert budget_runs[0].state == "failed" and budget_runs[0].stop_reason == "budget:time"

    # step_limit and terminate(status="failure") must also record failed rather than completed.
    settings_step = Settings(data_dir=settings.data_dir / "step_limit_case")
    settings_step.server.token = "secret-token"
    settings_step.agent.goal_shadow_eval = True
    settings_step.agent.max_steps = 1
    svc_step, _ = _make_server(
        settings_step,
        [
            LLMResponse(tool_calls=[_tc("terminate", status="failure", summary="Cannot proceed.")]),
            LLMResponse(tool_calls=[_tc("no_such_tool")]),
            LLMResponse(content="Reached step limit."),
        ],
    )
    g_fail_term = svc_step.app.goals.create("Fail terminate", steps=["S1"])
    g_step_lim = svc_step.app.goals.create("Step limit", steps=["S1"])
    app_step = create_app(settings_step, svc_step)
    with TestClient(app_step) as client_step:
        client_step.headers["Authorization"] = "Bearer secret-token"
        assert client_step.post(f"/api/goals/{g_fail_term.id}/advance").status_code == 200
        _wait_idle(svc_step)
        assert client_step.post(f"/api/goals/{g_step_lim.id}/advance").status_code == 200
        _wait_idle(svc_step)

    step_ledger = GoalShadowLedger(settings_step.goal_shadow_db)
    t_fail = step_ledger.list_runs(g_fail_term.id)
    t_step = step_ledger.list_runs(g_step_lim.id)
    step_ledger.close()
    assert len(t_fail) == 1 and t_fail[0].state == "failed"
    assert t_fail[0].stop_reason == "terminate_failure"
    assert len(t_step) == 1 and t_step[0].state == "failed"
    assert t_step[0].stop_reason == "step_limit"


def test_service_records_the_outcome_after_a_failed_call_beside_terminate(
    settings: Settings,
) -> None:
    settings.server.token = "secret-token"
    settings.agent.goal_shadow_eval = True
    service, llm = _make_server(
        settings,
        [
            LLMResponse(
                tool_calls=[
                    _tc("no_such_tool"),
                    _tc("terminate", status="success", summary="All done."),
                ]
            ),
            LLMResponse(tool_calls=[_tc("terminate", status="failure", summary="Not done.")]),
        ],
    )
    goal = service.app.goals.create("Bundled failure", steps=["S1"])
    with TestClient(create_app(settings, service)) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        _wait_idle(service)

    ledger = GoalShadowLedger(settings.goal_shadow_db)
    runs = ledger.list_runs(goal.id)
    ledger.close()
    assert [(r.state, r.stop_reason) for r in runs] == [("failed", "terminate_failure")]
    assert [(c["tool"], c["ok"]) for c in runs[0].key_calls] == [
        ("no_such_tool", False),
        ("terminate", True),
    ]


def test_cli_goals_run_and_daemon_once_with_surfacing_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    ws = tmp_path / "ws"
    data_dir.mkdir()
    ws.mkdir()
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f"""
data_dir = {json.dumps(str(data_dir))}

[llm]
provider = "openai"
model = "mock-model"
api_key = "test-key"
base_url = "http://127.0.0.1:9/v1"

[agent]
workspace = {json.dumps(str(ws))}
goal_shadow_eval = true
""".strip(),
        encoding="utf-8",
    )

    from nanomuse.goals import GoalStore

    store = GoalStore(data_dir / "goals.db")
    goal = store.create("CLI Goal", steps=["Do step"])
    store.close()

    long_summary = "CLI done: " + ("x" * 240) + " FULL_SUMMARY_END"
    monkeypatch.setattr(
        "nanomuse.app.NanoMuseApp.make_llm",
        lambda self: MockLLM(
            [
                LLMResponse(tool_calls=[_tc("terminate", status="success", summary=long_summary)]),
                LLMResponse(tool_calls=[_tc("terminate", status="success", summary=long_summary)]),
            ]
        ),
    )

    runner = CliRunner()
    res_run = runner.invoke(cli_app, ["goals", "run", goal.id, "--config", str(cfg)])
    assert res_run.exit_code == 0, res_run.output
    assert "KeyError" not in res_run.output
    assert "FULL_SUMMARY_END" in res_run.output.replace("\n", "")

    res_daemon = runner.invoke(cli_app, ["daemon", "--once", "--config", str(cfg)])
    assert res_daemon.exit_code == 0, res_daemon.output
    assert "FULL_SUMMARY_END" in res_daemon.output.replace("\n", "")

    ledger = GoalShadowLedger(data_dir / "goal-shadow.db")
    runs = ledger.list_runs(goal.id)
    ledger.close()
    assert [(r.source, r.state, r.verdict, r.decision_reason) for r in runs] == [
        ("cli_run", "completed", "unknown", "contract_missing"),
        ("cli_daemon", "completed", "unknown", "contract_missing"),
    ]

    store_after = GoalStore(data_dir / "goals.db")
    reloaded = store_after.get(goal.id)
    store_after.close()
    assert reloaded is not None and reloaded.status == "active"


EMPTY_FINISH = [
    ([LLMResponse(content=""), LLMResponse(content="")], ("failed", "empty_reply")),
    ([LLMResponse(content=""), LLMResponse(content="Done.")], ("completed", "normal")),
]


@pytest.mark.parametrize(("script", "expected"), EMPTY_FINISH)
async def test_app_records_an_empty_finish_as_failed(
    settings: Settings, script: list[Any], expected: tuple[str, str]
) -> None:
    settings.agent.goal_shadow_eval = True
    async with NanoMuseApp(settings, HeadlessUI(), llm=MockLLM(list(script))) as muse:
        goal = muse.goals.create("Quiet model", steps=["S1"])
        await muse.advance_goal(goal.id, source="cli_run")

    ledger = GoalShadowLedger(settings.goal_shadow_db)
    runs = ledger.list_runs(goal.id)
    ledger.close()
    assert [(r.state, r.stop_reason) for r in runs] == [expected]


@pytest.mark.parametrize(("script", "expected"), EMPTY_FINISH)
def test_service_records_an_empty_finish_as_failed(
    settings: Settings, script: list[Any], expected: tuple[str, str]
) -> None:
    settings.server.token = "secret-token"
    settings.agent.goal_shadow_eval = True
    service, _ = _make_server(settings, list(script))
    goal = service.app.goals.create("Quiet model", steps=["S1"])
    with TestClient(create_app(settings, service)) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        _wait_idle(service)

    ledger = GoalShadowLedger(settings.goal_shadow_db)
    runs = ledger.list_runs(goal.id)
    ledger.close()
    assert [(r.state, r.stop_reason) for r in runs] == [expected]


async def test_cli_interrupt_and_service_storage_failure_isolation(settings: Settings) -> None:
    settings.agent.goal_shadow_eval = True

    class InterruptLLM(MockLLM):
        async def ask(self, messages: Any, tools: Any = None, **kwargs: Any) -> LLMResponse:
            raise asyncio.CancelledError

    async with NanoMuseApp(settings, HeadlessUI(), llm=InterruptLLM([])) as muse:
        goal = muse.goals.create("Cancelled CLI goal", steps=["Step 1"])
        with pytest.raises(asyncio.CancelledError):
            await muse.advance_goal(goal.id, source="cli_run")
        # Agent state must reset cleanly so subsequent ordinary chat works on the same app.
        muse.llm = MockLLM([LLMResponse(content="Back to normal chat.")])
        muse.agent.llm = muse.llm
        assert await muse.run("hi") == "Back to normal chat."

    ledger = GoalShadowLedger(settings.goal_shadow_db)
    cli_runs = ledger.list_runs(goal.id)
    ledger.close()
    assert len(cli_runs) == 1
    assert cli_runs[0].state == "interrupted" and cli_runs[0].stop_reason == "cli_interrupt"

    # Storage failure during live service advance: observer drops safely, reply still lands.
    broken_settings = Settings(data_dir=settings.data_dir / "broken_srv")
    broken_settings.agent.goal_shadow_eval = True
    broken_settings.data_dir.mkdir(parents=True, exist_ok=True)
    # Place a directory where goal-shadow.db should be -> sqlite3.connect fails.
    broken_settings.goal_shadow_db.mkdir()

    service, _ = _make_server(
        broken_settings,
        [LLMResponse(tool_calls=[_tc("terminate", status="success", summary="Still works.")])],
    )
    g2 = service.app.goals.create("Resilient goal", steps=["Step 1"])
    app = create_app(broken_settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        resp = client.post(f"/api/goals/{g2.id}/advance")
        assert resp.status_code == 200
        _wait_idle(service)

    assert service.app.shadow_goals.loss_count >= 2
    assert any(
        ev.get("type") == "assistant" and "Still works." in ev.get("text", "")
        for ev in service.threads["main"].timeline.events
    )


@pytest.mark.parametrize("enabled", [False, True])
def test_stop_thread_leaves_unstarted_deliveries_and_source_stores_unchanged(
    settings: Settings, enabled: bool
) -> None:
    settings.server.token = "secret-token"
    settings.agent.goal_shadow_eval = enabled

    class BlockingLLM(MockLLM):
        def __init__(self) -> None:
            super().__init__([])
            self.entered = asyncio.Event()

        async def ask(self, messages: Any, tools: Any = None, **kwargs: Any) -> LLMResponse:
            self.entered.set()
            await asyncio.sleep(10)
            return LLMResponse(content="unreachable")

    blocking = BlockingLLM()
    service = MuseService(settings, llm=blocking)
    active_goal = service.app.goals.create("Busy Goal", steps=["S1"])
    reminder = service.app.reminders.create("Call tomorrow", at="2099-01-01T10:00:00+00:00")
    checkin_goal = service.app.goals.create("Recurring Check-in", check_in="daily 08:00")
    checkin_at = "2099-01-01T08:00:00+00:00"
    service.app.goals._conn.execute(
        "UPDATE goals SET next_check_in=? WHERE id=?", (checkin_at, checkin_goal.id)
    )
    service.app.goals._conn.commit()

    app = create_app(settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        assert client.post(f"/api/goals/{active_goal.id}/advance").status_code == 200
        _wait_for(lambda: blocking.entered.is_set())
        # Queue a second goal delivery AND a recurring goal_check behind the running turn.
        assert client.post(f"/api/goals/{active_goal.id}/advance").status_code == 200
        service.check_in(checkin_goal.id)
        service._claim_delivery(
            f"reminder:{reminder.id}:{reminder.next_at}",
            kind="reminder",
            source_id=reminder.id,
            occurrence=reminder.next_at,
            thread="main",
            text=reminder.text,
            label=reminder.text,
        )
        assert client.post("/api/threads/main/stop").status_code == 200
        _wait_idle(service)

        updated_checkin = service.app.goals.get(checkin_goal.id)
        assert updated_checkin is not None
        assert updated_checkin.next_check_in == checkin_at
        updated_reminder = service.app.reminders.get(reminder.id)
        assert updated_reminder is not None
        assert updated_reminder.status == "active" and updated_reminder.fired == 0
        assert {d.kind for d in service.deliveries.pending()} == {"goal", "goal_check", "reminder"}

    assert settings.goal_shadow_db.exists() is enabled


@pytest.mark.parametrize("source", ["cli_run", "cli_daemon"])
async def test_cli_recovery_preserves_live_owners_and_closes_dead_processes(
    settings: Settings, source: str
) -> None:
    settings.agent.goal_shadow_eval = True
    entered, release = asyncio.Event(), asyncio.Event()

    class BlockingLLM(MockLLM):
        async def ask(self, messages: Any, tools: Any = None, **kwargs: Any) -> LLMResponse:
            entered.set()
            await release.wait()
            return LLMResponse(content="Owner finished.")

    child_code = """
import os, sys
from nanomuse.goals.shadow import GoalShadowLedger
ledger = GoalShadowLedger(sys.argv[1])
ledger.begin_run(sys.argv[3], goal_id=sys.argv[2], source='cli_run',
                 host_id=f'cli:{os.getpid()}:child')
print('ready', flush=True)
sys.stdin.read(1)
os._exit(0)
"""
    children: list[asyncio.subprocess.Process] = []
    async with (
        NanoMuseApp(settings, HeadlessUI(), llm=BlockingLLM([])) as owner,
        NanoMuseApp(settings, HeadlessUI(), llm=MockLLM([LLMResponse(content="New run.")])) as app,
    ):
        goal = app.goals.create("Process recovery", steps=["Review"])
        active_run = asyncio.create_task(owner.advance_goal(goal.id))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            for run_id in ("live-child", "dead-child"):
                child = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-c",
                    child_code,
                    str(settings.goal_shadow_db),
                    goal.id,
                    run_id,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                )
                children.append(child)
                assert child.stdout is not None
                assert (await asyncio.wait_for(child.stdout.readline(), 10)).strip() == b"ready"
            dead = children[-1]
            assert dead.stdin is not None
            dead.stdin.close()
            assert await asyncio.wait_for(dead.wait(), 10) == 0

            await app.advance_goal(goal.id, source=source)
            ledger = GoalShadowLedger(settings.goal_shadow_db)
            try:
                rows = ledger.list_runs(goal.id)
                assert len(rows) == 4
                assert rows[0].state == "started"  # Another app in this process is running.
                assert rows[1].run_id == "live-child" and rows[1].state == "started"
                assert rows[2].run_id == "dead-child" and rows[2].state == "interrupted"
                assert rows[2].stop_reason == "stale_host"
                assert rows[3].source == source and rows[3].state == "completed"
                assert ledger.list_conflicts() == []
            finally:
                ledger.close()
        finally:
            release.set()
            await asyncio.wait_for(active_run, 5)
            for child in children:
                if child.returncode is None:
                    child.terminate()
                await asyncio.wait_for(child.wait(), 10)


@pytest.mark.parametrize("enabled", [False, True])
async def test_app_cancel_during_recall_and_mid_tool_keeps_reusable(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    from nanomuse.schema import AgentState

    settings.agent.goal_shadow_eval = enabled

    async with NanoMuseApp(settings, HeadlessUI(), llm=MockLLM([])) as muse:
        goal = muse.goals.create("Cancel phases", steps=["S1"])

        async def cancel_recall(_query: str) -> str:
            raise asyncio.CancelledError

        monkeypatch.setattr(muse.agent, "recall_for", cancel_recall)
        with pytest.raises(asyncio.CancelledError):
            await muse.advance_goal(goal.id, source="cli_run")
        assert muse.agent.state == AgentState.IDLE

        monkeypatch.undo()
        muse.llm = MockLLM(
            [
                LLMResponse(
                    tool_calls=[
                        _tc("shell", command="echo first"),
                        _tc("shell", command="echo second"),
                    ]
                )
            ]
        )
        muse.agent.llm = muse.llm

        async def cancel_exec(*_args: Any, **_kwargs: Any) -> Any:
            raise asyncio.CancelledError

        monkeypatch.setattr(muse.agent, "_execute_with_bounded_retry", cancel_exec)
        with pytest.raises(asyncio.CancelledError):
            await muse.advance_goal(goal.id, source="cli_run")
        assert muse.agent.state == AgentState.IDLE
        # Both dangling tool calls were paired with tool results so next run succeeds.
        assert muse.agent.messages[-1].role.value == "tool"

        monkeypatch.undo()
        muse.llm = MockLLM([LLMResponse(content="Reusable after both cancels.")])
        muse.agent.llm = muse.llm
        assert await muse.run("hi") == "Reusable after both cancels."

    assert settings.goal_shadow_db.exists() is enabled


def test_cross_instance_active_delivery_not_replayed(settings: Settings) -> None:
    settings.server.token = "secret-token"
    settings.agent.goal_shadow_eval = True

    class BlockingLLM(MockLLM):
        def __init__(self) -> None:
            super().__init__([])
            self.entered = asyncio.Event()

        async def ask(self, messages: Any, tools: Any = None, **kwargs: Any) -> LLMResponse:
            self.entered.set()
            await asyncio.sleep(10)
            return LLMResponse(content="unreachable")

    blocking = BlockingLLM()
    svc1 = MuseService(settings, llm=blocking)
    goal = svc1.app.goals.create("Cross-instance goal", steps=["S1"])
    app1 = create_app(settings, svc1)
    with TestClient(app1) as client1:
        client1.headers["Authorization"] = "Bearer secret-token"
        assert client1.post(f"/api/goals/{goal.id}/advance").status_code == 200
        _wait_for(lambda: blocking.entered.is_set())

        # Second MuseService on the same data_dir must NOT re-dispatch svc1's live pending delivery.
        svc2 = MuseService(settings, llm=MockLLM([LLMResponse(content="should not run")]))
        svc2._recover_deliveries()
        assert svc2.threads["main"].inbox.empty()
        svc2.deliveries.close()
        svc2.app.shadow_goals.close()

        client1.post("/api/threads/main/stop")
        _wait_idle(svc1)


def test_default_provider_and_collector_record_verified_and_contradicted_over_service(
    settings: Settings,
) -> None:
    settings.agent.goal_shadow_eval = True
    service, _ = _make_server(
        settings,
        [
            LLMResponse(
                tool_calls=[
                    _tc("files", action="write", path="summary.txt", content="ok"),
                ]
            ),
            LLMResponse(tool_calls=[_tc("terminate", status="success", summary="Wrote summary.")]),
            LLMResponse(tool_calls=[_tc("terminate", status="success", summary="Done empty.")]),
        ],
    )
    goal = service.app.goals.create("Summary deliverable", steps=["Write summary"])
    contract = Contract(
        goal_id=goal.id,
        revision=1,
        criteria=(
            Criterion(
                id="summary_size",
                subject="workspace://summary.txt",
                metric="size_bytes",
                op="gte",
                target=2,
                unit="bytes",
                collectors=("file.bytes.v1",),
                tier=1,
            ),
        ),
    )
    service.app.goals.set_contract(goal.id, contract)

    app = create_app(settings, service)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        _wait_idle(service)

        # Raise threshold above file size so tier-1 fails to contradicted under default wiring.
        service.app.goals.set_contract(
            goal.id,
            Contract(
                goal_id=goal.id,
                revision=2,
                criteria=(
                    Criterion(
                        id="summary_size",
                        subject="workspace://summary.txt",
                        metric="size_bytes",
                        op="gte",
                        target=100,
                        unit="bytes",
                        collectors=("file.bytes.v1",),
                        tier=1,
                    ),
                ),
            ),
        )
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        _wait_idle(service)

    from nanomuse.goals import GoalStore

    ledger = GoalShadowLedger(settings.goal_shadow_db)
    runs = ledger.list_runs(goal.id)
    ledger.close()
    store = GoalStore(settings.goals_db)
    persisted_goal = store.get(goal.id)
    store.close()
    assert [r.verdict for r in runs] == ["verified", "contradicted"]
    assert runs[1].decision == "replan"
    assert persisted_goal is not None
    assert persisted_goal.status == "active"


async def test_async_goal_evidence_collection_offloads_off_event_loop(settings: Settings) -> None:
    import threading

    settings.agent.goal_shadow_eval = True
    loop_thread_id = threading.get_ident()
    seen_threads: list[int] = []

    def tracking_collector(goal: Any, contract: Any, run_id: str, attempt: int) -> list[Any]:
        seen_threads.append(threading.get_ident())
        return []

    async with NanoMuseApp(
        settings,
        HeadlessUI(),
        llm=MockLLM([LLMResponse(content="Done.")]),
    ) as app:
        app.goal_evidence_collector = tracking_collector
        goal = app.goals.create("Offload CLI", steps=["S1"])
        await app.advance_goal(goal.id, source="cli_run")

    assert len(seen_threads) == 1
    assert seen_threads[0] != loop_thread_id

    seen_threads.clear()
    srv_loop_threads: list[int] = []
    settings.server.token = "secret-token"

    class TrackingLLM(MockLLM):
        async def ask(self, messages: Any, tools: Any = None, **kwargs: Any) -> LLMResponse:
            srv_loop_threads.append(threading.get_ident())
            return await super().ask(messages, tools=tools, **kwargs)

    service, _ = _make_server(
        settings,
        [],
    )
    service.llm = TrackingLLM(
        [LLMResponse(tool_calls=[_tc("terminate", status="success", summary="Service done.")])]
    )
    service.app.llm = service.llm
    for th in service.threads.values():
        th.agent.llm = service.llm
    service.app.goal_evidence_collector = tracking_collector
    srv_goal = service.app.goals.create("Offload service", steps=["S1"])
    srv_app = create_app(settings, service)
    with TestClient(srv_app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        assert client.post(f"/api/goals/{srv_goal.id}/advance").status_code == 200
        _wait_idle(service)

    assert len(srv_loop_threads) >= 1
    assert len(seen_threads) == 1
    assert seen_threads[0] != srv_loop_threads[0]


@pytest.mark.parametrize("outcome_path", ["success", "failure"])
@pytest.mark.parametrize("cancel_kind", ["user_stop", "shutdown"])
def test_service_cancel_during_post_run_evidence_collection_preserves_settlement(
    settings: Settings, outcome_path: str, cancel_kind: str
) -> None:
    import threading

    settings.agent.goal_shadow_eval = True
    settings.server.token = "secret-token"

    class ScriptedLLM(MockLLM):
        async def ask(self, messages: Any, tools: Any = None, **kwargs: Any) -> LLMResponse:
            if outcome_path == "failure":
                raise RuntimeError("boom")
            return await super().ask(messages, tools=tools, **kwargs)

    responses = (
        [LLMResponse(tool_calls=[_tc("terminate", status="success", summary="Finished run.")])]
        if outcome_path == "success"
        else []
    )
    service, _ = _make_server(settings, [])
    service.llm = ScriptedLLM(responses)
    service.app.llm = service.llm
    for th in service.threads.values():
        th.agent.llm = service.llm

    goal = service.app.goals.create("Post-run cancel", steps=["S1"])
    contract = Contract(
        goal_id=goal.id,
        revision=1,
        criteria=(
            Criterion(
                id="out",
                subject="workspace://out.txt",
                metric="size_bytes",
                op="gte",
                target=1,
                unit="bytes",
                collectors=("file.bytes.v1",),
                tier=1,
            ),
        ),
    )
    service.app.goals.set_contract(goal.id, contract)

    collect_entered = threading.Event()
    srv_loop_holder: list[asyncio.AbstractEventLoop] = []

    async def slow_collect(*_args: Any, **_kwargs: Any) -> list[Any]:
        srv_loop_holder.append(asyncio.get_running_loop())
        collect_entered.set()
        await asyncio.Future()
        return []

    service.app.collect_goal_evidence_async = slow_collect  # type: ignore[method-assign]

    srv_app = create_app(settings, service)
    with TestClient(srv_app) as client:
        client.headers["Authorization"] = "Bearer secret-token"
        assert client.post(f"/api/goals/{goal.id}/advance").status_code == 200
        assert collect_entered.wait(timeout=5)
        main_thread = service.threads["main"]
        worker_task = main_thread.worker
        assert worker_task is not None
        if cancel_kind == "user_stop":
            assert client.post("/api/threads/main/stop").status_code == 200
        else:
            srv_loop_holder[0].call_soon_threadsafe(worker_task.cancel)
        _wait_idle(service)
        assert service.deliveries.pending() == []

    main_thread = service.threads["main"]
    assert main_thread.stopping is False
    assert main_thread.agent.state.value == ("finished" if outcome_path == "success" else "idle")
    assert not any(
        "Stopped by the user before this ran." in str(m.content) for m in main_thread.agent.messages
    )

    events = list(main_thread.timeline.events)
    if outcome_path == "success":
        assert not any(
            ev.get("type") == "notice" and "Stopped" in ev.get("text", "") for ev in events
        )
    else:
        assert any(ev.get("type") == "notice" and ev.get("level") == "error" for ev in events)

    ledger = GoalShadowLedger(settings.goal_shadow_db)
    runs = ledger.list_runs(goal.id)
    conflicts = ledger.list_conflicts()
    ledger.close()
    assert len(runs) == 1
    assert runs[0].state == ("completed" if outcome_path == "success" else "failed")
    assert runs[0].verdict == "unknown"
    assert conflicts == []
