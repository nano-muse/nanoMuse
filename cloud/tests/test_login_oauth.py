from __future__ import annotations

import httpx
from test_accounts import make
from test_cloud import sign_up

ADMIN = {"X-Admin-Token": "admin"}


def wechat_transport(openid="openid-1", unionid="unionid-1"):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sns/oauth2/access_token":
            assert request.url.params["code"] == "good-code"
            return httpx.Response(200, json={"access_token": "tok", "openid": openid, "unionid": unionid})
        if request.url.path == "/sns/userinfo":
            return httpx.Response(
                200, json={"openid": openid, "unionid": unionid, "nickname": "小明", "headimgurl": "https://img.example/a.png"}
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


async def configured(allowance_cny=25, **kw):
    app, client, sender, up, cloud, settings = make(allowance_cny=allowance_cny, **kw)
    r = await client.put(
        "/v1/admin/login-providers/wechat",
        headers=ADMIN,
        json={
            "enabled": True,
            "fields": {
                "app_id": "wx123",
                "app_secret": "s3cr3t",
                "external_base_url": "http://cloud.test",
                "return_origins": "http://relay.test:8088",
            },
        },
    )
    assert r.status_code == 200, r.text
    return app, client, sender, up, cloud, settings


async def test_start_builds_wechat_url_and_validates_return():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    r = await client.get("/v1/auth/oauth/wechat/start", params={"return": "http://relay.test:8088/#account"})
    assert r.status_code == 302
    loc = r.headers["location"]
    assert loc.startswith("https://open.weixin.qq.com/connect/qrconnect?") and loc.endswith("#wechat_redirect")
    assert "redirect_uri=http%3A%2F%2Fcloud.test%2Fv1%2Fauth%2Foauth%2Fwechat%2Fcallback" in loc
    assert "scope=snsapi_login" in loc

    # a hostile return falls back to /app/ and still redirects to WeChat
    r = await client.get("/v1/auth/oauth/wechat/start", params={"return": "https://evil.example/x"})
    assert r.status_code == 302 and "open.weixin.qq.com" in r.headers["location"]
    # disabled or unknown provider
    assert (await client.get("/v1/auth/oauth/nope/start", params={"return": "/app/"})).status_code == 404
    await client.put("/v1/admin/login-providers/wechat", headers=ADMIN, json={"enabled": False})
    assert (await client.get("/v1/auth/oauth/wechat/start")).status_code == 404


async def test_new_wechat_login_requires_binding_and_never_issues_key():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "http://relay.test:8088/"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]

    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 302
    back = httpx.URL(r.headers["location"])
    assert back.host == "relay.test" and back.port == 8088
    ticket = back.params["ticket"]
    assert ticket

    # state is one-time
    r2 = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    assert r2.status_code == 302 and httpx.URL(r2.headers["location"]).params["login_error"] == "oauth_state"

    r = await client.post("/v1/auth/oauth/exchange", json={"ticket": ticket, "device": "web"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["binding_required"] is True and body["provider_id"] == "wechat"
    assert "link_token" in body and "api_key" not in body
    assert "api_key" not in r.text
    # ticket is one-time
    assert (await client.post("/v1/auth/oauth/exchange", json={"ticket": ticket, "device": "web"})).status_code == 400

    # logging in again with the same WeChat still requires binding
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    ticket = httpx.URL(r.headers["location"]).params["ticket"]
    body = (await client.post("/v1/auth/oauth/exchange", json={"ticket": ticket, "device": "web"})).json()
    assert body["binding_required"] is True and "api_key" not in body


async def test_existing_bound_identity_signs_in_directly():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    # seed a bound identity on an existing phone account
    acct = await sign_up(client, sender, "13800138000", "pixel")
    subject_hash = cloud._oauth_subject_hash("wechat", "unionid-1")
    cloud.db.identity_put("wechat", subject_hash, acct["account"]["id"], "小明", "")
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    ticket = httpx.URL(r.headers["location"]).params["ticket"]
    body = (await client.post("/v1/auth/oauth/exchange", json={"ticket": ticket, "device": "web"})).json()
    assert body["api_key"].startswith("nm_") and body["account"]["id"] == acct["account"]["id"]
    assert body["account"]["signed_in_via"] == "wechat" and body["created"] is False


async def test_cancelled_and_failed_oauth_redirect_with_login_error():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "http://relay.test:8088/"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"state": state})
    assert r.status_code == 302 and httpx.URL(r.headers["location"]).params["login_error"] == "oauth_cancelled"

    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "http://relay.test:8088/"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "bad", "state": state})
    assert r.status_code == 302 and httpx.URL(r.headers["location"]).params["login_error"] == "oauth_failed"

    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": "unknown"})
    assert r.status_code == 302 and httpx.URL(r.headers["location"]).params["login_error"] == "oauth_state"


async def test_wechat_signup_respects_closed_signup():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    await client.post("/v1/admin/controls/signups", headers=ADMIN, json={"enabled": False, "note": "test"})
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 302 and httpx.URL(r.headers["location"]).params["login_error"] == "signup_closed"


async def test_redirect_preserves_query_and_fragment():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "http://relay.test:8088/?tab=login#account"})).headers[
        "location"
    ]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    back = httpx.URL(r.headers["location"])
    assert back.host == "relay.test" and back.params["tab"] == "login" and back.fragment == "account" and back.params["ticket"]
    # an error keeps them too and adds login_error
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "http://relay.test:8088/?tab=login#account"})).headers[
        "location"
    ]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"state": state})
    back = httpx.URL(r.headers["location"])
    assert back.params["tab"] == "login" and back.fragment == "account" and back.params["login_error"] == "oauth_cancelled"


async def test_disabled_account_callback_redirects_with_account_disabled():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    acct = await sign_up(client, sender, "13800138000", "pixel")
    subject_hash = cloud._oauth_subject_hash("wechat", "unionid-1")
    cloud.db.identity_put("wechat", subject_hash, acct["account"]["id"], "小明", "")
    cloud.db.set_disabled(acct["account"]["id"], True)
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 302 and httpx.URL(r.headers["location"]).params["login_error"] == "account_disabled"
    assert "ticket" not in httpx.URL(r.headers["location"]).params


async def test_expired_state_and_loopback_return_and_tokens_stored_as_hashes():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    # loopback return is allowed without being in return_origins
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "http://localhost:8088/?x=1"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    cloud.db._conn.execute("UPDATE oauth_states SET expires_at=expires_at-1000000")
    cloud.db._conn.commit()
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 302 and httpx.URL(r.headers["location"]).params["login_error"] == "oauth_state"
    assert httpx.URL(r.headers["location"]).host == "relay.test"  # default landing: first return origin

    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "http://localhost:8088/?x=1"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    back = httpx.URL(r.headers["location"])
    assert back.host == "localhost" and back.port == 8088 and back.params["x"] == "1"
    ticket = back.params["ticket"]
    # neither the state nor the ticket is stored in plain text
    assert cloud.db._conn.execute("SELECT COUNT(*) FROM oauth_states WHERE state_hash=?", (state,)).fetchone()[0] == 0
    assert cloud.db._conn.execute("SELECT COUNT(*) FROM oauth_tickets WHERE ticket_hash=?", (ticket,)).fetchone()[0] == 0
    assert cloud.db._conn.execute("SELECT COUNT(*) FROM oauth_tickets").fetchone()[0] == 1
    body = (await client.post("/v1/auth/oauth/exchange", json={"ticket": ticket, "device": "web"})).json()
    link = body["link_token"]
    assert cloud.db._conn.execute("SELECT COUNT(*) FROM oauth_links WHERE link_hash=?", (link,)).fetchone()[0] == 0
    assert cloud.db._conn.execute("SELECT COUNT(*) FROM oauth_links").fetchone()[0] == 1
    # unknown or expired ticket gives the same 400 oauth_ticket
    r = await client.post("/v1/auth/oauth/exchange", json={"ticket": "nope", "device": "web"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "oauth_ticket"


async def test_start_is_rate_limited_per_ip_and_rules_tick_purges_expired_rows():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport(), login_fail_per_ip_hour=2)
    ip = {"X-Forwarded-For": "203.0.113.7"}
    for _ in range(2):
        assert (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"}, headers=ip)).status_code == 302
    r = await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"}, headers=ip)
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"
    # another address is unaffected
    other = {"X-Forwarded-For": "203.0.113.8"}
    assert (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"}, headers=other)).status_code == 302

    # an expired state, ticket and link are removed by the periodic tick; fresh rows stay
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"}, headers=other)).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    ticket = httpx.URL(r.headers["location"]).params["ticket"]
    body = (await client.post("/v1/auth/oauth/exchange", json={"ticket": ticket, "device": "web"})).json()
    assert "link_token" in body
    assert cloud.db.oauth_purge_expired() == 0  # nothing is past its time yet
    for table in ("oauth_states", "oauth_tickets", "oauth_links"):
        cloud.db._conn.execute(f"UPDATE {table} SET expires_at=expires_at-100000")
    cloud.db._conn.commit()
    cloud.rules_tick()
    for table in ("oauth_states", "oauth_tickets", "oauth_links"):
        assert cloud.db._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table


async def test_disabled_provider_at_callback_and_bot_refusal_map_to_spec_login_errors():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    await client.put("/v1/admin/login-providers/wechat", headers=ADMIN, json={"enabled": False})
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 302 and httpx.URL(r.headers["location"]).params["login_error"] == "oauth_failed"
    # turn it back on; a bot user agent on the callback is refused as rate_limited
    await client.put("/v1/admin/login-providers/wechat", headers=ADMIN, json={"enabled": True})
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get(
        "/v1/auth/oauth/wechat/callback",
        params={"code": "good-code", "state": state},
        headers={"User-Agent": "curl/8.0"},
    )
    assert r.status_code == 302 and httpx.URL(r.headers["location"]).params["login_error"] == "rate_limited"
    assert cloud.db._conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0


async def test_concurrent_first_sign_in_existing_unbound_account_stays_pending_link():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    subject_hash = cloud._oauth_subject_hash("wechat", "unionid-1")
    # simulate the other callback inserting the row first (pending_link=0) without the identity row
    seeded = cloud.db.create_account(
        cloud._oauth_account_hash(subject_hash),
        "wechat",
        "微信·小明",
        0,
        account_id="seeded-oauth",
        grant_uy=settings.allowance_uy,
    )
    assert seeded["pending_link"] == 0 and cloud.db.identity_get("wechat", subject_hash) is None
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 302
    ticket = httpx.URL(r.headers["location"]).params["ticket"]
    body = (await client.post("/v1/auth/oauth/exchange", json={"ticket": ticket, "device": "web"})).json()
    assert body["binding_required"] is True and "api_key" not in body
    assert "link_token" in body
    acct = cloud.db.account("seeded-oauth")
    assert acct["pending_link"] == 1
    identity = cloud.db.identity_get("wechat", subject_hash)
    assert identity["account_id"] == "seeded-oauth"


async def test_return_allows_relay_own_origin_relative_paths_and_falls_back_on_hostile():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    # the relay's own origin (public_base) is accepted even when return_origins names another app
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "http://cloud.test/app/?tab=login#account"})).headers[
        "location"
    ]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    back = httpx.URL(r.headers["location"])
    assert back.host == "cloud.test" and back.path == "/app/"
    assert back.params["tab"] == "login" and back.fragment == "account" and back.params["ticket"]
    # a site-relative path still works
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/?tab=login#account"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    back = httpx.URL(r.headers["location"])
    assert back.path == "/app/" and back.params["tab"] == "login" and back.params["ticket"]
    # a hostile return falls back to the first return origin
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "https://evil.example/x"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    back = httpx.URL(r.headers["location"])
    assert back.host == "relay.test" and back.port == 8088 and back.path == "/" and back.params["ticket"]
    # with no return_origins the fallback is the relay's /app/
    r = await client.put("/v1/admin/login-providers/wechat", headers=ADMIN, json={"enabled": True, "fields": {"return_origins": ""}})
    assert r.status_code == 200, r.text
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "https://evil.example/x"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    back = httpx.URL(r.headers["location"])
    assert back.host == "cloud.test" and back.path == "/app/" and back.params["ticket"]


async def test_oauth_state_is_bound_to_the_starting_browser_by_cookie():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    r = await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"})
    assert r.status_code == 302
    set_cookie = r.headers.get("set-cookie", "")
    low = set_cookie.lower()
    assert "nm_oauth_state=" in set_cookie
    assert "httponly" in low and "samesite=lax" in low and "path=/v1/auth/oauth" in low
    assert "secure" not in low
    state = httpx.URL(r.headers["location"].split("#")[0]).params["state"]
    start_cookie = client.cookies.get("nm_oauth_state")
    assert start_cookie

    # a callback from another browser (no cookie) is refused and creates no ticket or account
    client.cookies.clear()
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 302
    back = httpx.URL(r.headers["location"])
    assert back.params["login_error"] == "oauth_state" and "ticket" not in back.params
    assert back.host == "relay.test"
    assert cloud.db._conn.execute("SELECT COUNT(*) FROM oauth_tickets").fetchone()[0] == 0
    assert cloud.db._conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0

    # a callback with a different cookie is refused too
    r = await client.get(
        "/v1/auth/oauth/wechat/callback",
        params={"code": "good-code", "state": state},
        headers={"Cookie": "nm_oauth_state=not-the-one"},
    )
    assert r.status_code == 302 and httpx.URL(r.headers["location"]).params["login_error"] == "oauth_state"

    # the cookie from /start completes the flow, and the callback clears it
    r = await client.get(
        "/v1/auth/oauth/wechat/callback",
        params={"code": "good-code", "state": state},
        headers={"Cookie": f"nm_oauth_state={start_cookie}"},
    )
    assert r.status_code == 302
    back = httpx.URL(r.headers["location"])
    assert back.params["ticket"]
    cleared = r.headers.get("set-cookie", "").lower()
    assert "nm_oauth_state=" in cleared and ("max-age=0" in cleared or "expires=" in cleared)
    # replaying the consumed state fails even with the matching cookie
    r = await client.get(
        "/v1/auth/oauth/wechat/callback",
        params={"code": "good-code", "state": state},
        headers={"Cookie": f"nm_oauth_state={start_cookie}"},
    )
    assert r.status_code == 302 and httpx.URL(r.headers["location"]).params["login_error"] == "oauth_state"
    cleared = r.headers.get("set-cookie", "").lower()
    assert "nm_oauth_state=" in cleared and ("max-age=0" in cleared or "expires=" in cleared)


async def test_concurrent_sign_in_does_not_re_mark_a_bound_account_pending():
    app, client, sender, up, cloud, settings = await configured(oauth_transport=wechat_transport())
    subject_hash = cloud._oauth_subject_hash("wechat", "unionid-1")
    # a pre-existing account at the provider's derived id_hash that is already bound (for
    # instance bound by another callback) must not be sent back through binding
    cloud.db.create_account(
        cloud._oauth_account_hash(subject_hash),
        "phone",
        "138****8000",
        0,
        account_id="already-bound",
        grant_uy=settings.allowance_uy,
    )
    cloud.db.insert_key("hash-bound", "nm_bound", "already-bound", "pixel")
    loc = (await client.get("/v1/auth/oauth/wechat/start", params={"return": "/app/"})).headers["location"]
    state = httpx.URL(loc.split("#")[0]).params["state"]
    r = await client.get("/v1/auth/oauth/wechat/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 302
    acct = cloud.db.account("already-bound")
    assert acct["pending_link"] == 0 and acct["channel"] == "phone"
    assert cloud.db.identity_get("wechat", subject_hash) is None
