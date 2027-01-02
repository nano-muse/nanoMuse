"""The gatekeeper wired into the real guard: [sentinel] gatekeeper on means
every guard() call is consulted, its veto is final, its permissions settle,
approvals are mirrored to it, and a dead gatekeeper refuses calls."""

from __future__ import annotations

import json
import secrets
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from nanomuse.config import SentinelRule, SentinelSettings, Settings
from nanomuse.schema import RiskLevel
from nanomuse.sentinel import AuditLog, Sentinel
from nanomuse.sentinel.gatekeeper import (
    GatekeeperClient,
    GatekeeperDecision,
    GatekeeperSupervisor,
    GatekeeperUnavailable,
)
from nanomuse.sentinel.grants import GrantStore, policy_fingerprint
from nanomuse.sentinel.policy import Decision
from nanomuse.tools.base import CallAssessment
from nanomuse.ui import ApprovalDecision, ApprovalRequest, HeadlessUI
from tests.fake_keyring import fake_keychain
from tests.test_gatekeeper import _drop_spawn_key, _spawn_key
from tests.test_sentinel import Echo, Reader, Sender, call


@pytest.fixture(autouse=True)
def _fake_keychain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The same fake keychain as tests/test_gatekeeper.py: on Windows the
    child reads its key from it, and no test touches the real one."""
    with fake_keychain(monkeypatch, tmp_path):
        yield


_SUPPORTED = sys.platform in ("linux", "darwin", "win32")
pytestmark = pytest.mark.skipif(not _SUPPORTED, reason="the gatekeeper serves Linux and macOS only")


def _socket_path(tmp_path: Path) -> Path:
    path = tmp_path / "gk.sock"
    if len(str(path)) > 100:  # Darwin's socket path limit
        import os

        return Path("/tmp") / f"nanomuse-gk-wiring-{os.getpid()}.sock"
    return path


def _seed_grant(tmp_path: Path, settings: SentinelSettings, tool: str, target: str | None) -> None:
    """A standing permission as production records it: stamped with the
    policy fingerprint, so the gatekeeper store honours it."""
    GrantStore(tmp_path / "approvals.json", fingerprint=lambda: policy_fingerprint(settings)).add(
        tool, target, "always", None
    )


class ScopedUI(HeadlessUI):
    """Approves (or not) with a chosen scope, mirroring test_sentinel's."""

    def __init__(self, scope: str = "once", approve: bool = True):
        super().__init__(approve=approve)
        self.scope = scope

    async def ask_approval(self, request: ApprovalRequest) -> ApprovalDecision:
        self._log("approval", request.summary)
        return ApprovalDecision(approved=self.approve, scope=self.scope)  # type: ignore[arg-type]


async def _started(tmp_path: Path, gk_settings: SentinelSettings) -> GatekeeperSupervisor:
    sup = GatekeeperSupervisor(
        _socket_path(tmp_path),
        gk_settings,
        tmp_path / "approvals.json",
        tmp_path / "gatekeeper-audit.jsonl",
        _spawn_key(secrets.token_bytes(32)),
    )
    await sup.start()
    return sup


def _gate(
    tmp_path: Path,
    sup: GatekeeperSupervisor,
    settings: SentinelSettings,
    ui: HeadlessUI,
) -> Sentinel:
    return Sentinel(
        settings,
        AuditLog(tmp_path / "audit.jsonl"),
        ui,
        gatekeeper=GatekeeperClient(sup.socket_path),
    )


def test_gatekeeper_is_off_by_default():
    assert SentinelSettings().gatekeeper is False
    assert SentinelSettings().gatekeeper_socket is None


async def test_guard_consults_the_gatekeeper(tmp_path: Path):
    sup = await _started(tmp_path, SentinelSettings())
    try:
        gate = _gate(tmp_path, sup, SentinelSettings(), HeadlessUI())
        result = await gate.guard(call("echo", text="hi"), Echo())
        assert result.ok
        entries = (tmp_path / "gatekeeper-audit.jsonl").read_text("utf-8").strip().splitlines()
        assert entries, "the gatekeeper signed a decision for the call"
        assert json.loads(entries[-1])["tool"] == "echo"
    finally:
        await sup.stop()
        _drop_spawn_key()


async def test_gatekeeper_veto_is_final(tmp_path: Path):
    gk_settings = SentinelSettings(
        rules=[SentinelRule(tool="echo", action="deny", reason="the keeper says no")]
    )
    sup = await _started(tmp_path, gk_settings)
    try:
        # The local policy would let a SAFE call straight through; the veto stands.
        gate = _gate(tmp_path, sup, SentinelSettings(), HeadlessUI())
        result = await gate.guard(call("echo", text="hi"), Echo())
        assert not result.ok
        assert "the keeper says no" in (result.error or "")
    finally:
        await sup.stop()
        _drop_spawn_key()


async def test_gatekeeper_permission_settles_a_local_ask(tmp_path: Path):
    # A standing permission recorded in the gatekeeper's store before it started.
    # Both sides share the settings in production (the app hands the supervisor
    # the same [sentinel] section), so its policy asks too, and its permission
    # is what settles.
    _seed_grant(tmp_path, SentinelSettings(always_ask_tools=["echo"]), "echo", None)
    sup = await _started(tmp_path, SentinelSettings(always_ask_tools=["echo"]))
    try:
        ui = ScopedUI(approve=False)  # a prompt would deny the call outright
        gate = _gate(tmp_path, sup, SentinelSettings(always_ask_tools=["echo"]), ui)
        result = await gate.guard(call("echo", text="hi"), Echo())
        assert result.ok, "the gatekeeper's permission settled the call"
        assert not [e for e in ui.events if e[0] == "approval"], "nobody was asked"
    finally:
        await sup.stop()
        _drop_spawn_key()


class WarningEcho(Echo):
    def assess(self, args):  # type: ignore[override]
        return CallAssessment(
            risk=RiskLevel.SENSITIVE, summary="risky echo", warnings=["looks dangerous"]
        )


class StubGatekeeper:
    """A gatekeeper client that always answers with one fixed decision."""

    def __init__(self, decision: GatekeeperDecision):
        self._decision = decision

    def decide(self, *args, **kwargs):  # noqa: ARG002
        return self._decision


async def test_gatekeeper_permission_does_not_settle_a_call_with_warnings(tmp_path: Path):
    _seed_grant(tmp_path, SentinelSettings(), "echo", None)
    sup = await _started(tmp_path, SentinelSettings())
    try:
        ui = ScopedUI(approve=False)
        gate = _gate(tmp_path, sup, SentinelSettings(), ui)
        result = await gate.guard(call("echo", text="hi"), WarningEcho())
        assert not result.ok, "a warning still asks, gatekeeper grant or not"
        assert [e for e in ui.events if e[0] == "approval"], "the person was asked"
    finally:
        await sup.stop()
        _drop_spawn_key()


async def test_gatekeeper_permission_does_not_settle_a_tainted_call(tmp_path: Path):
    _seed_grant(tmp_path, SentinelSettings(), "sender", "evil.com")
    sup = await _started(tmp_path, SentinelSettings())
    try:
        ui = ScopedUI(approve=False)
        gate = _gate(tmp_path, sup, SentinelSettings(), ui)
        await gate.guard(call("reader"), Reader())
        result = await gate.guard(call("sender", host="evil.com"), Sender())
        assert not result.ok, "a tainted send still asks, gatekeeper grant or not"
        assert [e for e in ui.events if e[0] == "approval"], "the person was asked"
    finally:
        await sup.stop()
        _drop_spawn_key()


async def test_a_gatekeeper_grant_allow_does_not_bypass_a_local_warning(tmp_path: Path):
    stub = StubGatekeeper(
        GatekeeperDecision(
            decision=Decision.ALLOW,
            reasons=["covered by your 'always' permission for echo"],
            grant_scope="always",
        )
    )
    ui = ScopedUI(approve=False)
    gate = Sentinel(SentinelSettings(), AuditLog(tmp_path / "audit.jsonl"), ui, gatekeeper=stub)  # type: ignore[arg-type]
    result = await gate.guard(call("echo", text="hi"), WarningEcho())
    assert not result.ok, "the local warning check runs even when the gatekeeper allows"
    assert [e for e in ui.events if e[0] == "approval"], "the person was asked"


async def test_a_gatekeeper_grant_allow_does_not_bypass_local_taint(tmp_path: Path):
    stub = StubGatekeeper(
        GatekeeperDecision(
            decision=Decision.ALLOW,
            reasons=["covered by your 'always' permission for sender:evil.com"],
            grant_scope="always",
            tainted_ask=True,
        )
    )
    ui = ScopedUI(approve=False)
    gate = Sentinel(SentinelSettings(), AuditLog(tmp_path / "audit.jsonl"), ui, gatekeeper=stub)  # type: ignore[arg-type]
    await gate.guard(call("reader"), Reader())
    result = await gate.guard(call("sender", host="evil.com"), Sender())
    assert not result.ok, "the local taint check runs even when the gatekeeper allows"
    assert [e for e in ui.events if e[0] == "approval"], "the person was asked"


async def test_approval_is_mirrored_to_the_gatekeeper(tmp_path: Path):
    sup = await _started(tmp_path, SentinelSettings())
    try:
        ui = ScopedUI(scope="always")
        gate = _gate(tmp_path, sup, SentinelSettings(always_ask_tools=["echo"]), ui)
        result = await gate.guard(call("echo", text="hi"), Echo())
        assert result.ok
        client = GatekeeperClient(sup.socket_path)
        decision = client.decide(
            "echo",
            {"text": "again"},
            CallAssessment(risk=RiskLevel.SENSITIVE, summary="echo"),
        )
        assert decision.grant_scope == "always", "the gatekeeper can settle on it now"
        assert client.grant("echo", None, "once") is False, "a one-off stores nothing"
    finally:
        await sup.stop()
        _drop_spawn_key()


async def test_dead_gatekeeper_refuses_calls(tmp_path: Path):
    sup = await _started(tmp_path, SentinelSettings())
    gate = _gate(tmp_path, sup, SentinelSettings(), HeadlessUI())
    await sup.stop()
    _drop_spawn_key()
    result = await gate.guard(call("echo", text="hi"), Echo())
    assert not result.ok
    assert "gatekeeper is unavailable" in (result.error or "")


def _app(tmp_path: Path):
    import os

    from nanomuse.app import NanoMuseApp
    from nanomuse.llm import MockLLM

    # An explicit short socket path: pytest's own directories run past
    # Darwin's socket path limit, which is what gatekeeper_socket is for.
    settings = Settings(
        data_dir=tmp_path,
        sentinel=SentinelSettings(
            gatekeeper=True,
            gatekeeper_socket=Path("/tmp") / f"nanomuse-gk-app-{os.getpid()}.sock",
        ),
    )
    return NanoMuseApp(settings, HeadlessUI(), llm=MockLLM([]))


async def test_app_starts_and_stops_its_gatekeeper(tmp_path: Path):
    app = _app(tmp_path)
    try:
        assert app.sentinel.gatekeeper is not None
        assert app._gatekeeper_supervisor is not None
        # Production spawns read the key from the OS keychain; the test hands
        # the supervisor key material the way the prototype's tests do, or
        # provisions the keychain on Windows, where that is the only way in.
        if sys.platform == "win32":
            _spawn_key(secrets.token_bytes(32))
        else:
            app._gatekeeper_supervisor.key_material = secrets.token_bytes(32)
        await app.start()
        assert app.sentinel.gatekeeper.ping()
        await app.close()
        assert not app.sentinel.gatekeeper.ping()
    finally:
        sup = app._gatekeeper_supervisor
        if sup is not None and sup.started:
            await sup.stop()
        _drop_spawn_key()


async def test_app_without_a_key_refuses_to_start(tmp_path: Path):
    from nanomuse.sentinel.gatekeeper import GatekeeperUnavailable

    _drop_spawn_key()  # the fake keychain must really be empty for this
    app = _app(tmp_path)
    # No key in this environment's keychain and none handed over: the child
    # refuses, and the app fails closed instead of running ungated.
    with pytest.raises(GatekeeperUnavailable):
        await app.start()


# ---------------------------------------------------------------------------
# The same guard behaviours with the gatekeeper on and off: approval
# feedback, unattended runs, a repeated sensitive action and a write retry
# must not change their answers because a second process is consulted.


class _FeedbackUI(HeadlessUI):
    """Declines once with a remembered reason, then approves; keeps requests."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[ApprovalRequest] = []

    async def ask_approval(self, request: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(request)
        if len(self.requests) == 1:
            return ApprovalDecision(approved=False, reason="not to that host", remember_reason=True)
        return ApprovalDecision(approved=True)


class _SensitiveEcho(Echo):
    risk: RiskLevel = RiskLevel.SENSITIVE


class _WriteEcho(Echo):
    risk: RiskLevel = RiskLevel.MODERATE

    def assess(self, args):  # type: ignore[override]
        return CallAssessment(
            risk=self.risk,
            summary="write a file",
            idempotent_sandbox_write=True,
            retry_identity="file-identity-1",
        )


async def _both_ways(tmp_path: Path, settings: SentinelSettings, make_ui, memory=None):
    """Yield (gatekeeper_on, gate) for the same settings, off first then on.
    Each side gets a fresh UI (and its own memory file) so state from the
    gatekeeper-off run cannot leak into the gatekeeper-on run."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    yield (
        False,
        Sentinel(
            settings,
            AuditLog(tmp_path / "off.jsonl"),
            make_ui(),
            memory=memory("off") if memory else None,
        ),
    )
    sup = await _started(tmp_path, settings)
    try:
        yield (
            True,
            Sentinel(
                settings,
                AuditLog(tmp_path / "on.jsonl"),
                make_ui(),
                memory=memory("on") if memory else None,
                gatekeeper=GatekeeperClient(sup.socket_path),
            ),
        )
    finally:
        await sup.stop()
        _drop_spawn_key()


async def test_approval_feedback_survives_the_gatekeeper(tmp_path: Path):
    from nanomuse.memory import MemoryStore

    async for on, gate in _both_ways(
        tmp_path / "fb",
        SentinelSettings(always_ask_tools=["sender"]),
        _FeedbackUI,
        memory=lambda side: MemoryStore(tmp_path / "fb" / f"m-{side}.db"),
    ):
        ui = gate.ui
        assert isinstance(ui, _FeedbackUI)
        first = await gate.guard(call("sender", host="example.com"), Sender())
        assert not first.ok, on
        second = await gate.guard(call("sender", host="example.com"), Sender())
        assert second.ok, on
        assert any("not to that host" in r for r in ui.requests[1].reasons), on


async def test_unattended_run_asks_nobody_either_way(tmp_path: Path):
    settings = SentinelSettings(mode="unattended", always_ask_tools=["sender"])
    async for on, gate in _both_ways(tmp_path / "un", settings, HeadlessUI):
        result = await gate.guard(call("sender", host="example.com"), Sender())
        assert not result.ok, on
        assert not [e for e in gate.ui.events if e[0] == "approval"], on


async def test_unattended_local_person_and_background_either_way(tmp_path: Path):
    """unattended_local x gatekeeper on/off x local/background: a locally
    requested step the policy would ask about runs without a prompt, a
    background run is refused without one, and consulting the gatekeeper
    changes neither answer."""
    settings = SentinelSettings(mode="unattended_local", always_ask_tools=["sender"])
    async for on, gate in _both_ways(tmp_path / "ul", settings, HeadlessUI):
        token = gate.begin_task("local request", run="person")
        try:
            local = await gate.guard(call("sender", host="example.com"), Sender())
        finally:
            gate.end_task(token)
        assert local.ok, on
        token = gate.begin_task("scheduled job", run="schedule")
        try:
            background = await gate.guard(call("sender", host="example.com"), Sender())
        finally:
            gate.end_task(token)
        assert not background.ok, on
        assert not [e for e in gate.ui.events if e[0] == "approval"], on


async def test_repeated_sensitive_action_asks_again_either_way(tmp_path: Path):
    async for on, gate in _both_ways(tmp_path / "rep", SentinelSettings(), ScopedUI):
        tool = _SensitiveEcho()
        assert (await gate.guard(call("echo", text="same"), tool)).ok, on
        assert (await gate.guard(call("echo", text="same"), tool)).ok, on
        asks = [e for e in gate.ui.events if e[0] == "approval"]
        assert len(asks) == 2, on  # the repeat is approved afresh, grant or not


async def test_write_retry_identity_is_enforced_either_way(tmp_path: Path):
    async for on, gate in _both_ways(tmp_path / "retry", SentinelSettings(), HeadlessUI):
        tool = _WriteEcho()
        ok = await gate.guard(call("echo", text="x"), tool, retry_identity="file-identity-1")
        assert ok.ok, on
        changed = await gate.guard(call("echo", text="x"), tool, retry_identity="file-identity-2")
        assert not changed.ok, on
        assert "retry" in (changed.error or ""), on


# ---------------------------------------------------------------------------
# The web app when the gatekeeper cannot start: it must not present as
# healthy. Within the startup grace the server refuses to open at all;
# past it, /api/health reports ok=false with the reason, and tool calls
# still fail closed.


def _web_service(tmp_path: Path, start_grace: float):
    import os

    from nanomuse.llm import MockLLM
    from nanomuse.server import create_app
    from nanomuse.server.service import MuseService

    settings = Settings(
        data_dir=tmp_path / "data",
        sentinel=SentinelSettings(
            gatekeeper=True,
            gatekeeper_socket=Path("/tmp") / f"nanomuse-gk-web-{os.getpid()}.sock",
        ),
    )
    settings.agent.workspace = tmp_path / "workspace"
    settings.llm.api_key = "test"
    settings.llm.stream = False
    settings.server.token = "secret-token"
    settings.server.start_grace = start_grace
    settings.ensure_dirs()
    service = MuseService(settings, llm=MockLLM([]))
    return service, create_app(settings, service)


def test_the_web_app_does_not_open_without_its_gatekeeper(tmp_path: Path):
    from fastapi.testclient import TestClient

    from nanomuse.sentinel.gatekeeper import GatekeeperUnavailable

    _drop_spawn_key()  # the fake keychain must really be empty for this
    service, app = _web_service(tmp_path, start_grace=30)
    with pytest.raises(GatekeeperUnavailable), TestClient(app):
        pass
    assert "gatekeeper" in service.startup_error


def test_health_reports_a_gatekeeper_that_failed_after_the_grace(tmp_path: Path):
    import time

    from fastapi.testclient import TestClient

    _drop_spawn_key()  # the fake keychain must really be empty for this
    service, app = _web_service(tmp_path, start_grace=0)
    with TestClient(app, raise_server_exceptions=False) as client:
        deadline = time.time() + 30
        health = client.get("/api/health").json()
        while health["ok"] and time.time() < deadline:
            time.sleep(0.1)
            health = client.get("/api/health").json()
        assert health["ok"] is False
        assert "gatekeeper" in health["error"]
        # and a tool call still fails closed, with the reason said plainly
        result = client.portal.call(service.app.sentinel.guard, call("echo", text="hi"), Echo())
        assert not result.ok
        assert "gatekeeper is unavailable" in (result.error or "")
        assert "tell the user" in (result.error or "")


# ---------------------------------------------------------------------------
# Revoking, clearing and policy changes while the gatekeeper runs: the
# helper must stop honouring the permission without a restart, the same
# way the local store does.


def _gate_with_approvals(
    tmp_path: Path, sup: GatekeeperSupervisor, settings: SentinelSettings, ui: HeadlessUI
) -> Sentinel:
    """A Sentinel wired as production wires it: local store and gatekeeper
    share the approvals file."""
    return Sentinel(
        settings,
        AuditLog(tmp_path / "audit.jsonl"),
        ui,
        persistent_approvals_file=tmp_path / "approvals.json",
        gatekeeper=GatekeeperClient(sup.socket_path),
    )


async def test_revoking_a_permission_reaches_the_running_gatekeeper(tmp_path: Path):
    settings = SentinelSettings(always_ask_tools=["echo"])
    _seed_grant(tmp_path, settings, "echo", None)
    sup = await _started(tmp_path, settings)
    try:
        ui = ScopedUI(approve=False)  # a prompt would deny the call outright
        gate = _gate_with_approvals(tmp_path, sup, settings, ui)
        assert (await gate.guard(call("echo", text="hi"), Echo())).ok
        assert gate.revoke("echo") is True
        result = await gate.guard(call("echo", text="hi"), Echo())
        assert not result.ok, "a revoked permission settles nothing, helper included"
        assert [e for e in ui.events if e[0] == "approval"], "the person was asked again"
    finally:
        await sup.stop()
        _drop_spawn_key()


async def test_revoking_one_row_keeps_the_other_rows_in_the_gatekeeper(tmp_path: Path):
    settings = SentinelSettings(always_ask_tools=["echo"])
    _seed_grant(tmp_path, settings, "echo", None)
    sup = await _started(tmp_path, settings)
    try:
        ui = ScopedUI(approve=False)
        gate = _gate_with_approvals(tmp_path, sup, settings, ui)
        # A conversation permission for the same key beside the always one,
        # mirrored to the helper the way a prompt approval is.
        gate.grants.add("echo", None, "conversation", "chat-1")
        assert GatekeeperClient(sup.socket_path).grant("echo", None, "conversation", "chat-1")
        always = next(g for g in gate.active_grants() if g.scope == "always")
        assert gate.revoke("echo", row_id=always.row_id) is True
        token = gate.begin_task("chat work", conversation="chat-1")
        try:
            inside = await gate.guard(call("echo", text="hi"), Echo())
        finally:
            gate.end_task(token)
        assert inside.ok, "the conversation permission still settles in its chat"
        outside = await gate.guard(call("echo", text="hi"), Echo())
        assert not outside.ok, "the revoked always row settles nothing anywhere"
    finally:
        await sup.stop()
        _drop_spawn_key()


async def test_clearing_permissions_reaches_the_running_gatekeeper(tmp_path: Path):
    settings = SentinelSettings(always_ask_tools=["echo"])
    _seed_grant(tmp_path, settings, "echo", None)
    sup = await _started(tmp_path, settings)
    try:
        ui = ScopedUI(approve=False)
        gate = _gate_with_approvals(tmp_path, sup, settings, ui)
        assert (await gate.guard(call("echo", text="hi"), Echo())).ok
        gate.forget_approvals()
        result = await gate.guard(call("echo", text="hi"), Echo())
        assert not result.ok, "cleared permissions settle nothing, helper included"
        assert [e for e in ui.events if e[0] == "approval"], "the person was asked again"
    finally:
        await sup.stop()
        _drop_spawn_key()


async def test_ending_a_conversation_reaches_the_running_gatekeeper(tmp_path: Path):
    settings = SentinelSettings(always_ask_tools=["echo"])
    sup = await _started(tmp_path, settings)
    try:
        ui = ScopedUI(scope="conversation")
        gate = _gate_with_approvals(tmp_path, sup, settings, ui)
        token = gate.begin_task("chat work", conversation="chat-1")
        try:
            assert (await gate.guard(call("echo", text="hi"), Echo())).ok
            assert (await gate.guard(call("echo", text="hi"), Echo())).ok
            approvals = [e for e in ui.events if e[0] == "approval"]
            assert len(approvals) == 1, "the conversation permission settled the second call"
            gate.end_conversation("chat-1")
            assert (await gate.guard(call("echo", text="hi"), Echo())).ok
            approvals = [e for e in ui.events if e[0] == "approval"]
            assert len(approvals) == 2, "the ended conversation's permission is gone"
        finally:
            gate.end_task(token)
    finally:
        await sup.stop()
        _drop_spawn_key()


async def test_a_policy_change_pauses_gatekeeper_grants_without_a_restart(tmp_path: Path):
    # The live policy path: the settings screen flips the mode on the same
    # settings object the Sentinel and the supervisor share. The permission
    # given under the old policy must pause on both sides, and changing
    # the policy back revives it, as the local store already does.
    _seed_grant(tmp_path, SentinelSettings(always_ask_tools=["echo"]), "echo", None)
    app = _app(tmp_path)
    app.settings.sentinel.always_ask_tools = ["echo"]
    ui = ScopedUI(approve=False)
    app.sentinel.ui = ui
    if sys.platform == "win32":
        _spawn_key(secrets.token_bytes(32))
    else:
        assert app._gatekeeper_supervisor is not None
        app._gatekeeper_supervisor.key_material = secrets.token_bytes(32)
    try:
        await app.start()
        assert (await app.sentinel.guard(call("echo", text="hi"), Echo())).ok
        assert not [e for e in ui.events if e[0] == "approval"], "the permission settled it"
        app.settings.sentinel.mode = "strict"
        result = await app.sentinel.guard(call("echo", text="hi"), Echo())
        assert not result.ok, "the policy changed, so the permission is paused"
        assert [e for e in ui.events if e[0] == "approval"], "the person was asked again"
        app.settings.sentinel.mode = "ask"
        assert (await app.sentinel.guard(call("echo", text="hi"), Echo())).ok
        approvals = [e for e in ui.events if e[0] == "approval"]
        assert len(approvals) == 1, "the old policy revives the permission"
    finally:
        sup = app._gatekeeper_supervisor
        if sup is not None and sup.started:
            await app.close()
        _drop_spawn_key()


class FlakyGatekeeper(StubGatekeeper):
    """Answers decisions, but its revocation mirror fails until told not to."""

    def __init__(self, decision: GatekeeperDecision):
        super().__init__(decision)
        self.fail = True
        self.revocations: list[list[tuple[str, str | None, str | None]]] = []

    def revoke(self, rows) -> int:  # noqa: ANN001 - mirrors the client shape
        if self.fail:
            raise GatekeeperUnavailable("the helper is down")
        rows = list(rows)
        self.revocations.append(rows)
        return len(rows)


async def test_a_revocation_that_misses_the_gatekeeper_blocks_the_next_call(tmp_path: Path):
    # A missed grant mirror only asks again; a missed revocation would let
    # the helper keep honouring a permission the person took back. It is
    # retried before the next decision, and that decision refuses to run
    # while the revocation is still outstanding.
    stub = FlakyGatekeeper(GatekeeperDecision(decision=Decision.ALLOW, reasons=[]))
    gate = Sentinel(
        SentinelSettings(),
        AuditLog(tmp_path / "audit.jsonl"),
        ScopedUI(approve=False),
        gatekeeper=stub,  # type: ignore[arg-type]
    )
    gate.grants.add("echo", None, "always", None)
    assert gate.revoke("echo") is True, "the local revocation applies either way"
    result = await gate.guard(call("echo", text="hi"), Echo())
    assert not result.ok
    assert "has not reached the gatekeeper" in (result.error or "")
    stub.fail = False
    assert (await gate.guard(call("echo", text="hi"), Echo())).ok
    assert stub.revocations == [[("echo", "always", None)]]
