"""Multi-device sync for living Markdown docs (/v1/me/docs)."""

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


async def signed_in(client, sender, identifier="13800138088", device="mac") -> str:
    return (await sign_up(client, sender, identifier, device))["api_key"]


async def test_docs_crud_cas_idempotency_and_filters():
    app, client, sender, up, cloud, settings = make()
    key = await signed_in(client, sender)

    r0 = await client.get("/v1/me/docs", headers=auth(key))
    assert r0.status_code == 200
    assert r0.json() == {"rev": 0, "docs": []}

    r1 = await client.put(
        "/v1/me/docs/soul",
        headers=auth(key),
        json={"content": "Direct and warm.", "base_rev": 0, "device": "mac"},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["rev"] == 1 and d1["changed"] is True and d1["name"] == "soul"

    # Identical content is idempotent without bumping rev.
    r1_dup = await client.put(
        "/v1/me/docs/soul",
        headers=auth(key),
        json={"content": "Direct and warm.", "base_rev": 0, "device": "phone"},
    )
    assert r1_dup.status_code == 200
    assert r1_dup.json()["rev"] == 1 and r1_dup.json()["changed"] is False

    # Stale base_rev returns 409 doc_conflict with current server doc.
    r_conflict = await client.put(
        "/v1/me/docs/soul",
        headers=auth(key),
        json={"content": "Different text.", "base_rev": 0, "device": "phone"},
    )
    assert r_conflict.status_code == 409
    err = r_conflict.json()["error"]
    assert err["code"] == "doc_conflict"
    assert err["current"]["rev"] == 1
    assert err["current"]["content"] == "Direct and warm."

    # Valid CAS succeeds and increments monotonic rev.
    r2 = await client.put(
        "/v1/me/docs/user",
        headers=auth(key),
        json={"content": "- Call them: Boss\n", "base_rev": 0, "device": "phone"},
    )
    assert r2.status_code == 200
    assert r2.json()["rev"] == 2

    # Incremental pull since_rev=1 returns only user.
    r_inc = await client.get("/v1/me/docs?since_rev=1", headers=auth(key))
    assert r_inc.status_code == 200
    assert r_inc.json()["rev"] == 2
    assert r_inc.json()["docs"] == [
        {
            "name": "user",
            "rev": 2,
            "content": "- Call them: Boss\n",
            "sha256": r2.json()["sha256"],
            "updated_at": r2.json()["updated_at"],
            "device": "phone",
        }
    ]
    r_current = await client.get("/v1/me/docs?since_rev=2", headers=auth(key))
    assert r_current.json() == {"rev": 2, "docs": []}

    # Meta-only pull omits content.
    r_meta = await client.get("/v1/me/docs?meta=true", headers=auth(key))
    assert r_meta.status_code == 200
    docs = r_meta.json()["docs"]
    assert [(d["name"], d["rev"]) for d in docs] == [("soul", 1), ("user", 2)]
    assert all("content" not in d for d in docs)

    # Delete one doc, then all docs.
    rd1 = await client.delete("/v1/me/docs/user", headers=auth(key))
    assert rd1.status_code == 200 and rd1.json()["deleted"] == 1
    rd_all = await client.delete("/v1/me/docs", headers=auth(key))
    assert rd_all.status_code == 200 and rd_all.json()["deleted"] == 1


async def test_second_device_cannot_replace_an_unseen_profile_document():
    _, client, sender, *_ = make()
    key = await signed_in(client, sender)
    path = "/v1/me/docs/user"
    current = {"content": "Current profile", "device": "phone"}
    first = await client.put(path, headers=auth(key), json=current)
    assert first.status_code == 200
    replay = await client.put(path, headers=auth(key), json=current)
    assert replay.json()["changed"] is False

    stale = {"content": "Old profile", "device": "desktop"}
    for invalid in (True, -1):
        rejected = await client.put(path, headers=auth(key), json={**stale, "base_rev": invalid})
        assert rejected.status_code == 400
    conflict = await client.put(path, headers=auth(key), json=stale)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "doc_conflict"
    pulled = (await client.get("/v1/me/docs", headers=auth(key))).json()
    [doc] = pulled["docs"]
    assert doc == conflict.json()["error"]["current"]
    assert doc["name"] == "user" and doc["content"] == current["content"]
    assert doc["rev"] == first.json()["rev"] == pulled["rev"]
    edit = {"content": "Edited profile", "device": "desktop", "base_rev": doc["rev"]}
    saved = await client.put(path, headers=auth(key), json=edit)
    assert saved.status_code == 200 and saved.json()["rev"] == doc["rev"] + 1


async def test_docs_reject_secrets_oversize_and_unknown_name():
    app, client, sender, up, cloud, settings = make()
    key = await signed_in(client, sender)

    r_bad_name = await client.put(
        "/v1/me/docs/passwords",
        headers=auth(key),
        json={"content": "nope"},
    )
    assert r_bad_name.status_code == 400

    r_secret = await client.put(
        "/v1/me/docs/user",
        headers=auth(key),
        json={"content": "My key is sk-1234567890abcdefghijklmnop"},
    )
    assert r_secret.status_code == 400
    assert r_secret.json()["error"]["code"] == "no_secrets_in_docs"

    r_long_soul = await client.put(
        "/v1/me/docs/soul",
        headers=auth(key),
        json={"content": "a" * 80_000},
    )
    assert r_long_soul.status_code == 200

    r_big = await client.put(
        "/v1/me/docs/soul",
        headers=auth(key),
        json={"content": "a" * 263_000},
    )
    assert r_big.status_code == 413
    assert r_big.json()["error"]["code"] == "too_large"


async def test_delete_account_cleans_account_docs():
    app, client, sender, up, cloud, settings = make()
    key = await signed_in(client, sender)
    res = await client.put("/v1/me/docs/memory", headers=auth(key), json={"content": "- Uses pytest\n"})
    assert res.status_code == 200

    caller = cloud.authenticate(key)
    account_id = caller.account_id
    assert len(cloud.db.account_docs(account_id)) == 1

    cloud.db.delete_account(account_id)
    assert cloud.db.account_docs(account_id) == []


def test_docs_put_broadcasts_hub_docs_frame():
    settings = Settings(
        database=":memory:",
        secret="test-secret",
        public_base="http://cloud.test",
        hub_frame_limit=4096,
        code_per_identifier_10m=100,
        code_per_ip_hour=1000,
    )
    sender = LogSender()
    cloud = Cloud(settings, Database(":memory:"), sender)
    app = create_app(settings, cloud)

    with TestClient(app) as tc:
        tc.sender = sender
        key = ws_sign_up(tc, "13900139099")
        with connect(tc, key) as ws:
            ws.send_json(hello("phone", "phone-1", "Phone"))
            assert ws.receive_json()["type"] == "welcome"
            assert ws.receive_json()["type"] == "devices"
            r = tc.put(
                "/v1/me/docs/soul",
                headers={"Authorization": f"Bearer {key}"},
                json={"content": "Concise and helpful.", "device": "mac"},
            )
            assert r.status_code == 200
            frame = ws.receive_json()
            assert frame["type"] == "docs"
            assert frame["rev"] == 1
            assert frame["names"] == ["soul"]
            assert frame["device"] == "mac"
