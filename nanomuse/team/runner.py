"""Running one squad assignment: the factory and its two guards.

The squad's executor (``nanomuse.team.squad``) knows the ledger side:
enqueue, run, settle.  This module knows the agent side: given a role
preset and an assignment, build the one run that carries it out.

:class:`MuseAgentFactory` is the production factory.  Each call
builds a fresh :class:`~nanomuse.agent.core.MuseAgent` from the
runtime's own parts (the configured settings, the caller's tool
collection, Sentinel, UI and audit log), narrowed by the preset:

- the tool collection is filtered to the preset's face and every tool
  is wrapped in a tracker for the stall watch;
- a read-only preset's agent gets a gated Sentinel (below);
- the agent's conversation id is the assignment id, so the cost
  ledger records the subtask's model calls under the assignment,
  which is exactly what the startup reconcile's evidence check reads
  (``nanomuse.team.store.ledger_evidence``);
- the preset's prompt and the provenance line
  (``nanomuse.team.presets.envelope_note``) ride along as the
  conversation's prompt addendum;
- the parent conversation's Sentinel context rides along too: the
  factory snapshots it (see :meth:`MuseAgentFactory._parent_context`)
  and the subtask is built with that snapshot, so the Sentinel judges
  the subtask's calls with the parent conversation's taint. A subtask
  that receives a private brief is not a clean conversation, and an
  outbound call the parent conversation would have to ask for does
  not go out from the subtask without asking.

Tests inject their own factory instead: anything callable with
``(preset, assignment)`` returning a :class:`SubtaskRun`.

Two guards live here, both tightening, neither bypassing:

- the *stall watch* counts tool calls as the subtask makes them:
  successful calls, and failures by their error signature.  A run
  with no successful call that meets the same error
  ``after_errors`` times in a row is going nowhere; so is a run that
  tries a call past its tool-call cap when one is set (the cap is
  the number of calls allowed, so using it up and then answering is
  finishing inside the budget, and the call past it never runs).
  Either way the watch turns the current call's result into a stop,
  the agent loop ends, and the executor settles the assignment
  failed as stalled, with the counts written to the assignment's
  events.  The main loop's own stuck detection is a different signal
  (repeated replies) and is left alone.  Calls the Sentinel refuses
  never reach a tool, so they are not the watch's evidence.  The
  ``terminate`` call is exempt from the cap and never stalls: its
  status is the run's actual outcome, which the watch records for
  the executor, so a failed terminate with a summary settles failed
  and a successful one on the last allowed call settles completed.
- the *gate and ceiling* wrapper sits in front of the real Sentinel
  (below).  The gate serves read-only presets: ``guard`` first asks
  the preset layer whether the call only reads
  (``nanomuse.team.presets.is_read_only_call``) and refuses it on the
  spot when it does not, before any approval is asked for.  The
  ceiling serves every role: it is the assignment's frozen level,
  read from the ledger row the factory was handed, never from the
  preset or the settings of the moment, so nothing reconfigured
  after the assignment was enqueued can widen it.  A call measured
  above the ceiling (``nanomuse.team.presets.assessed_risk``) is
  refused before the wrapped Sentinel is consulted, which is what
  makes the ceiling unbypassable from inside the assignment: no
  approval, grant or token the Sentinel might honour is ever
  reached.  The ceiling bounds the whole assignment, where an
  approval settles one action.  Every call neither layer refuses
  goes to the real Sentinel's guard unchanged: the wrapper adds
  refusals and removes nothing.  An assignment whose row names no
  level gets no ceiling layer, exactly the second step's wiring.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import PrivateAttr

from nanomuse.agent.core import MuseAgent
from nanomuse.config import Settings
from nanomuse.cost.recording import TaskCostRecorder
from nanomuse.goals import GoalStore
from nanomuse.llm.base import BaseLLM
from nanomuse.logger import logger
from nanomuse.memory import MemoryStore
from nanomuse.schema import RiskLevel, ToolCall, ToolResult
from nanomuse.sentinel import AuditLog, Sentinel, SentinelContext
from nanomuse.sentinel.gate import current_task
from nanomuse.team.presets import (
    RolePreset,
    assessed_risk,
    envelope_note,
    is_read_only_call,
    read_only_face,
)
from nanomuse.team.store import Assignment
from nanomuse.tools.base import BaseTool, ToolCollection, safe_execute
from nanomuse.tools.terminate import Terminate
from nanomuse.ui import UI
from nanomuse.vault import PLACEHOLDER_RE, CredentialVault


@dataclass(frozen=True)
class StallPolicy:
    """When a subtask's tool calls say the run is going nowhere."""

    after_errors: int = 3
    max_tool_calls: int = 0  # 0: no cap of the watch's own


class StallWatch:
    """The evidence of one subtask run's tool calls, counted live."""

    def __init__(self, policy: StallPolicy) -> None:
        self.policy = policy
        self.calls = 0
        self.successes = 0
        self.stalled_reason = ""
        # The status of the run's terminate call, once it made one:
        # "success" or "failure".  The executor settles by this actual
        # outcome, never by whether a summary came with it.
        self.terminate_status = ""
        self._streak_signature: tuple[str, str] | None = None
        self._streak = 0

    @property
    def stalled(self) -> bool:
        return bool(self.stalled_reason)

    def over_cap(self, tool_name: str) -> bool:
        """Whether this call would pass the cap, checked before it runs.

        The cap is the number of calls allowed: a call that would pass
        it is refused here and never executes, so the run stalls
        unfinished instead of doing one call too many.  ``terminate``
        is always allowed through, at any count: reporting the
        outcome is not work past the cap.
        """
        if tool_name == "terminate" or not self.policy.max_tool_calls:
            return False
        if self.calls < self.policy.max_tool_calls:
            return False
        self.stalled_reason = f"tool call cap reached ({self.policy.max_tool_calls})"
        return True

    def record(self, tool_name: str, result: ToolResult, *, terminate_status: str = "") -> bool:
        """Count one finished call.  True means: stop the run here."""
        self.calls += 1
        if terminate_status:
            # The run ended by its own report.  Record the actual
            # outcome and never stall it: the cap and the error streak
            # judge work in progress, not a finished run.  A failed
            # terminate is not a successful call.
            self.terminate_status = terminate_status
            if terminate_status == "success":
                self.successes += 1
            return False
        if result.ok:
            self.successes += 1
            self._streak = 0
            self._streak_signature = None
        else:
            signature = (tool_name, (result.error or result.output or "")[:120])
            self._streak = self._streak + 1 if signature == self._streak_signature else 1
            self._streak_signature = signature
            if self.successes == 0 and self._streak >= self.policy.after_errors:
                self.stalled_reason = (
                    f"no successful tool call and the same error {self._streak} times"
                    f" in a row (last from {tool_name})"
                )
                return True
        if self.policy.max_tool_calls and self.calls > self.policy.max_tool_calls:
            # Past the cap, not at it: exactly ``max_tool_calls`` calls
            # is the budget used up, which the run may still answer
            # from.  The tracked tool refuses the call past the cap
            # before it runs (``over_cap``); this keeps the same rule
            # for a call recorded any other way.
            self.stalled_reason = f"tool call cap reached ({self.policy.max_tool_calls})"
            return True
        return False


class _TrackedTool(BaseTool):
    """One tool, wrapped so its calls land in the run's stall watch."""

    _inner: BaseTool = PrivateAttr()
    _watch: StallWatch = PrivateAttr()

    def __init__(self, inner: BaseTool, watch: StallWatch) -> None:
        super().__init__(
            name=inner.name,
            description=inner.description,
            parameters=inner.parameters,
            purpose=inner.purpose,
            keywords=inner.keywords,
            risk=inner.risk,
            reads_private_data=inner.reads_private_data,
            egress=inner.egress,
            accepts_secrets=inner.accepts_secrets,
        )
        self._inner = inner
        self._watch = watch

    @property
    def inner(self) -> BaseTool:
        return self._inner

    @property
    def watch(self) -> StallWatch:
        return self._watch

    def assess(self, args: dict[str, Any]):  # type: ignore[override]
        return self._inner.assess(args)

    async def execute(self, **kwargs: Any) -> ToolResult:
        if self._watch.over_cap(self._inner.name):
            return ToolResult(output=f"(subtask stopped: {self._watch.stalled_reason})", stop=True)
        result = await safe_execute(self._inner, kwargs)
        terminate_status = ""
        if self._inner.name == "terminate" and result.ok and result.stop:
            # The status the model reported, with the tool's own
            # default: anything but an explicit failure is success,
            # the same reading the agent loop gives it.
            terminate_status = "failure" if kwargs.get("status") == "failure" else "success"
        if not self._watch.record(self._inner.name, result, terminate_status=terminate_status):
            return result
        note = f"(subtask stopped: {self._watch.stalled_reason})"
        if result.ok:
            output = f"{result.output}\n{note}" if result.output else note
            return ToolResult(output=output, stop=True, images=result.images)
        return ToolResult(output=f"{result.for_model()} {note}", stop=True)


class _TrackedTerminate(_TrackedTool, Terminate):
    """Keep the agent's same-reply failure checks and summary fallback for Terminate."""

    def __init__(self, inner: Terminate, watch: StallWatch) -> None:
        super().__init__(inner, watch)

    async def execute(
        self, status: str = "success", summary: str = "", **kwargs: Any
    ) -> ToolResult:
        return await super().execute(status=status, summary=summary, **kwargs)


class _GuardedSentinel:
    """The real Sentinel, with the squad's refusals in front of guard().

    Two layers refuse here, the read-only gate first (the second
    step's order, kept), then the assignment's risk ceiling; a call
    neither refuses goes to the wrapped Sentinel's guard unchanged.
    Only the methods the agent loop uses are spelled out; anything
    else delegates to the wrapped Sentinel untouched.
    """

    def __init__(
        self,
        inner: Sentinel,
        *,
        read_only: bool = False,
        ceiling: RiskLevel | None = None,
        on_refusal: Callable[[str, str], None] | None = None,
        on_ceiling_refusal: Callable[[str, str], None] | None = None,
    ) -> None:
        self._inner = inner
        self._read_only = read_only
        self._ceiling = ceiling
        self._on_refusal = on_refusal
        self._on_ceiling_refusal = on_ceiling_refusal

    def __getattr__(self, name: str) -> Any:
        inner = self.__dict__.get("_inner")
        if inner is None:
            raise AttributeError(name)
        return getattr(inner, name)

    def begin_task(self, *args: Any, **kwargs: Any) -> Any:
        return self._inner.begin_task(*args, **kwargs)

    def end_task(self, token: Any) -> None:
        self._inner.end_task(token)

    def untaint(self, conversation: str | None = None) -> None:
        self._inner.untaint(conversation)

    async def guard(
        self, call: ToolCall, tool: BaseTool, *, retry_identity: str | None = None
    ) -> ToolResult:
        args = call.arguments
        if "__raw__" in args:
            # The arguments never parsed: the real Sentinel owns that
            # case (it runs the call unassessed or not at all), exactly
            # as it did before this wrapper existed.
            return await self._inner.guard(call, tool)
        if self._read_only and not is_read_only_call(tool, args):
            detail = "the call is not read-only under the squad preset"
            if self._on_refusal is not None:
                self._on_refusal(tool.name, detail)
            return ToolResult.fail(
                f"refused by the squad preset: {tool.name} may not run in a"
                f" read-only subtask ({detail})"
            )
        if self._ceiling is not None:
            risk = assessed_risk(tool, args)
            if risk is None or risk.rank > self._ceiling.rank:
                detail = (
                    "the call could not be assessed"
                    if risk is None
                    else f"the call assesses {risk.value}, above this"
                    f" assignment's ceiling of {self._ceiling.value}"
                )
                if self._on_ceiling_refusal is not None:
                    self._on_ceiling_refusal(tool.name, detail)
                return ToolResult.fail(
                    f"refused by the squad ceiling: {tool.name} may not run in"
                    f" this assignment ({detail}); the ceiling bounds the whole"
                    " assignment and no approval inside it can lift it"
                )
        return await self._inner.guard(call, tool, retry_identity=retry_identity)


@dataclass
class SubtaskRun:
    """One built subtask: the agent to run and its stall watch."""

    agent: Any  # anything with ``async run(task: str) -> str``; MuseAgent in production
    watch: StallWatch

    async def run(self, task: str) -> str:
        return str(await self.agent.run(task))

    @property
    def stop_reason(self) -> str:
        """Why the agent loop stopped, when the agent records it.

        ``terminate_failure`` is the loop's own reading of a failed
        ``terminate``; the executor settles by it beside the watch's
        record, so the actual outcome wins however the run was built.
        """
        return str(getattr(self.agent, "last_stop_reason", "") or "")


# The factory the squad's executor calls: preset and assignment in,
# one built run out.
AgentFactory = Callable[[RolePreset, Assignment], SubtaskRun]


def _frozen_ceiling(assignment: Assignment) -> RiskLevel | None:
    """The ceiling the assignment's ledger row froze, if it froze one.

    The row is the only source: not the preset, not the settings, so
    nothing reconfigured after enqueue can move it.  Rows are
    validated at enqueue, so an unrecognized value can only be a
    hand-edited row; it is read as the tightest level rather than
    silently widening to none.
    """
    if not assignment.level:
        return None
    try:
        return RiskLevel(assignment.level)
    except ValueError:
        return RiskLevel.SAFE


def _slot_llm(settings: Settings, preset: RolePreset, vault: CredentialVault | None) -> BaseLLM:
    """The model client for a preset's tier, from the [llm] slot.

    A preset's own model name wins; the cheap tier otherwise takes
    ``[squad] cheap_model`` when one is set, and the slot as
    configured when neither names a model (the same rule the decider
    uses for its cheap slot).
    """
    from nanomuse.llm.factory import create_llm

    slot = settings.llm
    model = preset.model or (settings.squad.cheap_model if preset.tier == "cheap" else "")
    if model and model != slot.model:
        slot = slot.model_copy(update={"model": model})
    # Like NanoMuseApp.make_llm, resolve only on the client's copy of the slot.
    if PLACEHOLDER_RE.search(slot.api_key):
        key = vault.resolve(slot.api_key, strict=False) if vault is not None else slot.api_key
        if PLACEHOLDER_RE.search(key):
            logger.warning("The subtask model's llm.api_key is unavailable in the vault")
            key = ""
        slot = slot.model_copy(update={"api_key": key})
    return create_llm(slot, data_dir=settings.data_dir)


class MuseAgentFactory:
    """Builds one real MuseAgent per assignment, narrowed by preset."""

    def __init__(
        self,
        settings: Settings,
        *,
        tools: ToolCollection,
        sentinel: Sentinel,
        ui: UI,
        audit: AuditLog,
        llm_for_tier: Callable[[RolePreset], BaseLLM] | None = None,
        memory: MemoryStore | None = None,
        goals: GoalStore | None = None,
        stall_policy: StallPolicy | None = None,
        on_tool_refused: Callable[[Assignment, str, str], None] | None = None,
        parent_conversation: str | None = None,
        parent_context: SentinelContext | None = None,
        cost_recorder: TaskCostRecorder | None = None,
        on_ceiling_refused: Callable[[Assignment, str, str], None] | None = None,
    ) -> None:
        self.settings = settings
        self.tools = tools
        self.sentinel = sentinel
        self.ui = ui
        self.audit = audit
        self.llm_for_tier = llm_for_tier or (
            lambda preset: _slot_llm(settings, preset, sentinel.vault)
        )
        self.memory = memory
        self.goals = goals
        self.stall_policy = stall_policy or StallPolicy(
            after_errors=settings.squad.stall_after_errors,
            max_tool_calls=settings.squad.max_tool_calls,
        )
        self.on_tool_refused = on_tool_refused
        self.on_ceiling_refused = on_ceiling_refused
        # The conversation every subtask from this factory is handed out
        # from, when the caller knows it up front. A per-call context or
        # conversation (the squad passes the one it captured at dispatch)
        # and the running task's context both take precedence over these;
        # see _parent_context.
        self.parent_conversation = parent_conversation
        self.parent_context = parent_context
        # The app's cost recorder, handed to every subtask agent so a
        # subtask's spend lands in the parent app's ledger (and its
        # budget gate answers for it) instead of the process-wide
        # fallback, which a normal startup never installs.
        self.cost_recorder = cost_recorder

    def _parent_context(
        self,
        *,
        parent_context: SentinelContext | None = None,
        parent_conversation: str | None = None,
    ) -> SentinelContext | None:
        """The parent conversation's Sentinel context for one subtask.

        The sources, in order: a snapshot handed to this call, a
        conversation named for this call (snapshotted here, from the
        Sentinel this factory shares with the parent), the factory's own
        snapshot or conversation, and the running task's context, which
        is the parent run whenever a dispatch happens inside one. None
        when no parent is known by any of them: the subtask then runs
        with only its own context, exactly as before."""
        if parent_context is not None:
            return parent_context
        named = parent_conversation or self.parent_conversation
        if named:
            return self.sentinel.snapshot_context(named)
        if self.parent_context is not None:
            return self.parent_context
        if current_task() is not None:
            return self.sentinel.snapshot_context()
        return None

    def _refused(self, assignment: Assignment, tool_name: str, detail: str) -> None:
        self.audit.record(
            "squad_tool_refused", tool=tool_name, assignment=assignment.id, detail=detail
        )
        if self.on_tool_refused is not None:
            self.on_tool_refused(assignment, tool_name, detail)

    def _ceiling_refused(self, assignment: Assignment, tool_name: str, detail: str) -> None:
        self.audit.record(
            "squad_ceiling_refused", tool=tool_name, assignment=assignment.id, detail=detail
        )
        if self.on_ceiling_refused is not None:
            self.on_ceiling_refused(assignment, tool_name, detail)

    def __call__(
        self,
        preset: RolePreset,
        assignment: Assignment,
        *,
        parent_context: SentinelContext | None = None,
        parent_conversation: str | None = None,
    ) -> SubtaskRun:
        watch = StallWatch(self.stall_policy)
        face = read_only_face(self.tools) if preset.read_only else self.tools
        tracked = ToolCollection(
            *[
                _TrackedTerminate(tool, watch)
                if isinstance(tool, Terminate)
                else _TrackedTool(tool, watch)
                for tool in face
            ]
        )
        ceiling = _frozen_ceiling(assignment)
        sentinel: Any = self.sentinel
        if preset.read_only or ceiling is not None:
            sentinel = _GuardedSentinel(
                self.sentinel,
                read_only=preset.read_only,
                ceiling=ceiling,
                on_refusal=lambda tool_name, detail: self._refused(assignment, tool_name, detail),
                on_ceiling_refusal=lambda tool_name, detail: self._ceiling_refused(
                    assignment, tool_name, detail
                ),
            )
        context = self._parent_context(
            parent_context=parent_context, parent_conversation=parent_conversation
        )
        if context is not None:
            # Carry the parent's taint into the subtask's own conversation
            # now, and keep the snapshot and the parent link on the agent:
            # the agent hands both to the Sentinel at begin_task, so taint
            # the parent picks up while the subtask runs counts too. The
            # assignment id stays the conversation id, so the cost ledger
            # still records the subtask's calls under the assignment.
            self.sentinel.inherit_context(context, assignment.id)
        agent = MuseAgent(
            self.settings,
            self.llm_for_tier(preset),
            tracked,
            sentinel,
            self.ui,
            self.audit,
            memory=self.memory,
            goals=self.goals,
            conversation_id=assignment.id,
            parent_conversation_id=context.conversation if context is not None else None,
            inherited_sentinel_context=context,
            cost_recorder=self.cost_recorder,
        )
        note = preset.system_prompt + "\n\n" + envelope_note(assignment.origin)
        agent.prompt_addendum = lambda: note
        return SubtaskRun(agent=agent, watch=watch)


def build_factory(
    settings: Settings,
    *,
    tools: ToolCollection,
    sentinel: Sentinel,
    ui: UI,
    audit: AuditLog,
    store: Any = None,
    **kwargs: Any,
) -> MuseAgentFactory:
    """The production factory for an executing squad.

    With the squad's store given, a read-only refusal is also written
    to the assignment's events, beside the audit line, and so is a
    ceiling refusal, under its own event kind.  Hand the result to
    ``Squad.form`` together with the store and
    ``execute=settings.squad.execute``; the server and the companion
    do not form executing squads yet, so this wiring is the caller's
    to make.
    """
    if store is not None and "on_tool_refused" not in kwargs:

        def _to_events(assignment: Assignment, tool_name: str, detail: str) -> None:
            try:
                store.append_event(assignment.id, "tool_refused", f"{tool_name}: {detail}")
            except Exception:  # noqa: BLE001 - the audit line already carries the refusal
                logger.warning("could not write a squad refusal to the ledger")

        kwargs["on_tool_refused"] = _to_events
    if store is not None and "on_ceiling_refused" not in kwargs:

        def _ceiling_to_events(assignment: Assignment, tool_name: str, detail: str) -> None:
            try:
                store.append_event(assignment.id, "ceiling_refused", f"{tool_name}: {detail}")
            except Exception:  # noqa: BLE001 - the audit line already carries the refusal
                logger.warning("could not write a squad ceiling refusal to the ledger")

        kwargs["on_ceiling_refused"] = _ceiling_to_events
    return MuseAgentFactory(settings, tools=tools, sentinel=sentinel, ui=ui, audit=audit, **kwargs)


__all__ = [
    "AgentFactory",
    "MuseAgentFactory",
    "StallPolicy",
    "StallWatch",
    "SubtaskRun",
    "build_factory",
]
