"""Tests for secret-free Gemini OAuth (token store, PKCE, refresh, backend, proxy, factory)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from nanomuse.config import LLMSettings
from nanomuse.llm.factory import create_llm, llm_ready
from nanomuse.llm.gemini_backend import GeminiOAuthClient, GeminiOAuthLLM, to_gemini_payload
from nanomuse.llm.gemini_oauth import (
    Auth,
    ClientCredentials,
    GeminiOAuthError,
    GeminiToken,
    TokenStore,
    build_authorize_url,
    discover_project_id,
    exchange_code,
    extract_project_id,
    generate_pkce,
    parse_callback_input,
    refresh_access_token,
    resolve_client_credentials,
)
from nanomuse.llm.gemini_proxy import create_proxy_app
from nanomuse.schema import Message


def test_resolve_client_credentials_requires_user_supplied_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NANOMUSE_GEMINI_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("NANOMUSE_GEMINI_OAUTH_CLIENT_SECRET", raising=False)
    with pytest.raises(GeminiOAuthError) as exc:
        resolve_client_credentials()
    assert exc.value.code == "missing_client_credentials"
    assert "June 18, 2026" in exc.value.message

    monkeypatch.setenv("NANOMUSE_GEMINI_OAUTH_CLIENT_ID", "test-cid.apps.googleusercontent.com")
    monkeypatch.setenv("NANOMUSE_GEMINI_OAUTH_CLIENT_SECRET", "test-secret-value")
    creds = resolve_client_credentials()
    assert creds.client_id == "test-cid.apps.googleusercontent.com"
    assert creds.client_secret == "test-secret-value"


def test_pkce_authorize_url_and_callback_parsing() -> None:
    verifier, challenge = generate_pkce()
    assert len(verifier) == 64
    assert challenge and "=" not in challenge
    url = build_authorize_url("cid-123", state="st-xyz", code_challenge=challenge)
    assert "client_id=cid-123" in url
    assert "code_challenge_method=S256" in url
    assert "access_type=offline" in url

    code, state = parse_callback_input(
        "http://localhost:8085/oauth2callback?code=auth-42&state=st-xyz",
        expected_state="st-xyz",
    )
    assert code == "auth-42" and state == "st-xyz"

    with pytest.raises(GeminiOAuthError) as bad_state:
        parse_callback_input(
            "http://localhost:8085/oauth2callback?code=auth-42&state=wrong",
            expected_state="st-xyz",
        )
    assert bad_state.value.code == "state_mismatch"


def test_extract_project_id_handles_all_google_keys() -> None:
    assert extract_project_id({"cloudaicompanionProject": "proj-a"}) == "proj-a"
    assert extract_project_id({"project": "projects/proj-b"}) == "proj-b"
    assert extract_project_id({"gcpProjectId": "proj-c"}) == "proj-c"
    assert extract_project_id({"projectId": "proj-d"}) == "proj-d"


@pytest.mark.asyncio
async def test_exchange_refresh_store_and_project_discovery(tmp_path: Path) -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url)))
        if str(request.url).endswith("/token"):
            body = request.content.decode("utf-8")
            if "grant_type=authorization_code" in body:
                return httpx.Response(
                    200,
                    json={
                        "access_token": "ya29.first",
                        "refresh_token": "1//ref",
                        "expires_in": 3600,
                    },
                )
            if "grant_type=refresh_token" in body:
                return httpx.Response(200, json={"access_token": "ya29.second", "expires_in": 3600})
        if ":loadCodeAssist" in str(request.url):
            return httpx.Response(200, json={"cloudaicompanionProject": "my-gcp-proj"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        creds = ClientCredentials("cid", "csec")
        tok = await exchange_code(code="abc", code_verifier="ver", creds=creds, http=http)
        assert tok.access_token == "ya29.first"
        assert tok.refresh_token == "1//ref"
        tok.project_id = await discover_project_id(tok.access_token, http=http)
        assert tok.project_id == "my-gcp-proj"

        store = TokenStore.in_dir(tmp_path)
        store.save(tok)
        if os.name != "nt":
            assert store.path.stat().st_mode & 0o777 == 0o600
        loaded = store.load()
        assert loaded is not None and loaded.project_id == "my-gcp-proj"

        # Force refresh preserves refresh_token when Google omits it on refresh.
        refreshed = await refresh_access_token(loaded, creds=creds, http=http)
        assert refreshed.access_token == "ya29.second"
        assert refreshed.refresh_token == "1//ref"


@pytest.mark.asyncio
async def test_gemini_oauth_backend_streams_text_reasoning_and_tool_calls(tmp_path: Path) -> None:
    store = TokenStore.in_dir(tmp_path)
    store.save(
        GeminiToken(
            access_token="ya29.live",
            refresh_token="1//ref",
            expires_at=time.time() + 3600,
            project_id="my-proj",
            client_id="cid",
            client_secret="csec",
        )
    )
    captured: dict[str, object] = {}

    sse = (
        'data: {"response":{"candidates":[{"content":{"parts":[{"text":"thinking...","thought":true}]}}]}}\n\n'
        'data: {"response":{"candidates":[{"content":{"parts":[{"text":"Hello "}]}}]}}\n\n'
        'data: {"response":{"candidates":[{"content":{"parts":[{"text":"world"},{"functionCall":{"name":"get_weather","args":{"city":"Hangzhou"}}}]},"finishReason":"STOP"}],"usageMetadata":{"promptTokenCount":12,"candidatesTokenCount":5,"totalTokenCount":17}}}\n\n'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = GeminiOAuthClient(Auth(store, http=http), http=http)
        deltas: list[str] = []
        thoughts: list[str] = []
        resp = await client.complete(
            "gemini-3.8-flash",
            [Message.system("Be brief."), Message.user("Weather?")],
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "get_weather",
                        "description": "Get weather",
                        "parameters": {
                            "type": "object",
                            "properties": {"city": {"type": "string"}},
                        },
                    },
                }
            ],
            on_delta=deltas.append,
            on_reasoning_delta=thoughts.append,
        )
    assert captured["auth"] == "Bearer ya29.live"
    assert str(captured["url"]).endswith(":streamGenerateContent?alt=sse")
    assert isinstance(captured["body"], dict) and captured["body"]["project"] == "my-proj"
    assert resp.content == "Hello world"
    assert resp.reasoning == "thinking..."
    assert deltas == ["Hello ", "world"]
    assert thoughts == ["thinking..."]
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].function.name == "get_weather"
    assert resp.tool_calls[0].function.parsed_arguments() == {"city": "Hangzhou"}
    assert resp.finish_reason == "tool_calls"
    assert resp.usage["total_tokens"] == 17


def test_proxy_factory_and_llm_ready(tmp_path: Path) -> None:
    settings = LLMSettings(provider="gemini_oauth", model="gemini-3.8-flash")
    assert llm_ready(settings, data_dir=tmp_path) is False
    store = TokenStore.in_dir(tmp_path)
    store.save(
        GeminiToken(
            access_token="ya29.tok",
            refresh_token="1//r",
            expires_at=time.time() + 3600,
            client_id="cid",
            client_secret="csec",
        )
    )
    assert llm_ready(settings, data_dir=tmp_path) is True
    llm = create_llm(settings, data_dir=tmp_path)
    assert isinstance(getattr(llm, "inner", llm), GeminiOAuthLLM)

    sse = 'data: {"candidates":[{"content":{"parts":[{"text":"pong"}]},"finishReason":"STOP"}]}\n\n'

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"}
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = GeminiOAuthClient(Auth(store, http=http), http=http)
    app, bearer = create_proxy_app(client=client)
    tc = TestClient(app)
    assert tc.get("/v1/models").status_code == 401
    models = tc.get("/v1/models", headers={"Authorization": f"Bearer {bearer}"})
    assert models.status_code == 200
    assert any(m["id"] == "gemini-3.8-flash" for m in models.json()["data"])
    reply = tc.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {bearer}"},
        json={"model": "gemini-3.8-flash", "messages": [{"role": "user", "content": "ping"}]},
    )
    assert reply.status_code == 200
    assert reply.json()["choices"][0]["message"]["content"] == "pong"
    assert to_gemini_payload([Message.user("hi")])["contents"][0]["parts"][0]["text"] == "hi"
