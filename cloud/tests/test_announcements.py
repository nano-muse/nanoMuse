"""Publishing is authenticated, revisioned, bounded and separate from user conversations."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from test_accounts import make

from nanomuse_cloud.announcements import Announcements
from nanomuse_cloud.db import Database, now
from nanomuse_cloud.service import CloudError

ADMIN = {"X-Admin-Token": "admin"}


def notice(**changes):
    return {
        "expected_revision": 0,
        "enabled": True,
        "published_at": now() - 60,
        "expires_at": None,
        "title": {"en": "Service update", "zh": "服务更新"},
        "body": {"en": "The service has been updated.\nRead the documentation.", "zh": "服务已更新。\n请查看文档。"},
        "action": {"url": "https://example.org/docs", "label": {"en": "Read more", "zh": "了解详情"}},
        **changes,
    }


async def test_publish_edit_withdraw_and_authentication():
    _, client, _, _, cloud, _ = make()
    assert (await client.get("/v1/announcements")).json()["announcements"] == []
    assert (await client.get("/v1/admin/announcements")).status_code == 401
    assert (await client.put("/v1/admin/announcements/update", json=notice())).status_code == 401
    result = await client.put("/v1/admin/announcements/update", json=notice(), headers=ADMIN)
    assert result.status_code == 200, result.text
    assert result.json()["revision"] == 1
    public = await client.get("/v1/announcements")
    assert public.headers["cache-control"] == "no-store"
    item = public.json()["announcements"][0]
    assert item["body"] == notice()["body"]
    assert "enabled" not in item and "updated_at" not in item
    assert (await client.put("/v1/admin/announcements/update", json=notice(), headers=ADMIN)).status_code == 409
    saved = await client.put("/v1/admin/announcements/update", json=notice(expected_revision=1, enabled=False), headers=ADMIN)
    assert saved.json()["revision"] == 2
    assert (await client.get("/v1/announcements")).json()["announcements"] == []
    assert len((await client.get("/v1/admin/announcements", headers=ADMIN)).json()["announcements"]) == 1
    assert [r["action"] for r in cloud.db.audit_recent()] == ["announcement.changed"] * 2


async def test_schedule_and_expiration(monkeypatch):
    _, client, _, _, _, _ = make()
    monkeypatch.setattr("nanomuse_cloud.announcements.now", lambda: 200)
    for slug, start, end in [("expired", 100, 200), ("future", 201, None), ("current", 200, 202)]:
        r = await client.put(f"/v1/admin/announcements/{slug}", headers=ADMIN, json=notice(published_at=start, expires_at=end))
        assert r.status_code == 200
    assert [r["id"] for r in (await client.get("/v1/announcements")).json()["announcements"]] == ["current"]


@pytest.mark.parametrize(
    "change",
    [
        {"title": {"en": "x"}},
        {"body": {"en": "a" * 4001, "zh": "x"}},
        {"enabled": "true"},
        {"published_at": True},
        {"expected_revision": -1},
        {"expires_at": 1},
        {"action": {"url": "javascript:alert(1)", "label": {"en": "x", "zh": "x"}}},
        {"action": {"url": "https://user:pass@example.org", "label": {"en": "x", "zh": "x"}}},
        {"action": {"url": "https://example.org\\@invalid", "label": {"en": "x", "zh": "x"}}},
        {"body": {"en": "a\x00b", "zh": "x"}},
    ],
)
async def test_invalid_content_never_changes_published_notice(change):
    _, client, _, _, _, _ = make()
    assert (await client.put("/v1/admin/announcements/update", headers=ADMIN, json=notice())).status_code == 200
    r = await client.put("/v1/admin/announcements/update", headers=ADMIN, json=notice(**{"expected_revision": 1, **change}))
    assert r.status_code == 400
    assert (await client.get("/v1/announcements")).json()["announcements"][0]["revision"] == 1


def test_concurrent_writers_and_restart(tmp_path):
    path = tmp_path / "relay.db"
    db1, db2 = Database(path), Database(path)

    def write(db):
        try:
            return Announcements(db).put("update", notice(), "test")["revision"]
        except CloudError as e:
            return e.status

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(write, [db1, db2])) == [1, 409]
    db1.close()
    db2.close()
    db3 = Database(path)
    assert Announcements(db3).list()["announcements"][0]["revision"] == 1
    assert len(db3.audit_recent()) == 1
    db3.close()


def test_enabled_limit_keeps_existing_records():
    db = Database(":memory:")
    store = Announcements(db)
    for n in range(20):
        store.put(f"notice-{n}", notice(), "test")
    with pytest.raises(CloudError):
        store.put("too-many", notice(), "test")
    assert len(store.list()["announcements"]) == 20
    store.put("draft", notice(enabled=False), "test")
    assert len(store.list(admin=True)["announcements"]) == 21
