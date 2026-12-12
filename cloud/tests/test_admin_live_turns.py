"""Tests for clickable Live inspection, materialized turn_summaries, and Rules 5 & 6 anti-abuse."""

from __future__ import annotations

import asyncio
import time

from test_accounts import auth, make
from test_cloud import sign_up

ADMIN = {"X-Admin-Token": "admin", "X-Admin-Actor": "ops"}


async def test_live_clickthrough_and_turn_summaries_flow():
    app, client, sender, up, cloud, settings = make(record_turns=True, improve_default=True)
    user = await sign_up(client, sender, "live-tester@example.com", "pixel")
    headers = {
        **auth(user["api_key"]),
        "User-Agent": "nanoMuse-Android/1.0.11",
        "X-NanoMuse-Conversation": "conv-live-01",
        "X-NanoMuse-Turn": "1",
        "X-NanoMuse-Step": "1",
    }
    r = await client.post(
        "/v1/chat/completions",
        json={"model": "qwen3.8-flash", "messages": [{"role": "user", "content": "帮我看看今天杭州天气怎么样"}]},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    req_id = r.headers["x-nanomuse-request"]

    # Wait for background record_turn to commit
    if app.state.record_tasks:
        await asyncio.gather(*list(app.state.record_tasks))

    # 1. /v1/admin/live includes full account_id, request_id, conversation, and question_preview for master/data.read
    live_r = await client.get("/v1/admin/live", headers=ADMIN)
    assert live_r.status_code == 200, live_r.text
    live = live_r.json()
    assert live["can_read_data"] is True
    rec = [x for x in live["recent"] if x.get("request_id") == req_id]
    assert len(rec) == 1
    assert rec[0]["account_id"] == user["account"]["id"]
    assert rec[0]["conversation"] == "conv-live-01"
    assert "杭州天气" in rec[0]["question_preview"]

    # 2. /v1/admin/live/call/{request_id} returns live memory snapshot AND recorded Turn detail
    detail_r = await client.get(f"/v1/admin/live/call/{req_id}", headers=ADMIN)
    assert detail_r.status_code == 200, detail_r.text
    detail = detail_r.json()
    assert detail["live"]["request_id"] == req_id
    assert "杭州天气" in detail["live"]["question"]
    assert detail["recorded"] is True
    assert detail["turn"]["key"] == req_id
    assert detail["turn"]["calls"] == 1
    assert len(detail["turn"]["steps"]) == 1

    # 3. Fast materialized turn_summaries list + search q + account prefix + on-demand expand
    list_r = await client.get("/v1/admin/record/turns?summary=1&q=杭州", headers=ADMIN)
    assert list_r.status_code == 200, list_r.text
    body = list_r.json()
    assert body["mode"] == "summary"
    assert len(body["turns"]) == 1
    assert body["turns"][0]["key"] == req_id
    assert body["turns"][0]["summary_only"] is True
    assert "杭州天气" in body["turns"][0]["person"]["content"]

    # Account prefix search works on summary mode
    pref = user["account"]["id"][:8]
    pref_r = await client.get(f"/v1/admin/record/turns?summary=1&account_id={pref}", headers=ADMIN)
    assert pref_r.status_code == 200 and len(pref_r.json()["turns"]) == 1

    # On-demand single Turn expansion
    one_r = await client.get(f"/v1/admin/record/turns/{req_id}", headers=ADMIN)
    assert one_r.status_code == 200, one_r.text
    assert one_r.json()["turn"]["key"] == req_id
    assert len(one_r.json()["turn"]["steps"]) == 1

    # Conversations grouped cleanly
    convs_r = await client.get(f"/v1/admin/record/conversations?account_id={user['account']['id']}", headers=ADMIN)
    assert convs_r.status_code == 200, convs_r.text
    convs = convs_r.json()["conversations"]
    assert len(convs) == 1 and convs[0]["conversation"] == "conv-live-01" and convs[0]["turns"] == 1


async def test_anti_abuse_tainted_inviter_and_proxy_pool_rules():
    app, client, sender, up, cloud, settings = make()
    # Rule 5: an active inviter with 4 disabled invitees (100% disabled) gets auto-disabled
    inviter = await sign_up(client, sender, "master-inviter@gmail.com", "phone")
    inv_id = inviter["account"]["id"]
    for i in range(4):
        kid = await sign_up(client, sender, f"kid{i}@gmail.com", "phone")
        kid_id = kid["account"]["id"]
        with cloud.db.tx() as c:
            c.execute("UPDATE accounts SET invited_by=?, disabled=1 WHERE id=?", (inv_id, kid_id))

    # Rule 6: an older zero-device account acting as a browser/Mozilla API proxy (>=10 browser calls)
    proxy = await sign_up(client, sender, "nm1@freshfarm.example", "phone")
    proxy_id = proxy["account"]["id"]
    now_ts = int(time.time())
    with cloud.db.tx() as c:
        # Age the account past 14d so only Rule 6 (calls-based) can catch it
        c.execute("UPDATE accounts SET created_at=?, last_ip=? WHERE id=?", (now_ts - 40 * 86400, "203.0.113.77", proxy_id))
    for _ in range(10):
        cloud.db.add_call(
            {
                "ts": now_ts - 60,
                "account_id": proxy_id,
                "model": "qwen3.8-flash",
                "platform": "browser",
                "family": "Mozilla",
                "status": "ok",
                "detail": "",
                "stream": 0,
                "wait_ms": 1,
                "ttft_ms": 10,
                "total_ms": 20,
                "prompt_tokens": 10,
                "completion_tokens": 10,
                "cached_tokens": 0,
                "messages": 1,
                "images": 0,
                "tools": 0,
                "tool_names": "",
                "hands": 0,
                "retries": 0,
                "request_id": "",
                "run": "",
            }
        )

    report = cloud.abuse.sweep(since_days=14, dry_run=False, actor="test.sweep")
    assert cloud.db.account(inv_id)["disabled"] == 1
    assert cloud.db.account(proxy_id)["disabled"] == 1
    assert "freshfarm.example" in cloud.abuse.dynamic_blocked_domains()
    rules = {f["rule"] for f in report["findings"]}
    assert "auto.tainted_inviter" in rules
    assert "auto.api_proxy_pool" in rules
