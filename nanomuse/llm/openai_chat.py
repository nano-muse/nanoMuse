"""OpenAI Chat Completions–compatible provider.

Works with: DeepSeek (``https://api.deepseek.com``), OpenAI, OpenRouter, Ollama,
vLLM, LM Studio, Anthropic/Gemini OpenAI-compatible endpoints, and any internal
gateway that speaks ``/chat/completions`` (extra headers/body supported).
"""

from __future__ import annotations

import json
from typing import Any

import openai
from openai import NOT_GIVEN, AsyncOpenAI
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
)

from nanomuse.config import LLMSettings
from nanomuse.llm.base import (
    BaseLLM,
    DeltaCallback,
    ThinkStreamFilter,
    ToolsUnsupported,
    begin_call,
    end_call,
    proxied_http,
    says_no_tools,
    split_think,
)
from nanomuse.llm.retry import (
    inline_error,
    inline_error_label,
    is_retryable_llm_error,
    wait_with_retry_after,
)
from nanomuse.llm.session import cache_key, client_headers, new_fallback, session_id
from nanomuse.llm.vision import (
    content_parts,
    has_images,
    model_takes_images,
    says_no_images,
    without_images,
)
from nanomuse.logger import logger
from nanomuse.schema import Function, LLMResponse, Message, ToolCall, new_id

try:
    import httpx2 as _httpx  # openai 3.x
except ImportError:
    import httpx as _httpx  # type: ignore[no-redef]


def _gateway_failure(value: Any) -> openai.APIError | None:
    """Keep the error for retry classification without displaying a gateway's raw message."""
    if not (error := inline_error(value)):
        return None
    request = _httpx.Request("POST", "https://api.openai.invalid/v1/chat/completions")
    return openai.APIError(inline_error_label(error), request, body=error)


async def _check_stream_response(stream: Any) -> None:
    # Some gateways ignore stream=True on refusals. The SSE decoder would skip
    # the JSON body and turn it into a retryable empty completion.
    response = getattr(stream, "response", None)
    if response is None:
        return
    mime = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if mime != "application/json" and not mime.endswith("+json"):
        return
    await response.aread()
    try:
        payload = response.json()
    except ValueError:
        return  # Let the SDK consume the cached bytes if the content type was wrong.
    if isinstance(payload, dict) and (failure := _gateway_failure(payload.get("error"))):
        raise failure


class EmptyCompletion(RuntimeError):
    """A 200 with no `choices`: the endpoint had nothing to say (a filter, an overload).
    The ``code`` lets the server word it as a provider failure, not a crash."""

    code = "upstream_empty"


class PartialStreamError(RuntimeError):
    """A stream failed after visible text reached the UI, so replaying would duplicate it."""


_RETRYABLE = (
    openai.APIConnectionError,
    openai.APITimeoutError,
    openai.RateLimitError,
    openai.InternalServerError,
    EmptyCompletion,
)


def _extra_content(obj: Any) -> dict[str, Any] | None:
    value = getattr(obj, "extra_content", None)
    if isinstance(value, dict) and value:
        return value
    extra = getattr(obj, "model_extra", None)
    if isinstance(extra, dict):
        value = extra.get("extra_content")
        if isinstance(value, dict) and value:
            return value
    return None


class OpenAIChatLLM(BaseLLM):
    name = "openai"
    supports_native_tools = True

    def __init__(self, settings: LLMSettings, session_header: str = ""):
        self.settings = settings
        # a vendor that wants one id per conversation (the catalogue's `session_header`)
        # also wants the client's own name rather than the SDK's
        self.session_header = session_header
        self._session_fallback = new_fallback()
        self.client = AsyncOpenAI(
            api_key=settings.api_key or "EMPTY",
            base_url=settings.base_url or None,
            timeout=settings.timeout,
            max_retries=0,  # we retry ourselves so streaming failures are covered too
            default_headers=client_headers(settings.extra_headers, session_header) or None,
            # `[llm] proxy`: this slot's requests through one proxy, the environment's ignored
            http_client=proxied_http(settings.proxy, settings.timeout),
        )
        # what the id says about pictures, so a text-only model is never sent one (and never
        # has to refuse a request first); "on" and "off" are the user's word and stand
        if settings.vision == "auto":
            self.vision_available = model_takes_images(settings.model)

    # ------------------------------------------------------------------ public
    async def ask(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "auto",
        on_delta: DeltaCallback | None = None,
        on_reasoning_delta: DeltaCallback | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        pictures = has_images(messages)
        with_images = (
            pictures and self.settings.vision != "off" and self.vision_available is not False
        )
        params: dict[str, Any] = {
            "model": self.settings.model,
            "messages": self._wire_messages(messages, with_images),
            "temperature": self.settings.temperature,
            "max_tokens": max_tokens or self.settings.max_tokens,
        }
        if tools:
            params["tools"] = tools
            params["tool_choice"] = tool_choice
        if self.settings.extra_body:
            params["extra_body"] = self.settings.extra_body
        if key := cache_key(str(self.client.base_url), self._session_fallback):
            # Check the resolved SDK endpoint, including its default and OPENAI_BASE_URL.
            params["extra_body"] = {"prompt_cache_key": key, **(self.settings.extra_body or {})}
        # where the call sits (relay 0.31: the X-NanoMuse-* headers, to the relay only) and
        # the vendor's own session header, when it has one
        call = begin_call(self.settings.base_url)
        extra_headers = dict(call.headers)
        if self.session_header:
            extra_headers[self.session_header] = session_id(self._session_fallback)
        if extra_headers:
            params["extra_headers"] = extra_headers
        # the body's size, so the next 413 from a relay is diagnosable from the log (the
        # pictures are in it as base64); measured only when debug logging is on
        logger.opt(lazy=True).debug(
            "chat request: {} bytes, {} messages, {} with images",
            lambda: len(json.dumps(params, ensure_ascii=False, default=str)),
            lambda: len(params["messages"]),
            lambda: sum(1 for m in params["messages"] if isinstance(m.get("content"), list)),
        )
        try:
            resp = await self._send(params, on_delta, on_reasoning_delta)
        except openai.BadRequestError as e:
            if tools and says_no_tools(str(e)):
                raise ToolsUnsupported(str(e)) from e
            if with_images and self.settings.vision == "auto" and says_no_images(str(e)):
                # the endpoint refused the request with pictures in it: the same request
                # with the text only, and no pictures for the rest of this run
                logger.warning(
                    "the endpoint rejected a message with images ({}); sending text only "
                    'from now on; set llm.vision = "off" to skip the attempt',
                    str(e).splitlines()[0][:200],
                )
                self.vision_available = False
                params["messages"] = self._wire_messages(messages, False)
                resp = await self._send(params, on_delta, on_reasoning_delta)
                end_call(call, settings=self.settings, params=params, response=resp)
                return resp
            raise
        if with_images and self.vision_available is None:
            self.vision_available = True
        end_call(call, settings=self.settings, params=params, response=resp)
        return resp

    def _wire_messages(self, messages: list[Message], with_images: bool) -> list[dict[str, Any]]:
        wire = messages if with_images or not has_images(messages) else without_images(messages)
        out = []
        for m in wire:
            d = m.to_openai(include_reasoning=self.settings.pass_reasoning)
            if with_images and m.images:
                d["content"] = content_parts(m)
            out.append(d)
        return out

    async def _send(
        self,
        params: dict[str, Any],
        on_delta: DeltaCallback | None,
        on_reasoning_delta: DeltaCallback | None = None,
    ) -> LLMResponse:
        async for attempt in AsyncRetrying(
            retry=retry_if_exception(is_retryable_llm_error),
            stop=stop_after_attempt(max(1, self.settings.max_retries + 1)),
            wait=wait_with_retry_after(min_s=2.0, max_s=30.0, multiplier=2.0),
            reraise=True,
        ):
            with attempt:
                if attempt.retry_state.attempt_number > 1:
                    logger.warning(
                        "LLM retry {}/{}",
                        attempt.retry_state.attempt_number - 1,
                        self.settings.max_retries,
                    )
                if self.settings.stream:
                    return await self._ask_stream(params, on_delta, on_reasoning_delta)
                return await self._ask_once(params)
        raise RuntimeError("unreachable")  # pragma: no cover

    async def close(self) -> None:
        await self.client.close()

    # ------------------------------------------------------------------ internals
    async def _ask_once(self, params: dict[str, Any]) -> LLMResponse:
        completion = await self.client.chat.completions.create(**params, stream=False)
        if failure := _gateway_failure(getattr(completion, "error", None)):
            raise failure
        if not completion.choices:
            # some gateways answer a content filter or an overload with a 200 and no choices
            raise EmptyCompletion("the endpoint answered with no choices")
        choice = completion.choices[0]
        msg = choice.message
        content, think_reasoning = split_think(msg.content)
        reasoning = getattr(msg, "reasoning_content", None) or think_reasoning
        tool_calls = [
            ToolCall(
                id=tc.id or new_id(),
                function=Function(
                    name=tc.function.name, arguments=tc.function.arguments or "{}"
                ),
                extra_content=_extra_content(tc),
            )
            for tc in (msg.tool_calls or [])
            if getattr(tc, "function", None) is not None
        ]
        usage = completion.usage.model_dump(exclude_none=True) if completion.usage else {}
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            reasoning=reasoning,
            finish_reason=choice.finish_reason,
            usage=usage,
            model=completion.model,
        )

    async def _ask_stream(
        self,
        params: dict[str, Any],
        on_delta: DeltaCallback | None,
        on_reasoning_delta: DeltaCallback | None = None,
    ) -> LLMResponse:
        stream = await self.client.chat.completions.create(
            **params, stream=True, stream_options={"include_usage": True}
        )
        think = ThinkStreamFilter()
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_acc: dict[int, dict[str, Any]] = {}
        finish_reason: str | None = None
        usage: dict[str, Any] = {}
        model: str | None = None

        try:
            await _check_stream_response(stream)
            next_unindexed = 0
            async for chunk in stream:
                if failure := _gateway_failure(getattr(chunk, "error", None)):
                    raise failure
                if chunk.usage:
                    usage = chunk.usage.model_dump(exclude_none=True)
                model = model or getattr(chunk, "model", None)
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                delta = choice.delta
                if choice.finish_reason:
                    finish_reason = choice.finish_reason
                if delta is None:
                    continue
                rc = getattr(delta, "reasoning_content", None)
                if rc:
                    reasoning_parts.append(rc)
                    if on_reasoning_delta:
                        on_reasoning_delta(rc)
                if delta.content:
                    visible = think.feed(delta.content)
                    if visible:
                        content_parts.append(visible)
                        if on_delta:
                            on_delta(visible)
                for tc in delta.tool_calls or []:
                    if tc.index is not None:
                        idx = tc.index
                    elif tc.id:
                        idx = next_unindexed
                        while idx in tool_acc:
                            idx += 1
                        next_unindexed = idx + 1
                    else:
                        idx = max(tool_acc) if tool_acc else 0
                    acc = tool_acc.setdefault(
                        idx,
                        {"id": None, "name": "", "arguments": "", "extra_content": None},
                    )
                    if tc.id:
                        acc["id"] = tc.id
                    extra = _extra_content(tc)
                    if extra:
                        acc["extra_content"] = extra
                    if tc.function is not None:
                        if tc.function.name:
                            acc["name"] += tc.function.name
                        if tc.function.arguments:
                            acc["arguments"] += tc.function.arguments
        except Exception as exc:
            # The SDK itself raises a base APIError before yielding a standard SSE error.
            # Keep HTTP status and transport exceptions intact.
            failure = _gateway_failure(exc.body) if type(exc) is openai.APIError else None
            # what the person already saw is not shown twice: text or thinking streamed live
            if (content_parts and on_delta is not None) or (
                reasoning_parts and on_reasoning_delta is not None
            ):
                raise PartialStreamError(
                    "the model stream failed after visible text was shown; it was not retried"
                ) from (failure or exc)
            if failure is not None:
                raise failure from None
            raise
        finally:
            closer = getattr(stream, "close", None) or getattr(stream, "aclose", None)
            if callable(closer):
                try:
                    res = closer()
                    if hasattr(res, "__await__"):
                        await res
                except Exception:  # noqa: BLE001
                    pass

        tail = think.flush()
        if tail:
            content_parts.append(tail)
            if on_delta:
                on_delta(tail)

        tool_calls = [
            ToolCall(
                id=acc["id"] or new_id(),
                function=Function(name=acc["name"], arguments=acc["arguments"] or "{}"),
                extra_content=acc.get("extra_content"),
            )
            for _, acc in sorted(tool_acc.items())
            if acc["name"]
        ]
        content = "".join(content_parts).strip() or None
        reasoning = "".join(reasoning_parts).strip() or think.reasoning
        if content is None and not tool_calls and reasoning is None and finish_reason is None:
            raise EmptyCompletion("the endpoint ended the stream with no content")
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            reasoning=reasoning,
            finish_reason=finish_reason,
            usage=usage,
            model=model,
        )


__all__ = ["OpenAIChatLLM", "NOT_GIVEN", "PartialStreamError"]
