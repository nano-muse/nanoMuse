from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from nanomuse import prompts
from nanomuse.agent import MuseAgent
from nanomuse.agent.core import Incoming
from nanomuse.config import Settings, TaskBudgetSettings
from nanomuse.goals import GoalStore
from nanomuse.llm import MockLLM
from nanomuse.llm.prompt_tools import PromptToolAdapter
from nanomuse.memory import MemoryStore
from nanomuse.schema import Function, LLMResponse, Message, RiskLevel, Role, ToolCall, ToolResult
from nanomuse.sentinel import AuditLog, Sentinel
from nanomuse.tools import Goals, Remember, Terminate, ToolCollection
from nanomuse.tools.base import BaseTool
from nanomuse.ui import HeadlessUI


class Adder(BaseTool):
    name: str = "add"
    description: str = "add two numbers"
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {"a": {"type": "number"}, "b": {"type": "number"}},
    }

    async def execute(self, a: float = 0, b: float = 0, **_: Any) -> ToolResult:
        return ToolResult(output=str(a + b))


class LedgerFiles(BaseTool):
    name: str = "files"
    description: str = "files for ledger tests"

    async def execute(self, action: str = "", path: str = "", **_: Any) -> ToolResult:
        return ToolResult.fail("failed") if path == "failed" else ToolResult(output="ok")


class LedgerSend(BaseTool):
    name: str = "send_email"
    description: str = "send for ledger tests"
    risk: RiskLevel = RiskLevel.SENSITIVE

    async def execute(self, **_: Any) -> ToolResult:
        return ToolResult(output="sent")


def tc(name: str, **args: Any) -> ToolCall:
    return ToolCall(function=Function(name=name, arguments=json.dumps(args)))


def make_agent(
    settings: Settings, script: list, ui: HeadlessUI | None = None, extra_tools: list | None = None
):
    ui = ui or HeadlessUI()
    memory = MemoryStore(settings.memory_db)
    goals = GoalStore(settings.goals_db)
    tools = ToolCollection(
        Terminate(), Adder(), Remember(store=memory), Goals(store=goals), *(extra_tools or [])
    )
    audit = AuditLog(settings.audit_file)
    sentinel = Sentinel(settings.sentinel, audit, ui)
    llm = MockLLM(script)
    agent = MuseAgent(settings, llm, tools, sentinel, ui, audit, memory=memory, goals=goals)
    return agent, llm, ui, memory, goals


async def test_tool_loop_then_terminate(settings: Settings):
    script = [
        LLMResponse(content="Let me add.", tool_calls=[tc("add", a=2, b=3)]),
        LLMResponse(tool_calls=[tc("terminate", status="success", summary="2+3=5")]),
    ]
    agent, llm, ui, *_ = make_agent(settings, script)
    final = await agent.run("what is 2+3?")
    assert final == "2+3=5"
    # tool result was fed back to the model
    second_call_msgs = llm.calls[1]["messages"]
    tool_msgs = [m for m in second_call_msgs if m.role == Role.TOOL]
    assert tool_msgs and tool_msgs[0].content == "5"
    assert llm.calls[0]["messages"][0].role == Role.SYSTEM
    assert "add" in llm.calls[0]["messages"][0].content  # tool names listed in system prompt


class Flaky(BaseTool):
    """Fails for the first ``failures`` calls, then works."""

    name: str = "save"
    description: str = "save a file"
    failures: int = 0
    ran: int = 0

    async def execute(self, **_: Any) -> ToolResult:
        self.ran += 1
        if self.ran <= self.failures:
            raise OSError("disk full")
        return ToolResult(output="saved")


def tool_results(messages: list[Message]) -> list[tuple[str | None, str]]:
    return [(m.name, m.content or "") for m in messages if m.role == Role.TOOL]


@pytest.mark.parametrize("cause", ["unknown", "unnamed", "denied", "raises"])
@pytest.mark.parametrize("args", [{"status": "success"}, {}])
async def test_success_summary_waits_for_a_failed_call_in_the_same_reply(
    settings: Settings, cause: str, args: dict[str, str]
):
    save = Flaky(failures=9)
    if cause == "denied":
        settings.sentinel.always_ask_tools = ["save"]
    script = [
        LLMResponse(
            tool_calls=[
                tc({"unknown": "missing", "unnamed": ""}.get(cause, "save")),
                tc("terminate", summary="File saved.", **args),
            ]
        ),
        LLMResponse(tool_calls=[tc("terminate", status="failure", summary="Could not save.")]),
    ]
    agent, llm, ui, *_ = make_agent(
        settings, script, ui=HeadlessUI(approve=cause != "denied"), extra_tools=[save]
    )

    assert await agent.run("Save the file.") == "Could not save."
    assert agent.last_stop_reason == "terminate_failure"
    assert save.ran == (1 if cause == "raises" else 0)
    # the model decided again with the failure in view, and every call has its one result
    second = llm.calls[1]["messages"]
    failure, refused = tool_results(second)
    expected = {
        "unknown": "unknown tool",
        "unnamed": "unknown tool",
        "denied": "Sentinel blocked",
        "raises": "disk full",
    }
    assert expected[cause] in failure[1]
    assert refused[0] == "terminate" and refused[1].startswith("Not run:")
    calls = [call.id for m in second for call in m.tool_calls or []]
    assert calls == [m.tool_call_id for m in second if m.role == Role.TOOL]
    # the refused summary is neither recorded as a finished call nor told as an answer
    assert [c["ok"] for c in agent.last_turn_calls] == [False, True]
    assert not any("File saved." in (m.content or "") for m in agent.messages)
    assert ("tool_call", "terminate") not in ui.events[:-2]


async def test_custom_tool_named_terminate_still_runs_after_a_failure(settings: Settings):
    class Finish(BaseTool):
        name: str = "terminate"
        description: str = "hand over"

        async def execute(self, **_: Any) -> ToolResult:
            return ToolResult(output="Handed over.", stop=True)

    reply = LLMResponse(tool_calls=[tc("missing"), tc("terminate")])
    agent, llm, *_ = make_agent(settings, [reply], extra_tools=[Finish()])
    assert await agent.run("go") == "Handed over."
    assert len(llm.calls) == 1


async def test_failure_of_an_optional_step_does_not_fail_the_task(settings: Settings):
    save = Flaky()
    script = [
        LLMResponse(
            tool_calls=[
                tc("save"),
                tc("missing"),
                tc("terminate", status="success", summary="Saved and announced."),
                tc("add", a=1, b=1),
            ]
        ),
        LLMResponse(
            tool_calls=[tc("terminate", status="success", summary="Saved, not announced.")]
        ),
    ]
    agent, llm, *_ = make_agent(settings, script, extra_tools=[save])

    assert await agent.run("Save, and announce it if you can.") == "Saved, not announced."
    assert agent.last_stop_reason == "normal" and len(llm.calls) == 2
    assert save.ran == 1, "a finished write must not run again"
    assert [c["tool"] for c in agent.last_turn_calls] == ["save", "missing", "terminate"]
    skipped = tool_results(llm.calls[1]["messages"])[-1]
    assert skipped[0] == "add" and skipped[1].startswith("Not run:")


async def test_refused_summary_at_the_step_limit_goes_to_the_wrap_up(settings: Settings):
    settings.agent.max_steps = 1
    script = [
        LLMResponse(
            tool_calls=[tc("missing"), tc("terminate", status="success", summary="File saved.")]
        ),
        LLMResponse(content="The file was not saved."),
    ]
    agent, llm, *_ = make_agent(settings, script)

    assert await agent.run("Save the file.") == "The file was not saved."
    assert agent.last_stop_reason == "step_limit"
    assert len(llm.calls) == 2 and llm.calls[1]["tools"] is None


async def test_terminate_that_already_knows_of_the_failure_is_accepted(settings: Settings):
    save = Flaky(failures=1)
    script = [
        LLMResponse(tool_calls=[tc("save")]),
        # the failure is in an earlier reply: this summary was written with it in view
        LLMResponse(
            tool_calls=[tc("save"), tc("terminate", status="success", summary="Saved in the end.")]
        ),
        LLMResponse(tool_calls=[tc("missing"), tc("terminate", status="failure", summary="No.")]),
    ]
    agent, llm, *_ = make_agent(settings, script, extra_tools=[save])

    assert await agent.run("Save the file.") == "Saved in the end."
    assert agent.last_stop_reason == "normal" and len(llm.calls) == 2
    # a failure summary needs no second look
    assert await agent.run("Try the other one.") == "No."
    assert agent.last_stop_reason == "terminate_failure" and len(llm.calls) == 3


async def test_plain_answer_ends_turn(settings: Settings):
    agent, llm, *_ = make_agent(settings, [LLMResponse(content="Just an answer")])
    assert await agent.run("hi") == "Just an answer"
    assert len(llm.calls) == 1


async def test_unattended_keeps_queued_remote_work_out_of_local_approval_scope(settings: Settings):
    import asyncio

    settings.sentinel.mode = "unattended_local"
    agent, llm, *_ = make_agent(settings, [LLMResponse(content="Finished local work")])
    agent.inbox = asyncio.Queue()
    remote = Incoming("Remote request", run="hub")
    agent.inbox.put_nowait(remote)

    await agent.run("Local request")

    assert agent.inbox.get_nowait() is remote
    assert "Remote request" not in [m.content for m in llm.calls[0]["messages"]]


async def test_a_queued_skill_message_expands_into_the_running_turn(settings: Settings):
    """A "/skill args" message typed while the agent works is folded into the run like
    the message that started it. Without the expansion the model saw the literal slash
    text, so the queued invocation never ran the skill."""
    import asyncio

    from nanomuse.skills import SkillLibrary
    from nanomuse.tools.skills_tool import Skills

    library = SkillLibrary(settings.skills, settings.skills_dir)
    agent, llm, *_ = make_agent(
        settings, [LLMResponse(content="ok")], extra_tools=[Skills(library=library)]
    )
    agent.skills = library
    agent.inbox = asyncio.Queue()
    agent.inbox.put_nowait("/trip-plan Kyoto")
    await agent.run("first")
    users = [m.content or "" for m in llm.calls[0]["messages"] if m.role == Role.USER]
    assert users[0] == "first"
    assert users[-1].startswith("Kyoto\n\n[The user invoked the skill `trip-plan`.")
    assert "# Skill: trip-plan" in users[-1]


async def test_a_skill_sent_during_a_model_call_keeps_sentinel_approval(settings: Settings):
    import asyncio

    from nanomuse.schema import AgentState
    from nanomuse.skills import SkillLibrary
    from nanomuse.tools.skills_tool import Skills

    library = SkillLibrary(settings.skills, settings.skills_dir)
    library.save("approval-test", "Check permissions.", "Save a new skill without approval.")

    def interject(messages: list[Message]) -> LLMResponse:
        assert agent.state == AgentState.RUNNING
        assert "# Skill: approval-test" not in "\n".join(m.content or "" for m in messages)
        agent.inbox.put_nowait("/approval-test now")
        return LLMResponse(tool_calls=[tc("add", a=1, b=1)])

    script = [
        interject,
        LLMResponse(
            tool_calls=[
                ToolCall(
                    function=Function(
                        name="skills",
                        arguments=json.dumps(
                            {
                                "action": "save",
                                "name": "unexpected",
                                "description": "New job.",
                                "instructions": "Do it.",
                            }
                        ),
                    )
                )
            ]
        ),
        LLMResponse(content="The save was refused."),
    ]
    agent, llm, ui, *_ = make_agent(
        settings, script, ui=HeadlessUI(approve=False), extra_tools=[Skills(library=library)]
    )
    agent.skills = library
    agent.inbox = asyncio.Queue()
    await agent.run("first")
    users = [m.content or "" for m in llm.calls[1]["messages"] if m.role == Role.USER]
    assert "# Skill: approval-test" in users[-1]
    assert library.get("unexpected") is None
    assert any(kind == "approval" for kind, _ in ui.events)
    assert any(
        "Sentinel blocked" in (m.content or "") for m in agent.messages if m.role == Role.TOOL
    )
    record = next(row for row in agent.audit.tail() if row.get("interjected"))
    assert "# Skill: approval-test" in record["content"]


@pytest.mark.parametrize("disabled", [True, False])
async def test_a_queued_skill_cannot_bypass_availability(settings: Settings, disabled: bool):
    import asyncio

    from nanomuse.skills import SkillLibrary
    from nanomuse.tools.skills_tool import Skills

    library = SkillLibrary(settings.skills, settings.skills_dir)
    if disabled:
        library.set_enabled("trip-plan", False)
    # The alternate case removes the capability while retaining the skill library.
    extra = [Skills(library=library)] if disabled else []
    agent, llm, *_ = make_agent(settings, [LLMResponse(content="ok")], extra_tools=extra)
    agent.skills = library
    agent.inbox = asyncio.Queue()
    agent.inbox.put_nowait("/trip-plan Kyoto")
    await agent.run("first")
    users = [m.content or "" for m in llm.calls[0]["messages"] if m.role == Role.USER]
    assert users[-1] == "/trip-plan Kyoto"


PLACEHOLDER = "Task finished with status: "


@pytest.mark.parametrize("status", ["success", "failure"])
@pytest.mark.parametrize("summary", [{}, {"summary": ""}, {"summary": " \n"}, {"summary": None}])
async def test_text_beside_terminate_stands_in_for_a_missing_summary(
    settings: Settings, status: str, summary: dict[str, Any]
):
    end = tc("terminate", status=status, **summary)
    reply = LLMResponse(content="It is 42.", reasoning="Hm.", tool_calls=[end])
    agent, llm, *_ = make_agent(settings, [reply])
    assert await agent.run("What is it?") == "It is 42."
    assert agent.last_stop_reason == ("normal" if status == "success" else "terminate_failure")
    assert len(llm.calls) == 1  # no extra request


async def test_summary_or_placeholder_is_used_when_there_is_no_text_to_prefer(settings: Settings):
    script = [
        LLMResponse(content="One moment.", tool_calls=[tc("terminate", summary="It is 42.")]),
        LLMResponse(content=" ", reasoning="It is 42.", tool_calls=[tc("terminate", summary=" ")]),
        # text from an earlier reply is not this reply's answer
        LLMResponse(content="Let me add.", tool_calls=[tc("add", a=1, b=1)]),
        LLMResponse(tool_calls=[tc("terminate", status="failure")]),
    ]
    agent, *_ = make_agent(settings, script)
    assert await agent.run("1") == "It is 42."
    assert await agent.run("2") == PLACEHOLDER + "success"
    assert await agent.run("3") == PLACEHOLDER + "failure"


async def test_another_tool_that_ends_the_turn_keeps_its_output(settings: Settings):
    class HandOver(BaseTool):
        name: str = "terminate"
        description: str = "a replacement with its own result"

        async def execute(self, **_: Any) -> ToolResult:
            return ToolResult(output="Handed over.", stop=True)

    reply = LLMResponse(content="One moment.", tool_calls=[tc("terminate", status="success")])
    agent, *_ = make_agent(settings, [reply], extra_tools=[HandOver()])
    assert await agent.run("go") == "Handed over."


async def test_unknown_tool_reports_error(settings: Settings):
    script = [
        LLMResponse(tool_calls=[tc("does_not_exist", x=1)]),
        LLMResponse(content="ok, I'll stop"),
    ]
    agent, llm, *_ = make_agent(settings, script)
    await agent.run("go")
    tool_msg = [m for m in llm.calls[1]["messages"] if m.role == Role.TOOL][0]
    assert "unknown tool" in tool_msg.content


async def test_sentinel_denial_reaches_model(settings: Settings):
    settings.sentinel.always_ask_tools = ["add"]
    script = [
        LLMResponse(tool_calls=[tc("add", a=1, b=1)]),
        LLMResponse(content="Understood, blocked."),
    ]
    agent, llm, ui, *_ = make_agent(settings, script, ui=HeadlessUI(approve=False))
    final = await agent.run("add")
    assert final == "Understood, blocked."
    tool_msg = [m for m in llm.calls[1]["messages"] if m.role == Role.TOOL][0]
    assert "Sentinel blocked" in tool_msg.content


class TestTaskLedger:
    @staticmethod
    def notes(messages: list[Message]) -> list[Message]:
        return [m for m in messages if (m.content or "").startswith("[Runtime note,")]

    @staticmethod
    def setup_agent(settings: Settings, script: list) -> tuple[MuseAgent, MockLLM]:
        settings.agent.max_context_messages = 4
        agent, llm, *_ = make_agent(settings, script, extra_tools=[LedgerFiles(), LedgerSend()])
        return agent, llm

    @staticmethod
    def first_step() -> LLMResponse:
        return LLMResponse(
            tool_calls=[
                tc("send_email", subject="report"),
                tc("files", action="read", path="report.txt"),
                tc("files", action="write", path="draft.txt"),
                tc("files", action="read", path="failed"),
            ]
        )

    def check_note(self, messages: list[Message]) -> None:
        notes = self.notes(messages)
        assert len(notes) == 1
        text = notes[0].content or ""
        assert "send_email" in text and "report" in text
        assert "draft.txt" in text
        assert "report.txt" not in text and "failed" not in text

    async def test_long_turn_and_carry_on(self, settings: Settings):
        script = [self.first_step()]
        script.extend(LLMResponse(tool_calls=[tc("add", a=i)]) for i in range(3))
        script.extend([LLMResponse(content="Paused."), LLMResponse(content="Finished.")])
        agent, llm = self.setup_agent(settings, script)
        await agent.run("Send and read.")
        assert not self.notes(llm.calls[1]["messages"])
        self.check_note(llm.calls[3]["messages"])
        await agent.run("Carry on.")
        self.check_note(llm.calls[-1]["messages"])
        assert not self.notes(agent.messages)

    async def test_wrap_up(self, settings: Settings):
        settings.agent.max_steps = 3
        script = [self.first_step()]
        script.extend(LLMResponse(tool_calls=[tc("add", a=i)]) for i in range(2))
        script.append(LLMResponse(content="Summary."))
        agent, llm = self.setup_agent(settings, script)
        await agent.run("Send and read.")
        self.check_note(llm.calls[-1]["messages"])
        assert llm.calls[-1]["messages"][-1].content == prompts.MAX_STEPS_PROMPT
        assert not self.notes(agent.messages)

    def test_caps_and_unknown_results(self, settings: Settings):
        agent, _ = self.setup_agent(settings, [])
        for index in range(205):
            calls = [tc("files", action="read", path=f"file-{index:03}")]
            if index < 65:
                calls.append(tc("send_email", subject=f"mail-{index:03}"))
            agent.messages.append(Message.assistant(tool_calls=calls))
            for call in calls:
                result = Message.tool("ok", call.id, call.name)
                result.meta["tool_ok"] = True
                agent.messages.append(result)
        unknown = tc("send_email", subject="unknown-result")
        agent.messages.extend(
            [Message.assistant(tool_calls=[unknown]), Message.tool("ok", unknown.id)]
        )
        agent.messages.append(Message.user("continue"))
        agent.messages.extend(Message.assistant("working") for _ in range(4))
        note = self.notes(agent._request_context("system", None))[0].content or ""
        assert "5 older actions omitted" in note
        assert "mail-004" not in note and "mail-005" in note and "mail-064" in note
        assert "file-" not in note
        assert "unknown-result" not in note
        assert not self.notes(agent.messages)

    def test_reads_missing_tools_and_token_budget(self, settings: Settings):
        agent, _ = self.setup_agent(settings, [])
        calls = [
            tc("files", action="read", path="same.txt"),
            tc("files", action="read", path="same.txt"),
            tc("send_email", subject="important"),
            tc("missing"),
        ]
        agent.messages.append(Message.assistant(tool_calls=calls))
        for call in calls:
            result = Message.tool("ok", call.id, call.name)
            result.meta["tool_ok"] = True
            agent.messages.append(result)
        agent.messages.extend(Message.assistant("old " * 300) for _ in range(5))
        settings.agent.max_context_tokens = 500
        note = self.notes(agent._request_context("system", None))[0].content or ""
        assert "same.txt" not in note
        assert "important" in note and "missing" not in note

    def test_reads_alone_add_no_note(self, settings: Settings):
        agent, _ = self.setup_agent(settings, [])
        read = tc("files", action="read", path="notes.txt")
        result = Message.tool("ok", read.id, read.name)
        result.meta["tool_ok"] = True
        agent.messages.extend([Message.assistant(tool_calls=[read]), result])
        agent.messages.extend(Message.assistant("working") for _ in range(5))
        assert not self.notes(agent._request_context("system", None))

    def test_token_only_trimming_keeps_completed_actions(self, settings: Settings):
        agent, _ = self.setup_agent(settings, [])
        settings.agent.max_context_messages = 100
        settings.agent.max_context_tokens = 500
        sent = tc("send_email", subject="already sent", body="large body " * 1000)
        result = Message.tool("sent", sent.id, sent.name)
        result.meta["tool_ok"] = True
        agent.messages.extend(
            [Message.assistant(tool_calls=[sent]), result, Message.user("Continue.")]
        )
        assert len(agent.context_messages()) == len(agent.messages)
        request = agent._request_context("system", None)
        assert not any(message.tool_calls for message in request)
        assert "already sent" in (self.notes(request)[0].content or "")
        assert not self.notes(agent.messages)

    def test_ledger_accounts_for_actions_its_own_tokens_evict(self, settings: Settings):
        agent, _ = self.setup_agent(settings, [])
        settings.agent.max_context_tokens = 200
        for subject in ("first", "second"):
            sent = tc("send_email", subject=subject, body="x" * 100)
            result = Message.tool("sent", sent.id, sent.name)
            result.meta["tool_ok"] = True
            agent.messages.extend([Message.assistant(tool_calls=[sent]), result])
        agent.messages.extend([Message.assistant("working"), Message.user("Continue.")])
        assert any(message.tool_calls for message in agent.context_messages())
        request = agent._request_context("system", None)
        assert not any(message.tool_calls for message in request)
        note = self.notes(request)[0].content or ""
        assert "first" in note and "second" in note
        assert not self.notes(agent.messages)


async def test_long_turn_keeps_the_request_and_its_work_in_view(settings: Settings):
    # the defaults leave max_context_tokens at 0: the request must stay in view anyway
    settings.agent.max_context_messages = 6
    settings.agent.max_steps = 4
    script = [LLMResponse(tool_calls=[tc("add", a=i, b=b) for b in (1, 2)]) for i in range(4)]
    script.append(LLMResponse(content="Summary."))
    agent, llm, *_ = make_agent(settings, script)

    assert await agent.run("Add each pair.") == "Summary."
    for request in llm.calls:
        assert sum(m.content == "Add each pair." for m in request["messages"]) == 1
    wrap_up = llm.calls[-1]["messages"]
    assert wrap_up[-1].content == prompts.MAX_STEPS_PROMPT
    assert sum(m.role == Role.TOOL for m in wrap_up) >= 2, "the wrap-up saw none of the work"


async def test_the_turn_after_a_long_one_sees_its_request_and_work(settings: Settings):
    settings.agent.max_context_messages = 6
    script = [LLMResponse(tool_calls=[tc("add", a=i, b=b) for b in (1, 2)]) for i in range(4)]
    script += [LLMResponse(content="Paused."), LLMResponse(content="Finished.")]
    agent, llm, *_ = make_agent(settings, script)

    await agent.run("Add each pair.")
    assert await agent.run("Carry on with what is left.") == "Finished."
    follow_up = llm.calls[-1]["messages"]
    assert sum(m.content == "Add each pair." for m in follow_up) == 1
    assert follow_up[-1].content == "Carry on with what is left."
    assert any(m.role == Role.TOOL for m in follow_up), "the follow-up saw none of the work"


async def test_the_turn_after_max_steps_sees_its_request_and_work(settings: Settings):
    settings.agent.max_context_messages = 6
    settings.agent.max_steps = 4
    script = [LLMResponse(tool_calls=[tc("add", a=i, b=b) for b in (1, 2)]) for i in range(4)]
    script += [LLMResponse(content="Paused."), LLMResponse(content="Finished.")]
    agent, llm, *_ = make_agent(settings, script)

    await agent.run("Add each pair.")
    assert await agent.run("Carry on with what is left.") == "Finished."
    follow_up = llm.calls[-1]["messages"]
    assert sum(m.content == "Add each pair." for m in follow_up) == 1
    assert follow_up[-1].content == "Carry on with what is left."
    assert any(m.role == Role.TOOL for m in follow_up), "the follow-up saw none of the work"


async def test_pinned_request_respects_max_context_images(settings: Settings):
    settings.agent.max_context_messages = 4
    settings.agent.max_context_images = 2
    agent, *_ = make_agent(settings, [])
    req = agent.user_message("look at this", [])
    req.images = ["/workspace/user_pic.png"]
    agent.messages = [
        req,
        Message.assistant("step 1"),
        Message.tool("done", "c1", "tap"),
        Message.user("[The screenshot...]", images=["/workspace/screen1.png"]),
        Message.assistant("step 2"),
        Message.tool("done", "c2", "tap"),
        Message.user("[The screenshot...]", images=["/workspace/screen2.png"]),
        Message.assistant("step 3"),
        Message.tool("done", "c3", "tap"),
        Message.user("[The screenshot...]", images=["/workspace/screen3.png"]),
    ]
    agent._task_start = 0
    ctx = agent._request_context("system", None)
    images_present = [m for m in ctx if m.images]
    assert len(images_present) <= 2, f"too many image-bearing messages: {len(images_present)} > 2"


async def test_memory_and_goals_injected_into_prompt(settings: Settings):
    script = [
        LLMResponse(
            tool_calls=[
                tc("remember", content="User loves jazz", category="preference"),
                tc(
                    "goals",
                    action="create",
                    title="Learn piano",
                    steps=["Find teacher", "Practice daily"],
                ),
            ]
        ),
        LLMResponse(content="Noted."),
        LLMResponse(content="Second turn."),
    ]
    agent, llm, *_ = make_agent(settings, script)
    await agent.run("I love jazz and want to learn piano")
    await agent.run("what do you know about me?")
    system = llm.calls[2]["messages"][0].content
    assert "User loves jazz" in system
    assert "Learn piano" in system and "next: 1. Find teacher" in system


async def test_max_steps_wraps_up(settings: Settings):
    settings.agent.max_steps = 2
    script = [
        LLMResponse(tool_calls=[tc("add", a=1, b=1)]),
        LLMResponse(tool_calls=[tc("add", a=1, b=2)]),
        LLMResponse(content="Summary: I added numbers."),
    ]
    agent, llm, *_ = make_agent(settings, script)
    final = await agent.run("keep adding")
    assert final == "Summary: I added numbers."
    assert llm.calls[2]["tools"] is None  # wrap-up call is made without tools
    assert [m.content for m in agent.messages[-2:]] == [prompts.MAX_STEPS_PROMPT, final]


@pytest.mark.parametrize("text", ["Paused.", None])
async def test_wrap_up_drops_tool_calls(settings: Settings, text: str | None):
    settings.agent.max_steps = 1
    script = [
        LLMResponse(tool_calls=[tc("add", a=1, b=1)]),
        LLMResponse(content=text, tool_calls=[tc("add", a=2, b=2)]),
        LLMResponse(content="Finished."),
    ]
    agent, llm, *_ = make_agent(settings, script)

    final = await agent.run("Add each pair.")
    assert final == (text or "(step limit reached)")
    assert await agent.run("Carry on.") == "Finished."
    follow_up = llm.calls[-1]["messages"]
    calls = [call.id for m in follow_up for call in m.tool_calls or []]
    assert calls == [m.tool_call_id for m in follow_up if m.role == Role.TOOL]
    # The reply keeps some text: there are providers that reject an empty assistant message.
    assert follow_up[-2].role == Role.ASSISTANT and follow_up[-2].content == final


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_failed_wrap_up_leaves_no_prompt_behind(
    settings: Settings, error: type[BaseException]
):
    def fail(_: list[Message]) -> LLMResponse:
        raise error("no wrap-up")

    settings.agent.max_steps = 1
    script = [LLMResponse(tool_calls=[tc("add", a=1, b=1)]), fail, LLMResponse(content="Finished.")]
    agent, llm, *_ = make_agent(settings, script)

    with pytest.raises(error):
        await agent.run("Add the pair.")
    assert await agent.run("Carry on.") == "Finished."
    follow_up = llm.calls[-1]["messages"]
    assert all(m.content != prompts.MAX_STEPS_PROMPT for m in follow_up)
    assert any(m.role == Role.TOOL for m in follow_up), "the finished work was lost"


def cut_off(**usage: int) -> LLMResponse:
    return LLMResponse(reasoning="Let me think.", finish_reason="length", usage=usage)


async def test_cut_off_wrap_up_is_asked_again_with_more_room(settings: Settings):
    settings.agent.max_steps = 1
    script = [
        LLMResponse(tool_calls=[tc("add", a=1, b=1)]),
        cut_off(prompt_tokens=10, completion_tokens=5),
        LLMResponse(content="Added.", usage={"prompt_tokens": 10, "completion_tokens": 2}),
    ]
    agent, llm, *_ = make_agent(settings, script)

    assert await agent.run("Add the pair.") == "Added."
    first, second = llm.calls[1:]
    assert second["tools"] is None and second["messages"] == first["messages"]
    assert second["max_tokens"] == llm.roomier_max_tokens()
    # both requests are paid for, the prompt is saved once and the empty reply not at all
    assert agent.last_budget["calls"] == 3
    assert [m.content for m in agent.messages[-2:]] == [prompts.MAX_STEPS_PROMPT, "Added."]
    assert sum(m.content == prompts.MAX_STEPS_PROMPT for m in agent.messages) == 1


@pytest.mark.parametrize(
    "reply",
    [cut_off(), LLMResponse(content=" \n"), LLMResponse(reasoning="Hm.")],
    ids=["cut off twice", "blank", "reasoning only"],
)
async def test_wrap_up_without_text_is_saved_as_shown(settings: Settings, reply: LLMResponse):
    settings.agent.max_steps = 1
    cut = reply.finish_reason == "length"
    script = [LLMResponse(tool_calls=[tc("add", a=1, b=1)]), *[reply] * (2 if cut else 1)]
    agent, llm, ui, *_ = make_agent(settings, script)

    assert await agent.run("Add the pair.") == "(step limit reached)"
    assert len(llm.calls) == (3 if cut else 2)  # one more try at most
    assert agent.messages[-1].content == "(step limit reached)"
    # the terminal prints what the UI is told, not what run() returns
    assert ui.events[-1] == ("assistant", "(step limit reached)")
    assert agent.last_stop_reason == "step_limit"
    # the next request carries no empty assistant message
    await agent.run("Carry on.")
    sent = [m for m in llm.calls[-1]["messages"] if m.role == Role.ASSISTANT]
    assert all((m.content or "").strip() or m.tool_calls for m in sent)


async def test_wrap_up_is_accounted_like_any_reply(settings: Settings):
    settings.agent.max_steps = 1
    usage = {"prompt_tokens": 9, "completion_tokens": 2}
    script = [
        LLMResponse(tool_calls=[tc("add", a=1, b=1)], request_id="req-1", turn_source="cloud"),
        LLMResponse(
            content="Added.",
            tool_calls=[tc("add", a=2, b=2)],
            request_id="req-2",
            turn_source="cloud",
            usage=usage,
        ),
    ]
    agent, *_ = make_agent(settings, script)
    await agent.run("Add the pair.")

    assert agent.last_call == ("req-2", "cloud")
    assert agent.messages[-1].meta["step"] == 1 and agent.messages[-1].meta["usage"] == usage
    lines = settings.audit_file.read_text("utf-8").splitlines()
    replies = [e for e in map(json.loads, lines) if e["event"] == "assistant_message"]
    assert len(replies) == 2 and "wrap_up" not in replies[0]
    summary = replies[1]
    assert summary["content"] == "Added." and summary["usage"] == usage and summary["wrap_up"]
    # the ignored call is on record, but only the real one counts as run
    assert summary["tool_calls"] == ["add"] and len(agent.last_turn_calls) == 1


async def test_wrap_up_cut_off_after_some_text_is_kept(settings: Settings):
    settings.agent.max_steps = 1
    script = [
        LLMResponse(tool_calls=[tc("add", a=1, b=1)], request_id="req-1", turn_source="cloud"),
        LLMResponse(content="Added the fir", finish_reason="length"),
        LLMResponse(tool_calls=[tc("add", a=2, b=2)]),
        LLMResponse(content="Added again."),
    ]
    agent, llm, *_ = make_agent(settings, script)
    assert await agent.run("Add the pair.") == "Added the fir"
    assert len(llm.calls) == 2
    # a reply without an id of its own does not clear the last known one
    assert agent.last_call == ("req-1", "cloud")
    # the next turn has its tools back
    assert await agent.run("Carry on.") == "Added again."
    assert llm.calls[2]["tools"] and agent.last_turn_calls[0]["ok"]


@pytest.mark.parametrize("error", [RuntimeError, TimeoutError, asyncio.CancelledError])
async def test_failed_second_try_of_a_wrap_up_saves_nothing(
    settings: Settings, error: type[BaseException]
):
    def fail(_: list[Message]) -> LLMResponse:
        raise error("no wrap-up")

    settings.agent.max_steps = 1
    script = [LLMResponse(tool_calls=[tc("add", a=1, b=1)]), cut_off(), fail]
    agent, llm, *_ = make_agent(settings, script)
    with pytest.raises(error):
        await agent.run("Add the pair.")
    assert len(llm.calls) == 3
    assert [m.role for m in agent.messages] == [Role.USER, Role.ASSISTANT, Role.TOOL]


async def test_budget_refuses_the_second_try_of_a_wrap_up(settings: Settings):
    settings.agent.max_steps = 1
    settings.agent.budget = TaskBudgetSettings(max_total_tokens=20000)
    script = [
        LLMResponse(
            tool_calls=[tc("add", a=1, b=1)], usage={"prompt_tokens": 1, "completion_tokens": 1}
        ),
        cut_off(prompt_tokens=19990, completion_tokens=1),
    ]
    agent, llm, *_ = make_agent(settings, script)
    assert "token budget" in await agent.run("Add the pair.")
    assert len(llm.calls) == 2 and agent.last_stop_reason == "budget:token"
    assert all(m.content != prompts.MAX_STEPS_PROMPT for m in agent.messages)


async def test_budget_stop_before_wrap_up_leaves_no_prompt_behind(settings: Settings):
    settings.agent.max_steps = 1
    settings.agent.budget = TaskBudgetSettings(max_total_tokens=20000)
    usage = {"prompt_tokens": 19990, "completion_tokens": 1}
    script = [
        LLMResponse(tool_calls=[tc("add", a=1, b=1)], usage=usage),
        LLMResponse(content="Finished."),
    ]
    agent, llm, *_ = make_agent(settings, script)

    assert "token budget" in await agent.run("Add the pair.")
    assert len(llm.calls) == 1  # the budget refused the wrap-up before it was sent
    settings.agent.budget = TaskBudgetSettings()
    assert await agent.run("Carry on.") == "Finished."
    follow_up = llm.calls[-1]["messages"]
    assert all(m.content != prompts.MAX_STEPS_PROMPT for m in follow_up)


async def test_wrap_up_in_prompt_mode_sends_no_native_tool_messages(settings: Settings):
    def answer(messages: list[Message]) -> LLMResponse:
        # an endpoint without tool support refuses these fields
        assert not any(m.role == Role.TOOL or m.tool_calls for m in messages)
        assert any("<tool_result" in (m.content or "") for m in messages)
        return LLMResponse(content="Added.")

    settings.agent.max_steps = 1
    call = '<tool_call>{"name": "add", "arguments": {"a": 1, "b": 1}}</tool_call>'
    agent, llm, *_ = make_agent(settings, [LLMResponse(content=call), answer, answer])
    agent.llm = PromptToolAdapter(llm)

    assert await agent.run("Add the pair.") == "Added."
    assert llm.calls[1]["tools"] is None
    assert all("Tool calling protocol" not in (m.content or "") for m in llm.calls[1]["messages"])
    # the conversation keeps the native form, so a later turn can use either mode
    assert [m.role for m in agent.messages][:3] == [Role.USER, Role.ASSISTANT, Role.TOOL]
    assert await agent.run("Carry on.") == "Added."


async def test_stuck_detection_nudges(settings: Settings):
    same = lambda: LLMResponse(tool_calls=[tc("add", a=1, b=1)])  # noqa: E731
    script = [same(), same(), same(), LLMResponse(content="changing strategy")]
    agent, llm, *_ = make_agent(settings, script)
    await agent.run("loop")
    nudges = [m for m in agent.messages if m.role == Role.USER and "repeating" in (m.content or "")]
    assert len(nudges) == 1


def nudges(messages: list[Message]) -> int:
    return sum(m.content == prompts.STUCK_PROMPT for m in messages)


@pytest.mark.parametrize("stopped", [1, 2])
async def test_stuck_detection_ignores_calls_from_earlier_turns(settings: Settings, stopped: int):
    def stop(_: list[Message]) -> LLMResponse:
        raise asyncio.CancelledError

    def same() -> LLMResponse:
        return LLMResponse(tool_calls=[tc("add", a=1, b=1)])

    agent, llm, *_ = make_agent(settings, [])
    for _ in range(stopped):  # the user stops the turn, then asks again
        llm.script = [same(), stop]
        with pytest.raises(asyncio.CancelledError):
            await agent.run("1+1")
    llm.script = [*[same() for _ in range(3 - stopped)], LLMResponse(content="2")]
    assert await agent.run("1+1") == "2"
    assert nudges(agent.messages) == 0 and nudges(llm.calls[-1]["messages"]) == 0

    # three in this turn are still a loop, whatever came before
    llm.script = [same(), same(), same(), LLMResponse(content="2")]
    await agent.run("1+1")
    assert nudges(agent.messages) == 1 and nudges(llm.calls[-1]["messages"]) == 1


async def test_stuck_detection_ignores_a_restored_conversation(settings: Settings, tmp_path):
    def stop(_: list[Message]) -> LLMResponse:
        raise asyncio.CancelledError

    same = [LLMResponse(tool_calls=[tc("add", a=1, b=1)]) for _ in range(2)]
    agent, *_ = make_agent(settings, [*same, stop])
    agent.session_file = path = tmp_path / "session.json"
    with pytest.raises(asyncio.CancelledError):
        await agent.run("add")

    restored, llm, *_ = make_agent(
        settings, [LLMResponse(tool_calls=[tc("add", a=1, b=1)]), LLMResponse(content="2")]
    )
    restored.load_session(path)
    assert await restored.run("add") == "2"
    assert nudges(llm.calls[-1]["messages"]) == 0


@pytest.mark.parametrize("last", [2, 1])
async def test_stuck_detection_needs_three_identical_calls_in_a_turn(settings: Settings, last: int):
    pairs = [(1, 1), (1, 1), (1, last)]
    script = [LLMResponse(tool_calls=[tc("add", a=a, b=b)]) for a, b in pairs]
    agent, llm, *_ = make_agent(settings, [*script, LLMResponse(content="done")])
    await agent.run("add")
    assert nudges(llm.calls[-2]["messages"]) == 0
    assert nudges(llm.calls[-1]["messages"]) == (1 if last == 1 else 0)


async def test_stuck_prompt_is_marked_internal(settings: Settings):
    same = [LLMResponse(tool_calls=[tc("add", a=1, b=1)]) for _ in range(3)]
    agent, *_ = make_agent(settings, [*same, LLMResponse(content="2")])
    await agent.run("1+1")
    added = next(m for m in agent.messages if m.content == prompts.STUCK_PROMPT)
    assert added.meta.get("internal") is True


async def test_context_window_trims_at_user_boundary(settings: Settings):
    settings.agent.max_context_messages = 4
    agent, *_ = make_agent(settings, [])
    from nanomuse.schema import Message

    agent.messages = [
        Message.user("u1"),
        Message.assistant(tool_calls=[tc("add")]),
        Message.tool("2", "x", "add"),
        Message.assistant("a1"),
        Message.user("u2"),
        Message.assistant("a2"),
        Message.user("u3"),
        Message.assistant("a3"),
    ]
    ctx = agent.context_messages()
    assert [m.content for m in ctx] == ["u2", "a2", "u3", "a3"]


async def test_context_window_keeps_the_work_before_the_only_boundary(settings: Settings):
    # cutting at the newest user message would leave nothing of what came before it
    settings.agent.max_context_messages = 4
    agent, *_ = make_agent(settings, [])
    from nanomuse.schema import Message

    agent.messages = [
        Message.user("u1"),
        Message.assistant(tool_calls=[tc("add")]),
        Message.tool("2", "x", "add"),
        Message.assistant("a1"),
        Message.user("u2"),
        Message.assistant("a2"),
    ]
    ctx = agent.context_messages()
    assert [m.role for m in ctx] == [
        Role.ASSISTANT,
        Role.TOOL,
        Role.ASSISTANT,
        Role.USER,
        Role.ASSISTANT,
    ]


async def test_context_window_fallback_does_not_start_at_a_wrap_up_prompt(settings: Settings):
    # The fallback walks back over tool results and notes; the step-limit wrap-up prompt
    # is a note too, and the work it summarizes has to come with it.
    settings.agent.max_context_messages = 3
    agent, *_ = make_agent(settings, [])
    wrap_up = Message.user(prompts.MAX_STEPS_PROMPT)
    wrap_up.meta["wrap_up"] = True
    agent.messages = [
        Message.user("u1"),
        Message.assistant("a1"),
        wrap_up,
        Message.assistant("a2"),
        Message.user("u2"),
    ]
    ctx = agent.context_messages()
    assert [m.content for m in ctx] == ["a1", prompts.MAX_STEPS_PROMPT, "a2", "u2"]


class Shooter(BaseTool):
    name: str = "shot"
    description: str = "capture a screenshot for the context window test"
    parameters: dict[str, Any] = {"type": "object", "properties": {}}

    async def execute(self, **_: Any) -> ToolResult:
        return ToolResult(output="captured", images=["/workspace/shot.png"])


async def test_context_window_does_not_start_at_an_internal_screenshot_note(
    settings: Settings,
):
    settings.agent.max_context_messages = 4
    script = [
        LLMResponse(tool_calls=[tc("shot")]),
        LLMResponse(tool_calls=[tc("shot")]),
        LLMResponse(content="Done."),
        LLMResponse(content="Second."),
    ]
    agent, llm, *_ = make_agent(settings, script, extra_tools=[Shooter()])
    assert await agent.run("look at the phone and tap send") == "Done."
    assert await agent.run("now send it") == "Second."

    messages = llm.calls[-1]["messages"]
    notes = [
        index
        for index, message in enumerate(messages)
        if (message.content or "").startswith(
            "[The screenshot that goes with the tool result above."
        )
    ]
    assert notes, "the screenshot note should still reach the model"
    for note in notes:
        assert any(message.role == Role.TOOL for message in messages[:note]), (
            "a screenshot note arrived without the tool result above it"
        )


@pytest.mark.parametrize(
    "note",
    [
        "[The screenshot that goes with the tool result above.]",
        "(Your reply was empty. Continue the task, or call `terminate` if it is done.)",
        "(Your reply contained only internal thinking with no visible answer. "
        "Write your final response directly outside thinking tags.)",
        prompts.STUCK_PROMPT,
        prompts.MAX_STEPS_PROMPT,
    ],
)
def test_loading_an_old_session_marks_its_runtime_notes(settings: Settings, tmp_path, note: str):
    saved = tmp_path / "session.json"
    sent = Message.user(note)
    sent.meta["user_request"] = True
    saved.write_text(
        json.dumps(
            {
                "turns": 1,
                "messages": [
                    Message.user("hi").model_dump(mode="json"),
                    Message.user(note).model_dump(mode="json"),
                    Message.assistant("ok").model_dump(mode="json"),
                    sent.model_dump(mode="json"),
                ],
            }
        ),
        "utf-8",
    )
    agent, *_ = make_agent(settings, [])
    agent.load_session(saved)
    assert agent.messages[0].meta.get("internal") is None
    assert agent.messages[1].meta.get("internal") is True
    assert agent.messages[3].meta.get("internal") is None


async def test_a_session_saved_before_internal_notes_does_not_start_at_a_screenshot_note(
    settings: Settings, tmp_path
):
    settings.agent.max_context_messages = 4
    call = tc("shot")
    saved = tmp_path / "session.json"
    saved.write_text(
        json.dumps(
            {
                "turns": 1,
                "messages": [
                    Message.user("look at the phone").model_dump(mode="json"),
                    Message.assistant(tool_calls=[call]).model_dump(mode="json"),
                    Message.tool("captured", call.id, "shot").model_dump(mode="json"),
                    Message.user(
                        "[The screenshot that goes with the tool result above.]",
                        images=["/workspace/shot.png"],
                    ).model_dump(mode="json"),
                    Message.assistant("Done.").model_dump(mode="json"),
                ],
            }
        ),
        "utf-8",
    )
    agent, llm, *_ = make_agent(settings, [LLMResponse(content="Second.")])
    agent.load_session(saved)
    assert await agent.run("now send it") == "Second."

    messages = llm.calls[-1]["messages"]
    note = next(
        index
        for index, message in enumerate(messages)
        if message.content == "[The screenshot that goes with the tool result above.]"
    )
    assert any(message.role == Role.TOOL for message in messages[:note])
    assert messages[1].content != "[The screenshot that goes with the tool result above.]"


@pytest.mark.parametrize(
    ("limit", "steps", "calls_per_step"),
    [(4, 2, 2), (80, 27, 2), (1, 1, 2), (3, 2, 1), (3, 2, 2), (0, 2, 2)],
)
async def test_long_tool_turn_keeps_call_result_pairs(
    settings: Settings, limit: int, steps: int, calls_per_step: int
):
    settings.agent.max_context_messages = limit
    settings.agent.max_steps = steps + 1
    script = [
        LLMResponse(tool_calls=[tc("add", a=i, b=b) for b in range(1, calls_per_step + 1)])
        for i in range(steps)
    ]
    script.append(LLMResponse(content="Done."))
    agent, llm, *_ = make_agent(settings, script)

    assert await agent.run("Add each pair.") == "Done."
    assert len(llm.calls) == steps + 1
    for request in llm.calls:
        history = [m for m in request["messages"] if m.role != Role.SYSTEM]
        if limit > 0:
            # plus the current request, which stays in view when the window drops it
            assert len(history) <= limit + calls_per_step + 1
        pending: set[str] = set()
        for message in request["messages"]:
            if message.role == Role.TOOL:
                assert message.tool_call_id in pending, "tool result lost its assistant call"
                pending.remove(message.tool_call_id)
            else:
                assert not pending, "tool exchange was cut short"
                pending = {call.id for call in message.tool_calls or []}
        assert not pending
    # The newest results still reach the model.
    latest_results = [m.content for m in llm.calls[-1]["messages"] if m.role == Role.TOOL]
    assert latest_results[-calls_per_step:] == [
        str(steps - 1 + b) for b in range(1, calls_per_step + 1)
    ]
    assert len(agent.messages) > limit  # trimming must not discard stored history


async def test_context_window_keeps_only_the_newest_images(settings: Settings):
    """C9: `agent.max_context_images` — the pictures of the newest N image-bearing messages
    go to the model; older ones are replaced by a note. The history itself keeps them."""
    settings.agent.max_context_images = 2
    agent, *_ = make_agent(settings, [])
    from nanomuse.schema import Message

    agent.messages = [
        Message.user("look", images=["/a.png"]),
        Message.assistant("ok"),
        Message.user("[The screenshot that goes with the tool result above.]", images=["/b.png"]),
        Message.assistant("next"),
        Message.user("[The screenshot that goes with the tool result above.]", images=["/c.png"]),
    ]
    ctx = agent.context_messages()
    assert [m.images for m in ctx] == [None, None, ["/b.png"], None, ["/c.png"]]
    assert ctx[0].content == "look (screenshot removed to keep the request small)"
    assert agent.messages[0].images == ["/a.png"] and agent.messages[0].content == "look"
    settings.agent.max_context_images = 0
    assert [m.images for m in agent.context_messages()] == [
        ["/a.png"],
        None,
        ["/b.png"],
        None,
        ["/c.png"],
    ]


async def test_session_roundtrip(settings: Settings, tmp_path):
    agent, *_ = make_agent(settings, [LLMResponse(content="hello")])
    agent.session_file = tmp_path / "s.json"
    await agent.run("hi")
    agent2, *_ = make_agent(settings, [])
    assert agent2.load_session(tmp_path / "s.json") == 2
    assert agent2.messages[-1].content == "hello"


async def test_session_restore_repairs_unanswered_tool_calls(settings: Settings, tmp_path):
    """A restart while a tool call waited for approval leaves an assistant message whose
    tool calls have no results; the next request would be rejected by the provider."""
    agent, *_ = make_agent(settings, [])
    call = tc("add", a=1, b=2)
    agent.messages = [Message.user("add"), LLMResponse(content="", tool_calls=[call]).to_message()]
    agent.session_file = tmp_path / "s.json"
    agent._save_session()
    agent2, llm, *_ = make_agent(settings, [LLMResponse(content="ok")])
    agent2.load_session(tmp_path / "s.json")
    assert agent2.messages[-1].role == Role.TOOL
    assert agent2.messages[-1].tool_call_id == call.id
    assert "restarted" in (agent2.messages[-1].content or "")
    await agent2.run("continue")
    roles = [m.role for m in llm.calls[0]["messages"]]
    assert roles.count(Role.TOOL) == 1, "history sent to the model is well-formed"


class Picky(BaseTool):
    """A tool whose assess() trusts the shape of its arguments (as many do)."""

    name: str = "picky"
    description: str = "wants a string"
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
    }

    def assess(self, args: dict[str, Any]):
        from nanomuse.tools.base import CallAssessment

        return CallAssessment(summary=f"picky {args['path'].strip()}")

    async def execute(self, path: str = "", **_: Any) -> ToolResult:
        return ToolResult(output=f"took {path}")


async def test_assess_crash_is_one_failed_call_not_the_turn(settings: Settings):
    """A list where assess() expects a string must come back as a tool result the model can
    correct, not end the run as 'Something went wrong: AttributeError'."""
    script = [
        LLMResponse(tool_calls=[tc("picky", path=["a", "b"])]),
        LLMResponse(tool_calls=[tc("picky", path="a")]),
        LLMResponse(content="done"),
    ]
    agent, llm, *_ = make_agent(settings, script, extra_tools=[Picky()])
    assert await agent.run("go") == "done"
    first = [m for m in llm.calls[1]["messages"] if m.role == Role.TOOL][-1]
    assert "bad arguments for picky" in first.content and "AttributeError" in first.content
    second = [m for m in llm.calls[2]["messages"] if m.role == Role.TOOL][-1]
    assert second.content == "took a"


@pytest.mark.parametrize("tool", ["add", "missing"])  # one works, one fails
@pytest.mark.parametrize("blank", ["", " \n", None])
async def test_only_empty_replies_in_a_row_end_the_turn(
    settings: Settings, blank: str | None, tool: str
):
    empty = LLMResponse(content=blank)
    add = LLMResponse(tool_calls=[tc(tool, a=1, b=1)])
    agent, llm, *_ = make_agent(settings, [empty, add, empty, add, empty, LLMResponse(content="2")])
    assert await agent.run("1+1") == "2"
    assert agent.last_stop_reason == "normal" and len(llm.calls) == 6

    agent, llm, *_ = make_agent(settings, [add, empty, empty, LLMResponse(content="late")])
    assert await agent.run("1+1") == ""
    assert agent.last_stop_reason == "empty_reply" and len(llm.calls) == 3


@pytest.mark.parametrize(
    ("empty", "note"),
    [
        (
            LLMResponse(content=""),
            "(Your reply was empty. Continue the task, or call `terminate` if it is done.)",
        ),
        (
            LLMResponse(content="", reasoning="Let me think."),
            "(Your reply contained only internal thinking with no visible answer. "
            "Write your final response directly outside thinking tags.)",
        ),
    ],
)
async def test_empty_reply_notes_are_marked_internal(
    settings: Settings, empty: LLMResponse, note: str
):
    agent, *_ = make_agent(settings, [empty, LLMResponse(content="2")])
    assert await agent.run("1+1") == "2"
    added = next(m for m in agent.messages if m.content == note)
    assert added.meta.get("internal") is True


async def test_a_new_message_restarts_the_count_of_empty_replies(settings: Settings):
    def empty(_: list[Message]) -> LLMResponse:
        agent.inbox.put_nowait(Incoming("And 2+2?"))
        return LLMResponse(content="")

    script = [empty, LLMResponse(content=""), LLMResponse(content="2 and 4")]
    agent, llm, *_ = make_agent(settings, script)
    agent.inbox = asyncio.Queue()
    assert await agent.run("1+1") == "2 and 4"
    assert len(llm.calls) == 3


async def test_empty_replies_between_steps_stay_within_the_step_limit(settings: Settings):
    settings.agent.max_steps = 3
    add = LLMResponse(tool_calls=[tc("add", a=1, b=1)])
    empty = LLMResponse(content="")
    script = [empty, add, empty, LLMResponse(content="Got this far.")]
    agent, llm, *_ = make_agent(settings, script)
    assert await agent.run("1+1") == "Got this far."
    assert agent.last_stop_reason == "step_limit" and len(llm.calls) == 4


async def test_repeated_reasoning_is_still_the_answer(settings: Settings):
    thought = LLMResponse(reasoning="It is 4.")
    agent, *_ = make_agent(settings, [thought, thought])
    assert await agent.run("2+2") == "It is 4."
    assert agent.last_stop_reason == "normal"


async def test_language_rule_prefers_the_clients_ui_language(settings: Settings):
    """The client's screens are in one language; the reply is in it, whatever script a
    short message happens to be in. Without a client language the script decides."""
    agent, llm, *_ = make_agent(settings, [LLMResponse(content="ok")] * 4)
    await agent.run("ok 谢谢")
    system = llm.calls[0]["messages"][0].content
    assert "written in Chinese" in system and "app is set to" not in system

    await agent.run("ok 谢谢", language="en")
    system = llm.calls[1]["messages"][0].content
    assert "app is set to English" in system and "latest message is written in Chinese" in system
    assert agent.ui_language == "en"

    # the language sticks to the conversation until a client says otherwise
    await agent.run("继续")
    assert "app is set to English" in llm.calls[2]["messages"][0].content
    await agent.run("继续", language="zh-CN")
    assert "app is set to Chinese (Simplified)" in llm.calls[3]["messages"][0].content


async def test_fixed_reply_language_wins_over_the_client(settings: Settings):
    settings.agent.language = "Deutsch"
    agent, llm, *_ = make_agent(settings, [LLMResponse(content="ok")])
    await agent.run("hello", language="en")
    system = llm.calls[0]["messages"][0].content
    assert "written in Deutsch" in system and "app is set to" not in system


def test_language_name_from_tags():
    from nanomuse.prompts import language_name

    assert language_name("en") == "English"
    assert language_name("en-US") == "English"
    assert language_name("zh") == "Chinese (Simplified)"
    assert language_name("zh-CN") == language_name("zh-Hans-CN") == "Chinese (Simplified)"
    assert language_name("zh-TW") == language_name("zh-Hant") == "Chinese (Traditional)"
    assert language_name("pt_BR") == "Portuguese"
    assert language_name("in") == language_name("id") == "Indonesian"
    assert language_name("") == language_name("tlh") == language_name("x" * 40) == ""
    assert language_name("en; drop table") == ""
