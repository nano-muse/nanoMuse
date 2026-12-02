"""Previously installed clients use the same Cloud account and chat API after the provider switch."""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest
from test_cloud import APP_UA, sign_up

from nanomuse_cloud.api import create_app
from nanomuse_cloud.config import PREVIOUS_CLOUD_MODEL, QIANFAN_BASE, QIANFAN_CHAT, QIANFAN_GUI, QIANFAN_IMAGE, QIANFAN_VIDEO, Settings
from nanomuse_cloud.db import Database
from nanomuse_cloud.senders import LogSender
from nanomuse_cloud.service import Cloud


@pytest.fixture
def qianfan(monkeypatch):
    monkeypatch.delenv("CLOUD_MODELS")
    monkeypatch.delenv("CLOUD_MEDIA_ENABLED")
    monkeypatch.setenv("UPSTREAM_BASE", QIANFAN_BASE)
    monkeypatch.setenv("QIANFAN_API_KEY", "primary-key")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "compat-key")
    return Settings(database=":memory:", secret="test-secret", per_minute_requests=100)


def test_qianfan_credentials_and_prices(monkeypatch, qianfan):
    assert qianfan.upstream_key == "primary-key"
    assert not qianfan.any_model_members and not qianfan.catalog_enabled
    assert qianfan.unlisted_model("some-other-model", "chat") is None
    assert qianfan.model(QIANFAN_CHAT).cached_in_rate == 0.02
    gui = qianfan.model(QIANFAN_GUI)
    assert gui.chat_cost_uy(131072, 200) == round(131072 * 1.2 + 200 * 7.2)
    assert gui.chat_cost_uy(131073, 200) == 131073 * 3 + 200 * 18
    monkeypatch.delenv("QIANFAN_API_KEY")
    assert Settings().upstream_key == "compat-key"
    monkeypatch.delenv("DASHSCOPE_API_KEY")
    monkeypatch.setenv("UPSTREAM_KEY", "previous-provider")
    assert Settings().upstream_key == ""
    monkeypatch.setenv("QIANFAN_API_KEY", "baidu-only")
    monkeypatch.setenv("UPSTREAM_BASE", "https://self-hosted.invalid/v1")
    assert Settings().upstream_key == "previous-provider"


async def test_qianfan_cached_models_and_hands_share_the_same_account(qianfan):
    calls = []

    def upstream(req: httpx.Request) -> httpx.Response:
        assert req.url == f"{QIANFAN_BASE}/chat/completions"
        assert req.headers["authorization"] == "Bearer primary-key"
        assert "x-nanomuse-trajectory" not in req.headers
        body = json.loads(req.content)
        calls.append(body)
        usage = {"prompt_tokens": 1000, "completion_tokens": 100}
        message = {"choices": [{"message": {"content": "ok"}}], "usage": usage}
        if body.get("stream"):
            answer = {"choices": [{"delta": {"content": "ok"}}]}
            return httpx.Response(
                200, content=f"data: {json.dumps(answer)}\n\ndata: {json.dumps({'choices': [], 'usage': usage})}\n\ndata: [DONE]\n\n"
            )
        return httpx.Response(200, json=message)

    sender = LogSender()
    cloud = Cloud(qianfan, Database(":memory:"), sender)
    app = create_app(qianfan, cloud, upstream_transport=httpx.MockTransport(upstream))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://cloud.test", headers=APP_UA) as client:
        signed = await sign_up(client, sender)
        auth = {"Authorization": f"Bearer {signed['api_key']}"}
        listing = (await client.get("/v1/models", headers=auth)).json()
        assert [m["id"] for m in listing["data"]] == [QIANFAN_CHAT, QIANFAN_GUI, QIANFAN_IMAGE, QIANFAN_VIDEO]
        assert listing["data"][0]["nanomuse"]["recommended_for"] == ["chat"]
        assert listing["data"][1]["nanomuse"]["recommended_for"] == ["gui"]
        old = await client.get(f"/v1/models/{PREVIOUS_CLOUD_MODEL}", headers=auth)
        assert old.status_code == 200 and old.json()["id"] == QIANFAN_CHAT
        assert (await client.get("/v1/models/", headers=auth)).json() == listing
        prompt = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://image.invalid/picture.png"}}]}
        for saved in (PREVIOUS_CLOUD_MODEL, "deepseek-v4.1-flash", "qwen3.8-27b", "qwen3.8-flash"):
            reply = await client.post(
                "/v1/chat/completions", headers=auth, json={"model": saved, "messages": [prompt], "reasoning_effort": "high"}
            )
            assert reply.status_code == 200 and reply.json()["model"] == QIANFAN_CHAT
            assert calls[-1]["model"] == QIANFAN_CHAT and calls[-1]["thinking"] == {"type": "enabled"}
            assert "enable_thinking" not in calls[-1]
        old_screen = {
            "role": "system",
            "content": "You are the hands of Muse, a personal agent, on the user's own Android phone. You see the screen only as a screenshot.",
        }
        for saved, messages, headers in (
            (PREVIOUS_CLOUD_MODEL, [prompt], {**auth, "X-NanoMuse-Trajectory": "screen-run"}),
            (PREVIOUS_CLOUD_MODEL, [old_screen, prompt], auth),
            (QIANFAN_GUI, [prompt], auth),
        ):
            reply = await client.post("/v1/chat/completions", headers=headers, json={"model": saved, "messages": messages, "stream": True})
            assert reply.status_code == 200 and "[DONE]" in reply.text
            assert calls[-1]["model"] == QIANFAN_GUI and calls[-1]["enable_thinking"] is False
            assert "thinking" not in calls[-1] and calls[-1]["stream_options"] == {"include_usage": True}
        assert all(call["model"] != PREVIOUS_CLOUD_MODEL for call in calls)
        assert len({call["user"] for call in calls}) == 1
        before = len(calls)
        unknown = await client.post("/v1/chat/completions", headers=auth, json={"model": "unoffered", "messages": [prompt]})
        assert unknown.status_code == 404 and len(calls) == before


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("route", ["direct", "trajectory", "legacy"])
@pytest.mark.parametrize(
    ("budgets", "expected"),
    [
        ({"max_tokens": 262144}, {"max_tokens": 65536}),
        ({"max_completion_tokens": 262144}, {"max_completion_tokens": 65536}),
        ({"max_completion_tokens": 393216}, {"max_completion_tokens": 65536}),
        ({"max_tokens": 1024, "max_completion_tokens": 262144}, {"max_tokens": 1024, "max_completion_tokens": 65536}),
        ({"max_completion_tokens": 2048}, {"max_completion_tokens": 2048}),
        ({}, {}),
    ],
)
async def test_qianfan_output_budget_follows_the_served_route(qianfan, stream, route, budgets, expected):
    """A screenshot run must not inherit a larger chat model's output allowance."""
    calls = []

    def upstream(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        assert body["model"] == QIANFAN_GUI
        if any(body.get(key, 1) > 65536 for key in ("max_tokens", "max_completion_tokens")):
            return httpx.Response(400, json={"error": {"message": "max_completion_tokens range is [1, 65536]"}})
        usage = {"prompt_tokens": 100, "completion_tokens": 1}
        if body.get("stream"):
            frame = {"choices": [{"delta": {"content": "ok"}}], "usage": usage}
            return httpx.Response(200, content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": usage})

    sender = LogSender()
    cloud = Cloud(qianfan, Database(":memory:"), sender)
    app = create_app(qianfan, cloud, upstream_transport=httpx.MockTransport(upstream))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://cloud.test", headers=APP_UA) as client:
        signed = await sign_up(client, sender)
        headers = {"Authorization": f"Bearer {signed['api_key']}"}
        messages = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://image.invalid/screen.png"}}]}]
        if route == "trajectory":
            headers["X-NanoMuse-Trajectory"] = "screen-run"
        elif route == "legacy":
            messages.insert(
                0, {"role": "system", "content": "You are the hands of Muse, a personal agent, on the user's own Android phone."}
            )
        model = QIANFAN_GUI if route == "direct" else PREVIOUS_CLOUD_MODEL if route == "legacy" else QIANFAN_CHAT
        result = await client.post(
            "/v1/chat/completions", headers=headers, json={"model": model, "messages": messages, "stream": stream, **budgets}
        )
        assert result.status_code == 200, result.text
        assert "[DONE]" in result.text if stream else result.json()["choices"][0]["message"]["content"] == "ok"
        assert len(calls) == 1
        assert {key: calls[0][key] for key in ("max_tokens", "max_completion_tokens") if key in calls[0]} == expected
        assert calls[0]["messages"] == messages


async def test_qianfan_operator_default_budget_is_limited_after_routing(qianfan):
    calls = []

    def upstream(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        )

    settings = replace(qianfan, chat_defaults={"max_completion_tokens": 262144})
    sender = LogSender()
    cloud = Cloud(settings, Database(":memory:"), sender)
    app = create_app(settings, cloud, upstream_transport=httpx.MockTransport(upstream))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://cloud.test", headers=APP_UA) as client:
        signed = await sign_up(client, sender)
        headers = {"Authorization": f"Bearer {signed['api_key']}"}
        for model, expected in ((QIANFAN_CHAT, 262144), (QIANFAN_GUI, 65536)):
            result = await client.post(
                "/v1/chat/completions", headers=headers, json={"model": model, "messages": [{"role": "user", "content": "hello"}]}
            )
            assert result.status_code == 200
            assert calls[-1]["model"] == model and calls[-1]["max_completion_tokens"] == expected
