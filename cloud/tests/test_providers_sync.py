"""Account-synced own-key API providers (AES-256-GCM encrypted at rest + Hub broadcast)."""

from __future__ import annotations

from fastapi.testclient import TestClient
from test_accounts import auth, make
from test_cloud import sign_up
from test_hub import connect, hello
from test_hub import sign_up as ws_sign_up

from nanomuse_cloud.api import create_app
from nanomuse_cloud.config import Settings
from nanomuse_cloud.db import Database
from nanomuse_cloud.senders import LogSender
from nanomuse_cloud.service import Cloud


async def _signed_in(client, sender, phone="13800138000", device="phone-a") -> str:
    return (await sign_up(client, sender, phone, device))["api_key"]


async def test_provider_sync_encrypts_at_rest_round_trips_and_tombstones():
    app, client, sender, up, cloud, settings = make()
    key = await _signed_in(client, sender)
    other_key = await _signed_in(client, sender, "13900139000", "other")

    r = await client.get("/v1/me/providers", headers=auth(key))
    assert r.status_code == 200
    assert r.json() == {"enabled": True, "rev": 0, "count": 0, "providers": []}

    secret = "sk-my-very-secret-key-987654321"
    payload = {
        "device": "phone-a",
        "provider": "bailian",
        "label": "阿里云百炼",
        "protocol": "openai",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1/",
        "api_key": secret,
        "models": ["deepseek-v4.1-flash", "qwen3.8-27b", "deepseek-v4.1-flash"],
        "custom_models": True,
        "capabilities": ["chat", "vision", "bogus"],
        "custom_user_agent": "CustomClient/1.0",
        "azure_mode": False,
        "enabled": True,
    }
    r = await client.put("/v1/me/providers/bailian", json=payload, headers=auth(key))
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved["id"] == "bailian" and saved["rev"] == 1 and saved["changed"] is True and saved["deleted"] is False

    # Verify raw database holds AES-256-GCM ciphertext only, never plaintext key or base URL.
    with cloud.db.tx() as c:
        row = c.execute("SELECT payload_enc, mac FROM account_providers WHERE provider_id='bailian'").fetchone()
        assert row is not None
        assert secret not in str(row["payload_enc"])
        assert "dashscope.aliyuncs.com" not in str(row["payload_enc"])
        assert "阿里云百炼" not in str(row["payload_enc"])

    # Idempotent push does not bump rev.
    r2 = await client.put("/v1/me/providers/bailian", json=payload, headers=auth(key))
    assert r2.status_code == 200
    assert r2.json()["changed"] is False and r2.json()["rev"] == 1

    # Full read decrypts cleanly with deduplicated models and normalized base_url.
    got = (await client.get("/v1/me/providers", headers=auth(key))).json()
    assert got["enabled"] is True and got["rev"] == 1 and got["count"] == 1
    item = got["providers"][0]
    assert item["id"] == "bailian"
    assert item["api_key"] == secret
    assert item["base_url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert item["models"] == ["deepseek-v4.1-flash", "qwen3.8-27b"]
    assert item["capabilities"] == ["chat", "vision"]
    assert item["custom_models"] is True
    assert item["append_v1"] is True

    # Account isolation: another account sees nothing.
    assert (await client.get("/v1/me/providers", headers=auth(other_key))).json()["providers"] == []

    # Incremental pull after rev 1 returns nothing; deleting emits tombstone and clears ciphertext.
    assert (await client.get("/v1/me/providers?since_rev=1", headers=auth(key))).json()["providers"] == []
    d = await client.delete("/v1/me/providers/bailian", headers={**auth(key), "X-Nanomuse-Device": "phone-a"})
    assert d.status_code == 200 and d.json()["deleted"] is True and d.json()["rev"] == 2
    with cloud.db.tx() as c:
        row = c.execute("SELECT payload_enc, deleted FROM account_providers WHERE provider_id='bailian'").fetchone()
        assert row["deleted"] == 1 and row["payload_enc"] == ""
    inc = (await client.get("/v1/me/providers?since_rev=1", headers=auth(key))).json()
    assert inc["count"] == 0 and len(inc["providers"]) == 1 and inc["providers"][0]["deleted"] is True
    assert "api_key" not in inc["providers"][0]


async def test_provider_sync_toggle_off_wipes_and_refuses_writes():
    app, client, sender, up, cloud, settings = make()
    key = await _signed_in(client, sender)
    r = await client.put(
        "/v1/me/providers/custom-abc123",
        json={
            "device": "mac-1",
            "provider": "custom",
            "label": "My Relay",
            "protocol": "anthropic",
            "base_url": "https://relay.example.com/v1",
            "api_key": "sk-ant-test-1234",
            "models": ["claude-sonnet-4-5"],
        },
        headers=auth(key),
    )
    assert r.status_code == 200 and r.json()["rev"] == 1

    # Turning off immediately wipes stored rows and rejects subsequent writes with 409.
    off = await client.put("/v1/me/providers/state", json={"enabled": False, "device": "mac-1"}, headers=auth(key))
    assert off.status_code == 200 and off.json()["enabled"] is False and off.json()["count"] == 0
    with cloud.db.tx() as c:
        assert c.execute("SELECT COUNT(*) FROM account_providers").fetchone()[0] == 0

    blocked = await client.put(
        "/v1/me/providers/custom-abc123",
        json={"device": "mac-1", "protocol": "openai", "base_url": "https://relay.example.com/v1", "api_key": "sk-1"},
        headers=auth(key),
    )
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "providers_sync_off"

    # Re-enable, write, and wipe via DELETE /v1/me/providers (switch stays on).
    on = await client.put("/v1/me/providers/state", json={"enabled": True}, headers=auth(key))
    assert on.status_code == 200 and on.json()["enabled"] is True
    assert (
        await client.put(
            "/v1/me/providers/custom-abc123",
            json={"device": "mac-1", "protocol": "openai", "base_url": "https://relay.example.com/v1", "api_key": "sk-1"},
            headers=auth(key),
        )
    ).status_code == 200
    wiped = await client.delete("/v1/me/providers", headers=auth(key))
    assert wiped.status_code == 200 and wiped.json()["enabled"] is True and wiped.json()["count"] == 0
    assert (await client.get("/v1/me/providers", headers=auth(key))).json()["providers"] == []


async def test_provider_sync_validation_and_account_deletion():
    app, client, sender, up, cloud, settings = make()
    key = await _signed_in(client, sender)

    # Reject loopback URLs, URL userinfo, bad protocol, bad id, whitespace in key.
    for pid, body, code in [
        ("ollama", {"protocol": "openai", "base_url": "http://localhost:11434/v1", "api_key": ""}, "local_url"),
        ("local-ip", {"protocol": "openai", "base_url": "http://127.0.0.1:8080/v1", "api_key": ""}, "local_url"),
        ("v6-local", {"protocol": "openai", "base_url": "http://[::1]:11434/v1", "api_key": ""}, "local_url"),
        ("creds-url", {"protocol": "openai", "base_url": "https://u:p@relay.example/v1", "api_key": "sk-1"}, "url_userinfo"),
        ("bad-proto", {"protocol": "grpc", "base_url": "https://relay.example/v1", "api_key": "sk-1"}, "bad_protocol"),
        ("bad-key", {"protocol": "openai", "base_url": "https://relay.example/v1", "api_key": "sk bad"}, "bad_api_key"),
        ("x", {"protocol": "openai", "base_url": "https://relay.example/v1", "api_key": "sk-1"}, "bad_provider_id"),
    ]:
        r = await client.put(f"/v1/me/providers/{pid}", json=body, headers=auth(key))
        assert r.status_code == 400 and r.json()["error"]["code"] == code, (pid, r.status_code, r.text)

    # Save valid entry, then delete account -> account_providers cleaned up.
    assert (
        await client.put(
            "/v1/me/providers/openrouter",
            json={"protocol": "openai", "base_url": "https://openrouter.ai/api/v1", "api_key": "sk-or-1"},
            headers=auth(key),
        )
    ).status_code == 200
    assert (await client.post("/v1/auth/delete", headers=auth(key))).status_code == 204
    with cloud.db.tx() as c:
        assert c.execute("SELECT COUNT(*) FROM account_providers").fetchone()[0] == 0


def test_provider_sync_hub_broadcasts_updates():
    settings = Settings(database=":memory:", secret="test-secret", public_base="http://cloud.test", hub_frame_limit=4096)
    sender = LogSender()
    cloud = Cloud(settings, Database(":memory:"), sender)
    app = create_app(settings, cloud)
    with TestClient(app) as client:
        client.sender = sender
        key_a = ws_sign_up(client, "13800138000")
        key_b = ws_sign_up(client, "13800138000")
        with connect(client, key_a) as phone, connect(client, key_b) as desk:
            phone.send_json(hello("phone", "phone-1", "iPhone"))
            phone.receive_json()  # welcome
            phone.receive_json()  # devices
            desk.send_json(hello("computer", "desk-1", "Mac"))
            desk.receive_json()  # welcome
            desk.receive_json()  # devices
            phone.receive_json()  # devices

            r = client.put(
                "/v1/me/providers/deepseek",
                json={
                    "device": "phone-1",
                    "provider": "deepseek",
                    "label": "DeepSeek",
                    "protocol": "openai",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-ds-12345",
                    "models": ["deepseek-chat"],
                },
                headers={"Authorization": f"Bearer {key_a}"},
            )
            assert r.status_code == 200
            frame = desk.receive_json()
            assert frame == {"type": "providers", "rev": 1, "ids": ["deepseek"], "device": "phone-1"}

            off = client.put(
                "/v1/me/providers/state",
                json={"enabled": False, "device": "phone-1"},
                headers={"Authorization": f"Bearer {key_a}"},
            )
            assert off.status_code == 200
            frame2 = desk.receive_json()
            assert frame2["type"] == "providers" and frame2["enabled"] is False and frame2["device"] == "phone-1"
