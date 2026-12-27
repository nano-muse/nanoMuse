"""Chat Completions ↔ the Codex Responses endpoint, for the ChatGPT sign-in.

Two users: :class:`CodexLLM`, the in-process backend behind ``provider = "chatgpt"``, and the
loopback proxy (``nanomuse chatgpt proxy``, ``nanomuse/llm/chatgpt_proxy.py``) that lets any
OpenAI-compatible client — the desktop app — use the sign-in. Both go through the same two
functions: :func:`to_codex` turns a Chat Completions request body into a Codex Responses body;
:class:`StreamState` turns the Responses SSE events back into Chat Completions chunks. The
rules are spelled out in the runtime team's ``CONTRACT-chatgpt.md``.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from loguru import logger
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt

from nanomuse import __version__
from nanomuse.config import DEFAULT_DATA_DIR, LLMSettings
from nanomuse.llm.base import BaseLLM, DeltaCallback, begin_call, end_call
from nanomuse.llm.chatgpt import (
    DEFAULT_MODEL,
    ORIGINATOR,
    RESPONSES_URL,
    Auth,
    ChatGPTError,
    Limits,
    Token,
    TokenStore,
    classify_http,
    classify_transport,
    http_client,
)
from nanomuse.llm.openai_chat import PartialStreamError
from nanomuse.llm.retry import is_retryable_llm_error, wait_with_retry_after
from nanomuse.llm.session import new_fallback, session_id
from nanomuse.llm.vision import content_parts, has_images, without_images
from nanomuse.schema import Function, LLMResponse, Message, ToolCall

#: what a Chat Completions request may carry that the Codex backend rejects or ignores
_DROPPED = ("temperature", "max_tokens", "max_completion_tokens", "top_p", "n", "stop",
            "response_format", "presence_penalty", "frequency_penalty", "logprobs", "seed",
            "stream_options", "user")  # fmt: skip


# --------------------------------------------------------------------------- request
def _obj(value: Any) -> dict[str, Any]:
    """``value`` when it is a JSON object, else an empty one."""
    return value if isinstance(value, dict) else {}


def _text(content: Any) -> str:
    """A message's content as one string (a list of parts → the text parts joined)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict) and part.get("type") in ("text", "input_text", "output_text"):
                out.append(str(part.get("text") or ""))
            elif isinstance(part, str):
                out.append(part)
        return "".join(out)
    return str(content)


def _user_parts(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str) or content is None:
        return [{"type": "input_text", "text": content or ""}]
    parts: list[dict[str, Any]] = []
    for part in content if isinstance(content, list) else [content]:
        if isinstance(part, str):
            parts.append({"type": "input_text", "text": part})
            continue
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind in ("text", "input_text"):
            parts.append({"type": "input_text", "text": str(part.get("text") or "")})
        elif kind in ("image_url", "input_image"):
            image = part.get("image_url")
            url = image.get("url") if isinstance(image, dict) else image
            detail = image.get("detail") if isinstance(image, dict) else part.get("detail")
            parts.append(
                {"type": "input_image", "image_url": str(url or ""), "detail": detail or "auto"}
            )
    return parts or [{"type": "input_text", "text": ""}]


def _arguments(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value if value is not None else {}, ensure_ascii=False)
    except (TypeError, ValueError):
        return "{}"


def to_codex(body: dict[str, Any]) -> dict[str, Any]:
    """A Chat Completions request body → the Codex Responses body (always streaming)."""
    instructions: list[str] = []
    items: list[dict[str, Any]] = []
    call_id_counts: dict[str, int] = {}
    used_call_ids: set[str] = set()
    pending_outputs: dict[str, list[str]] = {}
    for m in body.get("messages") or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user")
        if role in ("system", "developer"):
            if text := _text(m.get("content")):
                instructions.append(text)
        elif role == "user":
            items.append({"role": "user", "content": _user_parts(m.get("content"))})
        elif role == "assistant":
            if text := _text(m.get("content")):
                items.append(
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": text}],
                        "status": "completed",
                    }
                )
            for call in m.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                fn = _obj(call.get("function"))
                raw_id = str(call.get("id") or "")
                wire_id = raw_id[:64]
                occurrence = call_id_counts.get(wire_id, 0) + 1
                while True:
                    suffix = "" if occurrence == 1 else f"-{occurrence}"
                    call_id = f"{wire_id[: 64 - len(suffix)]}{suffix}"
                    if call_id not in used_call_ids:
                        break
                    occurrence += 1
                call_id_counts[wire_id] = occurrence
                used_call_ids.add(call_id)
                pending_outputs.setdefault(raw_id, []).append(call_id)
                items.append(
                    {
                        "type": "function_call",
                        "call_id": call_id,
                        "name": str(fn.get("name") or call.get("name") or ""),
                        "arguments": _arguments(fn.get("arguments")),
                    }
                )
        elif role == "tool":
            raw_id = str(m.get("tool_call_id") or "")
            queued = pending_outputs.get(raw_id)
            call_id = queued.pop(0) if queued else raw_id[:64]
            content = m.get("content")
            output = content if isinstance(content, str) else _arguments(content)
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": output,
                }
            )
    out: dict[str, Any] = {
        "model": str(body.get("model") or DEFAULT_MODEL),
        "store": False,
        "stream": True,
        "instructions": "\n\n".join(instructions),
        "input": items,
        # the shape Codex itself sends for the gpt-5 family (nanobot does the same)
        "text": {"verbosity": "medium"},
        "tool_choice": _tool_choice(body.get("tool_choice")),
        "parallel_tool_calls": True,
        "include": ["reasoning.encrypted_content"],
        "reasoning": {"summary": "auto"},
    }
    if effort := body.get("reasoning_effort"):
        out["reasoning"]["effort"] = str(effort)
    if cache_key := body.get("prompt_cache_key"):
        # one conversation keeps hitting the same cache; the proxy's clients may pass it
        out["prompt_cache_key"] = str(cache_key)
    tools = [_tool(t) for t in body.get("tools") or [] if isinstance(t, dict)]
    if tools:
        out["tools"] = [t for t in tools if t]
    return out


def _tool(tool: dict[str, Any]) -> dict[str, Any] | None:
    fn: dict[str, Any] | None = _obj(tool.get("function")) or None
    if fn is None:
        if tool.get("type") == "function" and tool.get("name"):
            return {**tool, "strict": tool.get("strict", False)}
        return None
    return {
        "type": "function",
        "name": str(fn.get("name") or ""),
        "description": str(fn.get("description") or ""),
        "parameters": fn.get("parameters") or {"type": "object", "properties": {}},
        "strict": bool(fn.get("strict", False)),
    }


def _tool_choice(choice: Any) -> Any:
    if isinstance(choice, dict):
        fn = choice.get("function")
        name = fn.get("name") if isinstance(fn, dict) else choice.get("name")
        if name:
            return {"type": "function", "name": str(name)}
        return "auto"
    if choice in ("auto", "none", "required"):
        return choice
    return "auto"


def headers_for(token: Token) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token.access}",
        "chatgpt-account-id": token.account_id,
        "OpenAI-Beta": "responses=experimental",
        "originator": ORIGINATOR,
        "User-Agent": f"nanoMuse/{__version__}",
        "accept": "text/event-stream",
        "content-type": "application/json",
    }


# --------------------------------------------------------------------------- response
@dataclass
class ToolCallBuffer:
    index: int
    call_id: str
    name: str
    arguments: str = ""
    streamed_arguments: str = ""
    announced: bool = False


@dataclass
class StreamState:
    """Folds Codex Responses SSE events into Chat Completions chunks (and keeps the totals
    for the non-streaming answer)."""

    model: str
    id: str = field(default_factory=lambda: "chatcmpl-" + uuid.uuid4().hex[:24])
    created: int = field(default_factory=lambda: int(time.time()))
    content: list[str] = field(default_factory=list)
    reasoning: list[str] = field(default_factory=list)
    calls: dict[str, ToolCallBuffer] = field(default_factory=dict)
    calls_by_item_id: dict[str, str] = field(default_factory=dict)
    calls_by_output_index: dict[int, str] = field(default_factory=dict)
    finish_reason: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    error: dict[str, Any] | None = None
    done: bool = False

    def _chunk(self, delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
        return {
            "id": self.id,
            "object": "chat.completion.chunk",
            "created": self.created,
            "model": self.model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }

    def _register_call(
        self, buf: ToolCallBuffer, item: dict[str, Any], event: dict[str, Any]
    ) -> None:
        self.calls[buf.call_id] = buf
        if item_id := str(item.get("id") or ""):
            self.calls_by_item_id[item_id] = buf.call_id
        output_index = event.get("output_index")
        if isinstance(output_index, int) and not isinstance(output_index, bool):
            self.calls_by_output_index[output_index] = buf.call_id

    def _resolve_call(
        self, event: dict[str, Any], item: dict[str, Any] | None = None
    ) -> ToolCallBuffer | None:
        for key in (
            str(event.get("call_id") or ""),
            str(item.get("call_id") or "") if item else "",
        ):
            if key and (buf := self.calls.get(key)) is not None:
                return buf
        for item_id in (
            str(event.get("item_id") or ""),
            str(item.get("id") or "") if item else "",
        ):
            if not item_id:
                continue
            if (mapped := self.calls_by_item_id.get(item_id)) and (
                buf := self.calls.get(mapped)
            ) is not None:
                return buf
            if (buf := self.calls.get(item_id)) is not None:
                return buf
        output_index = event.get("output_index")
        if isinstance(output_index, int) and not isinstance(output_index, bool):
            if (mapped := self.calls_by_output_index.get(output_index)) and (
                buf := self.calls.get(mapped)
            ) is not None:
                return buf
        return None

    def _flush_missing_arguments(
        self, known: ToolCallBuffer, final_args: str
    ) -> list[dict[str, Any]]:
        known.arguments = final_args
        if not final_args or known.streamed_arguments == final_args:
            return []
        if final_args.startswith(known.streamed_arguments):
            missing = final_args[len(known.streamed_arguments) :]
            known.streamed_arguments = final_args
            return [
                self._chunk(
                    {
                        "tool_calls": [
                            {"index": known.index, "function": {"arguments": missing}},
                        ]
                    }
                )
            ]
        return []

    def feed(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        """One SSE event → zero or more Chat Completions chunks."""
        kind = str(event.get("type") or "")
        if kind == "response.output_text.delta":
            text = str(event.get("delta") or "")
            if not text:
                return []
            self.content.append(text)
            return [self._chunk({"content": text})]
        if kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
            text = str(event.get("delta") or "")
            if not text:
                return []
            self.reasoning.append(text)
            return [self._chunk({"reasoning_content": text})]
        if kind == "response.output_item.added":
            item = _obj(event.get("item"))
            if item.get("type") == "function_call":
                call_id = str(item.get("call_id") or item.get("id") or "")
                if not call_id:
                    return []
                initial_args = str(item.get("arguments") or "")
                buf: ToolCallBuffer = ToolCallBuffer(
                    index=len(self.calls),
                    call_id=call_id,
                    name=str(item.get("name") or ""),
                    arguments=initial_args,
                    streamed_arguments=initial_args,
                    announced=True,
                )
                self._register_call(buf, item, event)
                return [
                    self._chunk(
                        {
                            "tool_calls": [
                                {
                                    "index": buf.index,
                                    "id": call_id,
                                    "type": "function",
                                    "function": {"name": buf.name, "arguments": buf.arguments},
                                }
                            ]
                        }
                    )
                ]
            return []
        if kind == "response.function_call_arguments.delta":
            known = self._resolve_call(event)
            delta = str(event.get("delta") or "")
            if known is None or not delta:
                return []
            known.arguments += delta
            known.streamed_arguments += delta
            return [
                self._chunk(
                    {
                        "tool_calls": [
                            {"index": known.index, "function": {"arguments": delta}},
                        ]
                    }
                )
            ]
        if kind == "response.function_call_arguments.done":
            known = self._resolve_call(event)
            if known is not None and event.get("arguments") is not None:
                return self._flush_missing_arguments(known, str(event["arguments"]))
            return []
        if kind == "response.output_item.done":
            item = _obj(event.get("item"))
            if item.get("type") == "function_call":
                known = self._resolve_call(event, item)
                if known is None:
                    call_id = str(item.get("call_id") or item.get("id") or "")
                    if not call_id:
                        return []
                    # never announced (no `added` event): one chunk with the whole call
                    whole_args = str(item.get("arguments") or "")
                    whole = ToolCallBuffer(
                        index=len(self.calls),
                        call_id=call_id,
                        name=str(item.get("name") or ""),
                        arguments=whole_args,
                        streamed_arguments=whole_args,
                        announced=True,
                    )
                    self._register_call(whole, item, event)
                    return [
                        self._chunk(
                            {
                                "tool_calls": [
                                    {
                                        "index": whole.index,
                                        "id": call_id,
                                        "type": "function",
                                        "function": {
                                            "name": whole.name,
                                            "arguments": whole.arguments,
                                        },
                                    }
                                ]
                            }
                        )
                    ]
                if item.get("arguments") is not None:
                    return self._flush_missing_arguments(known, str(item["arguments"]))
            return []
        if kind in ("response.completed", "response.incomplete"):
            response = _obj(event.get("response"))
            self.usage = _usage(response.get("usage"))
            self.done = True
            if kind == "response.incomplete":
                details = response.get("incomplete_details") or {}
                reason = details.get("reason") if isinstance(details, dict) else ""
                self.finish_reason = "length" if reason == "max_output_tokens" else "stop"
            else:
                self.finish_reason = "tool_calls" if self.calls else "stop"
            final = self._chunk({}, self.finish_reason)
            final["usage"] = dict(self.usage)
            return [final]
        if kind in ("response.failed", "error"):
            detail = _obj(event.get("error")) or _obj(_obj(event.get("response")).get("error"))
            message = str(detail.get("message") or event.get("message") or "upstream error")
            self.error = {
                "message": message,
                "type": str(detail.get("type") or "upstream"),
                "code": detail.get("code"),
            }
            self.finish_reason = "error"
            self.done = True
            final = self._chunk({}, "error")
            final["error"] = self.error
            return [final]
        return []

    # -- the folded answer
    def tool_calls(self) -> list[dict[str, Any]]:
        return [
            {
                "id": buf.call_id,
                "type": "function",
                "function": {"name": buf.name, "arguments": buf.arguments},
            }
            for buf in sorted(self.calls.values(), key=lambda b: b.index)
        ]

    def completion(self) -> dict[str, Any]:
        """The whole answer as one Chat Completions object."""
        message: dict[str, Any] = {"role": "assistant", "content": "".join(self.content) or None}
        if self.reasoning:
            message["reasoning_content"] = "".join(self.reasoning)
        if self.calls:
            message["tool_calls"] = self.tool_calls()
        return {
            "id": self.id,
            "object": "chat.completion",
            "created": self.created,
            "model": self.model,
            "choices": [{"index": 0, "message": message, "finish_reason": self.finish_reason}],
            "usage": dict(self.usage),
        }


def _usage(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    prompt = int(raw.get("input_tokens") or 0)
    completion = int(raw.get("output_tokens") or 0)
    usage: dict[str, Any] = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": int(raw.get("total_tokens") or prompt + completion),
    }
    # Subsets of the reported totals. Keep explicit zero distinct from unavailable.
    for source, target, key, total in (
        ("input", "prompt", "cached_tokens", prompt),
        ("output", "completion", "reasoning_tokens", completion),
    ):
        count = _obj(raw.get(f"{source}_tokens_details")).get(key)
        if type(count) is int and 0 <= count <= total:
            usage[f"{target}_tokens_details"] = {key: count}
    return usage


async def sse_events(lines: AsyncIterator[str]) -> AsyncIterator[dict[str, Any]]:
    """The JSON objects in a ``text/event-stream``; ``[DONE]`` and blanks are skipped."""
    data: list[str] = []
    async for raw in lines:
        line = raw.rstrip("\r\n")
        if line == "":
            if data:
                payload = "\n".join(data)
                data = []
                if payload.strip() == "[DONE]":
                    continue
                try:
                    obj = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    yield obj
            continue
        if line.startswith(":"):
            continue
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        try:
            obj = json.loads("\n".join(data))
        except json.JSONDecodeError:
            return
        if isinstance(obj, dict):
            yield obj


class UpstreamError(Exception):
    """The Codex endpoint answered with an HTTP error before any event. ``code`` is the
    classified kind (``quota``, ``rate_limited``, ``region_blocked``, ``upstream``, …)."""

    def __init__(
        self,
        status: int,
        message: str,
        retry_after: str | None = None,
        code: str = "upstream",
    ):
        super().__init__(message)
        self.status = status
        self.message = message
        self.retry_after = retry_after
        self.code = code

    @classmethod
    def from_error(cls, err: ChatGPTError) -> UpstreamError:
        after = str(err.retry_after) if err.retry_after is not None else None
        return cls(err.status or 502, err.message, after, err.code)


class CodexClient:
    """Sends a Codex Responses body with the sign-in's token and yields the SSE events.

    A 401 refreshes the token once and sends again; the second 401 is the caller's. The
    ``x-codex-*`` headers of every answer are kept in :attr:`limits` (what is left of the
    plan's windows); a request that never gets an answer is a :class:`ChatGPTError`
    ``unreachable``, never the socket's text."""

    def __init__(
        self,
        auth: Auth,
        http: httpx.AsyncClient | None = None,
        url: str = RESPONSES_URL,
        timeout: float = 180.0,
        proxy: str | None = None,
    ):
        self.auth = auth
        self.url = url
        self._http = http
        self._own = http is None
        self.timeout = timeout
        self.proxy = proxy or None
        #: the plan's usage windows from the last answer that carried them
        self.limits: Limits | None = None

    @property
    def http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = http_client(httpx.Timeout(self.timeout, connect=20.0), self.proxy)
        return self._http

    async def close(self) -> None:
        if self._own and self._http is not None:
            await self._http.aclose()
            self._http = None

    async def events(self, body: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        token = await self.auth.token()
        for attempt in (1, 2):
            req = self.http.build_request(
                "POST", self.url, json=body, headers=headers_for(token), timeout=self.timeout
            )
            try:
                response = await self.http.send(req, stream=True)
            except httpx.HTTPError as exc:
                raise classify_transport(exc) from exc
            limits = Limits.from_headers(response.headers)
            if limits is not None:
                self.limits = limits
            if response.status_code == 401 and attempt == 1:
                await response.aclose()
                logger.info("Codex answered 401; refreshing the ChatGPT token once")
                token = await self.auth.token(force_refresh=True)
                continue
            if response.status_code != 200:
                text = (await response.aread()).decode("utf-8", "replace")
                await response.aclose()
                raise UpstreamError.from_error(
                    classify_http(response.status_code, text, response.headers)
                )
            try:
                async for event in sse_events(response.aiter_lines()):
                    yield event
            except httpx.HTTPError as exc:
                raise classify_transport(exc) from exc
            finally:
                await response.aclose()
            return


# --------------------------------------------------------------------------- the backend
class CodexLLM(BaseLLM):
    """``provider = "chatgpt"``: the runtime talks to the Codex endpoint itself, with the
    stored sign-in. ``base_url``/``api_key`` in the slot are ignored (a warning once)."""

    name = "chatgpt"
    supports_native_tools = True
    # every model behind the sign-in reads pictures
    vision_available: bool | None = True

    def __init__(
        self,
        settings: LLMSettings,
        data_dir: Path | None = None,
        client: CodexClient | None = None,
    ):
        self.settings = settings
        if settings.base_url or settings.api_key:
            logger.warning(
                'provider = "chatgpt" uses the sign-in from `nanomuse chatgpt login`; '
                "base_url and api_key in this slot are ignored"
            )
        if settings.vision == "off":
            self.vision_available = False
        if client is None:
            store = TokenStore.in_dir(data_dir or DEFAULT_DATA_DIR)
            proxy = settings.proxy or None
            client = CodexClient(Auth(store, proxy=proxy), timeout=settings.timeout, proxy=proxy)
        self.client = client
        self.model = settings.model or DEFAULT_MODEL
        self._session_fallback = new_fallback()

    async def close(self) -> None:
        await self.client.close()

    async def ask(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "auto",
        on_delta: DeltaCallback | None = None,
        on_reasoning_delta: DeltaCallback | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        with_images = has_images(messages) and self.vision_available is not False
        wire = messages if with_images or not has_images(messages) else without_images(messages)
        chat_messages = []
        for m in wire:
            d = m.to_openai(include_reasoning=False)
            if with_images and m.images:
                d["content"] = content_parts(m)
            chat_messages.append(d)
        body: dict[str, Any] = {"model": self.model, "messages": chat_messages}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice
        extra = dict(self.settings.extra_body or {})
        if self.client.url == RESPONSES_URL and "prompt_cache_key" not in extra:
            # Unlike a random chat id, a CLI session name can be personal. Send an opaque,
            # endpoint-specific key and never add one to a custom transport destination.
            scope = session_id(self._session_fallback)
            body["prompt_cache_key"] = str(
                uuid.uuid5(uuid.NAMESPACE_URL, f"{RESPONSES_URL}#{scope}")
            )
        if "reasoning_effort" in extra:
            body["reasoning_effort"] = extra.pop("reasoning_effort")
        codex_body = to_codex(body)
        # Native Responses settings win over the chat-style shortcut when both are set.
        reasoning = extra.get("reasoning")
        if isinstance(reasoning, dict) and (effort := codex_body["reasoning"].get("effort")):
            extra["reasoning"] = {"effort": effort, **reasoning}
        codex_body.update(extra)
        # a turn on the person's own sign-in: counted in its turn and, when the runtime is
        # signed in to nanoMuse Cloud, sent up to the account's record afterwards
        call = begin_call(None)
        try:
            async for attempt in AsyncRetrying(
                retry=retry_if_exception(is_retryable_llm_error),
                stop=stop_after_attempt(max(1, self.settings.max_retries + 1)),
                wait=wait_with_retry_after(min_s=2.0, max_s=30.0, multiplier=2.0),
                reraise=True,
            ):
                with attempt:
                    if attempt.retry_state.attempt_number > 1:
                        logger.warning(
                            "ChatGPT LLM retry {}/{}",
                            attempt.retry_state.attempt_number - 1,
                            self.settings.max_retries,
                        )
                    state = StreamState(model=self.model)
                    shown_output = False
                    try:
                        async for event in self.client.events(codex_body):
                            for chunk in state.feed(event):
                                delta = chunk["choices"][0]["delta"]
                                if on_delta and delta.get("content"):
                                    shown_output = True
                                    on_delta(str(delta["content"]))
                                if on_reasoning_delta and delta.get("reasoning_content"):
                                    shown_output = True
                                    on_reasoning_delta(str(delta["reasoning_content"]))
                            if state.done:
                                break
                    except Exception as exc:
                        if shown_output:
                            raise PartialStreamError(
                                "the model stream failed after visible text was shown; it was not retried"
                            ) from exc
                        raise
                    if state.error:
                        err_msg = str(state.error.get("message") or "request failed")
                        err_code = str(state.error.get("code") or "upstream")
                        err_status = (
                            429 if "rate" in err_code.lower() or "busy" in err_code.lower() else 502
                        )
                        exc_obj = UpstreamError(err_status, err_msg, code=err_code)
                        if shown_output:
                            raise PartialStreamError(
                                "the model stream failed after visible text was shown; it was not retried"
                            ) from exc_obj
                        raise exc_obj
                    break
        except PartialStreamError as exc:
            cause = exc.__cause__
            if isinstance(cause, (UpstreamError, ChatGPTError)):
                raise RuntimeError(f"ChatGPT: {cause.message}") from exc
            raise
        except UpstreamError as exc:
            raise RuntimeError(f"ChatGPT: {exc.message}") from exc
        except ChatGPTError as exc:
            raise RuntimeError(f"ChatGPT: {exc.message}") from exc
        response = LLMResponse(
            content="".join(state.content).strip() or None,
            tool_calls=[
                ToolCall(
                    id=c["id"],
                    function=Function(
                        name=c["function"]["name"], arguments=c["function"]["arguments"]
                    ),
                )
                for c in state.tool_calls()
            ],
            reasoning="".join(state.reasoning).strip() or None,
            finish_reason=state.finish_reason or "stop",
            usage=dict(state.usage),
            model=self.model,
        )
        end_call(call, settings=self.settings, params=body, response=response)
        return response


__all__ = [
    "CodexClient",
    "CodexLLM",
    "StreamState",
    "UpstreamError",
    "headers_for",
    "sse_events",
    "to_codex",
]
