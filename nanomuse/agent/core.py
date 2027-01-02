"""The agent loop: think (LLM) → act (tools through the Sentinel) → repeat."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from nanomuse import prompts
from nanomuse.agent.context import fit_context, is_runtime_note
from nanomuse.calendar import CalendarFeeds
from nanomuse.config import LLMSettings, Settings
from nanomuse.contacts import ContactBook
from nanomuse.cost import recording as cost_recording
from nanomuse.cost.recording import TaskCostRecorder
from nanomuse.goals import GoalStore
from nanomuse.llm import budget as task_budget
from nanomuse.llm import session as llm_session
from nanomuse.llm.base import BaseLLM
from nanomuse.llm.decider import (
    DecideOutcome,
    DecideRequest,
    ScoreAnswer,
    build_decider,
    difficulty_question,
)
from nanomuse.llm.vision import keep_newest_images
from nanomuse.logger import logger
from nanomuse.memory import MemoryItem, MemoryStore
from nanomuse.persona_docs import PersonaDocStore
from nanomuse.runtime import device
from nanomuse.schema import (
    AgentState,
    Attachment,
    LLMResponse,
    Message,
    RiskLevel,
    Role,
    ToolCall,
    ToolResult,
    new_id,
)
from nanomuse.sentinel import AuditLog, Sentinel, SentinelContext
from nanomuse.skills import SkillLibrary
from nanomuse.tools.base import BaseTool, CallAssessment, ToolCollection
from nanomuse.tools.bridge import ToolBridge, build_tool_bridge
from nanomuse.tools.terminate import Terminate
from nanomuse.ui import UI

MAX_SANDBOX_WRITE_RETRIES = 2
SANDBOX_WRITE_RETRY_DELAYS = (0.2, 0.5)

# Notes this runtime adds to its own history. A session saved by an older version
# carries them without ``meta["internal"]``; loading it marks them from their text.
_SCREENSHOT_NOTE = "[The screenshot that goes with the tool result above.]"
_EMPTY_REPLY_NUDGE = "(Your reply was empty. Continue the task, or call `terminate` if it is done.)"
_REASONING_ONLY_NUDGE = (
    "(Your reply contained only internal thinking with no visible answer. "
    "Write your final response directly outside thinking tags.)"
)
_LEGACY_INTERNAL_NOTES = frozenset(
    {
        _SCREENSHOT_NOTE,
        _EMPTY_REPLY_NUDGE,
        _REASONING_ONLY_NUDGE,
        prompts.STUCK_PROMPT,
        prompts.MAX_STEPS_PROMPT,
    }
)


def _format_retry_summary(retries: list[dict[str, Any]]) -> str:
    parts = []
    for entry in retries:
        outcome = "succeeded" if entry["ok"] else f"failed: {entry['last_error']}"
        parts.append(
            f"{entry['summary']} (retried {entry['retries']} time(s) after "
            f"'{entry['first_error']}'; {outcome})"
        )
    return "[Retry summary] " + "; ".join(parts)


class Incoming:
    """A user message on its way to the agent: the text, what was attached to it, the
    language of the client's screens (a BCP-47 tag, "" when the client did not say), and,
    for *Use nanoMuse Cloud this time*, the model client this one turn runs on (``llm``)
    and its id (``model``); None and "" for a turn on the configured model. ``run`` is what
    set the turn going, in the relay's word (``person``, ``schedule``, ``feed``, ``goal``,
    ``hub``; docs/cloud.md "Provenance")."""

    __slots__ = ("delivery", "files", "language", "llm", "model", "run", "text")

    def __init__(
        self,
        text: str,
        files: list[Attachment] | None = None,
        language: str = "",
        llm: BaseLLM | None = None,
        model: str = "",
        delivery: str = "",
        run: str = "person",
    ):
        self.text = text
        self.files = files or []
        self.language = language
        self.llm = llm
        self.model = model
        self.delivery = delivery
        self.run = run


class MuseAgent:
    def __init__(
        self,
        settings: Settings,
        llm: BaseLLM,
        tools: ToolCollection,
        sentinel: Sentinel,
        ui: UI,
        audit: AuditLog,
        memory: MemoryStore | None = None,
        goals: GoalStore | None = None,
        calendar: CalendarFeeds | None = None,
        contacts: ContactBook | None = None,
        skills: SkillLibrary | None = None,
        session_file: Path | None = None,
        conversation_id: str | None = None,
        cost_recorder: TaskCostRecorder | None = None,
        parent_conversation_id: str | None = None,
        inherited_sentinel_context: SentinelContext | None = None,
    ):
        self.settings = settings
        self.llm = llm
        self.tools = tools
        self.sentinel = sentinel
        self.ui = ui
        self.audit = audit
        # The tool bridge's view of the collection, when [tool_bridge] turns
        # it on: the model's list is the view (a direct core plus find_tools
        # and use_tool), while self.tools stays the full collection every
        # internal probe reads. The bridge object is built once, here, and
        # follows the collection as it stands, so tools that join after
        # this point (the MCP tools of the app's start step) are reachable
        # through it and tools that leave are not; while the collection
        # does not change, the list on every call of the conversation is
        # the same bytes. None when off, and off is the default: nothing
        # about the list or the dispatch changes.
        self._bridge: ToolBridge | None = build_tool_bridge(tools, sentinel, settings)
        self.memory = memory
        self.goals = goals
        self.calendar = calendar
        self.contacts = contacts
        self.skills = skills
        self.session_file = session_file
        # The cost recorder of the app this agent belongs to, when the
        # app built one.  It is the only recorder this agent feeds or
        # is gated by; without one the agent falls back to the recorder
        # installed in nanomuse.cost.recording, if any.
        self.cost_recorder = cost_recorder
        # The conversation (thread) this agent is; approvals "for this conversation" are
        # bound to it and last as long as it does. Without one, each run stands alone.
        self.conversation_id = conversation_id
        # A subtask's link back to the conversation that handed it out, with the
        # Sentinel context snapshot taken there. Both go to the Sentinel at
        # begin_task, so the subtask is judged with the parent conversation's
        # taint, not as a fresh, clean conversation. Empty and None for an
        # ordinary agent, which is every agent except a squad subtask.
        self.parent_conversation_id = parent_conversation_id
        self.inherited_sentinel_context = inherited_sentinel_context
        # The id model calls carry for a vendor that wants one per conversation (OpenCode Go):
        # the thread's, else one of this agent's own for as long as it lives.
        self.session_id = conversation_id or llm_session.new_fallback()
        # the id the record keeps the latest model call under and where it was kept
        # (``cloud`` or ``own``; ""/"" before the first), for the notes about the turn
        self.last_call: tuple[str, str] = ("", "")
        self.messages: list[Message] = []
        self.state = AgentState.IDLE
        self.turns = 0
        self.last_retry_summary = ""
        self.last_stop_reason = ""
        self.last_turn_calls: list[dict[str, Any]] = []
        # Optional queue of user messages that arrive *while* a run is in progress (the app
        # lets you interrupt or pile on requests). They are folded into the conversation
        # before the next model call instead of waiting for the current run to finish.
        self.inbox: asyncio.Queue[str | Incoming] | None = None
        self._told_no_vision = False
        # Include the selected provider and endpoint, not just the model name.
        self._built_escalated: tuple[str, BaseLLM] | None = None
        self.last_budget: dict[str, Any] = {}
        self._task_start = 0
        # The language of the screens the person reads this conversation on, from the latest
        # message that said (a BCP-47 tag); the language rule names it ahead of the script
        # of one message. "" means no client has said, and the script decides.
        self.ui_language = ""
        # Words for this conversation alone, read when the system prompt is built (the first
        # conversation's phase, nanomuse/server/firstrun.py); None or "" adds nothing.
        self.prompt_addendum: Callable[[], str] | None = None

    def _drain_inbox(self) -> int:
        if self.inbox is None:
            return 0
        count = 0
        while not self.inbox.empty():
            # a look at the head before taking it: what must run as a turn of its own stays
            item = self.inbox._queue[0]  # type: ignore[attr-defined]
            incoming = item if isinstance(item, Incoming) else Incoming(item)
            if (
                incoming.llm is not None
                or incoming.model
                or incoming.delivery
                or (self.settings.sentinel.mode == "unattended_local" and incoming.run != "person")
            ):
                # A one-turn client belongs to the queued turn, not to the run that happens
                # to be in progress, and scheduled work (a reminder, a routine, a trigger)
                # is a background run with a purpose of its own that acknowledges its
                # source when it ends. A non-local request also needs its own approval scope.
                break
            try:
                self.inbox.get_nowait()
            except asyncio.QueueEmpty:  # pragma: no cover
                break
            if incoming.language:
                self.ui_language = incoming.language
            text = self._expand_skill(incoming.text)
            self.messages.append(self.user_message(text, incoming.files))
            self.audit.record("user_message", content=text, interjected=True)
            count += 1
        return count

    def _expand_skill(self, text: str) -> str:
        """A message that opens with a skill's slash command (``/weekly-review …``) gets
        the skill's instructions, whether it starts a turn or is folded into one already
        running."""
        if self.skills is not None and "skills" in self.tools:
            return self.skills.expand(text)
        return text

    def user_message(self, text: str, files: list[Attachment] | None = None) -> Message:
        """The user's message as the model gets it: the text, a line per attached file
        (path and what it is), and the pictures as images when the model takes them."""
        if not files:
            return Message(
                role=Role.USER,
                content=text,
                meta={"user_request": True, "request_id": new_id("message")},
            )
        lines = [f"- {a.path} ({a.describe()})" for a in files]
        note = "[Attached files]\n" + "\n".join(lines)
        if any(a.kind != "image" for a in files):
            note += "\nRead them with `files` action=read."
        content = f"{text}\n\n{note}" if text.strip() else note
        workspace = Path(self.settings.agent.workspace).expanduser()
        images = [str(workspace / a.path) for a in files if a.kind == "image"]
        return Message(
            role=Role.USER,
            content=content,
            images=images or None,
            meta={"user_request": True, "request_id": new_id("message")},
        )

    # ------------------------------------------------------------------ prompt
    def sandbox_note(self) -> str:
        """How commands run, from the shell tool's sandbox (the tools own it)."""
        shell = self.tools.get("shell")
        box = getattr(shell, "sandbox", None)
        if box is not None and box.active:
            note = box.describe().replace("Commands run", "Commands (shell, python_execute) run")
            if box.blocks_network:
                note += (
                    " Commands that need the network say so by what they run (curl, pip, git, a "
                    "URL, a script that imports requests …); otherwise pass network=true."
                )
            return note
        return "Commands (shell, python_execute) run in the workspace with a scrubbed environment."

    def skills_section(self) -> str:
        """The index of skills — names and descriptions; the tool has the instructions."""
        lib = self.skills
        if lib is None or "skills" not in self.tools:
            return ""
        index = lib.index()
        if not index:
            return ""
        return prompts.SKILLS_SECTION.format(items=index)

    def phone_section(self) -> str:
        """The phone, when GUI operation is on: connected or not, and what is on it."""
        task = self.tools.get("phone_task")
        link = getattr(task, "link", None)
        if task is None or link is None:
            return ""
        device = link.device
        if device is None:
            status = (
                "- GUI operation is on, but no phone is connected right now: the `phone_*` tools "
                "will fail until the user opens the nanoMuse app on the phone (or the MobileGym "
                "module). Say so if a step needs the phone."
            )
        else:
            apps = device.app_list()
            status = f"- The user's phone is connected: {device.name} ({device.platform})."
            if apps:
                status += f" Apps on it: {apps}."
        return prompts.PHONE_SECTION.format(status=status)

    def device_section(self) -> str:
        """The phone this runs on, when its capabilities are there as `device__*` tools."""
        from nanomuse.runtime import DEVICE_PREFIX

        names = sorted(
            t.name[len(DEVICE_PREFIX) :] for t in self.tools if t.name.startswith(DEVICE_PREFIX)
        )
        if not names:
            return ""
        return prompts.DEVICE_SECTION.format(tools=", ".join(names))

    def computer_section(self) -> str:
        """This computer's screen, when the hands are on: available or not, and what is in front.
        On a computer with the hands off, one line saying where the switch is — so a request
        for a desktop application gets the way to it, not a shrug."""
        task = self.tools.get("computer_task")
        link = getattr(task, "link", None)
        if task is None or link is None:
            if device() is None and not self.settings.hands.enabled:
                return prompts.COMPUTER_OFF_SECTION
            return ""
        status = link.status() if hasattr(link, "status") else {}
        if not status.get("available", True):
            reason = status.get("reason") or "no backend"
            status_line = (
                "- The hands are turned on, but they cannot drive this computer right now "
                f"({reason}): the `computer_*` tools will fail. Say so if a step needs the screen."
            )
        else:
            last = link.last_screen
            status_line = (
                f"- The hands can drive this computer ({status.get('backend') or 'hands'} on "
                f"{link.device.platform}, screen {link.device.width}×{link.device.height})."
            )
            if last is not None and last.title:
                status_line += f" In front last time: {last.title}."
        return prompts.COMPUTER_SECTION.format(status=status_line)

    def devices_section(self) -> str:
        """The user's other devices, when this computer is on the hub (the `devices` tool)."""
        tool = self.tools.get("devices")
        hub = getattr(tool, "hub", None)
        if tool is None or hub is None:
            return ""
        others = hub.others()
        if not getattr(hub, "client", None) or not hub.client.connected.is_set():
            status = (
                "- This computer is not connected to the nanoMuse hub right now, so the other "
                "devices cannot be reached; say so if a step needs one."
            )
        elif not others:
            status = (
                f"- This computer is on the hub as “{hub.device_name}”; no other device of the "
                "user's has joined yet."
            )
        else:
            listed = ", ".join(
                f"{d.get('name')} ({d.get('kind') or 'device'}, "
                f"{'online' if d.get('online') else 'offline'})"
                for d in others
            )
            status = f"- This computer is “{hub.device_name}”. Other devices: {listed}."
        return prompts.DEVICES_SECTION.format(status=status)

    def contacts_note(self) -> str:
        """One line on the address book, when there is one (the tool does the looking up)."""
        book = self.contacts
        if book is None or "contacts" not in self.tools or not book.configured:
            return ""
        n = len(book)
        return (
            f"- Address book: {n} {'person' if n == 1 else 'people'}; look someone up with "
            "`contacts` before writing to them; never guess an address\n"
        )

    async def recall_for(self, user_input: str) -> list[MemoryItem] | None:
        """The memories to put in the system prompt for this message — by meaning too,
        when an embedding endpoint is set up (that is the awaited part)."""
        if self.memory is None or not self.settings.memory.enabled:
            return None
        try:
            return await self.memory.relevant_async(
                user_input, limit=self.settings.memory.max_inject
            )
        except Exception as exc:  # noqa: BLE001 — recall must never stop a turn
            logger.warning("recall failed ({}); using the keyword ranking", exc)
            return self.memory.relevant(user_input, limit=self.settings.memory.max_inject)

    def language_rule(self, user_input: str) -> str:
        """The `## Language` paragraph of the system prompt. A reply language set under
        Settings wins; else the language of the client's screens when a client has said
        (``ui_language``); else the script of the message."""
        fixed = self.settings.agent.language
        if fixed not in ("", "auto"):
            return prompts.LANGUAGE_FIXED.format(language=fixed)
        detected = prompts.detect_language(user_input)
        ui = prompts.language_name(self.ui_language)
        if ui:
            return prompts.LANGUAGE_UI.format(language=ui, detected=detected)
        return prompts.LANGUAGE_AUTO.format(detected=detected)

    def build_system_prompt(
        self, user_input: str, memories_: list[MemoryItem] | None = None
    ) -> str:
        """``memories_`` is what ``recall_for`` returned; without it the keyword ranking is
        used on the spot."""
        a = self.settings.agent
        language_rule = self.language_rule(user_input)
        memories = ""
        if self.memory is not None and self.settings.memory.enabled:
            items = (
                memories_
                if memories_ is not None
                else self.memory.relevant(user_input, limit=self.settings.memory.max_inject)
            )
            if items:
                memories = prompts.MEMORY_SECTION.format(
                    items="\n".join(f"- {m.render()}" for m in items)
                )
                if self.turns <= 1:
                    memories += prompts.MEMORY_OPENING_NOTE
        goals = ""
        if self.goals is not None:
            active = self.goals.list("active")[:5]
            if active:
                lines = []
                for g in active:
                    nxt = g.next_step
                    bits = [f"progress {g.progress}"]
                    if g.category:
                        bits.append(g.category)
                    if g.due:
                        bits.append(f"due {g.due}" + (", overdue" if g.overdue else ""))
                    if nxt:
                        bits.append(f"next: {nxt.idx}. {nxt.title}")
                    if g.proposal:
                        bits.append("a plan change is awaiting the user's answer")
                    lines.append(f"- {g.id}: {g.title} ({', '.join(bits)})")
                goals = prompts.GOALS_SECTION.format(items="\n".join(lines))
        calendar = ""
        if self.calendar is not None and self.calendar.configured:
            # today and tomorrow, from the cache — the tool fetches when more is needed
            today = datetime.now(self.calendar.tz).date()
            events = self.calendar.agenda(today, 2)
            calendar = prompts.CALENDAR_SECTION.format(
                items=self.calendar.render(events, today)
                if events
                else "(nothing on the calendar today or tomorrow)"
            )
        profile = (
            prompts.USER_PROFILE_SECTION.format(profile=a.user_profile.strip())
            if a.user_profile.strip()
            else ""
        )
        extra = (
            f"\n## Additional instructions\n{a.instructions.strip()}\n"
            if a.instructions.strip()
            else ""
        )
        if self.settings.sentinel.mode in ("unattended_local", "unattended"):
            extra += (
                "\n## Unattended safety level\n"
                "Unattended mode skips routine permission cards for eligible local actions, so "
                "make routine choices without interrupting. Never use `ask_user` or request "
                "approval. Skip blocked steps and explain what could not be completed. "
                "Only a local person can take over the screen, and only for missing sign-in "
                "details or a verification code. Use `hand_over` with a short, explicit login "
                "reason. Never request a password or code in chat, or use a hand-over to ask "
                "for payment, permissions or ordinary choices. Never save credentials.\n"
            )
        has_profile_doc = any(t.name == "profile_doc" for t in self.tools)
        docs_text = PersonaDocStore(self.settings.data_dir).render_prompt_sections(
            include_routing=has_profile_doc
        )
        if docs_text:
            extra += f"\n{docs_text}\n"
        addendum = (self.prompt_addendum() if self.prompt_addendum is not None else "").strip()
        if addendum:
            extra += f"\n## This conversation\n{addendum}\n"
        return prompts.SYSTEM_PROMPT.format(
            name=a.name,
            language_rule=language_rule,
            now=datetime.now().astimezone().strftime("%Y-%m-%d %H:%M (%A, UTC%z)"),
            workspace=str(a.workspace.resolve()),
            sentinel_mode=self.settings.sentinel.mode,
            sandbox=self.sandbox_note(),
            contacts=self.contacts_note(),
            tool_names=", ".join(
                self._bridge.names() if self._bridge is not None else [t.name for t in self.tools]
            ),
            user_profile=profile,
            memories=memories,
            goals=goals
            + calendar
            + self.device_section()
            + self.phone_section()
            + self.computer_section()
            + self.devices_section()
            + self.skills_section(),
            extra=extra,
        )

    # ------------------------------------------------------------------ context window
    @staticmethod
    def _is_user_turn(message: Message) -> bool:
        """A real person's message, not a note this runtime added to its own history."""
        return message.role == Role.USER and not is_runtime_note(message)

    def _mark_legacy_internal_notes(self) -> None:
        """Older sessions saved these notes without the marker that keeps them out of
        the window's start. They are matched by exact text and left out when a
        ``user_request`` marker says the person sent the same words."""
        for message in self.messages:
            if (
                message.role == Role.USER
                and message.content in _LEGACY_INTERNAL_NOTES
                and not message.meta.get("user_request")
                and not is_runtime_note(message)
            ):
                message.meta["internal"] = True

    def context_messages(self) -> list[Message]:
        """The window the model sees: the newest ``max_context_messages`` (never starting
        inside a tool exchange), with pictures only on the newest ``max_context_images``
        image-bearing messages — a hands session would otherwise send every screenshot of
        the run on every step (C9). Copies where a picture was dropped; the history itself
        keeps them."""
        limit = self.settings.agent.max_context_messages
        msgs = self.messages
        if len(msgs) <= limit:
            window = list(msgs)
        else:
            cutoff = len(msgs) - limit
            # Never start in the middle of a tool exchange: advance to the next user message.
            # The step-limit wrap-up prompt is not a boundary: cutting there would leave the
            # next turn only the wrap-up, none of the work it sums up.
            while cutoff < len(msgs) and not self._is_user_turn(msgs[cutoff]):
                cutoff += 1
            if cutoff >= len(msgs) or not any(self._is_user_turn(m) for m in msgs[cutoff + 1 :]):
                # A single long turn can fill the window, and after one the next user
                # message is the only boundary left: cutting there would leave the model
                # nothing of the work before it. Keep the newest messages instead, with the
                # leading tool exchange whole, even if that takes a few over the limit.
                cutoff = slice(-limit, None).indices(len(msgs))[0]
                while 0 < cutoff < len(msgs) and (
                    msgs[cutoff].role == Role.TOOL or is_runtime_note(msgs[cutoff])
                ):
                    cutoff -= 1
            window = list(msgs[cutoff:])
        return keep_newest_images(window, self.settings.agent.max_context_images)

    # ------------------------------------------------------------------ stuck detection
    def _is_stuck(self) -> bool:
        # This turn only: asking for the same thing again in a new message is not a loop.
        turn = self.messages[self._task_start :]
        assistants = [m for m in turn if m.role == Role.ASSISTANT][-3:]
        if len(assistants) < 3:
            return False

        def sig(m: Message) -> str:
            calls = [(tc.function.name, tc.function.arguments) for tc in (m.tool_calls or [])]
            return json.dumps([m.content, calls], ensure_ascii=False, sort_keys=True)

        return len({sig(m) for m in assistants}) == 1

    # ------------------------------------------------------------------ decision layer
    def _run_model_name(self) -> str:
        """The model the current client runs, named the way run()'s cost
        accounting names it: the client's own settings first, the
        configured [llm] model next, the client's label last."""
        return str(
            getattr(getattr(self.llm, "settings", None), "model", None)
            or self.settings.llm.model
            or getattr(self.llm, "name", "")
        )

    def _escalated_client(self, selected: LLMSettings, model: str) -> BaseLLM | None:
        """The client for ``model`` on the run's selected provider slot.

        ``selected`` is the slot the current client runs on, the same
        slot scoring uses, so the stronger model goes to the provider
        the person picked for this turn and not to the configured
        default.  The cache key hashes the whole slot (provider,
        endpoint, key and the rest), so switching providers under the
        same model name builds a fresh client instead of reusing the
        previous provider's; the hash is only ever compared, never
        logged.  None when the slot cannot answer or the build fails;
        active routing then routes nothing, which the caller logs.
        Building a client places no call, so building it before the
        decision costs nothing when the score does not escalate.
        """
        slot = selected.model_copy(deep=True, update={"model": model})
        key = hashlib.sha256(slot.model_dump_json().encode()).hexdigest()
        if self._built_escalated is not None and self._built_escalated[0] == key:
            return self._built_escalated[1]
        # Never cache failures. A sign-in or a provider outage may resolve between turns
        # without changing the selected slot.
        self._built_escalated = None
        try:
            from nanomuse.llm.factory import create_llm, llm_ready
            from nanomuse.vault.vault import PLACEHOLDER_RE

            if PLACEHOLDER_RE.search(slot.api_key) or not llm_ready(
                slot, data_dir=self.settings.data_dir
            ):
                return None
            client = create_llm(slot, data_dir=self.settings.data_dir)
        except Exception:  # noqa: BLE001 - an unbuildable upgrade is no upgrade
            logger.warning("decider escalated client could not be built")
            return None
        self._built_escalated = (key, client)
        return client

    def _routing_plan(
        self,
        outcome: DecideOutcome,
        *,
        escalated_client: BaseLLM | None,
        escalated_model: str,
        current_model: str,
    ) -> dict[str, Any]:
        """What active mode does with one outcome, as decision log fields.

        Pure in the outcome and the names it is handed, so the log
        line (written by annotate, inside decide) and the swap after
        decide returns always agree.  The run escalates only when the
        probability mass on the levels centred at or above the
        threshold reaches the threshold itself, an escalated model is
        configured, it is not the model already running, and its
        client built.

        ``acted`` here is not ``would_choose`` restated: that field
        only compares the weighted score with the threshold, while
        acting also needs the escalated-level mass (``p_escalate``)
        to reach the threshold and a usable escalated client.  The
        two can therefore differ in either direction, and shadow mode
        logs ``would_choose`` with no ``acted`` at all.
        """
        cfg = self.settings.decider
        fields: dict[str, Any] = {"mode": cfg.mode, "acted": False, "model": current_model}
        answers = outcome.answers or []
        first = answers[0] if answers else None
        if not isinstance(first, ScoreAnswer):
            fields["p_escalate"] = None
            fields["inactive_reason"] = "no_decision"
            return fields
        p_escalate = first.probability_at_or_above(cfg.threshold)
        fields["p_escalate"] = round(p_escalate, 4)
        if not escalated_model:
            fields["inactive_reason"] = "no_escalated_model"
        elif escalated_model == current_model:
            fields["inactive_reason"] = "same_model"
        elif escalated_client is None:
            fields["inactive_reason"] = "escalated_unavailable"
        elif p_escalate < cfg.threshold:
            fields["inactive_reason"] = "below_threshold"
        else:
            fields["acted"] = True
            fields["model"] = escalated_model
        return fields

    async def _decider_route(self, user_input: str) -> BaseLLM | None:
        """The decision layer's one question per run: how hard is this task.

        Only with ``[decider] enabled``; with it off this returns before
        anything is built or called.  The answer is written to the
        decision log with the tier it picked at the configured
        threshold.  In shadow mode that is all that happens: the run's
        model, tools and budget are exactly as they would have been.
        In active mode a confident hard score also swaps this run's
        client for the escalated one, and this returns the original
        client so the caller restores it when the run ends; the
        run's cost entry then names the model that actually ran,
        because run() reads it from the client in place.  Subtask
        agents built by the squad factory are MuseAgents too and
        take the same path.  The decider fails open on its own; this
        wrapper swallows anything else, because the layer must never
        break a task.
        """
        cfg = self.settings.decider
        if not cfg.enabled:
            return None
        try:
            # A thread can switch providers between turns or for just one turn.
            # Follow its current client, including the app's resolved model
            # slot: scoring and the escalated model both use this selected
            # provider, never the configured default behind it.
            settings = self.settings
            active = getattr(self.llm, "settings", None)
            if isinstance(active, LLMSettings):
                settings = settings.model_copy(update={"llm": active})
            decider = build_decider(settings, recorder=self.cost_recorder)
            threshold = cfg.threshold
            active_mode = cfg.mode == "active"
            current_model = self._run_model_name()
            escalated_model = cfg.escalated_model if active_mode else ""
            escalated_client = (
                self._escalated_client(settings.llm, escalated_model)
                if escalated_model and escalated_model != current_model
                else None
            )

            def annotate(outcome: DecideOutcome) -> dict[str, Any]:
                answers = outcome.answers or []
                first = answers[0] if answers else None
                if isinstance(first, ScoreAnswer):
                    tier = "escalated" if first.score >= threshold else "default"
                    fields: dict[str, Any] = {"would_choose": tier}
                else:
                    fields = {"would_choose": None}
                if active_mode:
                    fields.update(
                        self._routing_plan(
                            outcome,
                            escalated_client=escalated_client,
                            escalated_model=escalated_model,
                            current_model=current_model,
                        )
                    )
                return fields

            if self.sentinel.vault is not None:
                user_input = self.sentinel.vault.redact(user_input)
            outcome = await decider.decide(
                "task_difficulty",
                DecideRequest(
                    state=user_input[:2000],
                    questions=[difficulty_question()],
                ),
                annotate=annotate,
            )
            if active_mode:
                plan = self._routing_plan(
                    outcome,
                    escalated_client=escalated_client,
                    escalated_model=escalated_model,
                    current_model=current_model,
                )
                if plan["acted"] and escalated_client is not None:
                    original = self.llm
                    self.llm = escalated_client
                    return original
            return None
        except Exception:  # noqa: BLE001 - the layer routes or observes; it never breaks a run
            logger.exception("decider routing call failed")
            return None

    # ------------------------------------------------------------------ main loop
    async def run(
        self,
        user_input: str,
        purpose: str | None = None,
        files: list[Attachment] | None = None,
        language: str = "",
        run: str = "person",
    ) -> str:
        if self.state == AgentState.RUNNING:
            raise RuntimeError("agent is already running")
        self.last_retry_summary = ""
        self.last_stop_reason = ""
        self.last_turn_calls = []
        # Reserve the agent before the first await below (the decider
        # classification): a run that arrives while that call is awaited
        # is refused by the check above, before it can reset this run's
        # budget or request boundary. A failure before _run takes over
        # hands the state back, so a refused or cancelled attempt leaves
        # the agent as it was.
        reserved_from = self.state
        self.state = AgentState.RUNNING
        swapped_from: BaseLLM | None = None
        try:
            # The cost gate's hard mode refuses here, before any work or spend;
            # a no-op unless this agent's recorder (or, for an agent built
            # without one, the fallback recorder) has a hard gate.
            if self.cost_recorder is not None:
                self.cost_recorder.preflight()
            else:
                cost_recording.preflight()
            # Active decider routing may swap this run's client for the
            # escalated one; swapped_from is the original client, restored
            # in the finally below, after the cost entry has named the
            # model that actually ran. Shadow mode only logs.
            swapped_from = await self._decider_route(user_input)
        except BaseException:
            self.state = reserved_from
            raise
        token = task_budget.begin(self.settings.agent.budget, inherit=False)
        budget = task_budget.current()
        assert budget is not None
        self._task_start = len(self.messages)
        deadline = asyncio.timeout(self.settings.agent.budget.max_seconds or None)
        try:
            async with deadline:
                return await self._run(
                    user_input, purpose=purpose, files=files, language=language, run=run
                )
        except (task_budget.BudgetExceeded, TimeoutError) as exc:
            if isinstance(exc, TimeoutError) and not deadline.expired():
                raise
            reason = exc.reason if isinstance(exc, task_budget.BudgetExceeded) else "time"
            budget.stopped = reason
            self.last_stop_reason = f"budget:{reason}"
            reply_language = language or self.ui_language or self.settings.agent.language
            if reply_language in ("", "auto"):
                reply_language = "zh" if prompts.detect_language(user_input) == "Chinese" else "en"
            final = task_budget.BudgetExceeded(reason).message(reply_language)
            if self.last_retry_summary:
                final = f"{final}\n\n{self.last_retry_summary}"
            self._repair_dangling_tool_calls(reason=final)
            self.messages.append(Message.assistant(final))
            self.ui.on_assistant_message(final, None)
            self.state = AgentState.FINISHED
            self._save_session()
            return final
        finally:
            try:
                self.last_budget = budget.snapshot()
                # Feed the cost ledger from the real run; bookkeeping only, so a
                # ledger failure never reaches the finished task.
                try:
                    # The ledger names the model that ran: the one in
                    # the llm's own settings.  The client's ``name`` is
                    # the wrapper's label (the prompt adapter's is
                    # "prompt_tools"), never a model id, so it is only
                    # a last resort: pricing by it missed every real
                    # model and recorded zero costs.  The snapshot's
                    # per-model split is what the recorder prices when
                    # nested calls ran on other models; this name is
                    # the task's own model and the fallback for a
                    # snapshot without a split.
                    model = self._run_model_name()
                    if self.cost_recorder is not None:
                        self.cost_recorder.record_finished_task(
                            task_id=self.conversation_id or self.session_id,
                            model=model,
                            snapshot=self.last_budget,
                        )
                    else:
                        cost_recording.record_finished_task(
                            task_id=self.conversation_id or self.session_id,
                            model=model,
                            snapshot=self.last_budget,
                        )
                except Exception:
                    logger.exception("cost ledger recording failed")
                # a line in the audit log when a budget is in force or was reached; a task
                # with no limits set leaves the log as it was
                if budget.limited or budget.stopped:
                    self.audit.record("task_budget", **self.last_budget)
            finally:
                if swapped_from is not None:
                    self.llm = swapped_from
                task_budget.end(token)

    def _previous_requests(self) -> list[Message]:
        """The requests of the turn before this one. "Carry on" or "send that report" means
        nothing once a long turn has pushed them out of the window."""
        earlier = self.messages[: self._task_start]
        starts = [i for i, m in enumerate(earlier) if m.meta.get("turn_start")]
        if not starts:
            # history saved before turns were marked: its last request
            return [m for m in earlier if m.meta.get("user_request")][-1:]
        return [m for m in earlier[starts[-1] :] if m.meta.get("user_request")]

    def _request_context(
        self,
        system_prompt: str,
        tools: list[dict[str, Any]] | None,
        tail: Message | None = None,
    ) -> list[Message]:
        window = self.context_messages()
        protected = self._previous_requests() + [
            m for m in self.messages[self._task_start :] if m.meta.get("user_request")
        ]
        # A long turn pushes the request out of the message window; without it the model
        # forgets what it was asked and guesses, so it stays in view whatever the limits,
        # and so do the previous turn's.
        present = {rid for m in window if (rid := m.meta.get("request_id")) is not None}
        window = [m for m in protected if m.meta.get("request_id") not in present] + window
        if tail:
            window.append(tail)
        # pinned requests may carry pictures: the cap counts them too
        window = keep_newest_images(window, self.settings.agent.max_context_images)
        window = fit_context(
            [Message.system(system_prompt), *window],
            tools,
            self.settings.agent.max_context_tokens,
            protected,
        )
        while True:
            visible = {call.id for message in window for call in message.tool_calls or []}
            ledger = self._task_ledger(visible)
            if ledger is None:
                return window
            # The note can evict another exchange. Recompute from the retained window
            # until the action IDs stop changing; removed messages never reenter.
            position = len(window) - 1 if tail is not None and window[-1] is tail else len(window)
            candidate = window[:position] + [ledger] + window[position:]
            fitted = fit_context(
                candidate,
                tools,
                self.settings.agent.max_context_tokens,
                protected + [ledger],
            )
            remaining = {call.id for message in fitted for call in message.tool_calls or []}
            if remaining == visible:
                return fitted
            window = [message for message in fitted if message is not ledger]

    def _task_ledger(self, visible: set[str]) -> Message | None:
        """The sensitive actions and file writes whose calls are no longer in view.
        Out of the window, the model sends the same mail again. Files
        read are left out: listing their names did not cut rereads."""
        pending: dict[str, tuple[int, Any]] = {}
        succeeded: list[tuple[int, Any]] = []
        for index, message in enumerate(self.messages):
            if message.role == Role.ASSISTANT:
                for call in message.tool_calls or []:
                    pending[call.id] = (index, call)
            elif message.role == Role.TOOL and message.tool_call_id in pending:
                entry = pending.pop(message.tool_call_id)
                if message.meta.get("tool_ok") is True and message.tool_call_id not in visible:
                    succeeded.append(entry)

        done: list[str] = []
        for _, call in sorted(succeeded, key=lambda entry: entry[0]):
            tool = self.tools.get(call.name)
            if tool is None:
                continue
            args = call.arguments
            action = args.get("action") if call.name == "files" else None
            try:
                assessment = tool.assess(args)
                risk, summary = assessment.risk, assessment.summary
            except Exception:  # noqa: BLE001
                risk, summary = tool.risk, tool.name
            if risk == RiskLevel.SENSITIVE or action in ("write", "append"):
                done.append(summary)
        if not done:
            return None
        lines = ["[Runtime note, not from the user] Earlier in this conversation, out of view now:"]
        lines.append("Done:")
        if len(done) > 60:
            lines.append(f"({len(done) - 60} older actions omitted)")
        lines.extend(f"- {summary}" for summary in done[-60:])
        lines.append("Do not repeat an action listed as done unless the user asks for it again.")
        return Message.user("\n".join(lines))

    async def _ask_model(
        self, context: list[Message], tools: list[dict[str, Any]] | None
    ) -> LLMResponse:
        """One reply, for a step and for the wrap-up at the step limit alike."""
        response = await task_budget.ask(
            self.llm,
            context,
            tools=tools,
            on_delta=self.ui.on_text_delta,
            on_reasoning_delta=self.ui.on_reasoning_delta,
        )
        if response.finish_reason == "length" and not response.content and not response.tool_calls:
            # the model thought until the budget ran out (reasoning models do on a
            # hard step): the same call once more, with room to think and answer
            logger.info("reply cut off before it began; asking again with more room")
            response = await task_budget.ask(
                self.llm,
                context,
                tools=tools,
                on_delta=self.ui.on_text_delta,
                on_reasoning_delta=self.ui.on_reasoning_delta,
                max_tokens=self.llm.roomier_max_tokens(),
            )
        if response.request_id:
            self.last_call = (response.request_id, response.turn_source)
        return response

    async def _run(
        self,
        user_input: str,
        purpose: str | None = None,
        files: list[Attachment] | None = None,
        language: str = "",
        run: str = "person",
    ) -> str:
        """One task: a user message (or a background prompt) worked to completion.

        ``purpose`` is what approval cards show as the reason for an action; it defaults
        to the message itself. ``files`` are the attachments that came with the message.
        ``language`` is the BCP-47 tag of the client's screens when the client sent one;
        it is remembered for the conversation and names the reply language ahead of the
        script of the message. ``run`` is what set the turn going (``person`` by default;
        ``schedule``, ``feed``, ``goal``, ``hub`` for the runs nobody typed), told to the
        relay with every call of the turn. Task-scoped approvals end when this call returns.
        """
        # run() reserved the agent before its first await, so the state is
        # already RUNNING when this call is handed the run; the assignment
        # is this run taking ownership, not a second check.
        self.state = AgentState.RUNNING
        self.turns += 1
        final: str | None = None
        turn_retries: list[dict[str, Any]] = []
        task_token: Any = None
        session_token: Any = None
        turn_token: Any = None
        try:
            if language:
                self.ui_language = language
            user_input = self._expand_skill(user_input)
            request = self.user_message(user_input, files)
            request.meta["turn_start"] = True
            self.messages.append(request)
            attached = {"files": [a.path for a in files]} if files else {}
            self.audit.record("user_message", content=user_input, **attached)
            system_prompt = self.build_system_prompt(user_input, await self.recall_for(user_input))
            tool_params = (
                self._bridge.params() if self._bridge is not None else self.tools.to_params()
            )
            step = 0
            empty_replies = 0
            task_token = self.sentinel.begin_task(
                purpose or user_input,
                conversation=self.conversation_id,
                execution_llm=self.llm,
                run=run,
                parent_conversation=self.parent_conversation_id,
                inherited_context=self.inherited_sentinel_context,
            )
            session_token = llm_session.enter(self.session_id)
            turn_token = llm_session.begin_turn(run, self.turns)
            while step < self.settings.agent.max_steps:
                step += 1
                if self._drain_inbox():
                    logger.debug("folded queued user message(s) into the running turn")
                    empty_replies = 0  # a new message deserves its own second try
                    # the language rule and the memory section follow the latest message
                    latest = self.messages[-1].content or ""
                    system_prompt = self.build_system_prompt(latest, await self.recall_for(latest))
                context = self._request_context(system_prompt, tool_params)
                response = await self._ask_model(context, tool_params)
                if self.llm.vision_available is False and not self._told_no_vision:
                    if any(m.images for m in self.messages if m.role == Role.USER):
                        self._told_no_vision = True
                        self.ui.warn(
                            "This model does not take images, so the picture was described to "
                            "it by name only. It stays in the workspace; a model with vision "
                            "(Settings → Connections) would see it."
                        )
                assistant = response.to_message()
                assistant.meta.update({"step": step, "usage": response.usage})
                self.messages.append(assistant)
                self.ui.on_assistant_message(response.content, response.reasoning)
                self.audit.record(
                    "assistant_message",
                    step=step,
                    content=response.content or "",
                    tool_calls=[tc.function.name for tc in response.tool_calls],
                    usage=response.usage,
                )

                if not response.tool_calls:
                    if response.content and response.content.strip():
                        final = response.content
                        self.last_stop_reason = "normal"
                        break
                    empty_replies += 1
                    if empty_replies >= 2:
                        if response.reasoning and response.reasoning.strip():
                            final = response.reasoning.strip()
                            self.ui.on_text_delta(final)
                            self.last_stop_reason = "normal"
                        else:
                            final = ""
                            self.last_stop_reason = "empty_reply"
                        break
                    nudge = (
                        _REASONING_ONLY_NUDGE
                        if response.reasoning and response.reasoning.strip()
                        else _EMPTY_REPLY_NUDGE
                    )
                    nudge_message = Message.user(nudge)
                    nudge_message.meta["internal"] = True
                    self.messages.append(nudge_message)
                    continue

                empty_replies = 0  # only replies in a row count, and this one asked for a tool
                stop = False
                batch_failed = False
                pictures: list[str] = []
                for call in response.tool_calls:
                    budget = task_budget.current()
                    if budget is not None:
                        budget.check()
                    tool = self.tools.get(call.name)
                    if tool is None and self._bridge is not None:
                        # a call to one of the bridge's own tools, which live
                        # in the view, not in the collection itself
                        tool = self._bridge.get(call.name)
                    if (
                        batch_failed
                        and isinstance(tool, Terminate)
                        and call.arguments.get("status") != "failure"
                    ):
                        # The model wrote this summary before it could see the failure. The
                        # step may not matter to the task, so the model reads the results
                        # and decides again; nothing after `terminate` runs either.
                        self._repair_dangling_tool_calls(
                            reason="Not run: a tool failed in this same reply, before you "
                            "could see its result. Read the results above, then continue the "
                            "task or call `terminate` again."
                        )
                        break
                    assessment = None
                    if tool is None:
                        summary = f"{call.name}(?)"
                    elif "__raw__" in call.arguments:
                        raw = str(call.arguments["__raw__"])
                        summary = f"{call.name}: arguments cut off ({len(raw)} chars)"
                    else:
                        try:
                            assessment = tool.assess(call.arguments)
                            summary = assessment.summary
                        except Exception as exc:  # noqa: BLE001
                            # the gate's assess will fail the same way, as a tool result
                            summary = f"{call.name}: bad arguments ({type(exc).__name__})"
                    self.ui.on_tool_call(call, summary)
                    call_entry: dict[str, Any] = {
                        "call_id": call.id,
                        "tool": call.name,
                        "ok": None,
                        "blocked": False,
                    }
                    self.last_turn_calls.append(call_entry)
                    if tool is None:
                        result = ToolResult.fail(
                            f"unknown tool '{call.name}'. Available tools: "
                            + ", ".join(
                                self._bridge.names()
                                if self._bridge is not None
                                else [t.name for t in self.tools]
                            )
                        )
                    else:
                        result, retry_info = await self._execute_with_bounded_retry(
                            call, tool, assessment, summary
                        )
                        if retry_info is not None:
                            turn_retries.append(retry_info)
                    self.ui.on_tool_result(call, result)
                    call_entry["ok"] = result.ok
                    call_entry["blocked"] = result.blocked
                    if not result.ok:
                        batch_failed = True
                    tool_message = Message.tool(result.for_model(), call.id, call.name)
                    tool_message.meta["tool_ok"] = result.ok  # read by the task ledger
                    self.messages.append(tool_message)
                    if result.images:
                        pictures.extend(result.images)
                    if result.stop:
                        final = result.output
                        given = call.arguments.get("summary")
                        if (
                            isinstance(tool, Terminate)
                            and result.ok
                            and not (isinstance(given, str) and given.strip())
                            and (response.content or "").strip()
                        ):
                            # the model wrote its answer beside the call and left the summary out
                            final = response.content
                        self.last_stop_reason = (
                            "terminate_failure"
                            if call.name == "terminate"
                            and call.arguments.get("status") == "failure"
                            else "normal"
                        )
                        stop = True
                        break
                if stop:
                    # Keep tool_calls/tool-result parity if the model bundled another call after terminate.
                    self._repair_dangling_tool_calls(reason="Skipped after terminate.")
                    break
                if (
                    pictures
                    and self.llm.vision_available is not False
                    and self.settings.llm.vision != "off"
                ):
                    # A tool result cannot carry an image, so the picture (the phone's screen)
                    # follows as a user message; models without vision get the text alone.
                    screenshot = Message.user(_SCREENSHOT_NOTE, images=pictures[-2:])
                    screenshot.meta["internal"] = True
                    self.messages.append(screenshot)
                if self._is_stuck():
                    logger.warning("agent seems stuck; nudging")
                    stuck = Message.user(prompts.STUCK_PROMPT)
                    stuck.meta["internal"] = True
                    self.messages.append(stuck)
            else:
                # Step budget exhausted: ask for a wrap-up without tools.
                # The window is taken before the prompt joins the history: as the newest
                # user message it would be the cutoff, and the wrap-up would see no work.
                wrap_up = Message.user(prompts.MAX_STEPS_PROMPT)
                wrap_up.meta["wrap_up"] = True
                context = self._request_context(system_prompt, None, wrap_up)
                response = await self._ask_model(context, None)
                final = response.content or ""
                if not final.strip():
                    final = "(step limit reached)"
                reply = response.to_message()
                # No tools were offered, so nothing will answer any calls in the reply. The
                # text is saved as it is shown: some providers reject an empty reply.
                reply.tool_calls = None
                reply.content = final
                reply.meta.update({"step": step, "usage": response.usage})
                # The prompt joins the history with its reply: left behind by a failed
                # request, it would tell the next turn not to call tools.
                self.messages += [wrap_up, reply]
                self.ui.on_assistant_message(final, response.reasoning)
                self.audit.record(
                    "assistant_message",
                    step=step,
                    content=final,
                    tool_calls=[tc.function.name for tc in response.tool_calls],
                    usage=response.usage,
                    wrap_up=True,  # any calls listed here were ignored
                )
                self.last_stop_reason = "step_limit"
            self.state = AgentState.FINISHED
        except asyncio.CancelledError:
            self._repair_dangling_tool_calls(reason="Cancelled before this tool finished.")
            self.state = AgentState.IDLE
            raise
        except task_budget.BudgetExceeded:
            raise
        except Exception as exc:
            self._repair_dangling_tool_calls(
                reason=f"Tool failed unexpectedly: {type(exc).__name__}"
            )
            self.state = AgentState.ERROR
            raise
        finally:
            text = final or ""
            if turn_retries:
                note = _format_retry_summary(turn_retries)
                self.last_retry_summary = note
                text = f"{text}\n\n{note}" if text else note
                final = text
                if (
                    self.state == AgentState.FINISHED
                    and self.messages
                    and self.messages[-1].role == Role.ASSISTANT
                ):
                    existing = self.messages[-1].content or ""
                    self.messages[-1].content = f"{existing}\n\n{note}" if existing else note
            if turn_token is not None:
                llm_session.end_turn(turn_token)
            if session_token is not None:
                llm_session.leave(session_token)
            if task_token is not None:
                self.sentinel.end_task(task_token)
            self._save_session()
        return text

    async def _execute_with_bounded_retry(
        self,
        call: ToolCall,
        tool: BaseTool,
        assessment: CallAssessment | None,
        summary: str,
    ) -> tuple[ToolResult, dict[str, Any] | None]:
        """Retry only idempotent in-sandbox writes up to MAX_SANDBOX_WRITE_RETRIES,
        rechecking eligibility and routing every attempt through Sentinel."""
        result = await self.sentinel.guard(call, tool)

        identity = assessment.retry_identity if assessment is not None else None
        if (
            result.ok
            or result.blocked
            or assessment is None
            or not assessment.permits_retry(identity)
        ):
            return result, None

        first_error = result.error or "unknown error"
        retries = 0
        for retry_num in range(1, MAX_SANDBOX_WRITE_RETRIES + 1):
            try:
                fresh_assessment = tool.assess(call.arguments)
            except Exception:  # noqa: BLE001
                break
            if not fresh_assessment.permits_retry(identity):
                break
            budget = task_budget.current()
            if budget is not None:
                budget.check()
            delay = SANDBOX_WRITE_RETRY_DELAYS[
                min(retry_num - 1, len(SANDBOX_WRITE_RETRY_DELAYS) - 1)
            ]
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                fresh_assessment = tool.assess(call.arguments)
            except Exception:  # noqa: BLE001
                break
            if not fresh_assessment.permits_retry(identity):
                break
            if budget is not None:
                budget.check()
            self.ui.warn(f"Retrying {summary} ({retry_num}/{MAX_SANDBOX_WRITE_RETRIES})")
            result = await self.sentinel.guard(call, tool, retry_identity=identity)
            retries = retry_num
            if result.ok or result.blocked:
                break

        if retries == 0:
            return result, None

        note = f"[retried {retries} time(s) inside sandbox; initial error: {first_error}]"
        if result.ok:
            result.output = f"{result.output}\n{note}" if result.output else note
        elif result.error:
            result.error = f"{result.error} {note}"
        else:
            result.error = note
        return result, {
            "summary": summary,
            "retries": retries,
            "ok": result.ok,
            "first_error": first_error,
            "last_error": result.error or "",
        }

    # ------------------------------------------------------------------ session persistence
    def reset(self) -> None:
        self.messages.clear()
        # only this conversation: the taint of the chats running beside this one is theirs
        self.sentinel.untaint(self.conversation_id or "")
        self.state = AgentState.IDLE

    def _save_session(self) -> None:
        if not self.session_file:
            return
        temporary: Path | None = None
        try:
            self.session_file.parent.mkdir(parents=True, exist_ok=True)
            data: dict[str, Any] = {
                "saved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "turns": self.turns,
                "messages": [m.model_dump(mode="json") for m in self.messages],
            }
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=self.session_file.parent,
                prefix=f".{self.session_file.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                json.dump(data, handle, ensure_ascii=False, indent=1)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.session_file)
            temporary = None
        except OSError as exc:  # pragma: no cover
            logger.warning("could not save session: {}", exc)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def load_session(self, path: Path) -> int:
        data = json.loads(Path(path).read_text("utf-8"))
        self.messages = [Message.model_validate(m) for m in data.get("messages", [])]
        self._mark_legacy_internal_notes()
        self.turns = int(data.get("turns", 0))
        self._repair_dangling_tool_calls()
        return len(self.messages)

    def _repair_dangling_tool_calls(self, reason: str = "") -> None:
        """A restart in the middle of a tool call (say, while an approval was pending)
        leaves an assistant message whose tool calls have no results. Providers reject
        that history outright, so give every orphan a result that says what happened."""
        repaired: list[Message] = []
        i = 0
        while i < len(self.messages):
            msg = self.messages[i]
            repaired.append(msg)
            i += 1
            if msg.role != Role.ASSISTANT or not msg.tool_calls:
                continue
            answered: set[str] = set()
            while i < len(self.messages) and self.messages[i].role == Role.TOOL:
                repaired.append(self.messages[i])
                answered.add(self.messages[i].tool_call_id or "")
                i += 1
            for call in msg.tool_calls:
                if call.id not in answered:
                    repaired.append(
                        Message.tool(
                            reason
                            or "(no result: the app was restarted before this call finished)",
                            call.id,
                            call.function.name,
                        )
                    )
                    if reason:
                        self.ui.on_tool_result(call, ToolResult.fail(reason))
        if len(repaired) != len(self.messages):
            logger.info("repaired {} unanswered tool call(s)", len(repaired) - len(self.messages))
            self.messages = repaired


__all__ = ["MuseAgent"]
