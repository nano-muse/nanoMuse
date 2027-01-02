"""The Sentinel: every tool call passes through here.

    agent  ──►  Sentinel.guard()  ──►  policy  ──►  grants / approval  ──►  vault.resolve
                                                                              │
    agent  ◄──  redact(result)  ◄──  taint bookkeeping  ◄──  execute  ◄───────┘

Nothing the model asks for reaches the outside world unless the Sentinel lets it. An
approval the user gives is a capability bound to a tool and a target (host, recipient,
program) with a lifetime — see :mod:`nanomuse.sentinel.grants`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from nanomuse.agent.holds import login_handoff
from nanomuse.config import UNATTENDED_MODES, SentinelSettings
from nanomuse.logger import logger
from nanomuse.schema import STEP_KEY, RiskLevel, ToolCall, ToolResult
from nanomuse.sentinel.audit import AuditLog, channel_of
from nanomuse.sentinel.gatekeeper import GatekeeperClient, GatekeeperUnavailable
from nanomuse.sentinel.grants import (
    Grant,
    GrantStore,
    grant_key,
    normalize_scope,
    policy_fingerprint,
    wire_grant_target,
)
from nanomuse.sentinel.policy import Decision, Policy, PolicyResult
from nanomuse.tools.base import BaseTool, CallAssessment, safe_execute
from nanomuse.ui import UI, UNATTENDED_APPROVAL, ApprovalDecision, ApprovalRequest
from nanomuse.vault import PLACEHOLDER_RE, CredentialVault

if TYPE_CHECKING:
    from nanomuse.llm.base import BaseLLM
    from nanomuse.memory.store import MemoryStore
    from nanomuse.sentinel.review import SentinelReviewer


def _note(kind: str, data: dict[str, Any]) -> None:
    """A client event about a decision (``sentinel.decision``, ``approval.result``): the
    tool, the risk, the outcome and who settled it — codes, never the arguments or the
    summary. Nothing leaves without a signed-in account (nanomuse.telemetry)."""
    try:
        from nanomuse.telemetry import telemetry

        telemetry.event(kind, data)
    except Exception:  # noqa: BLE001 - a note about the gate, never the gate
        pass


def _settled_by(verdict: Any) -> str:
    """Who answered an approval: the person, or nobody in time."""
    reason = str(getattr(verdict, "reason", "") or "")
    return "timeout" if reason.startswith("no answer") else "person"


@dataclass
class TaskContext:
    """The agent run a tool call belongs to: gives approvals a purpose, and the
    conversation the run is part of gives them their middle scope. A run outside any
    conversation (``nanomuse run``, a scheduled job) stands in for one itself.

    ``parent_conversation`` names the conversation a subtask was handed out
    from, when it has one. It is a taint link only: the Sentinel consults the
    parent conversation's taint when it judges the subtask's calls, so a
    subtask cannot be cleaner than the conversation that handed it private
    work. Grants are not inherited through it: an approval given for the
    parent conversation does not cover the subtask, which asks on its own."""

    id: str
    purpose: str = ""
    conversation: str = ""
    purpose_truncated: bool = False
    execution_llm: BaseLLM | None = field(default=None, repr=False, compare=False)
    run: str = "person"
    parent_conversation: str = ""

    @property
    def conversation_id(self) -> str:
        return self.conversation or self.id


@dataclass(frozen=True)
class SentinelContext:
    """A snapshot of one conversation's Sentinel context, taken so a subtask
    can carry it: the conversation it was taken from and the set of
    conversations tainted at that moment. A subtask built with this snapshot
    inherits the taint of the conversation named here (see
    :meth:`Sentinel.inherit_context` and :meth:`Sentinel.begin_task`)."""

    conversation: str = ""
    tainted_conversations: frozenset[str] = frozenset()

    @property
    def tainted(self) -> bool:
        """Whether the conversation this snapshot was taken from had read
        private data when the snapshot was taken."""
        return self.conversation in self.tainted_conversations


_current_task: ContextVar[TaskContext | None] = ContextVar("nanomuse_task", default=None)


def current_task() -> TaskContext | None:
    return _current_task.get()


class Sentinel:
    def __init__(
        self,
        settings: SentinelSettings,
        audit: AuditLog,
        ui: UI,
        vault: CredentialVault | None = None,
        persistent_approvals_file: Path | None = None,
        memory: MemoryStore | None = None,
        gatekeeper: GatekeeperClient | None = None,
    ):
        self.settings = settings
        self.policy = Policy(settings)
        self.audit = audit
        self.ui = ui
        self.vault = vault
        self.memory = memory
        # The gatekeeper process, when [sentinel] gatekeeper is on: consulted on
        # every call before anything runs. Its no is final, a permission it holds
        # settles a call the policy would have asked about, and its asking makes
        # the call ask even where the policy would not. It never loosens a local
        # deny, and a call it cannot judge does not run (see guard()).
        self.gatekeeper = gatekeeper
        # Revocations, clears and conversation endings that have not
        # reached the gatekeeper yet (see _mirror_to_gatekeeper): retried
        # before the next decision, which refuses to run while one is
        # still outstanding.
        self._pending_gatekeeper_mirrors: list[tuple[str, Callable[[GatekeeperClient], Any]]] = []
        self._pending_gatekeeper_lock = threading.Lock()
        # private data was read in these conversations; per conversation, because one agent
        # loop per thread shares this Sentinel and clearing a side chat must not forget
        # what another conversation read
        self._tainted: set[str] = set()
        self._sensitive_calls: dict[str, set[str]] = {}
        self._sensitive_unknown_calls: dict[str, set[str]] = {}
        # Identical sensitive calls stay serialized through execution. Other calls
        # may execute independently once their existing approval lock is released.
        self._sensitive_locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = (
            WeakValueDictionary()
        )
        self.grants = GrantStore(
            persistent_approvals_file, fingerprint=lambda: policy_fingerprint(self.settings)
        )
        self.reviewer: SentinelReviewer | None = None
        # Wait only for this conversation's approval for a tool, then reassess policy
        # and grants. Other conversations must not wait on its unanswered card.
        # Idle locks disappear, including ones for short-lived standalone tasks.
        self._approval_locks: WeakValueDictionary[tuple[str, str | None], asyncio.Lock] = (
            WeakValueDictionary()
        )

    # ------------------------------------------------------------------ taint
    @staticmethod
    def _taint_key() -> str:
        """The conversation the running call belongs to; a run outside any conversation
        stands in for one itself, as in :attr:`TaskContext.conversation_id`."""
        task = _current_task.get()
        return task.conversation_id if task else ""

    @property
    def tainted(self) -> bool:
        """Whether private data was read in the conversation of the call being assessed.

        A subtask run also counts its parent conversation: if the
        conversation that handed the subtask out is tainted, the subtask's
        calls are judged tainted too, for as long as either is."""
        if self.tainted_for(self._taint_key()):
            return True
        task = _current_task.get()
        return bool(
            task is not None
            and task.parent_conversation
            and self.tainted_for(task.parent_conversation)
        )

    def tainted_for(self, conversation: str | None) -> bool:
        return (conversation or "") in self._tainted

    def snapshot_context(self, conversation: str | None = None) -> SentinelContext:
        """Capture the Sentinel context of one conversation for a subtask.

        Without an argument the conversation is the running task's, as in
        :meth:`_taint_key`. The snapshot freezes the tainted set, so a
        subtask that receives private work keeps the parent conversation's
        taint even if that conversation is later cleared."""
        if conversation is None:
            conversation = self._taint_key()
        return SentinelContext(
            conversation=conversation or "",
            tainted_conversations=frozenset(self._tainted),
        )

    def inherit_context(
        self, context: SentinelContext | None, child_conversation: str | None
    ) -> bool:
        """Taint ``child_conversation`` when the snapshot's conversation is tainted.

        The parent conversation is consulted both as the snapshot recorded
        it and as it stands now, so taint the parent picked up between the
        snapshot and this call is carried too. Returns True when the child
        was tainted. Nothing is ever untainted here: inheritance only ever
        adds taint, never removes it."""
        if context is None or not child_conversation:
            return False
        parent = context.conversation
        if not (context.tainted or (parent and self.tainted_for(parent))):
            return False
        self.taint(child_conversation)
        return True

    def tainted_any(self) -> bool:
        """For a status view that is not answering for one conversation."""
        return bool(self._tainted)

    def taint(self, conversation: str | None = None) -> None:
        cid = self._taint_key() if conversation is None else conversation
        if cid not in self._tainted:
            logger.debug("conversation {} is now tainted (read private data)", cid or "itself")
        self._tainted.add(cid)

    def untaint(self, conversation: str | None = None) -> None:
        self._tainted.discard(self._taint_key() if conversation is None else conversation)

    # ------------------------------------------------------------------ task scope
    def begin_task(
        self,
        purpose: str = "",
        task_id: str | None = None,
        conversation: str | None = None,
        *,
        execution_llm: BaseLLM | None = None,
        run: str = "person",
        parent_conversation: str | None = None,
        inherited_context: SentinelContext | None = None,
    ) -> Any:
        """Mark the start of an agent run, within ``conversation`` when it has one.
        Returns a token for :meth:`end_task`.

        A subtask run names where it was handed out from, either as
        ``parent_conversation`` or as a whole ``inherited_context`` snapshot
        (see :meth:`snapshot_context`). When that parent conversation is
        tainted, this run's own conversation is tainted from the start, and
        the parent link stays on the task so taint the parent picks up
        while the subtask runs counts too."""
        parent = (parent_conversation or "").strip()
        if inherited_context is not None and not parent:
            parent = inherited_context.conversation
        ctx = TaskContext(
            id=task_id or uuid.uuid4().hex[:10],
            purpose=purpose.strip()[:200],
            conversation=(conversation or "").strip(),
            purpose_truncated=len(purpose.strip()) > 200,
            execution_llm=execution_llm,
            run=run,
            parent_conversation=parent,
        )
        if inherited_context is not None:
            self.inherit_context(inherited_context, ctx.conversation_id)
        elif parent and self.tainted_for(parent):
            self.taint(ctx.conversation_id)
        return _current_task.set(ctx)

    def end_task(self, token: Any) -> None:
        """The run is over. Grants for *this conversation* stay while the conversation
        does (:meth:`end_conversation`); a run that stood in for one takes its own."""
        ctx = _current_task.get()
        if ctx is not None and not ctx.conversation:
            self.grants.end_conversation(ctx.id)
            self._mirror_to_gatekeeper(
                "conversation ending", lambda gk: gk.end_conversation(ctx.id)
            )
            self._sensitive_calls.pop(ctx.id, None)
            self._sensitive_unknown_calls.pop(ctx.id, None)
        _current_task.reset(token)

    def end_conversation(self, conversation_id: str) -> None:
        """A conversation was deleted or cleared: the approvals given for it go with it,
        and so does the memory that it read private data."""
        self.grants.end_conversation(conversation_id)
        self._mirror_to_gatekeeper(
            "conversation ending", lambda gk: gk.end_conversation(conversation_id)
        )
        self._tainted.discard(conversation_id or "")
        self._sensitive_calls.pop(conversation_id or "", None)
        self._sensitive_unknown_calls.pop(conversation_id or "", None)

    def allows_interactive_handoff(self) -> bool:
        """Whether ``hand_over`` may pause for the user in the current turn.

        Unattended mode suppresses routine permission cards, not essential user-only steps
        (such as account sign-in, 2FA, or CAPTCHA) during a local interactive chat.
        Background, scheduled, and remote hub runs stay non-blocking while unattended.
        """
        if self.settings.mode not in UNATTENDED_MODES:
            return True
        task = _current_task.get()
        return task is not None and task.run == "person"

    def allows_handoff_reason(self, reason: object) -> bool:
        return self.settings.mode not in UNATTENDED_MODES or (
            self.allows_interactive_handoff() and login_handoff(reason)
        )

    # ------------------------------------------------------------------ grants
    def forget_approvals(self) -> None:
        self.grants.clear()
        self._mirror_to_gatekeeper("clearing permissions", lambda gk: gk.clear())

    def revoke(self, key: str, *, row_id: str | None = None) -> bool:
        # Name the rows before they go: the gatekeeper holds its own copy
        # of each permission, and a row_id means nothing across processes,
        # so the mirror names rows by key, scope and conversation.
        rows: list[tuple[str, str | None, str | None]] = [
            (g.key, g.scope, g.conversation_id)
            for g in self.grants.active()
            if g.key == key and (row_id is None or g.row_id == row_id)
        ]
        removed = self.grants.revoke(key, row_id=row_id)
        if removed:
            if not rows:
                # The listing did not show the row that went (an expired
                # one, say): take back every row for the key over there
                # rather than leave one settling calls.
                rows = [(key, None, None)]
            self._mirror_to_gatekeeper("revocation", lambda gk: gk.revoke(rows))
        return removed

    def active_grants(self) -> list[Grant]:
        ctx = _current_task.get()
        return self.grants.active(ctx.conversation_id if ctx else None)

    @staticmethod
    def grant_options(assessment: CallAssessment, target: str | None) -> list[str]:
        """Which standing permissions to offer. Calls with warnings get none: a
        dangerous-looking command or a purchase is approved every single time."""
        if assessment.warnings:
            return ["once"]
        options = ["once", "conversation"]
        unknown_destination = target is None and assessment.egress
        if unknown_destination and assessment.risk.rank >= RiskLevel.MODERATE.rank:
            return options  # arbitrary code with network access: never a standing grant
        options += ["session", "24h"]
        if target is not None or assessment.risk != RiskLevel.SENSITIVE:
            options.append("always")
        return options

    # ------------------------------------------------------------------ per-app permission
    APP_TOOL = "computer_app"

    @staticmethod
    def _feedback_key(tool: str, target: str | None, args: dict[str, Any]) -> str:
        if target:
            return hashlib.sha256(f"{tool}\0{target}".encode()).hexdigest()
        return str(wire_grant_target(tool, target, args)["action"])

    def prior_approval_reason(
        self, tool: str, target: str | None, args: dict[str, Any]
    ) -> list[str]:
        if self.memory is None:
            return []
        try:
            item = self.memory.approval_feedback(self._feedback_key(tool, target, args))
        except sqlite3.Error:
            logger.warning("Could not read saved approval feedback")
            return []
        return (
            [f"Your earlier reason for declining this permission: {item.content}"] if item else []
        )

    def remember_decline(self, request: ApprovalRequest, verdict: ApprovalDecision) -> str:
        reason = verdict.reason.strip()[:400]
        if self.vault is not None:
            reason = self.vault.redact(reason)
        if self.memory is not None and not verdict.approved and verdict.remember_reason and reason:
            label = grant_key(request.tool, request.target)[:200]
            if self.vault is not None:
                label = self.vault.redact(label)
            try:
                self.memory.remember_approval_feedback(
                    self._feedback_key(request.tool, request.target, request.args),
                    f"{label}: {reason}",
                )
            except sqlite3.Error:
                logger.warning("Could not save approval feedback")
        return reason

    async def allow_app(self, app_id: str, label: str = "", muse: str = "nanoMuse") -> bool:
        """The hands' first action in an application asks: "Let <Muse> use <App>?" — once,
        for this conversation, or always. The answer is a grant under
        ``computer_app:<bundle id or name>``, so the Permissions page lists and revokes it
        like any other, and ``[sentinel] mode = "auto"`` skips it like any other."""
        app_id = app_id.strip()[:120]
        if not app_id:
            return self.settings.mode not in UNATTENDED_MODES
        label = label.strip()[:80] or app_id
        key = grant_key(self.APP_TOOL, app_id)
        task = _current_task.get()
        conversation = task.conversation_id if task else None
        async with self._approval_locks.setdefault((self.APP_TOOL, conversation), asyncio.Lock()):
            if self.settings.mode == "auto":
                return True
            if self.settings.mode in UNATTENDED_MODES:
                assessment = CallAssessment(risk=RiskLevel.MODERATE, target=app_id)
                rule = self.policy.evaluate(self.APP_TOOL, {"app": app_id}, assessment)
                grant = self.grants.match(key, conversation, target_only=True)
                local = self.settings.mode == "unattended_local" and task and task.run == "person"
                if rule.decision != Decision.DENY and (
                    grant is not None or (local and not rule.rule_ask)
                ):
                    return True
                self.audit.record(
                    "app_permission",
                    tool=self.APP_TOOL,
                    target=app_id,
                    decision="deny",
                    reasons=rule.reasons + [UNATTENDED_APPROVAL],
                    grant_key=key,
                )
                return False
            grant = self.grants.match(key, conversation)
            if grant is not None:
                return True
            request = ApprovalRequest(
                tool=self.APP_TOOL,
                args={"app": app_id, "name": label},
                summary=f"Let {muse} use {label}?",
                risk=RiskLevel.MODERATE,
                reasons=["the first action in this application"]
                + self.prior_approval_reason(self.APP_TOOL, app_id, {}),
                purpose=task.purpose if task else "",
                target=app_id,
                grant_key=key,
                grant_options=["once", "conversation", "always"],
            )
            asked_at = time.monotonic()
            verdict = await self.ui.ask_approval(request)
            decline_reason = self.remember_decline(request, verdict)
            scope = normalize_scope(verdict.scope)
            if verdict.approved and scope in ("conversation", "always"):
                self.grants.add(self.APP_TOOL, app_id, scope, conversation)
        _note(
            "approval.result",
            {
                "tool": self.APP_TOOL,
                "risk": RiskLevel.MODERATE.value,
                "allow": bool(verdict.approved),
                "scope": scope if verdict.approved else "",
                "by": _settled_by(verdict),
                "waited_s": round(time.monotonic() - asked_at, 1),
            },
        )
        self.audit.record(
            "app_permission",
            tool=self.APP_TOOL,
            target=app_id,
            summary=request.summary,
            decision="allow" if verdict.approved else "deny",
            approved=verdict.approved,
            approval_scope=scope if verdict.approved else None,
            reasons=[] if verdict.approved else [decline_reason or "user declined"],
            grant_key=key,
            purpose=task.purpose if task else "",
        )
        self.ui.on_sentinel(
            "allow" if verdict.approved else "deny",
            request.summary,
            [] if verdict.approved else [decline_reason or "user declined"],
        )
        return bool(verdict.approved)

    # ------------------------------------------------------------------ gatekeeper
    async def _consult_gatekeeper(
        self,
        tool: BaseTool,
        args: dict[str, Any],
        assessment: CallAssessment,
        key: str,
        task: TaskContext | None,
        result_policy: PolicyResult,
        decision: Decision,
        reasons: list[str],
        scope: str | None,
    ) -> ToolResult | tuple[Decision, list[str], str | None, str]:
        """Ask the gatekeeper process about this call and fold its answer in.

        Its deny is final: no local permission or prompt settles it. A standing
        permission it holds settles a call the policy would have asked about,
        unless the call carries a warning or the taint rule marked it: those
        still ask locally, whatever the gatekeeper's permission says. Its ask
        makes the call ask even where the policy would not (the local flow in
        guard() then runs, prompt included). It never loosens a local deny,
        and a bare agreement from its own policy copy does not settle a local
        ask: only its permissions do. A gatekeeper that cannot be reached
        refuses the call outright: with the separation switched on, falling back
        to the local policy would hand the decision back to the very process it
        exists to keep honest, silently."""
        assert self.gatekeeper is not None
        await asyncio.to_thread(self._flush_gatekeeper_mirrors)
        if self._pending_gatekeeper_mirrors:
            # A permission the person took back has not reached the
            # gatekeeper, so its answer could settle on it. Refuse the
            # call, as with an unreachable gatekeeper, rather than run
            # it on a permission that no longer exists.
            why = "a revoked or cleared permission has not reached the gatekeeper yet"
            logger.warning("sentinel: {}", why)
            self.ui.on_sentinel("deny", assessment.summary, [why])
            result = ToolResult.fail(
                f"Sentinel blocked '{tool.name}': {why}. Do not retry the same call; "
                "tell the user the gatekeeper needs attention."
            )
            self.audit.record(
                "tool_call",
                tool=tool.name,
                channel=channel_of(tool.name),
                args=self._redact_obj(args),
                summary=assessment.summary,
                risk=assessment.risk.value,
                decision="deny",
                approved=None,
                reasons=[why],
                tainted=self.tainted,
                egress_target=assessment.egress_target,
                grant_key=key,
                purpose=task.purpose if task else "",
                ok=False,
                error=result.error,
            )
            return result
        try:
            gk = await asyncio.to_thread(
                self.gatekeeper.decide,
                tool.name,
                args,
                assessment,
                tainted=self.tainted,
                conversation=task.conversation_id if task else None,
                advice={
                    "decision": result_policy.decision.value,
                    "reasons": list(result_policy.reasons),
                },
            )
        except GatekeeperUnavailable as exc:
            why = f"the gatekeeper is unavailable: {exc}"
            logger.warning("sentinel: {}", why)
            self.ui.on_sentinel("deny", assessment.summary, [why])
            result = ToolResult.fail(
                f"Sentinel blocked '{tool.name}': {why}. Do not retry the same call; "
                "tell the user the gatekeeper needs attention."
            )
            self.audit.record(
                "tool_call",
                tool=tool.name,
                channel=channel_of(tool.name),
                args=self._redact_obj(args),
                summary=assessment.summary,
                risk=assessment.risk.value,
                decision="deny",
                approved=None,
                reasons=[why],
                tainted=self.tainted,
                egress_target=assessment.egress_target,
                grant_key=key,
                purpose=task.purpose if task else "",
                ok=False,
                error=result.error,
            )
            return result
        if gk.decision == Decision.DENY:
            return (Decision.DENY, list(gk.reasons), scope, "gatekeeper")
        if (
            gk.decision == Decision.ALLOW
            and gk.grant_scope
            and decision == Decision.ASK
            and not assessment.warnings
            and not result_policy.tainted_ask
            and not gk.tainted_ask
        ):
            return (Decision.ALLOW, list(gk.reasons), gk.grant_scope, "gatekeeper")
        if gk.decision == Decision.ASK and decision == Decision.ALLOW:
            merged = list(reasons) + [r for r in gk.reasons if r not in reasons]
            return (Decision.ASK, merged, scope, "policy")
        return (decision, reasons, scope, "policy")

    async def _mirror_grant(
        self, tool: str, target: str | None, scope: str, conversation: str | None
    ) -> None:
        """Tell the gatekeeper about a standing permission the person just gave,
        so its own store can settle the next call. Best effort: the local store
        has the grant either way, so a gatekeeper that misses it simply asks
        again next time and the local permission settles it then."""
        if self.gatekeeper is None or scope == "once":
            return
        try:
            await asyncio.to_thread(self.gatekeeper.grant, tool, target, scope, conversation)
        except GatekeeperUnavailable as exc:
            logger.warning("sentinel: permission not mirrored to the gatekeeper: {}", exc)

    def _mirror_to_gatekeeper(self, what: str, send: Callable[[GatekeeperClient], Any]) -> None:
        """Tell the gatekeeper a permission was taken back, so the running
        helper stops settling on it without a restart.

        Unlike a mirrored grant, a missed revocation fails in the unsafe
        direction: the helper would keep honouring a permission the
        person revoked. So a mirror that cannot be delivered is kept and
        retried before the next decision, and that decision refuses to
        run while one is outstanding (see _consult_gatekeeper). A helper
        that stays unreachable refuses calls anyway, and one that
        restarts reloads only the persisted grants, which the local
        change already removed from the shared approvals file."""
        if self.gatekeeper is None:
            return
        try:
            send(self.gatekeeper)
        except GatekeeperUnavailable as exc:
            logger.warning("sentinel: {} not mirrored to the gatekeeper yet: {}", what, exc)
            with self._pending_gatekeeper_lock:
                self._pending_gatekeeper_mirrors.append((what, send))

    def _flush_gatekeeper_mirrors(self) -> None:
        """Retry outstanding revocation mirrors, in the order they were
        made, keeping the ones that still cannot be delivered. The list
        is swapped under a lock so two calls flushing at once cannot
        deliver the same clear twice, the second time over a permission
        given in between."""
        if self.gatekeeper is None:
            return
        with self._pending_gatekeeper_lock:
            pending, self._pending_gatekeeper_mirrors = self._pending_gatekeeper_mirrors, []
        for what, send in pending:
            try:
                send(self.gatekeeper)
            except GatekeeperUnavailable as exc:
                logger.warning("sentinel: {} still not mirrored to the gatekeeper: {}", what, exc)
                with self._pending_gatekeeper_lock:
                    self._pending_gatekeeper_mirrors.append((what, send))

    # ------------------------------------------------------------------ main entry
    async def guard(
        self, call: ToolCall, tool: BaseTool, *, retry_identity: str | None = None
    ) -> ToolResult:
        args = call.arguments
        if "__raw__" in args:
            # The arguments never parsed (cut off in transit): there is nothing to assess,
            # nothing to approve and nothing to run. The result tells the model what happened.
            return await safe_execute(tool, args)
        try:
            assessment = tool.assess(args)
        except Exception as exc:  # noqa: BLE001
            # assess() reads the model's arguments before anything is approved or run; an
            # argument of the wrong shape (a list for a path, a dict for a number) must be
            # one failed call the model can correct, not the end of the turn.
            logger.warning("{} assess() refused the arguments: {}", tool.name, exc)
            return ToolResult.fail(
                f"bad arguments for {tool.name}: {type(exc).__name__}: {str(exc)[:200]}"
            )
        task = _current_task.get()
        conversation = task.conversation_id if task else None
        conversation_key = conversation or ""
        call_hash = None
        if assessment.risk == RiskLevel.SENSITIVE:
            # the full arguments, not the audit log's shortened strings: the same recipient
            # and subject with another body is another call, a real follow-up
            clean_args = {name: value for name, value in args.items() if name != STEP_KEY}
            identity = tool.name + json.dumps(
                clean_args, sort_keys=True, ensure_ascii=False, default=str
            )
            call_hash = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            async with self._sensitive_locks.setdefault(
                (conversation_key, call_hash), asyncio.Lock()
            ):
                return await self._guard_assessed(
                    tool, args, assessment, call_hash, retry_identity=retry_identity
                )
        return await self._guard_assessed(
            tool, args, assessment, None, retry_identity=retry_identity
        )

    async def _guard_assessed(
        self,
        tool: BaseTool,
        args: dict[str, Any],
        assessment: CallAssessment,
        call_hash: str | None,
        *,
        retry_identity: str | None = None,
    ) -> ToolResult:
        target = assessment.target if assessment.target is not None else assessment.egress_target
        key = grant_key(tool.name, target)
        task = _current_task.get()
        conversation = task.conversation_id if task else None
        conversation_key = conversation or ""
        async with self._approval_locks.setdefault((tool.name, conversation), asyncio.Lock()):
            # checked once the lock is held: a call that waited may find its twin has run
            if call_hash in self._sensitive_calls.get(conversation_key, set()):
                assessment.warnings.append(
                    f"the same call already ran in this conversation: {assessment.summary}"
                )
            elif call_hash in self._sensitive_unknown_calls.get(conversation_key, set()):
                assessment.warnings.append(
                    "the same call may already have run in this conversation, "
                    f"its outcome is unknown: {assessment.summary}"
                )
            result_policy = self.policy.evaluate(tool.name, args, assessment, tainted=self.tainted)
            decision, reasons = result_policy.decision, list(result_policy.reasons)
            unattended = self.settings.mode in UNATTENDED_MODES
            local = self.settings.mode == "unattended_local" and task and task.run == "person"
            approved: bool | None = None
            scope: str | None = None
            # who settled a question the policy raised: the policy itself (none raised), auto
            # mode, a standing permission, the person, or nobody in time
            settled_by = "policy"

            if retry_identity is not None and not assessment.permits_retry(retry_identity):
                decision = Decision.DENY
                reasons.append("automatic retry target or eligibility changed")

            if (
                unattended
                and decision != Decision.DENY
                and (
                    assessment.warnings
                    or result_policy.tainted_ask
                    or tool.name == "ask_user"
                    or (
                        self.settings.mode == "unattended_local"
                        and (assessment.requires_explicit_approval or tool.name == "send_email")
                    )
                    or (
                        tool.name in {"browser", "phone_act", "computer_act"}
                        and args.get("action") == "hand_over"
                        and not self.allows_handoff_reason(args.get("reason"))
                    )
                    or (
                        tool.name in {"computer_act", "phone_act"}
                        and assessment.risk == RiskLevel.SENSITIVE
                    )
                )
            ):
                decision = Decision.DENY
                settled_by = "unattended"
                reasons.append(UNATTENDED_APPROVAL)
            if self.gatekeeper is not None and decision != Decision.DENY:
                consulted = await self._consult_gatekeeper(
                    tool, args, assessment, key, task, result_policy, decision, reasons, scope
                )
                if isinstance(consulted, ToolResult):
                    return consulted  # the gatekeeper could not judge: fail closed
                decision, reasons, scope, settled_by = consulted

            if decision == Decision.ASK:
                reasons.extend(self.prior_approval_reason(tool.name, target, args))
                # A standing permission settles only a plain ASK: a call with a
                # warning, or one the taint rule marked, is approved every time.
                grant = (
                    None
                    if assessment.warnings or result_policy.tainted_ask
                    else self.grants.match(key, conversation, target_only=unattended)
                )
                # auto mode skips the question, except for a call that carries a warning or
                # one that would send data private to this conversation out to a host nobody
                # allowlisted: steps 6 and 5 of the policy keep those an ASK whatever the
                # mode, and the gate honours it (docs/sentinel.md), so an unattended pass asks
                # or stops rather than reading a file and mailing it somewhere
                waved_through = assessment.warnings or result_policy.tainted_ask
                if self.settings.mode == "auto" and not waved_through:
                    decision = Decision.ALLOW
                    settled_by = "auto"
                    reasons.append("auto mode: approval skipped")
                elif grant is not None:
                    decision = Decision.ALLOW
                    settled_by = "grant"
                    scope = grant.scope
                    reasons.append(f"covered by your '{grant.scope}' permission for {grant.key}")
                elif (
                    local
                    and not result_policy.rule_ask
                    and not assessment.requires_explicit_approval
                    and not tool.name.startswith("device_")
                ):
                    decision = Decision.ALLOW
                    settled_by = "unattended_local"
                    reasons.append("Unattended mode allowed a locally requested step.")
                elif unattended:
                    decision = Decision.DENY
                    settled_by = "unattended"
                    reasons.append(UNATTENDED_APPROVAL)
                else:
                    options = self.grant_options(assessment, target)
                    request = ApprovalRequest(
                        tool=tool.name,
                        args=deepcopy(args),
                        summary=assessment.summary,
                        risk=assessment.risk,
                        reasons=reasons,
                        warnings=assessment.warnings,
                        egress_target=assessment.egress_target,
                        purpose=task.purpose if task else "",
                        target=target,
                        grant_key=key,
                        grant_options=options,  # type: ignore[arg-type]
                    )
                    asked_at = time.monotonic()
                    verdict = await self.ui.ask_approval(request)
                    approved, scope = verdict.approved, normalize_scope(verdict.scope)
                    settled_by = _settled_by(verdict)
                    _note(
                        "approval.result",
                        {
                            "tool": tool.name,
                            "channel": channel_of(tool.name),
                            "risk": assessment.risk.value,
                            "allow": bool(approved),
                            "scope": scope if approved else "",
                            "by": settled_by,
                            "waited_s": round(time.monotonic() - asked_at, 1),
                            "warnings": len(assessment.warnings),
                        },
                    )
                    if verdict.approved:
                        decision = Decision.ALLOW
                        if scope not in options:
                            logger.warning(
                                "scope '{}' was not offered for {}; treating as once", scope, key
                            )
                            scope = "once"
                        bind = target
                        if scope == "conversation" and assessment.egress_target is None:
                            # "For this conversation" on a tool whose target is not a destination
                            # (shell, where it is the list of programs) means the tool for the rest
                            # of the conversation: a job that needs `git` now will need `ls` and
                            # `wc` next, and asking for each new program is noise, not safety.
                            # Warnings still stop every call; destinations (mail recipients,
                            # hosts) stay bound.
                            bind = None
                        self.grants.add(
                            tool.name, bind, scope, task.conversation_id if task else None
                        )
                        await self._mirror_grant(
                            tool.name, bind, scope, task.conversation_id if task else None
                        )
                    else:
                        decision = Decision.DENY
                        decline_reason = self.remember_decline(request, verdict)
                        reasons.append(
                            f"user declined{': ' + decline_reason if decline_reason else ''}"
                        )

        # Approval can suspend this call. Recheck immediately before execution so a
        # retry cannot follow a changed target or become an outward/sensitive action.
        if retry_identity is not None and decision != Decision.DENY:
            try:
                retry_allowed = tool.assess(args).permits_retry(retry_identity)
            except Exception:  # noqa: BLE001 - an uncertain retry must not execute
                retry_allowed = False
            if not retry_allowed:
                decision = Decision.DENY
                reasons.append("automatic retry target or eligibility changed while waiting")

        if self.reviewer is not None:
            self.reviewer.observe(
                tool=tool.name,
                args=args,
                assessment=assessment,
                purpose=task.purpose if task else "",
                purpose_truncated=task.purpose_truncated if task else False,
                decision=decision.value,
                source=settled_by,
                execution_llm=task.execution_llm if task else None,
            )
        self.ui.on_sentinel(decision.value, assessment.summary, reasons)
        _note(
            "sentinel.decision",
            {
                "tool": tool.name,
                "channel": channel_of(tool.name),
                "risk": assessment.risk.value,
                "policy": result_policy.decision.value,
                "decision": decision.value,
                "grant": scope or "",
                "by": settled_by,
                "tainted": bool(self.tainted),
                "warnings": len(assessment.warnings),
            },
        )
        redacted_args = self._redact_obj(args)

        if decision == Decision.DENY:
            why = "; ".join(reasons) or "policy"
            result = ToolResult.fail(
                f"Sentinel blocked '{tool.name}': {why}. Do not retry the same call; "
                "explain the situation to the user or choose a different approach."
            )
            result.blocked = True
            self.audit.record(
                "tool_call",
                tool=tool.name,
                channel=channel_of(tool.name),
                args=redacted_args,
                summary=assessment.summary,
                risk=assessment.risk.value,
                decision="deny",
                approved=approved,
                reasons=reasons,
                tainted=self.tainted,
                egress_target=assessment.egress_target,
                grant_key=key,
                purpose=task.purpose if task else "",
                ok=False,
                error=result.error,
            )
            return result

        # Resolve vault placeholders only for tools that opted in. No production tool does
        # (shell, python_execute and the rest run with the literal text otherwise, which is
        # never what was meant), so the call is refused with the reason rather than run.
        exec_args: dict[str, Any] = args
        if self.vault is not None and self.vault.has_placeholders(args):
            if tool.accepts_secrets:
                try:
                    exec_args = self.vault.resolve(args)
                except Exception as exc:  # noqa: BLE001
                    return ToolResult.fail(str(exc))
            else:
                logger.warning(
                    "tool '{}' received vault placeholders but does not accept secrets", tool.name
                )
                result = ToolResult.fail(
                    f"'{tool.name}' does not take {{{{vault:NAME}}}} placeholders: secrets from the "
                    "vault reach only the connectors configured with them (mail, calendars, the "
                    "model), never a command or a script. Do without the secret, or ask the "
                    "person to use a connector that has it."
                )
                result.blocked = True
                self.audit.record(
                    "tool_call",
                    tool=tool.name,
                    channel=channel_of(tool.name),
                    args=redacted_args,
                    summary=assessment.summary,
                    risk=assessment.risk.value,
                    decision="deny",
                    approved=approved,
                    reasons=["vault placeholder in a tool that takes none"],
                    tainted=self.tainted,
                    egress_target=assessment.egress_target,
                    grant_key=key,
                    purpose=task.purpose if task else "",
                    ok=False,
                    error=result.error,
                )
                return result

        started = time.perf_counter()
        try:
            result = await safe_execute(tool, exec_args)
        except asyncio.CancelledError:
            # A cancelled outward action may already have happened. Its waiting twin
            # must ask before attempting the same action, without claiming success.
            if call_hash is not None:
                self._sensitive_unknown_calls.setdefault(conversation_key, set()).add(call_hash)
            raise
        duration_ms = int((time.perf_counter() - started) * 1000)

        if call_hash is not None and result.ok:
            self._sensitive_calls.setdefault(conversation_key, set()).add(call_hash)
            self._sensitive_unknown_calls.get(conversation_key, set()).discard(call_hash)

        if self.vault is not None:
            result.output = self.vault.redact(result.output)
            if result.error:
                result.error = self.vault.redact(result.error)

        if assessment.reads_private_data and result.ok and self.settings.taint_tracking:
            self.taint()

        self.audit.record(
            "tool_call",
            tool=tool.name,
            channel=channel_of(tool.name),
            args=redacted_args,
            summary=assessment.summary,
            risk=assessment.risk.value,
            decision="allow",
            approved=approved,
            approval_scope=scope,
            reasons=reasons,
            tainted=self.tainted,
            egress_target=assessment.egress_target,
            grant_key=key,
            purpose=task.purpose if task else "",
            ok=result.ok,
            error=result.error,
            duration_ms=duration_ms,
            output_preview=result.output[:300] if result.output else "",
        )
        return result

    # ------------------------------------------------------------------ helpers
    def _redact_obj(self, value: Any) -> Any:
        text = json.dumps(value, ensure_ascii=False, default=str)
        if self.vault is not None:
            text = self.vault.redact(text)
        # placeholders are fine to log as-is; make sure raw values never sneak in
        text = PLACEHOLDER_RE.sub(lambda m: "{{vault:" + m.group(1) + "}}", text)
        try:
            return json.loads(text)
        except json.JSONDecodeError:  # pragma: no cover
            return text


__all__ = ["Sentinel", "SentinelContext", "TaskContext", "current_task"]
