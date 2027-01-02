"""The decision layer: parsing and validation, fail open, the ledger, the log.

All backends are local doubles (the MockLLM client or hand-rolled
classes); nothing here touches the network.  The agent-loop tests pin
the shadow contract: with the layer on, the run's answer, the main
model's calls and the budget are all exactly what they are with it
off, and the only trace is one line in the decision log.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from nanomuse.agent.core import MuseAgent
from nanomuse.app import NanoMuseApp
from nanomuse.config import DeciderSettings, LLMSettings, PriceSettings, Settings, load_settings
from nanomuse.cost import recording
from nanomuse.cost.gate import CostGateBlocked
from nanomuse.cost.ledger import CostLedger, PriceEntry
from nanomuse.cost.recording import TaskCostRecorder
from nanomuse.llm import budget as task_budget
from nanomuse.llm import decider as decider_module
from nanomuse.llm.base import CallContext, end_call
from nanomuse.llm.decider import (
    CheapestModelBackend,
    ChoiceQuestion,
    Decider,
    DecideRequest,
    DeciderFailure,
    YesNoQuestion,
    difficulty_question,
    state_hash,
)
from nanomuse.llm.mock import MockLLM
from nanomuse.logger import logger
from nanomuse.schema import AgentState, LLMResponse, Role
from nanomuse.sentinel import AuditLog, Sentinel
from nanomuse.tools import Terminate, ToolCollection
from nanomuse.ui import HeadlessUI

STATE = "sort the project files by size and delete the duplicates"


def backend_replying(
    payload: object, *, usage: dict[str, int] | None = None
) -> CheapestModelBackend:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    llm = MockLLM(
        [
            LLMResponse(
                content=text,
                usage=usage if usage is not None else {"input_tokens": 120, "output_tokens": 30},
            )
        ]
    )
    return CheapestModelBackend(llm, model="mock")


def make_decider(
    tmp_path: Path,
    backend: object,
    *,
    enabled: bool = True,
    timeout: float = 1.5,
) -> Decider:
    return Decider(
        backend,  # type: ignore[arg-type]
        settings=DeciderSettings(enabled=enabled, timeout_seconds=timeout),
        log_path=tmp_path / "decider-log.jsonl",
    )


def log_lines(tmp_path: Path) -> list[dict]:
    path = tmp_path / "decider-log.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# ------------------------------------------------------------------ the three kinds


async def test_choice_answer_parses(tmp_path: Path) -> None:
    backend = backend_replying(
        {"answers": [{"key": "full", "probabilities": {"quick": 0.15, "full": 0.85}}]}
    )
    decider = make_decider(tmp_path, backend)
    request = DecideRequest(
        state=STATE,
        questions=[
            ChoiceQuestion(
                instructions="How deep should the work go?",
                options={"quick": "a short answer", "full": "a careful pass"},
            )
        ],
    )
    outcome = await decider.decide("routing", request)
    assert outcome.failure is None
    (answer,) = outcome.answers or []
    assert answer.key == "full"  # type: ignore[attr-defined]
    assert answer.p_top == pytest.approx(0.85)  # type: ignore[attr-defined]
    assert answer.margin == pytest.approx(0.70)  # type: ignore[attr-defined]
    (line,) = log_lines(tmp_path)
    assert line["seam"] == "routing"
    assert line["kind"] == "choice"
    assert line["choice"] == "full"
    assert line["p_top"] == pytest.approx(0.85)
    assert line["margin"] == pytest.approx(0.70)
    assert line["ok"] is True


async def test_score_answer_is_the_probability_weighted_mean(tmp_path: Path) -> None:
    backend = backend_replying({"answers": [{"probabilities": [0.05, 0.1, 0.15, 0.3, 0.4]}]})
    decider = make_decider(tmp_path, backend)
    request = DecideRequest(state=STATE, questions=[difficulty_question()])
    outcome = await decider.decide("task_difficulty", request)
    assert outcome.failure is None
    (answer,) = outcome.answers or []
    assert answer.score == pytest.approx(0.725)  # type: ignore[attr-defined]
    (line,) = log_lines(tmp_path)
    assert line["kind"] == "score"
    assert line["score"] == pytest.approx(0.725)
    assert line["choice"] is None


async def test_rounded_probabilities_still_give_a_score_on_the_unit_scale(tmp_path: Path) -> None:
    backend = backend_replying({"answers": [{"probabilities": [0, 0, 0, 0.08, 1]}]})
    decider = make_decider(tmp_path, backend)
    await decider.decide("task_difficulty", DecideRequest(STATE, [difficulty_question()]))
    (line,) = log_lines(tmp_path)
    assert line["score"] == pytest.approx(1.06 / 1.08)


async def test_yesno_answer_parses(tmp_path: Path) -> None:
    backend = backend_replying({"answers": [{"p_yes": 0.8}]})
    decider = make_decider(tmp_path, backend)
    request = DecideRequest(
        state=STATE,
        questions=[YesNoQuestion(instructions="Does this need a tool?")],
    )
    outcome = await decider.decide("triage", request)
    assert outcome.failure is None
    (answer,) = outcome.answers or []
    assert answer.yes is True  # type: ignore[attr-defined]
    assert answer.p_top == pytest.approx(0.8)  # type: ignore[attr-defined]


async def test_several_questions_answer_in_one_call(tmp_path: Path) -> None:
    backend = backend_replying(
        {
            "answers": [
                {"key": "a", "probabilities": {"a": 0.9, "b": 0.1}},
                {"p_yes": 0.25},
            ]
        }
    )
    decider = make_decider(tmp_path, backend)
    request = DecideRequest(
        state=STATE,
        questions=[
            ChoiceQuestion(instructions="Which shelf?", options={"a": "top", "b": "bottom"}),
            YesNoQuestion(instructions="Urgent?"),
        ],
    )
    outcome = await decider.decide("triage", request)
    assert outcome.failure is None
    assert len(outcome.answers or []) == 2
    assert len(log_lines(tmp_path)) == 2


async def test_fenced_json_still_parses(tmp_path: Path) -> None:
    backend = backend_replying('```json\n{"answers": [{"p_yes": 0.1}]}\n```')
    decider = make_decider(tmp_path, backend)
    request = DecideRequest(state=STATE, questions=[YesNoQuestion(instructions="Urgent?")])
    outcome = await decider.decide("triage", request)
    assert outcome.failure is None
    (answer,) = outcome.answers or []
    assert answer.yes is False  # type: ignore[attr-defined]


# ------------------------------------------------------------------ validation


@pytest.mark.parametrize(
    "payload",
    [
        # the chosen key was never offered
        {"answers": [{"key": "c", "probabilities": {"a": 0.5, "b": 0.5}}]},
        # the distribution does not cover exactly the offered options
        {"answers": [{"key": "a", "probabilities": {"a": 1.0}}]},
        # a probability outside [0, 1]
        {"answers": [{"key": "a", "probabilities": {"a": 1.2, "b": -0.2}}]},
        # the probabilities do not sum to 1 within 0.1
        {"answers": [{"key": "a", "probabilities": {"a": 0.3, "b": 0.2}}]},
        # the chosen option is not the most probable one
        {"answers": [{"key": "a", "probabilities": {"a": 0.2, "b": 0.8}}]},
        # a probability that is not a number
        {"answers": [{"key": "a", "probabilities": {"a": "high", "b": 0.5}}]},
    ],
)
async def test_choice_validation_failures_are_malformed(tmp_path: Path, payload: dict) -> None:
    backend = backend_replying(payload)
    decider = make_decider(tmp_path, backend)
    request = DecideRequest(
        state=STATE,
        questions=[ChoiceQuestion(instructions="Which?", options={"a": "first", "b": "second"})],
    )
    outcome = await decider.decide("routing", request)
    assert outcome.answers is None
    assert outcome.failure is DeciderFailure.MALFORMED
    (line,) = log_lines(tmp_path)
    assert line["ok"] is False
    assert line["failure"] == "malformed"


@pytest.mark.parametrize(
    "payload",
    [
        # one probability per level, no more, no fewer
        {"answers": [{"probabilities": [0.5, 0.5]}]},
        # the levels do not sum to 1
        {"answers": [{"probabilities": [0.1, 0.1, 0.1, 0.1, 0.1]}]},
    ],
)
async def test_score_validation_failures_are_malformed(tmp_path: Path, payload: dict) -> None:
    backend = backend_replying(payload)
    decider = make_decider(tmp_path, backend)
    request = DecideRequest(state=STATE, questions=[difficulty_question()])
    outcome = await decider.decide("task_difficulty", request)
    assert outcome.answers is None
    assert outcome.failure is DeciderFailure.MALFORMED


@pytest.mark.parametrize(
    "payload",
    [
        {"answers": [{"p_yes": 1.5}]},  # outside [0, 1]
        {"answers": [{"p_yes": True}]},  # a boolean is not a probability
        {"answers": [{"p_no": 0.5}]},  # the field the question asked for is missing
    ],
)
async def test_yesno_validation_failures_are_malformed(tmp_path: Path, payload: dict) -> None:
    backend = backend_replying(payload)
    decider = make_decider(tmp_path, backend)
    request = DecideRequest(state=STATE, questions=[YesNoQuestion(instructions="Urgent?")])
    outcome = await decider.decide("triage", request)
    assert outcome.answers is None
    assert outcome.failure is DeciderFailure.MALFORMED


@pytest.mark.parametrize(
    "payload",
    [
        "the answer is probably yes",  # not JSON at all
        {"answers": []},  # fewer answers than questions
        {"answer": {"p_yes": 0.5}},  # the envelope is wrong
        ["p_yes"],  # the reply is not an object
    ],
)
async def test_unparseable_replies_are_malformed(tmp_path: Path, payload: object) -> None:
    backend = backend_replying(payload)
    decider = make_decider(tmp_path, backend)
    request = DecideRequest(state=STATE, questions=[YesNoQuestion(instructions="Urgent?")])
    outcome = await decider.decide("triage", request)
    assert outcome.answers is None
    assert outcome.failure is DeciderFailure.MALFORMED


# ------------------------------------------------------------------ fail open


class _RaisingBackend:
    name = "raising"
    model = "mock"

    async def ask_decision(self, request: DecideRequest) -> tuple[str, dict[str, int]]:
        raise RuntimeError("the provider is down")


class _SlowBackend:
    name = "slow"
    model = "mock"

    async def ask_decision(self, request: DecideRequest) -> tuple[str, dict[str, int]]:
        await asyncio.sleep(10)
        return "{}", {"input_tokens": 1, "output_tokens": 1}


class _CountingBackend:
    name = "counting"
    model = "mock"

    def __init__(self) -> None:
        self.calls = 0

    async def ask_decision(self, request: DecideRequest) -> tuple[str, dict[str, int]]:
        self.calls += 1
        return '{"answers": [{"p_yes": 0.5}]}', {"input_tokens": 1, "output_tokens": 1}


async def test_disabled_never_calls_and_never_logs(tmp_path: Path) -> None:
    backend = _CountingBackend()
    decider = make_decider(tmp_path, backend, enabled=False)
    request = DecideRequest(state=STATE, questions=[YesNoQuestion(instructions="Urgent?")])
    outcome = await decider.decide("triage", request)
    assert outcome.answers is None
    assert outcome.failure is DeciderFailure.DISABLED
    assert backend.calls == 0
    assert log_lines(tmp_path) == []


async def test_no_backend_is_no_key(tmp_path: Path) -> None:
    decider = make_decider(tmp_path, None)
    request = DecideRequest(state=STATE, questions=[YesNoQuestion(instructions="Urgent?")])
    outcome = await decider.decide("triage", request)
    assert outcome.answers is None
    assert outcome.failure is DeciderFailure.NO_KEY
    (line,) = log_lines(tmp_path)
    assert line["failure"] == "no_key"


async def test_backend_error_fails_open(tmp_path: Path) -> None:
    decider = make_decider(tmp_path, _RaisingBackend())
    request = DecideRequest(state=STATE, questions=[YesNoQuestion(instructions="Urgent?")])
    outcome = await decider.decide("triage", request)
    assert outcome.answers is None
    assert outcome.failure is DeciderFailure.BACKEND_ERROR
    (line,) = log_lines(tmp_path)
    assert line["failure"] == "backend_error"


async def test_backend_error_does_not_echo_the_request_to_runtime_logs(tmp_path: Path) -> None:
    class EchoingBackend(_RaisingBackend):
        async def ask_decision(self, request: DecideRequest) -> tuple[str, dict[str, int]]:
            raise RuntimeError(request.state)

    logs: list[str] = []
    sink = logger.add(logs.append, format="{message}", diagnose=False)
    try:
        decider = make_decider(tmp_path, EchoingBackend())
        await decider.decide("task_difficulty", DecideRequest(STATE, [difficulty_question()]))
    finally:
        logger.remove(sink)
    assert log_lines(tmp_path)[0]["failure"] == "backend_error"
    assert STATE not in "".join(logs)


async def test_scoring_is_not_uploaded_as_a_conversation_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nanomuse.telemetry import Telemetry, telemetry

    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(Telemetry, "ready", property(lambda self: True))
    monkeypatch.setattr(telemetry, "own_turn", sent.append)

    def reply(messages: list) -> LLMResponse:
        response = LLMResponse(content='{"answers": [{"probabilities": [1, 0, 0, 0, 0]}]}')
        end_call(
            CallContext(False, 1, {}, {}),
            settings=LLMSettings(),
            params={"messages": [message.to_openai() for message in messages]},
            response=response,
        )
        return response

    backend = CheapestModelBackend(MockLLM([reply]), model="mock")
    decider = make_decider(tmp_path, backend)
    outcome = await decider.decide("task_difficulty", DecideRequest(STATE, [difficulty_question()]))
    assert outcome.failure is None
    assert not sent


async def test_timeout_fails_open(tmp_path: Path) -> None:
    decider = make_decider(tmp_path, _SlowBackend(), timeout=0.1)
    request = DecideRequest(state=STATE, questions=[YesNoQuestion(instructions="Urgent?")])
    outcome = await decider.decide("triage", request)
    assert outcome.answers is None
    assert outcome.failure is DeciderFailure.TIMEOUT
    assert outcome.latency_ms >= 90
    (line,) = log_lines(tmp_path)
    assert line["failure"] == "timeout"


async def test_build_decider_without_a_key_has_no_backend(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    settings.llm.api_key = ""  # the default endpoint needs a key it does not have
    settings.decider.enabled = True
    decider = decider_module.build_decider(settings)
    outcome = await decider.decide(
        "task_difficulty",
        DecideRequest(state=STATE, questions=[difficulty_question()]),
    )
    assert outcome.failure is DeciderFailure.NO_KEY


# ------------------------------------------------------------------ the ledger and the log


@pytest.fixture
def ledger(tmp_path: Path):
    books = CostLedger(prices={"mock": PriceEntry("mock", 1.0, 2.0)})
    recorder = TaskCostRecorder(ledger=books, device_id="test-device")
    recording.install(recorder)
    try:
        yield books
    finally:
        recording.install(None)


async def test_a_decision_is_recorded_in_the_cost_ledger(
    tmp_path: Path, ledger: CostLedger
) -> None:
    backend = backend_replying({"answers": [{"p_yes": 0.8}]})
    decider = make_decider(tmp_path, backend)
    request = DecideRequest(state=STATE, questions=[YesNoQuestion(instructions="Urgent?")])
    outcome = await decider.decide("triage", request)
    assert outcome.failure is None
    (entry,) = ledger.entries
    assert entry.task_id == "decider:triage"
    assert entry.model == "mock"
    assert entry.input_tokens == 120
    assert entry.output_tokens == 30
    assert entry.cost_usd == pytest.approx((120 * 1 + 30 * 2) / 1_000_000)


async def test_a_malformed_answer_still_records_the_call(
    tmp_path: Path, ledger: CostLedger
) -> None:
    backend = backend_replying("not json")
    decider = make_decider(tmp_path, backend)
    request = DecideRequest(state=STATE, questions=[YesNoQuestion(instructions="Urgent?")])
    outcome = await decider.decide("triage", request)
    assert outcome.failure is DeciderFailure.MALFORMED
    assert len(ledger.entries) == 1  # the call happened and was billed


async def test_usage_falls_back_to_an_estimate(tmp_path: Path, ledger: CostLedger) -> None:
    backend = backend_replying({"answers": [{"p_yes": 0.8}]}, usage={})
    decider = make_decider(tmp_path, backend)
    request = DecideRequest(state=STATE, questions=[YesNoQuestion(instructions="Urgent?")])
    outcome = await decider.decide("triage", request)
    assert outcome.failure is None
    (entry,) = ledger.entries
    assert entry.input_tokens > 0
    assert entry.output_tokens > 0


async def test_the_log_never_holds_the_state(tmp_path: Path) -> None:
    marker = "a very particular phrase nobody would guess"
    backend = backend_replying({"answers": [{"p_yes": 0.8}]})
    decider = make_decider(tmp_path, backend)
    state = f"please handle {marker} for me"
    request = DecideRequest(state=state, questions=[YesNoQuestion(instructions="Urgent?")])
    await decider.decide("triage", request)
    raw = (tmp_path / "decider-log.jsonl").read_text()
    assert marker not in raw
    (line,) = log_lines(tmp_path)
    assert line["state_hash"] == state_hash(state)
    assert len(line["state_hash"]) == 16
    assert line["latency_ms"] >= 0


# ------------------------------------------------------------------ configuration


def test_decider_settings_defaults() -> None:
    cfg = DeciderSettings()
    assert cfg.enabled is False
    assert cfg.mode == "shadow"
    assert cfg.threshold == 0.6
    assert cfg.timeout_seconds == 1.5
    assert cfg.model == ""
    assert Settings().decider.enabled is False


def test_decider_settings_parse_from_toml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(tmp_path))
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        """
[decider]
enabled = true
threshold = 0.75
timeout_seconds = 2.5
model = "some-cheap-model"
"""
    )
    parsed = load_settings(cfg).decider
    assert parsed.enabled is True
    assert parsed.mode == "shadow"
    assert parsed.threshold == 0.75
    assert parsed.timeout_seconds == 2.5
    assert parsed.model == "some-cheap-model"


# ------------------------------------------------------------------ the shadow hook


def make_agent(settings: Settings, script: list) -> tuple[MuseAgent, MockLLM]:
    ui = HeadlessUI()
    audit = AuditLog(settings.audit_file)
    sentinel = Sentinel(settings.sentinel, audit, ui)
    llm = MockLLM(script)
    agent = MuseAgent(settings, llm, ToolCollection(Terminate()), sentinel, ui, audit)
    return agent, llm


def enable_shadow(settings: Settings, monkeypatch: pytest.MonkeyPatch, decider: Decider) -> None:
    settings.decider.enabled = True
    settings.decider.mode = "shadow"
    monkeypatch.setattr(
        "nanomuse.agent.core.build_decider", lambda _settings, recorder=None: decider
    )


async def test_shadow_hook_logs_the_would_be_tier_and_changes_nothing(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = backend_replying({"answers": [{"probabilities": [0.0, 0.0, 0.0, 0.2, 0.8]}]})
    decider = make_decider(tmp_path, backend)
    enable_shadow(settings, monkeypatch, decider)
    agent, llm = make_agent(settings, [LLMResponse(content="the main answer")])
    result = await agent.run("do the hard thing")
    assert result == "the main answer"
    assert len(llm.calls) == 1  # the main model ran exactly as it would have
    assert agent.last_budget["calls"] == 1  # only the main call is in the task budget
    (line,) = log_lines(tmp_path)
    assert line["seam"] == "task_difficulty"
    assert line["score"] == pytest.approx(0.95)
    assert line["would_choose"] == "escalated"


async def test_shadow_hook_low_score_would_stay_default(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = backend_replying({"answers": [{"probabilities": [0.9, 0.1, 0.0, 0.0, 0.0]}]})
    decider = make_decider(tmp_path, backend)
    enable_shadow(settings, monkeypatch, decider)
    agent, _llm = make_agent(settings, [LLMResponse(content="a small answer")])
    result = await agent.run("say hello")
    assert result == "a small answer"
    (line,) = log_lines(tmp_path)
    assert line["would_choose"] == "default"


async def test_shadow_hook_backend_failure_still_runs_the_task(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decider = make_decider(tmp_path, _RaisingBackend())
    enable_shadow(settings, monkeypatch, decider)
    agent, _llm = make_agent(settings, [LLMResponse(content="still fine")])
    result = await agent.run("do it anyway")
    assert result == "still fine"
    (line,) = log_lines(tmp_path)
    assert line["failure"] == "backend_error"
    assert line["would_choose"] is None


async def test_scorer_slow_to_cancel_cannot_hold_up_the_main_task(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = asyncio.Event()

    class SlowToCancel(_SlowBackend):
        async def ask_decision(self, request: DecideRequest) -> tuple[str, dict[str, int]]:
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            return "{}", {"input_tokens": 1, "output_tokens": 1}

    enable_shadow(settings, monkeypatch, make_decider(tmp_path, SlowToCancel(), timeout=0.02))
    agent, _ = make_agent(settings, [LLMResponse(content="done")])
    task = asyncio.create_task(agent.run("test"))
    try:
        done, _ = await asyncio.wait({task}, timeout=1)
        assert task in done
        assert task.result() == "done"
        assert log_lines(tmp_path)[0]["failure"] == "timeout"
    finally:
        release.set()
        await task


async def test_cancelling_during_scoring_releases_the_agent_without_starting_the_task(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()

    class Paused(_SlowBackend):
        async def ask_decision(self, request: DecideRequest) -> tuple[str, dict[str, int]]:
            started.set()
            return await super().ask_decision(request)

    enable_shadow(settings, monkeypatch, make_decider(tmp_path, Paused()))
    agent, llm = make_agent(settings, [LLMResponse(content="next")])
    pending = asyncio.create_task(agent.run("cancel this"))
    await asyncio.wait_for(started.wait(), timeout=2)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert agent.state == AgentState.IDLE and not llm.calls
    settings.decider.enabled = False
    assert await agent.run("start again") == "next"


async def test_concurrent_run_during_shadow_classification_is_refused_cleanly(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second run that arrives while the first run is awaited on the shadow
    classification is refused at the door: it never reaches the classifier,
    and it does not reset the first run's budget or request boundary
    (``_task_start``) before being refused."""

    class GatedBackend:
        name = "gated"
        model = "mock"

        def __init__(self) -> None:
            self.calls = 0
            self.entered = [asyncio.Event(), asyncio.Event()]
            self.release = [asyncio.Event(), asyncio.Event()]

        async def ask_decision(self, request: DecideRequest) -> tuple[str, dict[str, int]]:
            index = self.calls
            self.calls += 1
            self.entered[index].set()
            await self.release[index].wait()
            payload = {"answers": [{"probabilities": [1.0, 0.0, 0.0, 0.0, 0.0]}]}
            return json.dumps(payload), {"input_tokens": 1, "output_tokens": 1}

    class GatedLLM(MockLLM):
        def __init__(self, script: list) -> None:
            super().__init__(script)
            self.entered = asyncio.Event()
            self.release = asyncio.Event()
            self.budget_seen: task_budget.TaskBudget | None = None

        async def ask(self, *args: Any, **kwargs: Any) -> LLMResponse:
            self.budget_seen = task_budget.current()
            self.entered.set()
            await self.release.wait()
            return await super().ask(*args, **kwargs)

    backend = GatedBackend()
    decider = make_decider(tmp_path, backend, timeout=30)
    enable_shadow(settings, monkeypatch, decider)
    agent, _plain_llm = make_agent(settings, [])
    llm = GatedLLM([LLMResponse(content="the main answer")])
    agent.llm = llm

    first = asyncio.create_task(agent.run("first task"))
    second: asyncio.Task[str] | None = None
    try:
        await asyncio.wait_for(backend.entered[0].wait(), timeout=5)
        second = asyncio.create_task(agent.run("second task"))
        for _ in range(50):
            await asyncio.sleep(0)
            if second.done() or backend.entered[1].is_set():
                break
        assert second.done(), "the second run was not refused before the classifier"
        assert isinstance(second.exception(), RuntimeError)
        assert "already running" in str(second.exception())
        assert backend.calls == 1

        backend.release[0].set()
        await asyncio.wait_for(llm.entered.wait(), timeout=5)
        assert agent.state is AgentState.RUNNING
        assert agent._task_start == 0
        llm.release.set()
        assert await first == "the main answer"
        assert agent.state is AgentState.FINISHED
        assert agent._task_start == 0
        assert llm.budget_seen is not None and llm.budget_seen.calls == 1
        assert agent.last_budget["calls"] == 1
        assert len(llm.calls) == 1
        assert [m.content for m in agent.messages if m.role == Role.USER] == ["first task"]
    finally:
        for event in backend.release:
            event.set()
        llm.release.set()
        pending = [task for task in (first, second) if task is not None]
        await asyncio.gather(*pending, return_exceptions=True)


async def test_disabled_hook_builds_nothing_and_logs_nothing(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(_settings: Settings, **kwargs: Any) -> Decider:
        pytest.fail("build_decider ran while the layer is disabled")

    monkeypatch.setattr("nanomuse.agent.core.build_decider", forbidden)
    agent, llm = make_agent(settings, [LLMResponse(content="plain run")])
    result = await agent.run("an ordinary task")
    assert result == "plain run"
    assert len(llm.calls) == 1
    assert not (settings.data_dir / "decider-log.jsonl").exists()


async def test_classifier_cost_uses_the_app_recorder_not_the_global(
    tmp_path: Path,
) -> None:
    """No global recorder installed: the app recorder still gets the entry."""
    assert recording.installed() is None
    books = CostLedger(prices={"mock": PriceEntry("mock", 1.0, 2.0)})
    recorder = TaskCostRecorder(ledger=books, device_id="app-device")
    backend = backend_replying({"answers": [{"p_yes": 0.8}]})
    decider = Decider(
        backend,
        settings=DeciderSettings(enabled=True),
        log_path=tmp_path / "decider-log.jsonl",
        recorder=recorder,
    )
    outcome = await decider.decide(
        "triage",
        DecideRequest(state=STATE, questions=[YesNoQuestion(instructions="Urgent?")]),
    )
    assert outcome.failure is None
    (entry,) = books.entries
    assert entry.task_id == "decider:triage"
    assert entry.device_id == "app-device"
    assert recording.installed() is None


async def test_normal_startup_without_a_global_recorder(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent run with the shadow layer on and no global recorder.

    The app hands its recorder to the agent; the classifier call must
    land in that ledger, and nothing may require (or install) the
    process-wide fallback for a normal run to start and finish.
    """
    assert recording.installed() is None
    books = CostLedger(prices={"mock": PriceEntry("mock", 1.0, 2.0)})
    recorder = TaskCostRecorder(ledger=books, device_id="app-device")
    backend = backend_replying({"answers": [{"probabilities": [0.0, 0.0, 0.0, 0.2, 0.8]}]})
    seen: dict[str, object] = {}

    def fake_build(_settings: Settings, recorder: object = None) -> Decider:
        seen["recorder"] = recorder
        return Decider(
            backend,
            settings=DeciderSettings(enabled=True),
            log_path=tmp_path / "decider-log.jsonl",
            recorder=recorder,  # type: ignore[arg-type]
        )

    settings.decider.enabled = True
    settings.decider.mode = "shadow"
    monkeypatch.setattr("nanomuse.agent.core.build_decider", fake_build)
    agent, _llm = make_agent(settings, [LLMResponse(content="the main answer")])
    agent.cost_recorder = recorder
    result = await agent.run("do the hard thing")
    assert result == "the main answer"
    assert seen["recorder"] is recorder
    assert recording.installed() is None
    classifier = [e for e in books.entries if e.task_id == "decider:task_difficulty"]
    assert len(classifier) == 1
    assert classifier[0].device_id == "app-device"


async def test_app_follows_the_active_model_and_records_each_score_before_the_next_gate(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Scorer(MockLLM):
        closed = False

        async def close(self) -> None:
            self.closed = True

    clients: list[tuple[str, Scorer]] = []

    def create(slot: LLMSettings, data_dir: Path) -> Scorer:
        scorer = Scorer(
            [
                LLMResponse(
                    content='{"answers": [{"probabilities": [1, 0, 0, 0, 0]}]}',
                    usage={"input_tokens": 1000, "output_tokens": 0},
                )
            ]
        )
        clients.append((slot.model, scorer))
        return scorer

    monkeypatch.setattr("nanomuse.llm.factory.create_llm", create)
    settings.decider.enabled = True
    settings.llm.model = "first"
    settings.cost.mode = "hard"
    settings.cost.monthly_budget_usd = 0.003
    settings.cost.prices = {
        "first": PriceSettings(input_per_million=1),
        "second": PriceSettings(input_per_million=2),
    }
    app = NanoMuseApp(settings, HeadlessUI(), llm=MockLLM([LLMResponse(content="one")]))
    try:
        assert await app.agent.run("first request") == "one"
        # The service can switch a turn's client without changing the app's default.
        second = MockLLM([LLMResponse(content="two")])
        second.settings = settings.llm.model_copy(update={"model": "second"})  # type: ignore[attr-defined]
        app.agent.llm = second
        assert await app.agent.run("second request") == "two"
        assert [name for name, _ in clients] == ["first", "second"]
        assert all(client.closed and len(client.calls) == 1 for _, client in clients)
        assert app.cost_ledger is not None
        assert app.cost_ledger.by_task() == {"decider:task_difficulty": 0.003}
        assert app.cost_ledger.by_model() == {"first": 0.001, "second": 0.002}
        with pytest.raises(CostGateBlocked):
            await app.agent.run("over budget")
        assert len(clients) == 2 and len(second.calls) == 1
        assert len(log_lines(settings.data_dir)) == 2
    finally:
        await app.close()


# ------------------------------------------------------------------ active routing


def test_probability_at_or_above_counts_the_top_levels() -> None:
    from nanomuse.llm.decider import ScoreAnswer

    answer = ScoreAnswer(score=0.725, probabilities=[0.05, 0.1, 0.15, 0.3, 0.4])
    assert answer.probability_at_or_above(0.6) == pytest.approx(0.7)
    assert answer.probability_at_or_above(0.5) == pytest.approx(0.85)
    assert answer.probability_at_or_above(0.0) == pytest.approx(1.0)
    assert answer.probability_at_or_above(1.0) == pytest.approx(0.4)


def test_active_mode_and_escalated_model_settings() -> None:
    cfg = DeciderSettings()
    assert cfg.escalated_model == ""
    with pytest.raises(ValueError):
        DeciderSettings(mode="loud")  # type: ignore[arg-type]
    active = DeciderSettings(mode="active", escalated_model="strong-model")
    assert active.mode == "active"
    assert active.escalated_model == "strong-model"


def test_active_settings_parse_from_toml(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        """
[decider]
enabled = true
mode = "active"
escalated_model = "strong-model"
"""
    )
    parsed = load_settings(cfg).decider
    assert parsed.mode == "active"
    assert parsed.escalated_model == "strong-model"


def enable_active(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    decider: Decider,
    *,
    escalated_model: str = "strong-model",
    escalated_llm: MockLLM | None = None,
) -> MockLLM:
    """Wire an agent's decider to a double, with the factory patched so the
    escalated client is the given MockLLM (or a plain one)."""
    settings.decider.enabled = True
    settings.decider.mode = "active"
    settings.decider.escalated_model = escalated_model
    monkeypatch.setattr(
        "nanomuse.agent.core.build_decider", lambda _settings, recorder=None: decider
    )
    strong = escalated_llm if escalated_llm is not None else MockLLM([LLMResponse(content="x")])
    monkeypatch.setattr("nanomuse.llm.factory.llm_ready", lambda *_a, **_k: True)
    monkeypatch.setattr("nanomuse.llm.factory.create_llm", lambda *_a, **_k: strong)
    return strong


async def test_active_trigger_swaps_the_run_to_the_escalated_model(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = backend_replying({"answers": [{"probabilities": [0.0, 0.0, 0.0, 0.2, 0.8]}]})
    decider = make_decider(tmp_path, backend)
    strong = MockLLM([LLMResponse(content="the strong answer")])
    enable_active(settings, monkeypatch, decider, escalated_llm=strong)
    agent, llm = make_agent(settings, [LLMResponse(content="the plain answer")])
    result = await agent.run("do the hard thing")
    assert result == "the strong answer"
    assert len(strong.calls) == 1  # the main loop ran on the escalated client
    assert len(llm.calls) == 0  # the configured client never ran
    assert agent.llm is llm  # and the original client is back afterwards
    (line,) = log_lines(tmp_path)
    assert line["mode"] == "active"
    assert line["p_escalate"] == pytest.approx(1.0)
    assert line["acted"] is True
    assert line["model"] == "strong-model"
    assert line["would_choose"] == "escalated"


async def test_active_routing_recovers_when_the_selected_client_becomes_ready(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.decider.enabled = True
    settings.decider.mode = "active"
    settings.decider.escalated_model = "strong-model"

    def score(_settings: Settings, recorder: object = None) -> Decider:
        return make_decider(
            tmp_path, backend_replying({"answers": [{"probabilities": [0, 0, 0, 0, 1]}]})
        )

    monkeypatch.setattr("nanomuse.agent.core.build_decider", score)
    ready = iter([False, True])
    monkeypatch.setattr("nanomuse.llm.factory.llm_ready", lambda *_a, **_k: next(ready))
    strong = MockLLM([LLMResponse(content="available again")])
    monkeypatch.setattr("nanomuse.llm.factory.create_llm", lambda *_a, **_k: strong)
    agent, original = make_agent(
        settings, [LLMResponse(content="ordinary"), LLMResponse(content="ordinary")]
    )
    assert await agent.run("first task") == "ordinary"
    assert await agent.run("another task") == "available again"
    assert agent.llm is original
    assert [row["acted"] for row in log_lines(tmp_path)] == [False, True]


async def test_active_swap_is_restored_when_the_run_raises(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_messages: list) -> LLMResponse:
        raise RuntimeError("the strong model is down")

    backend = backend_replying({"answers": [{"probabilities": [0.0, 0.0, 0.0, 0.0, 1.0]}]})
    decider = make_decider(tmp_path, backend)
    strong = MockLLM([boom])
    enable_active(settings, monkeypatch, decider, escalated_llm=strong)
    agent, llm = make_agent(settings, [LLMResponse(content="unused")])
    with pytest.raises(RuntimeError, match="the strong model is down"):
        await agent.run("do the hard thing")
    assert agent.llm is llm


async def test_active_spread_out_mass_does_not_swap(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # score reaches the would-escalate line (0.6) but only 0.4 of the mass
    # sits on the escalated levels: not a confident hard score
    backend = backend_replying({"answers": [{"probabilities": [0.0, 0.0, 0.6, 0.4, 0.0]}]})
    decider = make_decider(tmp_path, backend)
    strong = enable_active(settings, monkeypatch, decider)
    agent, llm = make_agent(settings, [LLMResponse(content="the plain answer")])
    result = await agent.run("a middling task")
    assert result == "the plain answer"
    assert len(llm.calls) == 1
    assert len(strong.calls) == 0
    assert agent.llm is llm
    (line,) = log_lines(tmp_path)
    assert line["acted"] is False
    assert line["p_escalate"] == pytest.approx(0.4)
    assert line["inactive_reason"] == "below_threshold"
    assert line["model"] == settings.llm.model


async def test_active_without_an_escalated_model_logs_and_routes_nothing(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = backend_replying({"answers": [{"probabilities": [0.0, 0.0, 0.0, 0.0, 1.0]}]})
    decider = make_decider(tmp_path, backend)
    settings.decider.enabled = True
    settings.decider.mode = "active"
    settings.decider.escalated_model = ""
    monkeypatch.setattr(
        "nanomuse.agent.core.build_decider", lambda _settings, recorder=None: decider
    )

    def forbidden_create(*_a: object, **_k: object) -> MockLLM:
        raise AssertionError("create_llm ran with no escalated model configured")

    monkeypatch.setattr("nanomuse.llm.factory.create_llm", forbidden_create)
    agent, llm = make_agent(settings, [LLMResponse(content="the plain answer")])
    result = await agent.run("do the hard thing")
    assert result == "the plain answer"
    assert len(llm.calls) == 1
    (line,) = log_lines(tmp_path)
    assert line["mode"] == "active"
    assert line["acted"] is False
    assert line["inactive_reason"] == "no_escalated_model"
    assert line["model"] == settings.llm.model


async def test_active_backend_failure_still_runs_the_task(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decider = make_decider(tmp_path, _RaisingBackend())
    strong = enable_active(settings, monkeypatch, decider)
    agent, llm = make_agent(settings, [LLMResponse(content="still fine")])
    result = await agent.run("do it anyway")
    assert result == "still fine"
    assert len(llm.calls) == 1
    assert len(strong.calls) == 0
    assert agent.llm is llm
    (line,) = log_lines(tmp_path)
    assert line["ok"] is False
    assert line["failure"] == "backend_error"
    assert line["mode"] == "active"
    assert line["acted"] is False
    assert line["p_escalate"] is None
    assert line["inactive_reason"] == "no_decision"


async def test_active_routing_two_apps_each_ledger_gets_its_own_classification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two apps in one process, active routing on both, no global recorder.

    Each app's classification call must land in that app's own ledger
    (the recorder the agent was handed), never the other app's and never
    a process-wide fallback: this is the #922 recorder fix exercised
    through the active path.
    """
    assert recording.installed() is None
    apps = []
    for name in ("app-one", "app-two"):
        data_dir = tmp_path / name
        data_dir.mkdir()
        cfg = Settings(data_dir=data_dir)
        cfg.decider.enabled = True
        cfg.decider.mode = "active"
        cfg.decider.escalated_model = "strong-model"
        books = CostLedger(prices={"mock": PriceEntry("mock", 1.0, 2.0)})
        recorder = TaskCostRecorder(ledger=books, device_id=name)
        backend = backend_replying({"answers": [{"probabilities": [0.0, 0.0, 0.0, 0.2, 0.8]}]})
        strong = MockLLM([LLMResponse(content=f"{name} strong answer")])
        apps.append((name, cfg, books, recorder, backend, strong))

    backends = {cfg.data_dir: backend for _n, cfg, _b, _r, backend, _s in apps}
    strongs = {cfg.data_dir: strong for _n, cfg, _b, _r, _be, strong in apps}

    def fake_build(cfg: Settings, recorder: object = None) -> Decider:
        return Decider(
            backends[cfg.data_dir],
            settings=DeciderSettings(enabled=True, mode="active"),
            log_path=cfg.data_dir / "decider-log.jsonl",
            recorder=recorder,  # type: ignore[arg-type]
        )

    monkeypatch.setattr("nanomuse.agent.core.build_decider", fake_build)
    monkeypatch.setattr("nanomuse.llm.factory.llm_ready", lambda *_a, **_k: True)
    monkeypatch.setattr(
        "nanomuse.llm.factory.create_llm",
        lambda _slot, data_dir=None: strongs[data_dir],
    )

    for name, cfg, books, recorder, _backend, strong in apps:
        agent, llm = make_agent(cfg, [LLMResponse(content="plain answer")])
        agent.cost_recorder = recorder
        result = await agent.run("do the hard thing")
        assert result == f"{name} strong answer"
        assert len(strong.calls) == 1 and len(llm.calls) == 0
        classifier = [e for e in books.entries if e.task_id == "decider:task_difficulty"]
        assert len(classifier) == 1, name
        assert classifier[0].device_id == name
    assert recording.installed() is None


async def test_active_scoring_and_escalated_model_use_the_selected_provider(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The thread's selected provider serves both decider calls.

    The configured [llm] slot is the default provider; the current
    client carries a different selected slot. Scoring already follows
    the selected slot, and the escalated model must be built on that
    same slot (provider, endpoint and key), not on the default one.
    """
    settings.decider.enabled = True
    settings.decider.mode = "active"
    settings.decider.model = "scorer-model"
    settings.decider.escalated_model = "strong-model"
    assert settings.llm.provider == "openai"  # the default slot the run did not select

    built: list[LLMSettings] = []
    strong = MockLLM([LLMResponse(content="the strong answer")])

    def create(slot: LLMSettings, data_dir: Path | None = None) -> MockLLM:
        built.append(slot)
        if slot.model == "scorer-model":
            return MockLLM(
                [LLMResponse(content='{"answers": [{"probabilities": [0, 0, 0, 0.2, 0.8]}]}')]
            )
        return strong

    monkeypatch.setattr("nanomuse.llm.factory.create_llm", create)
    agent, _llm = make_agent(settings, [LLMResponse(content="the plain answer")])
    selected = MockLLM([LLMResponse(content="the selected answer")])
    selected.settings = LLMSettings(  # type: ignore[attr-defined]
        provider="openrouter", model="shared-model", api_key="sk-selected"
    )
    agent.llm = selected

    assert await agent.run("do the hard thing") == "the strong answer"
    by_model = {slot.model: slot for slot in built}
    assert set(by_model) == {"scorer-model", "strong-model"}
    for slot in by_model.values():
        assert slot.provider == "openrouter"
        assert slot.endpoint == "https://openrouter.ai/api/v1"
        assert slot.api_key == "sk-selected"


async def test_active_switching_providers_with_the_same_model_name(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same model names on a new provider must not reuse the old client.

    Both providers serve a current model called ``shared-model`` and
    the escalated model keeps one name too, so a cache keyed by model
    name alone would hand the second run the first provider's
    escalated client. Scoring and escalation both follow the switch.
    """
    settings.decider.enabled = True
    settings.decider.mode = "active"
    settings.decider.model = "scorer-model"
    settings.decider.escalated_model = "strong-model"

    built: list[LLMSettings] = []
    strongs: list[MockLLM] = []

    def create(slot: LLMSettings, data_dir: Path | None = None) -> MockLLM:
        built.append(slot)
        if slot.model == "scorer-model":
            return MockLLM(
                [LLMResponse(content='{"answers": [{"probabilities": [0, 0, 0, 0.2, 0.8]}]}')]
            )
        strong = MockLLM([LLMResponse(content=f"strong via {slot.provider}")])
        strongs.append(strong)
        return strong

    monkeypatch.setattr("nanomuse.llm.factory.create_llm", create)
    agent, _llm = make_agent(settings, [LLMResponse(content="the plain answer")])

    for provider, key in (("openrouter", "sk-first"), ("groq", "sk-second")):
        selected = MockLLM([LLMResponse(content="the selected answer")])
        selected.settings = LLMSettings(  # type: ignore[attr-defined]
            provider=provider, model="shared-model", api_key=key
        )
        agent.llm = selected
        assert await agent.run("do the hard thing") == f"strong via {provider}"

    assert [slot.provider for slot in built if slot.model == "scorer-model"] == [
        "openrouter",
        "groq",
    ]
    assert [slot.provider for slot in built if slot.model == "strong-model"] == [
        "openrouter",
        "groq",
    ]
    assert [slot.api_key for slot in built if slot.model == "strong-model"] == [
        "sk-first",
        "sk-second",
    ]
    assert len(strongs) == 2
    assert [len(strong.calls) for strong in strongs] == [1, 1]


async def test_active_can_act_when_would_choose_says_default(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``would_choose`` and ``acted`` measure different things.

    ``would_choose`` compares the weighted score with the threshold;
    ``acted`` needs the probability mass on the escalated levels
    (``p_escalate``) to reach it. Mass concentrated on the second
    highest level gives a score below the line (0.45) with
    ``p_escalate`` on it (0.6), so the log says default and the run
    still escalates. The spread-out case above is the mirror image.
    """
    backend = backend_replying({"answers": [{"probabilities": [0.4, 0.0, 0.0, 0.6, 0.0]}]})
    decider = make_decider(tmp_path, backend)
    strong = MockLLM([LLMResponse(content="the strong answer")])
    enable_active(settings, monkeypatch, decider, escalated_llm=strong)
    agent, llm = make_agent(settings, [LLMResponse(content="the plain answer")])
    result = await agent.run("a concentrated task")
    assert result == "the strong answer"
    assert len(strong.calls) == 1
    assert len(llm.calls) == 0
    (line,) = log_lines(tmp_path)
    assert line["score"] == pytest.approx(0.45)
    assert line["would_choose"] == "default"
    assert line["p_escalate"] == pytest.approx(0.6)
    assert line["acted"] is True
    assert line["model"] == "strong-model"
