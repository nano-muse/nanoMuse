"""Loopback OpenAI-compatible proxy over Gemini OAuth (``nanomuse gemini proxy``).

Accepts standard OpenAI ``/v1/models`` and ``/v1/chat/completions`` requests authenticated
with a local loopback bearer token and forwards them to :class:`GeminiOAuthClient`.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from nanomuse.llm.gemini_backend import GeminiOAuthClient
from nanomuse.llm.gemini_oauth import (
    BUILTIN_MODELS,
    DEFAULT_MODEL,
    Auth,
    GeminiOAuthError,
    TokenStore,
)
from nanomuse.schema import Function, Message, Role, ToolCall, new_id


def _openai_messages(raw_messages: list[dict[str, Any]]) -> list[Message]:
    out: list[Message] = []
    for item in raw_messages:
        role_raw = str(item.get("role") or "user").lower()
        content = item.get("content")
        if isinstance(content, list):
            text = "\n".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        else:
            text = "" if content is None else str(content)
        if role_raw == "system":
            out.append(Message.system(text))
        elif role_raw == "assistant":
            tcs: list[ToolCall] = []
            for raw_tc in item.get("tool_calls") or []:
                fn = raw_tc.get("function") if isinstance(raw_tc, dict) else None
                if isinstance(fn, dict) and fn.get("name"):
                    tcs.append(
                        ToolCall(
                            id=str(raw_tc.get("id") or new_id()),
                            function=Function(
                                name=str(fn["name"]),
                                arguments=str(fn.get("arguments") or "{}"),
                            ),
                        )
                    )
            out.append(Message.assistant(content=text or None, tool_calls=tcs or None))
        elif role_raw == "tool":
            out.append(
                Message(
                    role=Role.TOOL,
                    content=text,
                    tool_call_id=str(item.get("tool_call_id") or ""),
                    name=str(item.get("name") or "") or None,
                )
            )
        else:
            out.append(Message.user(text))
    return out


def create_proxy_app(
    *,
    data_dir: Path | None = None,
    client: GeminiOAuthClient | None = None,
    token: str | None = None,
    proxy: str | None = None,
) -> tuple[FastAPI, str]:
    """Build the FastAPI loopback proxy app and return ``(app, local_bearer_token)``."""
    bearer = token or ("nm_gemini_" + secrets.token_hex(16))
    if client is None:
        if data_dir is None:
            raise ValueError("data_dir or client is required")
        auth = Auth(TokenStore.in_dir(data_dir), proxy=proxy)
        client = GeminiOAuthClient(auth, proxy=proxy)

    app = FastAPI(title="nanoMuse Gemini OAuth Proxy")

    def _check(request: Request) -> None:
        got = request.headers.get("authorization", "")
        if not secrets.compare_digest(got.encode(), f"Bearer {bearer}".encode()):
            raise HTTPException(status_code=401, detail="invalid loopback token")

    @app.get("/v1/models")
    async def list_models(request: Request) -> dict[str, Any]:
        _check(request)
        now = int(time.time())
        return {
            "object": "list",
            "data": [
                {"id": m, "object": "model", "created": now, "owned_by": "google"}
                for m in BUILTIN_MODELS
            ],
        }

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request) -> Any:
        _check(request)
        body = await request.json()
        model = str(body.get("model") or DEFAULT_MODEL)
        messages = _openai_messages(list(body.get("messages") or []))
        tools = body.get("tools") if isinstance(body.get("tools"), list) else None
        max_tokens = body.get("max_tokens") or body.get("max_completion_tokens")
        temperature = body.get("temperature")
        stream = bool(body.get("stream"))
        chat_id = f"chatcmpl-{secrets.token_hex(12)}"
        created = int(time.time())

        if not stream:
            try:
                resp = await client.complete(
                    model,
                    messages,
                    tools=tools,
                    max_tokens=int(max_tokens) if max_tokens is not None else None,
                    temperature=float(temperature) if temperature is not None else None,
                )
            except GeminiOAuthError as exc:
                return JSONResponse(
                    {"error": {"message": exc.message, "type": "gemini_oauth", "code": exc.code}},
                    status_code=exc.status or 502,
                )
            msg: dict[str, Any] = {"role": "assistant", "content": resp.content or ""}
            if resp.tool_calls:
                msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                    }
                    for tc in resp.tool_calls
                ]
            return {
                "id": chat_id,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [
                    {"index": 0, "message": msg, "finish_reason": resp.finish_reason or "stop"}
                ],
                "usage": resp.usage,
            }

        async def _sse() -> AsyncIterator[str]:
            try:
                resp = await client.complete(
                    model,
                    messages,
                    tools=tools,
                    max_tokens=int(max_tokens) if max_tokens is not None else None,
                    temperature=float(temperature) if temperature is not None else None,
                )
            except GeminiOAuthError as exc:
                err = {"error": {"message": exc.message, "code": exc.code}}
                yield f"data: {json.dumps(err)}\n\n"
                yield "data: [DONE]\n\n"
                return
            if resp.content:
                chunk = {
                    "id": chat_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": resp.content},
                            "finish_reason": None,
                        }
                    ],
                }
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            if resp.tool_calls:
                tc_deltas = [
                    {
                        "index": i,
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                    }
                    for i, tc in enumerate(resp.tool_calls)
                ]
                chunk = {
                    "id": chat_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [
                        {"index": 0, "delta": {"tool_calls": tc_deltas}, "finish_reason": None}
                    ],
                }
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            end_chunk = {
                "id": chat_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [
                    {"index": 0, "delta": {}, "finish_reason": resp.finish_reason or "stop"}
                ],
            }
            yield f"data: {json.dumps(end_chunk)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(_sse(), media_type="text/event-stream")

    return app, bearer
