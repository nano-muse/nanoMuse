"""0.35.0 tests: strict contribute=0 admin isolation, msg_chunks O(N^2) dedup,
WRITE_LEGACY_SAMPLES=0, future-timestamp clamping, and core.db / records.db split."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sqlite3
import time

import httpx
from test_accounts import auth, make
from test_cloud import fake_upstream, sign_up

from nanomuse_cloud.api import create_app
from nanomuse_cloud.config import ModelSpec, Settings
from nanomuse_cloud.record import CHUNK_REF_KEY, TOOLS_REF_KEY, unpack
from nanomuse_cloud.senders import LogSender
from nanomuse_cloud.service import Cloud

ADMIN = {"X-Admin-Token": "admin", "X-Admin-Actor": "ops"}
PNG_1PX = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=")
PNG_DATA = "data:image/png;base64," + base64.b64encode(PNG_1PX).decode()
PNG_SHA = hashlib.sha256(PNG_1PX).hexdigest()


def _make_split_stack(tmp_path, **overrides):
    up = fake_upstream()
    core_db = str(tmp_path / "core.db")
    rec_db = str(tmp_path / "records.db")
    base = dict(
        database=core_db,
        records_database=rec_db,
        media_dir=str(tmp_path / "blobs"),
        secret="split-test-secret",
        admin_token="admin",
        upstream_base="http://upstream/compat/v1",
        upstream_key="up-key",
        record_turns=True,
        write_legacy_samples=False,
        improve_default=False,
        github_collect=False,
        geoip_enabled=False,
        catalog_enabled=False,
        models=(
            ModelSpec(
                id="qwen3.8-flash",
                name="Qwen 3.8 Flash",
                upstream="qwen3.8-flash",
                input_modalities=("text", "image"),
                recommended=True,
                price_in=1.0,
                price_out=2.0,
            ),
        ),
    )
    base.update(overrides)
    settings = Settings(**base)
    sender = LogSender()
    cloud = Cloud(settings, sender=sender)
    app = create_app(
        settings,
        cloud,
        upstream_transport=httpx.ASGITransport(app=up),
    )
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"User-Agent": "nanoMuse-Desktop/1.0.11"},
    )
    return app, client, sender, up, cloud, settings, core_db, rec_db


async def test_contribute_off_strict_admin_isolation_and_opt_in_revisibility():
    """Accounts with contribute=0 keep turns & media for their own devices, while EVERY admin
    raw-content endpoint blocks viewing their messages, tool outputs, live previews, and blobs.
    Turning contribute ON makes prior saved turns & blobs visible; turning it OFF hides them again."""
    app, client, sender, up, cloud, settings = make(record_turns=True, improve_default=False)
    user = await sign_up(client, sender, "private-user@example.com", "iphone")
    aid = user["account"]["id"]
    headers = {
        **auth(user["api_key"]),
        "User-Agent": "nanoMuse-iOS/1.0.11",
        "X-NanoMuse-Conversation": "conv-priv",
        "X-NanoMuse-Turn": "1",
        "X-NanoMuse-Step": "1",
    }
    msgs = [
        {"role": "system", "content": "Private SOUL instructions " * 30},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "我的私密备忘录内容请保密"},
                {"type": "image_url", "image_url": {"url": PNG_DATA}},
            ],
        },
    ]
    r = await client.post("/v1/chat/completions", json={"model": "qwen3.8-flash", "messages": msgs}, headers=headers)
    assert r.status_code == 200, r.text
    req_id = r.headers["x-nanomuse-request"]
    if app.state.record_tasks:
        await asyncio.gather(*list(app.state.record_tasks))

    # 1. User's own endpoints work normally
    my_turns = (await client.get("/v1/turns", headers=headers)).json()["turns"]
    assert len(my_turns) == 1 and my_turns[0]["id"] == req_id
    assert "私密备忘录" in json.dumps(my_turns[0]["request"], ensure_ascii=False)
    assert (await client.get(f"/v1/blobs/{PNG_SHA}", headers=headers)).content == PNG_1PX

    # 2. EVERY admin raw-content endpoint hides this account's raw data while contribute=0
    assert (await client.get("/v1/admin/turns", headers=ADMIN)).json()["total"] == 0
    assert (await client.get(f"/v1/admin/turns/{req_id}", headers=ADMIN)).status_code == 404
    assert (await client.get("/v1/admin/record/turns?summary=1", headers=ADMIN)).json()["turns"] == []
    assert (await client.get("/v1/admin/record/turns?summary=0", headers=ADMIN)).json()["turns"] == []
    assert (await client.get(f"/v1/admin/record/turns/{req_id}", headers=ADMIN)).status_code == 404
    assert (await client.get(f"/v1/admin/record/conversations?account_id={aid}", headers=ADMIN)).json()["conversations"] == []
    assert (await client.get("/v1/admin/turns/export", headers=ADMIN)).text == ""
    assert (await client.get(f"/v1/admin/blobs/{PNG_SHA}", headers=ADMIN)).status_code == 404
    assert (await client.get("/v1/admin/samples", headers=ADMIN)).json()["total"] == 0
    assert (await client.get("/v1/admin/samples/export", headers=ADMIN)).text == ""

    # Live telemetry keeps operational metrics (model/status/tokens) while redacting raw text
    live = (await client.get("/v1/admin/live", headers=ADMIN)).json()
    rec = [x for x in live["recent"] if x.get("request_id") == req_id]
    assert len(rec) == 1
    assert rec[0]["contribute"] is False
    assert "question_preview" not in rec[0] and "reply_preview" not in rec[0]
    live_call = (await client.get(f"/v1/admin/live/call/{req_id}", headers=ADMIN)).json()
    assert live_call["live"]["content_hidden"] is True
    assert live_call["live"]["question"] == "" and live_call["live"]["reply"] == ""
    assert live_call["turn"] is None and live_call["recorded"] is False

    # 3. User later opts IN -> prior turns & blobs become visible to admin/research exports
    assert (await client.post("/v1/me/contribute", headers=headers, json={"on": True})).status_code == 200
    assert (await client.get("/v1/admin/turns", headers=ADMIN)).json()["total"] == 1
    assert (await client.get(f"/v1/admin/turns/{req_id}", headers=ADMIN)).status_code == 200
    assert len((await client.get("/v1/admin/record/turns?summary=1&q=私密", headers=ADMIN)).json()["turns"]) == 1
    assert (await client.get(f"/v1/admin/record/turns/{req_id}", headers=ADMIN)).status_code == 200
    assert len((await client.get(f"/v1/admin/record/conversations?account_id={aid}", headers=ADMIN)).json()["conversations"]) == 1
    assert len((await client.get("/v1/admin/turns/export", headers=ADMIN)).text.splitlines()) == 1
    assert (await client.get(f"/v1/admin/blobs/{PNG_SHA}", headers=ADMIN)).content == PNG_1PX

    # 4. Turning contribute back OFF immediately hides everything again
    assert (await client.post("/v1/me/contribute", headers=headers, json={"on": False})).status_code == 200
    assert (await client.get("/v1/admin/turns", headers=ADMIN)).json()["total"] == 0
    assert (await client.get(f"/v1/admin/record/turns/{req_id}", headers=ADMIN)).status_code == 404
    assert (await client.get(f"/v1/admin/blobs/{PNG_SHA}", headers=ADMIN)).status_code == 404


async def test_msg_chunks_dedup_lossless_and_future_ts_clamping(tmp_path):
    """Multi-step agent turns deduplicate repeated system prompts, tool outputs, and tool
    schemas into per-account `msg_chunks`, hydrate losslessly, clamp skewed future timestamps,
    and clean up completely on account data deletion."""
    app, client, sender, up, cloud, settings, core_db, rec_db = _make_split_stack(tmp_path, improve_default=True)
    try:
        user = await sign_up(client, sender, "dedup@example.com", "mac")
        aid = user["account"]["id"]
        headers = {**auth(user["api_key"]), "User-Agent": "nanoMuse-Desktop/1.0.11"}
        big_system = {"role": "system", "content": ("You are nanoMuse. Follow SOUL.md carefully. " * 200).strip()}
        big_tools = [
            {
                "type": "function",
                "function": {
                    "name": f"tool_{i}",
                    "description": f"Execute action number {i} with detailed parameters " * 5,
                    "parameters": {"type": "object", "properties": {"target": {"type": "string"}}},
                },
            }
            for i in range(15)
        ]
        history = [big_system, {"role": "user", "content": "帮我检查工程目录"}]
        # Run 4 agent steps with growing message history and identical tools schema
        for step in range(1, 5):
            r = await client.post(
                "/v1/chat/completions",
                json={"model": "qwen3.8-flash", "messages": history, "tools": big_tools},
                headers={
                    **headers,
                    "X-NanoMuse-Conversation": "conv-agent",
                    "X-NanoMuse-Turn": "1",
                    "X-NanoMuse-Step": str(step),
                },
            )
            assert r.status_code == 200, r.text
            history.append({"role": "assistant", "content": f"Step {step} reasoning " * 40})
            history.append({"role": "tool", "tool_call_id": f"tc-{step}", "content": f"Large tool output #{step}: " + ("x" * 1200)})
        if app.state.record_tasks:
            await asyncio.gather(*list(app.state.record_tasks))

        # Inspect raw stored turns vs msg_chunks: chunks are referenced and deduplicated!
        raw_turns = cloud.db._conn.execute("SELECT request FROM turns WHERE account_id=? ORDER BY ts, rowid", (aid,)).fetchall()
        assert len(raw_turns) == 4
        unpacked_last = unpack(raw_turns[-1]["request"])
        assert TOOLS_REF_KEY in unpacked_last and "tools" not in unpacked_last
        assert any(isinstance(m, dict) and CHUNK_REF_KEY in m for m in unpacked_last["messages"])
        chunk_count = cloud.db._conn.execute("SELECT COUNT(*) FROM msg_chunks WHERE account_id=?", (aid,)).fetchone()[0]
        # 1 system + 1 tools + 3 assistant + 3 tool outputs = 8 unique chunks (NOT 1+1 + 3+1 + 5+1 + 7+1 = 20!)
        assert chunk_count == 8

        # Hydrated turn returned by API matches the exact full original messages & tools
        admin_turns = (await client.get("/v1/admin/turns?limit=10", headers=ADMIN)).json()["turns"]
        assert len(admin_turns) == 4
        newest_req = admin_turns[0]["request"]
        assert newest_req["tools"] == big_tools
        assert newest_req["messages"][0] == big_system
        assert len(newest_req["messages"]) == 8  # system + user + 3*(assistant+tool)

        # Future-clock timestamp in POST /v1/turns is clamped near server now
        future_ts = int(time.time()) + 86400 * 10
        own_r = await client.post(
            "/v1/turns",
            headers=headers,
            json={
                "model": "gpt-5",
                "ts": future_ts,
                "messages": [big_system, {"role": "user", "content": "clock skew test"}],
                "response": {
                    "message": {"role": "assistant", "content": "clamped"},
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            },
        )
        assert own_r.status_code == 201, own_r.text
        assert own_r.json()["ts"] <= int(time.time()) + 305

        # Deleting saved data removes all msg_chunks for the account
        del_r = await client.delete("/v1/me/samples", headers=headers)
        assert del_r.status_code == 200
        assert cloud.db._conn.execute("SELECT COUNT(*) FROM msg_chunks WHERE account_id=?", (aid,)).fetchone()[0] == 0
    finally:
        await client.aclose()
        cloud.db.close()


async def test_write_legacy_samples_off_and_physical_core_records_split(tmp_path):
    """With CLOUD_DB=core.db, CLOUD_RECORDS_DB=records.db, and WRITE_LEGACY_SAMPLES=0:
    - Core tables live ONLY in core.db; record tables live ONLY in records.db
    - `samples` table stays empty (zero uncompressed dual-write) while `sample_stats`,
      `/v1/admin/data`, `/v1/admin/analytics/quality`, `/v1/admin/samples`, and
      `/v1/admin/samples/export` keep working seamlessly from `turns`
    - Read-only pool works across both attached files, health reports split sizes, and
      delete_account cleans both DBs cleanly with PRAGMA foreign_keys=ON."""
    app, client, sender, up, cloud, settings, core_db, rec_db = _make_split_stack(
        tmp_path, write_legacy_samples=False, improve_default=True
    )
    try:
        user = await sign_up(client, sender, "split@example.com", "desktop")
        aid = user["account"]["id"]
        headers = {**auth(user["api_key"]), "User-Agent": "nanoMuse-Desktop/1.0.11"}
        r = await client.post(
            "/v1/chat/completions",
            json={
                "model": "qwen3.8-flash",
                "messages": [
                    {"role": "system", "content": "Secret system prompt"},
                    {"role": "user", "content": "帮我写一段 Python 快速排序"},
                ],
            },
            headers=headers,
        )
        assert r.status_code == 200, r.text
        if app.state.record_tasks:
            await asyncio.gather(*list(app.state.record_tasks))

        # 1. Verify physical table placement in core.db vs records.db
        c_core = sqlite3.connect(core_db)
        core_tables = {r[0] for r in c_core.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        c_core.close()
        c_rec = sqlite3.connect(rec_db)
        rec_tables = {r[0] for r in c_rec.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        c_rec.close()
        assert {"accounts", "api_keys", "ledger", "sync_conversations", "account_docs", "account_providers"} <= core_tables
        assert not ({"turns", "turn_summaries", "msg_chunks", "samples", "sample_stats", "calls", "blobs"} & core_tables)
        assert {"turns", "turn_summaries", "msg_chunks", "samples", "sample_stats", "calls", "blobs", "blob_refs"} <= rec_tables
        assert not ({"accounts", "api_keys", "ledger", "sync_messages"} & rec_tables)

        # 2. WRITE_LEGACY_SAMPLES=0: zero rows written to legacy `samples`, stats & endpoints still accurate
        assert cloud.db.sample_count() == 0
        assert cloud.db.sample_stats_count() == 1
        me = (await client.get("/v1/me", headers=headers)).json()
        assert me["contribute"]["samples"] == 1
        admin_s = (await client.get("/v1/admin/samples", headers=ADMIN)).json()
        assert admin_s["total"] == 1 and len(admin_s["samples"]) == 1
        assert "Secret system prompt" not in json.dumps(admin_s["samples"][0])
        assert admin_s["samples"][0]["request"][0]["content"] == "帮我写一段 Python 快速排序"
        exp = (await client.get("/v1/admin/samples/export", headers=ADMIN)).text
        exp_lines = [json.loads(ln) for ln in exp.splitlines() if ln]
        assert len(exp_lines) == 1 and "account_id" not in exp_lines[0] and "Secret system prompt" not in exp
        data_view = (await client.get("/v1/admin/data?days=7", headers=ADMIN)).json()
        assert data_view["totals"]["samples"] == 1 and len(data_view["recent"]) == 1
        quality = (await client.get("/v1/admin/analytics/quality?days=7", headers=ADMIN)).json()
        assert quality["coverage"]["described"] == 1 and quality["coverage"]["share"] == 1.0

        # 3. Health endpoint reports split=True and both file sizes
        health = (await client.get("/v1/admin/health", headers=ADMIN)).json()
        assert health["db"]["split"] is True
        assert health["db"]["core_size_bytes"] > 0 and health["db"]["records_size_bytes"] > 0
        assert health["db"]["writable"] is True

        # 4. delete_account cleanly purges both core.db and records.db with foreign_keys=ON
        assert (await client.post("/v1/auth/delete", headers=headers)).status_code == 204
        assert cloud.db.account(aid) is None
        assert cloud.db.turn_count() == 0
        assert cloud.db.sample_stats_count() == 0
        assert cloud.db._conn.execute("SELECT COUNT(*) FROM msg_chunks").fetchone()[0] == 0
    finally:
        await client.aclose()
        cloud.db.close()
