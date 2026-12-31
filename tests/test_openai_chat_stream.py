"""Streaming accumulation in OpenAIChatLLM, using fake SSE chunks (no network)."""

from __future__ import annotations

import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import httpx
import openai
import pytest

from nanomuse.config import LLMSettings
from nanomuse.llm.openai_chat import OpenAIChatLLM, PartialStreamError


def _chunk(content=None, tool_calls=None, finish=None, reasoning=None, usage=None):
    delta = NS(content=content, tool_calls=tool_calls, reasoning_content=reasoning)
    return NS(choices=[NS(delta=delta, finish_reason=finish)], usage=usage, model="m")


def _tc(index, id=None, name=None, arguments=None):
    return NS(index=index, id=id, function=NS(name=name, arguments=arguments))


def _connection_error():
    import httpx

    return openai.APIConnectionError(
        request=httpx.Request("POST", "http://localhost/chat/completions")
    )


class _FakeStream:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.chunks:
            raise StopAsyncIteration
        item = self.chunks.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _llm(chunks) -> OpenAIChatLLM:
    llm = OpenAIChatLLM(LLMSettings(api_key="x", base_url="http://localhost"))

    async def fake_create(**_):
        return _FakeStream(chunks)

    llm.client.chat.completions.create = fake_create  # type: ignore[method-assign]
    return llm


async def test_inline_think_then_text_in_same_chunk():
    chunks = [
        _chunk(""),
        _chunk("<think>The"),
        _chunk(" user wants"),
        _chunk("</think>你好！我能"),
        _chunk("帮你写作"),
        _chunk(None, finish="stop", usage=NS(model_dump=lambda exclude_none: {"total_tokens": 3})),
    ]
    deltas: list[str] = []
    resp = await _llm(chunks)._ask_stream({"model": "m", "messages": []}, deltas.append)
    assert "".join(deltas) == "你好！我能帮你写作"
    assert resp.content == "你好！我能帮你写作"
    assert resp.reasoning == "The user wants"
    assert resp.finish_reason == "stop"
    assert resp.usage == {"total_tokens": 3}


async def test_reasoning_content_field_and_tool_call_deltas():
    chunks = [
        _chunk(reasoning="thinking..."),
        _chunk("", tool_calls=[_tc(0, id="call_1", name="get_weather", arguments="")]),
        _chunk("", tool_calls=[_tc(0, arguments='{"city":')]),
        _chunk("", tool_calls=[_tc(0, arguments=' "北京"}')]),
        _chunk("", tool_calls=[_tc(1, id="call_2", name="terminate", arguments="{}")]),
        _chunk(None, finish="tool_calls"),
    ]
    resp = await _llm(chunks)._ask_stream({"model": "m", "messages": []}, None)
    assert resp.content is None
    assert resp.reasoning == "thinking..."
    assert [tc.id for tc in resp.tool_calls] == ["call_1", "call_2"]
    assert resp.tool_calls[0].arguments == {"city": "北京"}
    assert resp.finish_reason == "tool_calls"


async def test_reasoning_content_streams_live():
    """on_reasoning_delta sees each reasoning_content chunk as it arrives, in order,
    while the final response still carries the whole reasoning for the fold."""
    chunks = [
        _chunk(reasoning="Hmm, "),
        _chunk(reasoning="let me see."),
        _chunk("answer", finish="stop"),
    ]
    seen: list[str] = []
    resp = await _llm(chunks)._ask_stream({"model": "m", "messages": []}, None, seen.append)
    assert seen == ["Hmm, ", "let me see."]
    assert resp.reasoning == "Hmm, let me see."
    assert resp.content == "answer"


async def test_tools_rejection_becomes_tools_unsupported():
    import httpx

    from nanomuse.llm.base import ToolsUnsupported
    from nanomuse.schema import Message

    def bad_request(message: str):
        req = httpx.Request("POST", "http://localhost/chat/completions")
        resp = httpx.Response(400, request=req, json={"error": {"message": message}})
        return openai.BadRequestError(
            f"Error code: 400 - {{'error': {{'message': '{message}'}}}}",
            response=resp,
            body={"error": {"message": message}},
        )

    def llm_raising(message: str) -> OpenAIChatLLM:
        llm = OpenAIChatLLM(LLMSettings(api_key="x", base_url="http://localhost", stream=False))

        async def fake_create(**_):
            raise bad_request(message)

        llm.client.chat.completions.create = fake_create  # type: ignore[method-assign]
        return llm

    tools = [{"type": "function", "function": {"name": "echo", "parameters": {}}}]
    # Ollama's wording for a model without a tool template
    with pytest.raises(ToolsUnsupported):
        await llm_raising("registry.ollama.ai/library/gemma3:4b does not support tools").ask(
            [Message.user("hi")], tools
        )
    # the same error without tools in the request is not about tools
    with pytest.raises(openai.BadRequestError):
        await llm_raising("model does not support tools").ask([Message.user("hi")], None)
    # an unrelated 400 stays what it is
    with pytest.raises(openai.BadRequestError):
        await llm_raising("maximum context length is 8192 tokens").ask([Message.user("hi")], tools)


async def test_a_completion_with_no_choices_is_a_provider_failure():
    """Some gateways answer a filter or an overload with a 200 and `choices: []`; that is
    retried like a 5xx and, when it stays, told as the provider having trouble."""

    from nanomuse.llm.openai_chat import EmptyCompletion
    from nanomuse.server.failures import describe_failure

    llm = OpenAIChatLLM(LLMSettings(api_key="x", base_url="http://localhost"))

    async def fake_create(**_):
        return NS(choices=[], usage=None, model="m")

    llm.client.chat.completions.create = fake_create  # type: ignore[method-assign]
    with pytest.raises(EmptyCompletion) as info:
        await llm._ask_once({"model": "m", "messages": []})
    code, text = describe_failure(info.value)
    assert code == "provider" and "having trouble" in text


async def test_visible_partial_stream_is_not_retried():
    llm = OpenAIChatLLM(
        LLMSettings(api_key="x", base_url="http://localhost", stream=True, max_retries=2)
    )
    calls = 0

    async def fake_create(**_):
        nonlocal calls
        calls += 1
        return _FakeStream([_chunk("visible"), _connection_error()])

    llm.client.chat.completions.create = fake_create  # type: ignore[method-assign]
    deltas: list[str] = []
    with pytest.raises(PartialStreamError):
        await llm._send({"model": "m", "messages": []}, deltas.append)
    assert calls == 1 and deltas == ["visible"]


async def test_thinking_shown_live_is_not_retried_but_a_hidden_tool_fragment_is():
    """What the person saw is not shown twice: a stream that broke after live reasoning
    is not retried either. A tool-call fragment nobody saw is: the retry is invisible."""
    llm = OpenAIChatLLM(
        LLMSettings(api_key="x", base_url="http://localhost", stream=True, max_retries=2)
    )
    calls = 0

    async def fail_after_reasoning(**_):
        nonlocal calls
        calls += 1
        return _FakeStream([_chunk(reasoning="hmm"), _connection_error()])

    llm.client.chat.completions.create = fail_after_reasoning  # type: ignore[method-assign]
    shown: list[str] = []
    with pytest.raises(PartialStreamError):
        await llm._send({"model": "m", "messages": []}, None, shown.append)
    assert calls == 1 and shown == ["hmm"]

    # the same reasoning with nobody displaying it, then a tool fragment: retried, answered
    calls = 0

    async def fail_once_then_answer(**_):
        nonlocal calls
        calls += 1
        if calls == 1:
            return _FakeStream(
                [
                    _chunk(reasoning="hmm"),
                    _chunk(tool_calls=[_tc(0, id="c1", name="ls", arguments="{")]),
                    _connection_error(),
                ]
            )
        return _FakeStream([_chunk(content="done", finish="stop")])

    llm.client.chat.completions.create = fail_once_then_answer  # type: ignore[method-assign]
    resp = await llm._send({"model": "m", "messages": []}, None, None)
    assert calls == 2 and resp.content == "done"


@pytest.mark.parametrize("stream", [True, False])
async def test_quota_error_inside_success_stops_before_a_retry(stream: bool) -> None:
    llm = OpenAIChatLLM(LLMSettings(api_key="x", stream=stream, max_retries=2))
    refusal = NS(error={"code": "insufficient_quota", "message": "private detail"}, choices=[])
    create = AsyncMock(return_value=_FakeStream([refusal]) if stream else refusal)
    llm.client.chat.completions.create = create  # type: ignore[method-assign]
    with pytest.raises(openai.APIError, match="^insufficient_quota$"):
        await llm._send({}, None)
    create.assert_awaited_once()
    await llm.close()


async def test_busy_frame_retries_only_before_visible_output() -> None:
    from nanomuse.llm.retry import extract_retry_after_seconds

    busy = NS(error={"code": "upstream_busy", "retry_after": 1})
    ok = _chunk(content="finished", finish="stop")
    ok.error = {"message": "  ", "code": None}
    llm = OpenAIChatLLM(LLMSettings(api_key="x", stream=True, max_retries=1))
    create = AsyncMock(
        side_effect=[
            _FakeStream([busy]),
            _FakeStream([ok]),
            _FakeStream([_chunk("partial"), busy]),
        ]
    )
    llm.client.chat.completions.create = create  # type: ignore[method-assign]
    shown: list[str] = []
    assert (await llm._send({}, shown.append)).content == "finished"
    with pytest.raises(PartialStreamError) as failure:
        await llm._send({}, shown.append)
    assert failure.value.__cause__ is not None
    assert extract_retry_after_seconds(failure.value.__cause__) == 1
    assert shown == ["finished", "partial"] and create.await_count == 3
    await llm.close()


@pytest.mark.parametrize(
    ("stream", "sse", "error", "attempts"),
    [
        (False, False, {"message": "The provider is busy"}, 2),
        (
            False,
            False,
            {"code": "rate_limit_exceeded", "message": "You exceeded your current quota"},
            1,
        ),
        (True, False, {"code": "insufficient_quota"}, 1),
        (True, False, {"code": "unrecognized"}, 1),
        (True, True, {"code": "429", "type": "insufficient_quota", "status": 429}, 1),
        (True, True, {"code": "provider_busy"}, 2),
    ],
)
async def test_sdk_handles_json_and_stream_errors_without_echoing_input(
    monkeypatch: pytest.MonkeyPatch, stream: bool, sse: bool, error: dict, attempts: int
) -> None:
    """The real SDK raises before yielding an SSE error, and skips non-SSE JSON entirely."""
    from nanomuse.llm import openai_chat

    calls = 0

    def reply(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        body = {"error": {**error, "message": error.get("message", "") + " private detail"}}
        if not sse:
            return httpx.Response(200, json=body)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, text=f"data: {json.dumps(body)}\n\n"
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(openai_chat, "proxied_http", lambda *_: client)
    monkeypatch.setattr(openai_chat, "wait_with_retry_after", lambda **_: lambda _: 0)
    llm = OpenAIChatLLM(LLMSettings(api_key="x", stream=stream, max_retries=1))
    try:
        with pytest.raises(openai.APIError) as failure:
            await llm._send({"model": "m", "messages": []}, None)
        assert calls == attempts
        assert "private detail" not in str(failure.value)
    finally:
        await llm.close()


async def test_stream_tool_call_extra_content_round_trips():
    """Gemini 3 thought_signature arrives under extra_content.google and must be
    sent back verbatim with the tool result, or the next turn fails with 400."""
    from nanomuse.schema import Message

    extra = {"google": {"thought_signature": "sig-123"}}
    tc = NS(
        index=0,
        id="call_1",
        function=NS(name="shell", arguments="{}"),
        extra_content=extra,
    )
    chunks = [_chunk("", tool_calls=[tc]), _chunk(None, finish="tool_calls")]
    resp = await _llm(chunks)._ask_stream({"model": "m", "messages": []}, None)
    assert resp.tool_calls[0].extra_content == extra
    wire = Message.assistant(tool_calls=resp.tool_calls).to_openai()
    assert wire["tool_calls"][0]["extra_content"] == extra
