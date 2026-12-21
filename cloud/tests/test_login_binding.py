from __future__ import annotations

import httpx
from test_accounts import auth
from test_cloud import sign_up
from test_login_oauth import ADMIN, configured, wechat_transport

from nanomuse_cloud.service import _token_hash


async def wechat_login(client, sender, return_to="http://relay.test:8088/"):
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": return_to})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    ticket = httpx.URL(r.headers["location"]).params["ticket"]
    body = (await client.post("/v1/auth/oauth/exchange", json={"ticket": ticket, "device": "web"})).json()
    assert body["binding_required"] is True
    return body["link_token"]


async def test_bind_new_phone_completes_account_and_keeps_balance():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    token = await wechat_login(client, sender)
    r = await client.post("/v1/auth/link/code", json={"link_token": token, "identifier": "13800138000"})
    assert r.status_code == 204, r.text
    ident, code = sender.sent[-1]
    r = await client.post("/v1/auth/link/verify", json={"link_token": token, "identifier": "13800138000", "code": code, "device": "web"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] is True and body["api_key"].startswith("nm_")
    assert body["account"]["channel"] == "phone" and body["account"]["hint"] == "138****8000"
    assert body["spend"]["grant"] == 25
    # the link token is spent and the number works for a code sign-in as the same account
    again = await sign_up(client, sender, "13800138000", "pixel")
    assert again["account"]["id"] == body["account"]["id"] and again["created"] is False


async def test_bind_existing_identifier_merges_into_existing_account():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    existing = await sign_up(client, sender, "13900139000", "pixel")
    target_id = existing["account"]["id"]
    token = await wechat_login(client, sender)
    await client.post("/v1/auth/link/code", json={"link_token": token, "identifier": "13900139000"})
    _, code = sender.sent[-1]
    r = await client.post("/v1/auth/link/verify", json={"link_token": token, "identifier": "13900139000", "code": code, "device": "web"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] is False and body["account"]["id"] == target_id
    assert body["account"]["signed_in_via"] == "wechat"
    # exactly one account on this relay besides none extra; the identity points at the target
    rows = cloud.db._conn.execute("SELECT COUNT(*) FROM accounts").fetchone()
    assert int(rows[0]) == 1
    identity = cloud.db.identity_get("wechat", cloud._oauth_subject_hash("wechat", "unionid-1"))
    assert identity["account_id"] == target_id
    # next WeChat login signs straight into the target
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    ticket = httpx.URL(r.headers["location"]).params["ticket"]
    body = (await client.post("/v1/auth/oauth/exchange", json={"ticket": ticket, "device": "web"})).json()
    assert body["account"]["id"] == target_id and body["api_key"].startswith("nm_")


async def test_bind_disabled_account_is_refused_and_invite_applies_only_on_new_identifier():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    other = await sign_up(client, sender, "13700137000", "pixel")
    await client.post("/v1/admin/disable", headers=ADMIN, json={"account_id": other["account"]["id"], "disabled": True})
    inviter = await sign_up(client, sender, "13600136000", "pixel")
    inv = (await client.get("/v1/me/invite", headers=auth(inviter["api_key"]))).json()
    # start with invite code
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/", "invite": inv["code"]})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    ticket = httpx.URL(r.headers["location"]).params["ticket"]
    token = (await client.post("/v1/auth/oauth/exchange", json={"ticket": ticket, "device": "web"})).json()["link_token"]
    await client.post("/v1/auth/link/code", json={"link_token": token, "identifier": "13700137000"})
    _, code = sender.sent[-1]
    r = await client.post("/v1/auth/link/verify", json={"link_token": token, "identifier": "13700137000", "code": code, "device": "web"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "account_disabled"
    # now bind a fresh number: the invite is used on the new account
    await client.post("/v1/auth/link/code", json={"link_token": token, "identifier": "13500135000"})
    _, code = sender.sent[-1]
    r = await client.post("/v1/auth/link/verify", json={"link_token": token, "identifier": "13500135000", "code": code, "device": "web"})
    assert r.status_code == 200 and r.json()["created"] is True
    inviter_after = (await client.get("/v1/me/invite", headers=auth(inviter["api_key"]))).json()
    assert inviter_after["invites"] == 1


async def test_merge_does_not_pay_invite_and_respects_link_token_state():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    existing = await sign_up(client, sender, "13900139000", "pixel")
    inviter = await sign_up(client, sender, "13600136000", "pixel")
    inv = (await client.get("/v1/me/invite", headers=auth(inviter["api_key"]))).json()
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/", "invite": inv["code"]})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    ticket = httpx.URL(r.headers["location"]).params["ticket"]
    token = (await client.post("/v1/auth/oauth/exchange", json={"ticket": ticket, "device": "web"})).json()["link_token"]

    # wrong code keeps the token usable
    await client.post("/v1/auth/link/code", json={"link_token": token, "identifier": "13900139000"})
    _, code = sender.sent[-1]
    r = await client.post(
        "/v1/auth/link/verify", json={"link_token": token, "identifier": "13900139000", "code": "000000", "device": "web"}
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "code_wrong"
    r = await client.post("/v1/auth/link/verify", json={"link_token": token, "identifier": "13900139000", "code": code, "device": "web"})
    assert r.status_code == 200 and r.json()["account"]["id"] == existing["account"]["id"]
    inviter_after = (await client.get("/v1/me/invite", headers=auth(inviter["api_key"]))).json()
    assert inviter_after["invites"] == 0
    # link token is spent
    r = await client.post("/v1/auth/link/code", json={"link_token": token, "identifier": "13800138000"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "oauth_link"


async def test_binding_works_with_phone_and_email_login_switches_off():
    app, client, sender, up, cloud, settings = await configured(
        oauth_transport=wechat_transport(), login_phone_code=False, login_email_code=False, login_password=False
    )
    token = await wechat_login(client, sender)
    assert (await client.post("/v1/auth/link/code", json={"link_token": token, "identifier": "someone@example.com"})).status_code == 204
    _, code = sender.sent[-1]
    r = await client.post(
        "/v1/auth/link/verify", json={"link_token": token, "identifier": "someone@example.com", "code": code, "device": "web"}
    )
    assert r.status_code == 200, r.text


async def test_merge_into_existing_account_is_refused_when_the_shell_has_a_key():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    existing = await sign_up(client, sender, "13900139000", "pixel")
    target_id = existing["account"]["id"]
    token = await wechat_login(client, sender)
    subject_hash = cloud._oauth_subject_hash("wechat", "unionid-1")
    shell = cloud.db.identity_get("wechat", subject_hash)
    cloud.db.insert_key("hash-shell", "nm_shell", shell["account_id"], "pixel")
    await client.post("/v1/auth/link/code", json={"link_token": token, "identifier": "13900139000"})
    _, code = sender.sent[-1]
    r = await client.post("/v1/auth/link/verify", json={"link_token": token, "identifier": "13900139000", "code": code, "device": "web"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "link_conflict"
    # nothing moved: the shell and its identity are intact, the target is untouched
    assert cloud.db.account(shell["account_id"]) is not None
    assert cloud.db.identity_get("wechat", subject_hash)["account_id"] == shell["account_id"]
    assert cloud.db.account(target_id) is not None
    # the link token stays usable for another identifier
    assert cloud.db.oauth_link_get(_token_hash(token)) is not None


async def test_rules_tick_removes_stale_pending_accounts_and_keeps_live_ones():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    # an old pending WeChat account with no key: swept, identity row and account gone
    old_id = cloud.db.new_account_id()
    old_subject = cloud._oauth_subject_hash("wechat", "unionid-old")
    cloud.db.create_account(
        cloud._oauth_account_hash(old_subject), "wechat", "微信·旧", 0, account_id=old_id, grant_uy=settings.allowance_uy
    )
    cloud.db.set_pending_link(old_id, True)
    cloud.db.identity_put("wechat", old_subject, old_id, "旧", "")
    # an old pending account that has a key is not touched
    kept_id = cloud.db.new_account_id()
    kept_subject = cloud._oauth_subject_hash("wechat", "unionid-kept")
    cloud.db.create_account(
        cloud._oauth_account_hash(kept_subject), "wechat", "微信·留", 0, account_id=kept_id, grant_uy=settings.allowance_uy
    )
    cloud.db.set_pending_link(kept_id, True)
    cloud.db.identity_put("wechat", kept_subject, kept_id, "留", "")
    cloud.db.insert_key("hash-kept", "nm_kept", kept_id, "pixel")
    # a fresh pending account with a key stays too
    young_id = cloud.db.new_account_id()
    young_subject = cloud._oauth_subject_hash("wechat", "unionid-young")
    cloud.db.create_account(
        cloud._oauth_account_hash(young_subject), "wechat", "微信·新", 0, account_id=young_id, grant_uy=settings.allowance_uy
    )
    cloud.db.set_pending_link(young_id, True)
    cloud.db.identity_put("wechat", young_subject, young_id, "新", "")
    cloud.db.insert_key("hash-young", "nm_young", young_id, "pixel")
    cloud.db._conn.execute("UPDATE accounts SET created_at=created_at-31*86400 WHERE id IN (?,?)", (old_id, kept_id))
    cloud.db._conn.commit()

    cloud.rules_tick()

    assert cloud.db.account(old_id) is None
    assert cloud.db.identity_get("wechat", old_subject) is None
    assert cloud.db.account(kept_id) is not None and cloud.db.identity_get("wechat", kept_subject) is not None
    assert cloud.db.account(young_id) is not None and cloud.db.identity_get("wechat", young_subject) is not None


async def test_rules_tick_keeps_pending_account_with_ledger_spend():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    spend_id = cloud.db.new_account_id()
    subject = cloud._oauth_subject_hash("wechat", "unionid-spend")
    cloud.db.create_account(cloud._oauth_account_hash(subject), "wechat", "微信·用", 0, account_id=spend_id, grant_uy=settings.allowance_uy)
    cloud.db.set_pending_link(spend_id, True)
    cloud.db.identity_put("wechat", subject, spend_id, "用", "")
    # a ledger row beyond the sign-up grant and credit means the shell is no longer empty
    cloud.db._conn.execute("INSERT INTO ledger(account_id, ts, kind, charged) VALUES (?,?,?,?)", (spend_id, 1, "chat", 1))
    cloud.db._conn.execute("UPDATE accounts SET created_at=created_at-31*86400 WHERE id=?", (spend_id,))
    cloud.db._conn.commit()
    cloud.rules_tick()
    assert cloud.db.account(spend_id) is not None
    assert cloud.db.identity_get("wechat", subject) is not None
