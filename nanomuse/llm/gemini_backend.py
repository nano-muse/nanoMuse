"""Gemini OAuth backend client and :class:`BaseLLM` implementation.

Speaks either Google Cloud Code Assist (``cloudcode-pa.googleapis.com/v1internal``)
when a GCP project ID is configured/discovered, or the standard Gemini REST API
(``generativelanguage.googleapis.com/v1beta``) with ``Authorization: Bearer <token>``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
from loguru import logger
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt

from nanomuse.config import LLMSettings
from nanomuse.llm.base import BaseLLM, DeltaCallback
from nanomuse.llm.gemini_oauth import (
    CLI_USER_AGENT,
    CLOUD_CODE_BASE,
    DEFAULT_MODEL,
    GEMINI_API_BASE,
    Auth,
    GeminiOAuthError,
    TokenStore,
    http_client,
)
from nanomuse.llm.openai_chat import EmptyCompletion, PartialStreamError
from nanomuse.llm.retry import is_retryable_llm_error, wait_with_retry_after
from nanomuse.llm.vision import image_data_url, without_images
from nanomuse.schema import Function, LLMResponse, Message, Role, ToolCall, new_id


def _append_user_parts(contents: list[dict[str, Any]], parts: list[dict[str, Any]]) -> None:
    """Append user-role parts, coalescing consecutive user turns as Gemini requires."""
    if not parts:
        return
    if contents and contents[-1].get("role") == "user":
        contents[-1]["parts"].extend(parts)
    else:
        contents.append({"role": "user", "parts": parts})


def to_gemini_payload(
    messages: list[Message],
    *,
    tools: list[dict[str, Any]] | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    with_images: bool = True,
) -> dict[str, Any]:
    """Translate nanoMuse :class:`Message` history & OpenAI-style tool schemas to Gemini JSON."""
    wire = messages if with_images else without_images(messages)
    system_parts: list[str] = []
    contents: list[dict[str, Any]] = []
    tool_names: dict[str, str] = {}

    for msg in wire:
        if msg.role == Role.SYSTEM:
            if msg.content:
                system_parts.append(msg.content)
            continue
        if msg.role == Role.USER:
            parts: list[dict[str, Any]] = []
            if msg.content:
                parts.append({"text": msg.content})
            if with_images and msg.images:
                for path in msg.images:
                    url = image_data_url(path)
                    if url and url.startswith("data:") and ";base64," in url:
                        header, b64 = url.split(";base64,", 1)
                        mime = header[5:] or "image/jpeg"
                        parts.append({"inlineData": {"mimeType": mime, "data": b64}})
            _append_user_parts(contents, parts)
            continue
        if msg.role == Role.ASSISTANT:
            parts = []
            if msg.content:
                parts.append({"text": msg.content})
            for tc in msg.tool_calls or []:
                tool_names[tc.id] = tc.function.name
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except ValueError:
                    args = {}
                if not isinstance(args, dict):
                    args = {"value": args}
                parts.append({"functionCall": {"name": tc.function.name, "args": args}})
            if parts:
                contents.append({"role": "model", "parts": parts})
            continue
        if msg.role == Role.TOOL:
            fn_name = msg.name or tool_names.get(msg.tool_call_id or "", "tool")
            _append_user_parts(
                contents,
                [
                    {
                        "functionResponse": {
                            "name": fn_name,
                            "response": {"output": msg.content or ""},
                        }
                    }
                ],
            )

    payload: dict[str, Any] = {"contents": contents}
    if system_parts:
        payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}

    gen_cfg: dict[str, Any] = {}
    if max_tokens is not None:
        gen_cfg["maxOutputTokens"] = int(max_tokens)
    if temperature is not None:
        gen_cfg["temperature"] = float(temperature)
    if gen_cfg:
        payload["generationConfig"] = gen_cfg

    if tools:
        decls: list[dict[str, Any]] = []
        for tool in tools:
            fn = tool.get("function") if isinstance(tool, dict) else None
            if not isinstance(fn, dict) or not fn.get("name"):
                continue
            decl: dict[str, Any] = {
                "name": str(fn["name"]),
                "description": str(fn.get("description") or ""),
            }
            if isinstance(fn.get("parameters"), dict):
                decl["parameters"] = fn["parameters"]
            decls.append(decl)
        if decls:
            payload["tools"] = [{"functionDeclarations": decls}]

    return payload


def unwrap_gemini_envelope(chunk: dict[str, Any]) -> dict[str, Any]:
    """Cloud Code Assist wraps each SSE object in ``{"response": {...}}``."""
    inner = chunk.get("response")
    return inner if isinstance(inner, dict) else chunk


class GeminiOAuthClient:
    """Async streaming client for Gemini OAuth (Cloud Code Assist or direct Bearer API)."""

    def __init__(
        self,
        auth: Auth,
        *,
        proxy: str | None = None,
        http: httpx.AsyncClient | None = None,
        cloud_code_base: str = CLOUD_CODE_BASE,
        api_base: str = GEMINI_API_BASE,
    ) -> None:
        self.auth = auth
        self.proxy = proxy
        self._http = http
        self.cloud_code_base = cloud_code_base.rstrip("/")
        self.api_base = api_base.rstrip("/")
        self._session_id = str(uuid.uuid4())

    def build_request(
        self,
        model: str,
        payload: dict[str, Any],
        *,
        access_token: str,
        project_id: str,
        stream: bool = True,
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        method = "streamGenerateContent?alt=sse" if stream else "generateContent"
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "User-Agent": CLI_USER_AGENT,
        }
        if project_id:
            url = f"{self.cloud_code_base}:{method}"
            body: dict[str, Any] = {
                "model": model,
                "project": project_id,
                "user_prompt_id": self._session_id,
                "request": payload,
            }
            return url, headers, body
        url = f"{self.api_base}/models/{model}:{method}"
        return url, headers, payload

    async def stream_events(
        self,
        model: str,
        payload: dict[str, Any],
    ) -> AsyncIterator[dict[str, Any]]:
        token = await self.auth.access_token()
        owns = self._http is None
        client = self._http or http_client(proxy=self.proxy, timeout=180.0)
        try:
            for attempt in range(2):
                url, headers, body = self.build_request(
                    model,
                    payload,
                    access_token=token.access_token,
                    project_id=token.project_id,
                    stream=True,
                )
                async with client.stream("POST", url, json=body, headers=headers) as res:
                    if res.status_code == 401 and attempt == 0:
                        token = await self.auth.access_token(force_refresh=True)
                        continue
                    if res.status_code >= 400:
                        raw = (await res.aread()).decode("utf-8", errors="replace")
                        raise GeminiOAuthError(
                            f"http_{res.status_code}",
                            f"Gemini OAuth request failed (HTTP {res.status_code}): {raw[:400]}",
                            status=res.status_code,
                        )
                    async for line in res.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw_data = line[5:].strip()
                        if not raw_data or raw_data == "[DONE]":
                            continue
                        try:
                            parsed = json.loads(raw_data)
                        except ValueError:
                            continue
                        if isinstance(parsed, dict):
                            yield unwrap_gemini_envelope(parsed)
                    return
        finally:
            if owns:
                await client.aclose()

    async def complete(
        self,
        model: str,
        messages: list[Message],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        with_images: bool = True,
        on_delta: DeltaCallback | None = None,
        on_reasoning_delta: DeltaCallback | None = None,
    ) -> LLMResponse:
        payload = to_gemini_payload(
            messages,
            tools=tools,
            max_tokens=max_tokens,
            temperature=temperature,
            with_images=with_images,
        )
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        finish_reason = "stop"
        usage: dict[str, Any] = {}

        async for chunk in self.stream_events(model, payload):
            meta = chunk.get("usageMetadata")
            if isinstance(meta, dict):
                usage = {
                    "prompt_tokens": int(meta.get("promptTokenCount") or 0),
                    "completion_tokens": int(meta.get("candidatesTokenCount") or 0),
                    "total_tokens": int(meta.get("totalTokenCount") or 0),
                }
            for cand in chunk.get("candidates") or []:
                if not isinstance(cand, dict):
                    continue
                fr = cand.get("finishReason")
                if isinstance(fr, str) and fr:
                    finish_reason = _map_finish_reason(fr)
                content = cand.get("content")
                if not isinstance(content, dict):
                    continue
                for part in content.get("parts") or []:
                    if not isinstance(part, dict):
                        continue
                    if isinstance(part.get("text"), str):
                        piece = part["text"]
                        if part.get("thought") is True:
                            reasoning_parts.append(piece)
                            if on_reasoning_delta is not None:
                                on_reasoning_delta(piece)
                        else:
                            text_parts.append(piece)
                            if on_delta is not None:
                                on_delta(piece)
                    fc = part.get("functionCall")
                    if isinstance(fc, dict) and fc.get("name"):
                        args = fc.get("args")
                        args_json = json.dumps(
                            args if isinstance(args, dict) else {}, ensure_ascii=False
                        )
                        tool_calls.append(
                            ToolCall(
                                id=new_id("call"),
                                function=Function(name=str(fc["name"]), arguments=args_json),
                            )
                        )

        if tool_calls:
            finish_reason = "tool_calls"
        content_text = "".join(text_parts) or None
        reasoning_text = "".join(reasoning_parts) or None
        if content_text is None and reasoning_text is None and not tool_calls:
            raise EmptyCompletion("Gemini OAuth returned an empty response")
        return LLMResponse(
            content=content_text,
            tool_calls=tool_calls,
            reasoning=reasoning_text,
            finish_reason=finish_reason,
            usage=usage,
            model=model,
        )


def _map_finish_reason(reason: str) -> str:
    upper = reason.upper()
    if upper == "MAX_TOKENS":
        return "length"
    if upper in ("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT"):
        return "content_filter"
    return "stop"


class GeminiOAuthLLM(BaseLLM):
    """nanoMuse :class:`BaseLLM` backed by :class:`GeminiOAuthClient`."""

    name = "gemini_oauth"

    def __init__(
        self,
        settings: LLMSettings,
        *,
        data_dir: Path | None = None,
        client: GeminiOAuthClient | None = None,
    ) -> None:
        self.settings = settings
        self.model = settings.model or DEFAULT_MODEL
        if client is not None:
            self.client = client
        else:
            if data_dir is None:
                raise GeminiOAuthError("missing_data_dir", "data_dir is required for gemini_oauth")
            auth = Auth(TokenStore.in_dir(data_dir), proxy=settings.proxy.strip() or None)
            self.client = GeminiOAuthClient(auth, proxy=settings.proxy.strip() or None)

    async def ask(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "auto",
        on_delta: DeltaCallback | None = None,
        on_reasoning_delta: DeltaCallback | None = None,
        max_tokens: int | None = None,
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
                        "Gemini OAuth LLM retry {}/{}",
                        attempt.retry_state.attempt_number - 1,
                        self.settings.max_retries,
                    )
                shown_output = False

                def _delta(piece: str) -> None:
                    nonlocal shown_output
                    shown_output = True
                    if on_delta is not None:
                        on_delta(piece)

                def _reasoning(piece: str) -> None:
                    nonlocal shown_output
                    shown_output = True
                    if on_reasoning_delta is not None:
                        on_reasoning_delta(piece)

                try:
                    return await self.client.complete(
                        self.model,
                        messages,
                        tools=tools if tool_choice != "none" else None,
                        max_tokens=max_tokens or self.settings.max_tokens,
                        temperature=self.settings.temperature,
                        with_images=self.settings.vision != "off",
                        on_delta=_delta if on_delta is not None else None,
                        on_reasoning_delta=_reasoning if on_reasoning_delta is not None else None,
                    )
                except Exception as exc:
                    if shown_output:
                        raise PartialStreamError(
                            "the model stream failed after visible text was shown; it was not retried"
                        ) from exc
                    raise
        raise RuntimeError("unreachable")  # pragma: no cover
