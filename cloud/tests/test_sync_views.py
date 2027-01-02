"""Cross-installation tests using real relay routes and separate signed-in devices."""

from __future__ import annotations

import asyncio

import pytest
from test_accounts import auth, make
from test_hub import connect, hello, sign_up
from test_sync import SYNC_ACCOUNT, conv, uid
from test_sync import ws_client as ws_client

from nanomuse_cloud.identifiers import parse

FEED = "/v1/sync/feed"
GOALS = "/v1/sync/goals"
DECIDE = GOALS + "/decision"
POST = {"id": "e1", "kind": "background", "title": "Report", "text": "Ready", "quiet": True, "created_at": 1738000000}
GOAL = {
    "id": "g1",
    "title": "Walk",
    "status": "active",
    "steps": [{"title": "Read map", "status": "done"}],
    "proposal": {"id": "p1", "reason": "Rain", "steps": ["Take an umbrella"]},
}


@pytest.fixture
async def devices():
    _, client, _, _, cloud, _ = make()

    def sign(device, account=SYNC_ACCOUNT):
        key, *_ = cloud.sign_in(
            parse(account), device, "code", hub_device_id=device, hub_device_kind="computer" if device == "home" else "phone"
        )
        return auth(key)

    async with client:
        yield client, cloud, sign("home"), sign("phone"), sign("phone", SYNC_ACCOUNT[:-1] + "1")


def test_hub_only_announces_channel_and_revision(ws_client):
    phone = sign_up(ws_client, SYNC_ACCOUNT, device_id="phone", device_kind="phone")
    home = sign_up(ws_client, SYNC_ACCOUNT, device_id="home", device_kind="computer")
    with connect(ws_client, phone) as sock:
        sock.send_json(hello("phone", "phone", "Mobile"))
        assert sock.receive_json()["type"] == "welcome"
        assert sock.receive_json()["type"] == "devices"
        view = ws_client.get(GOALS, headers=auth(home)).json()
        data = {"device": "home", "epoch": view["epoch"], "cursor": view["cursor"], "goals": [GOAL]}
        push = ws_client.put(GOALS, headers=auth(home), json=data)
        assert push.status_code == 200
        assert sock.receive_json() == {"type": "sync", "from": "home", "what": "goals", "cursor": push.json()["cursor"]}
        enabled = ws_client.put(FEED, headers=auth(home), json={"device": "home", "enabled": True}).json()
        assert sock.receive_json()["what"] == "feed"
        push = ws_client.post(FEED, headers=auth(home), json={"device": "home", "epoch": enabled["epoch"], "entries": [POST]})
        assert push.status_code == 200
        assert sock.receive_json() == {"type": "sync", "from": "home", "what": "feed", "cursor": push.json()["cursor"]}


async def test_newest_feed_entries_survive_and_off_discards_pending_writes(devices):
    c, _, home, phone, _ = devices
    switch = {"device": "phone", "enabled": True}
    epoch = (await c.put(FEED, json=switch, headers=phone)).json()["epoch"]
    for batch in range(6):
        entries = [dict(POST, id=f"post-{batch}-{i}") for i in range(100)]
        data = {"device": "home", "epoch": epoch, "entries": entries}
        assert (await c.post(FEED, json=data, headers=home)).status_code == 200
    rows = (await c.get(FEED, headers=phone)).json()["entries"]
    assert len(rows) == 500 and rows[0]["id"] == "post-5-99" and rows[-1]["id"] == "post-1-0"
    await c.put(FEED, json=dict(switch, enabled=False), headers=phone)
    assert not (await c.put(FEED, json=switch, headers=phone)).json()["entries"]
    assert (await c.post(FEED, json=data, headers=home)).status_code == 409


async def test_feed_consent_device_ownership_text_only_and_replay(devices):
    c, cloud, home, phone, other = devices
    before = (await c.get(FEED, headers=phone)).json()
    assert not before["enabled"] and not before["entries"]
    data = {"device": "home", "epoch": before["epoch"], "entries": [POST]}
    assert (await c.post(FEED, json=data, headers=home)).status_code == 409
    enabled = (await c.put(FEED, json={"device": "phone", "enabled": True}, headers=phone)).json()
    assert enabled["enabled"] and enabled["epoch"] != before["epoch"]
    data.update(epoch=enabled["epoch"], entries=[dict(POST, text="水" * 6000, evidence="local", files=["file"])])
    assert (await c.post(FEED, json=data, headers=phone)).status_code == 403
    assert (await c.post(FEED, json=data, headers=home)).json()["changed"]
    assert not (await c.post(FEED, json=data, headers=home)).json()["changed"]
    assert not (await c.get(FEED, headers=other)).json()["entries"]
    current = (await c.get(FEED, headers=phone)).json()
    (entry,) = current["entries"]
    assert entry["device"] == "home" and entry["quiet"] and entry["truncated"]
    assert entry["title"] == ""
    assert entry["text"] == "水" * (16384 // 3) and "evidence" not in entry and "files" not in entry
    assert (await c.get(FEED, params={"since": current["cursor"]}, headers=phone)).json()["unchanged"]
    assert not (await c.get("/v1/sync/changes", headers=phone)).json()["messages"]
    for kind in ["question", "artifact", "approval", "prepared"]:
        batch = [dict(POST, id="atomic"), dict(POST, id="no", kind=kind)]
        assert (await c.post(FEED, json=dict(data, entries=batch), headers=home)).status_code == 400
    assert len((await c.get(FEED, headers=phone)).json()["entries"]) == 1
    edit = dict(data, device="phone", entries=[dict(POST, device="home")])
    assert (await c.post(FEED, json=edit, headers=phone)).status_code == 403
    edit["entries"] = [{"id": "e1", "device": "home", "deleted": True}]
    assert (await c.post(FEED, json=edit, headers=phone)).status_code == 200
    assert not (await c.post(FEED, json=data, headers=home)).json()["changed"]
    (deleted,) = (await c.get(FEED, headers=home)).json()["entries"]
    assert deleted["deleted"] and "text" not in deleted
    cloud.controls.set("sync", False)
    for path in (FEED, GOALS):
        assert (await c.get(path, headers=home)).status_code == 503
    assert (await c.post(FEED, json=data, headers=home)).status_code == 503


@pytest.mark.parametrize("via_batch", [True, False])
async def test_chat_removal_also_tombstones_quiet_results_and_late_posts(devices, via_batch):
    c, _, home, phone, _ = devices
    epoch = (await c.put(FEED, json={"device": "home", "enabled": True}, headers=home)).json()["epoch"]
    cid = uid()
    await c.post("/v1/sync/changes", json={"device": "home", "conversations": [conv(cid)]}, headers=home)
    body = {"device": "home", "epoch": epoch, "entries": [dict(POST, cid=cid)]}
    assert (await c.post(FEED, json=body, headers=home)).status_code == 200
    if via_batch:
        await c.post("/v1/sync/changes", json={"device": "phone", "conversations": [conv(cid, deleted=True)]}, headers=phone)
    else:
        await c.delete(f"/v1/sync/conversations/{cid}", headers=phone)
    body["entries"] = [dict(POST, id="late", cid=cid)]
    await c.post(FEED, json=body, headers=home)
    entries = (await c.get(FEED, headers=phone)).json()["entries"]
    assert len(entries) == 2 and all(entry["deleted"] and "text" not in entry for entry in entries)


async def test_only_one_decision_for_the_exact_shared_plan_and_only_the_owner_updates(devices):
    c, _, home, phone, other = devices
    view = (await c.get(GOALS, headers=home)).json()
    epoch = view["epoch"]
    snapshot = {"device": "home", "epoch": epoch, "cursor": view["cursor"], "goals": [GOAL]}
    assert (await c.put(GOALS, json=snapshot, headers=phone)).status_code == 403
    assert (await c.put(GOALS, json=snapshot, headers=home)).status_code == 200
    assert not (await c.get(GOALS, headers=other)).json()["goals"]
    (plan,) = (await c.get(GOALS, headers=phone)).json()["goals"]
    request = {
        "device": "phone",
        "owner": "home",
        "id": "g1",
        "epoch": epoch,
        "seq": plan["seq"],
        "proposal_id": "p1",
        "decision": "accept",
    }
    assert (await c.post(DECIDE, json=request, headers=other)).status_code == 409
    assert (await c.post(DECIDE, json=dict(request, proposal_id="stale"), headers=phone)).status_code == 409
    requests = [request, dict(request, decision="reject")]
    results = await asyncio.gather(*(c.post(DECIDE, json=x, headers=phone) for x in requests))
    codes = [r.status_code for r in results]
    assert sorted(codes) == [200, 409]
    winner = requests[codes.index(200)]
    assert not (await c.post(DECIDE, json=winner, headers=phone)).json()["changed"]
    assert (await c.put(GOALS, json=snapshot, headers=home)).status_code == 409
    snapshot["cursor"] = (await c.get(GOALS, headers=home)).json()["cursor"]
    assert not (await c.put(GOALS, json=snapshot, headers=home)).json()["changed"]
    (receipt,) = (await c.get(GOALS, headers=home)).json()["goals"]
    assert receipt["decision"] == winner["decision"] and receipt["proposal"] == GOAL["proposal"]
    assert (await c.put(GOALS, json=dict(snapshot, goals=[dict(GOAL, title="New")]), headers=home)).status_code == 200
    assert (await c.post(DECIDE, json=winner, headers=phone)).status_code == 409
    (plan,) = (await c.get(GOALS, headers=phone)).json()["goals"]
    assert not plan["decision"]
    snapshot["cursor"] = (await c.get(GOALS, headers=home)).json()["cursor"]
    assert (await c.put(GOALS, json=dict(snapshot, goals=[]), headers=home)).status_code == 200
    assert not (await c.get(GOALS, headers=phone)).json()["goals"]


@pytest.mark.parametrize("turn_off", [True, False])
async def test_reset_rejects_offline_queues_and_delete_account_clears_views(devices, turn_off):
    c, cloud, home, phone, _ = devices
    epoch = (await c.get(GOALS, headers=home)).json()["epoch"]
    snapshot = {"device": "home", "epoch": epoch, "cursor": 0, "goals": [GOAL]}
    assert (await c.put(GOALS, json=snapshot, headers=home)).status_code == 200
    switch = {"device": "phone", "enabled": True}
    old = (await c.put(FEED, json=switch, headers=phone)).json()
    posts = {"device": "home", "epoch": old["epoch"], "entries": [POST]}
    await c.post(FEED, json=posts, headers=home)
    if turn_off:
        for enabled in (False, True):
            await c.put("/v1/sync/state", json={"enabled": enabled}, headers=phone)
    else:
        await c.delete("/v1/sync/changes", headers=phone)
    assert not (await c.get(FEED, headers=home)).json()["enabled"]
    fresh = (await c.put(FEED, json=switch, headers=phone)).json()
    assert not fresh["entries"] and fresh["epoch"] != old["epoch"]
    assert (await c.post(FEED, json=posts, headers=home)).status_code == 409
    assert (await c.put(GOALS, json=snapshot, headers=home)).status_code == 409
    assert not (await c.get(GOALS, headers=phone)).json()["goals"]
    await c.post(FEED, json=dict(posts, epoch=fresh["epoch"]), headers=home)
    view = (await c.get(GOALS, headers=home)).json()
    snapshot.update(epoch=view["epoch"], cursor=view["cursor"])
    assert (await c.put(GOALS, json=snapshot, headers=home)).status_code == 200
    assert (await c.post("/v1/auth/delete", headers=phone)).status_code == 204
    with cloud.db.tx() as conn:
        for table in ("sync_views", "sync_feed", "sync_goal_views"):
            assert not conn.execute(f"SELECT 1 FROM {table}").fetchone()


async def test_withdrawal_wins_against_delayed_first_upload_and_stale_switch(devices):
    c, _, home, phone, _ = devices
    state = (await c.get(GOALS, params={"since": 0}, headers=home)).json()
    assert not state["unchanged"]
    body = {"device": "home", "epoch": state["epoch"], "cursor": state["cursor"]}
    # The first nonempty PUT was cancelled in transit. The owner switched off
    # before it arrived, so even an empty store must advance its revision.
    assert (await c.put(GOALS, headers=home, json=dict(body, goals=[]))).status_code == 200
    assert (await c.put(GOALS, headers=home, json=dict(body, goals=[GOAL]))).status_code == 409
    assert not (await c.get(GOALS, headers=phone)).json()["goals"]
    switch = {"device": "phone", "enabled": True}
    first = (await c.put(FEED, headers=phone, json=switch)).json()
    stop = dict(switch, enabled=False, epoch=first["epoch"])
    assert (await c.put(FEED, headers=phone, json=stop)).status_code == 200
    assert (await c.put(FEED, headers=phone, json=switch)).json()["enabled"]
    assert (await c.put(FEED, headers=phone, json=stop)).status_code == 409
    assert (await c.get(FEED, headers=home)).json()["enabled"]


async def test_reenable_replaces_the_disabled_projection(devices):
    c, _, home, phone, _ = devices
    await c.get(GOALS, headers=home)
    await c.put("/v1/sync/state", json={"enabled": False}, headers=phone)
    off = (await c.get(GOALS, headers=home)).json()
    assert not off["enabled"]
    await c.put("/v1/sync/state", json={"enabled": True}, headers=phone)
    on = (await c.get(GOALS, params={"since": off["cursor"]}, headers=home)).json()
    assert on["enabled"] and not on["unchanged"] and on["cursor"] > off["cursor"]
