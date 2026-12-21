from __future__ import annotations

import httpx
from test_accounts import make
from test_cloud import sign_up

from nanomuse_cloud import login_providers as lp

ADMIN = {"X-Admin-Token": "admin"}


async def test_login_methods_admin_roundtrip_and_invariant():
    app, client, sender, up, cloud, settings = make()
    r = await client.get("/v1/admin/login-methods", headers=ADMIN)
    assert r.status_code == 200
    body = r.json()
    assert body["methods"]["values"] == {"login_password": True, "login_phone_code": True, "login_email_code": True}
    assert body["methods"]["overridden"] == {"login_password": False, "login_phone_code": False, "login_email_code": False}
    assert [p["id"] for p in body["providers"]] == ["wechat"]
    assert body["providers"][0]["enabled"] is False and body["providers"][0]["configured"] is False

    r = await client.put("/v1/admin/login-methods", headers=ADMIN, json={"methods": {"login_password": False}})
    assert r.status_code == 200 and r.json()["methods"]["values"]["login_password"] is False
    assert (await client.get("/v1/config")).json()["login_methods"]["password"] is False
    r = await client.put("/v1/admin/login-methods", headers=ADMIN, json={"methods": {"login_password": None}})
    assert r.json()["methods"]["values"]["login_password"] is True

    r = await client.put(
        "/v1/admin/login-methods",
        headers=ADMIN,
        json={"methods": {"login_password": False, "login_phone_code": False, "login_email_code": False}},
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "no_login_method"


async def test_provider_config_is_encrypted_and_enables_public_entry():
    app, client, sender, up, cloud, settings = make()
    r = await client.put(
        "/v1/admin/login-providers/wechat",
        headers=ADMIN,
        json={
            "enabled": True,
            "fields": {
                "app_id": "wx123",
                "app_secret": "s3cr3t-value",
                "external_base_url": "http://cloud.test",
                "return_origins": "http://relay.test:8088",
            },
        },
    )
    assert r.status_code == 200, r.text
    p = r.json()["providers"][0]
    assert p["enabled"] is True and p["configured"] is True
    assert p["fields"]["app_id"] == "wx123"
    assert p["fields"]["secret_set"] is True and "s3cr3t-value" not in r.text
    assert p["callback_url"] == "http://cloud.test/v1/auth/oauth/wechat/callback"

    row = cloud.db.login_provider_get("wechat")
    assert "s3cr3t-value" not in (row["config_enc"] or "") and "s3cr3t-value" not in row["config_meta"]
    cfg = (await client.get("/v1/config")).json()
    assert cfg["providers"] == [{"id": "wechat", "name": "微信", "authorize_url": "http://cloud.test/v1/auth/oauth/wechat/start"}]

    # second save without app_secret keeps the stored secret
    r = await client.put("/v1/admin/login-providers/wechat", headers=ADMIN, json={"fields": {"app_id": "wx456"}})
    assert r.json()["providers"][0]["fields"]["secret_set"] is True
    assert cloud.provider_config("wechat")["app_secret"] == "s3cr3t-value"
    # explicit clear removes it and disables the provider
    r = await client.put("/v1/admin/login-providers/wechat", headers=ADMIN, json={"clear_secret": True})
    assert r.json()["providers"][0]["fields"]["secret_set"] is False and r.json()["providers"][0]["enabled"] is False
    assert (await client.get("/v1/config")).json()["providers"] == []

    # incomplete enable and bad values
    r = await client.put("/v1/admin/login-providers/wechat", headers=ADMIN, json={"enabled": True})
    assert r.status_code == 400 and r.json()["error"]["code"] == "provider_incomplete"
    for bad in ("ftp://x", "http://x/path?q=1"):
        r = await client.put("/v1/admin/login-providers/wechat", headers=ADMIN, json={"fields": {"external_base_url": bad}})
        assert r.status_code == 400, bad
    r = await client.put("/v1/admin/login-providers/wechat", headers=ADMIN, json={"fields": {"return_origins": "javascript:alert(1)"}})
    assert r.status_code == 400
    assert (await client.put("/v1/admin/login-providers/nope", headers=ADMIN, json={})).status_code == 404
    assert (await client.get("/v1/admin/login-methods")).status_code == 401


async def test_admin_settings_does_not_accept_login_keys():
    app, client, sender, up, cloud, settings = make()
    await client.put("/v1/admin/login-methods", headers=ADMIN, json={"methods": {"login_password": False}})
    r = await client.post("/v1/admin/settings", headers=ADMIN, json={"login_password": True})
    assert r.status_code == 400
    r = await client.post("/v1/admin/settings", headers=ADMIN, json={"allowance_cny": 30, "login_password": True})
    assert r.status_code == 200 and r.json()["values"]["allowance_cny"] == 30
    assert (await client.get("/v1/config")).json()["login_methods"]["password"] is False
    assert (await client.get("/v1/admin/login-methods", headers=ADMIN)).json()["methods"]["values"]["login_password"] is False


async def test_invariant_holds_when_disabling_or_clearing_the_only_provider():
    app, client, sender, up, cloud, settings = make()
    r = await client.put(
        "/v1/admin/login-providers/wechat",
        headers=ADMIN,
        json={
            "enabled": True,
            "fields": {
                "app_id": "wx123",
                "app_secret": "s3cr3t-value",
                "external_base_url": "http://cloud.test",
                "return_origins": "http://relay.test:8088",
            },
        },
    )
    assert r.status_code == 200, r.text
    r = await client.put(
        "/v1/admin/login-methods",
        headers=ADMIN,
        json={"methods": {"login_password": False, "login_phone_code": False, "login_email_code": False}},
    )
    assert r.status_code == 200, r.text

    r = await client.put("/v1/admin/login-providers/wechat", headers=ADMIN, json={"enabled": False})
    assert r.status_code == 400 and r.json()["error"]["code"] == "no_login_method"
    r = await client.put("/v1/admin/login-providers/wechat", headers=ADMIN, json={"clear_secret": True})
    assert r.status_code == 400 and r.json()["error"]["code"] == "no_login_method"
    # nothing was saved by the refused updates
    view = (await client.get("/v1/admin/login-methods", headers=ADMIN)).json()["providers"][0]
    assert view["enabled"] is True and view["configured"] is True and view["fields"]["secret_set"] is True
    assert cloud.provider_config("wechat")["app_secret"] == "s3cr3t-value"
    assert len((await client.get("/v1/config")).json()["providers"]) == 1

    # with a base method back on, the provider can be disabled
    r = await client.put("/v1/admin/login-methods", headers=ADMIN, json={"methods": {"login_password": True}})
    assert r.status_code == 200
    r = await client.put("/v1/admin/login-providers/wechat", headers=ADMIN, json={"enabled": False})
    assert r.status_code == 200 and r.json()["providers"][0]["enabled"] is False

    # and it is now the only method again, so the last base switch cannot be turned off
    r = await client.put("/v1/admin/login-methods", headers=ADMIN, json={"methods": {"login_password": False}})
    assert r.status_code == 400 and r.json()["error"]["code"] == "no_login_method"


async def test_preview_provider_builds_authorize_url_without_network():
    app, client, sender, up, cloud, settings = make()
    r = await client.post("/v1/admin/login-providers/wechat/test", headers=ADMIN)
    assert r.status_code == 400 and r.json()["error"]["code"] == "provider_incomplete"
    await client.put(
        "/v1/admin/login-providers/wechat",
        headers=ADMIN,
        json={
            "enabled": False,
            "fields": {
                "app_id": "wx123",
                "app_secret": "s3cr3t-value",
                "external_base_url": "http://cloud.test",
            },
        },
    )
    r = await client.post("/v1/admin/login-providers/wechat/test", headers=ADMIN)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["callback_url"] == "http://cloud.test/v1/auth/oauth/wechat/callback"
    assert body["authorize_url"].startswith("https://open.weixin.qq.com/connect/qrconnect?")
    assert "appid=wx123" in body["authorize_url"] and "s3cr3t-value" not in r.text
    assert (await client.post("/v1/admin/login-providers/nope/test", headers=ADMIN)).status_code == 404


async def test_login_provider_audit_and_validation_edges():
    app, client, sender, up, cloud, settings = make()
    r = await client.put(
        "/v1/admin/login-providers/wechat",
        headers=ADMIN,
        json={"fields": {"app_id": "wx123", "external_base_url": "http://cloud.test/", "return_origins": ["http://relay.test:8088"]}},
    )
    assert r.status_code == 400  # trailing slash on the base URL
    r = await client.put(
        "/v1/admin/login-providers/wechat",
        headers=ADMIN,
        json={"fields": {"app_id": "wx123", "external_base_url": "http://cloud.test", "return_origins": ["http://relay.test:8088/x"]}},
    )
    assert r.status_code == 400  # an origin with a path is rejected
    r = await client.put(
        "/v1/admin/login-providers/wechat",
        headers=ADMIN,
        json={"fields": {"app_id": "wx123", "external_base_url": "http://cloud.test", "secret": "nope"}},
    )
    assert r.status_code == 400  # unknown field
    for bad in (
        {"fields": {"external_base_url": "http://user:pass@cloud.test"}},
        {"fields": {"return_origins": "http://relay.test:8088\nftp://relay.test"}},
        {"enabled": "yes"},
        {"clear_secret": "yes"},
        {"methods": {"login_password": False}},
    ):
        path = "/v1/admin/login-providers/wechat"
        r = await client.put(path, headers=ADMIN, json=bad)
        assert r.status_code == 400, bad
    assert (await client.put("/v1/admin/login-methods", headers=ADMIN, json={"methods": {"nope": False}})).status_code == 400
    assert (await client.put("/v1/admin/login-methods", headers=ADMIN, json={"methods": {"login_password": "maybe"}})).status_code == 400
    r = await client.put("/v1/admin/login-methods", headers=ADMIN, json={"methods": {"login_password": False}})
    assert r.status_code == 200 and r.json()["methods"]["overridden"]["login_password"] is True

    r = await client.put(
        "/v1/admin/login-providers/wechat",
        headers=ADMIN,
        json={
            "fields": {
                "app_id": "wx123",
                "app_secret": "s3cr3t-value",
                "external_base_url": "http://cloud.test",
                "return_origins": "http://relay.test:8088\nhttp://other.test:9000",
            }
        },
    )
    assert r.status_code == 200 and r.json()["providers"][0]["fields"]["return_origins"] == [
        "http://relay.test:8088",
        "http://other.test:9000",
    ]
    audit = cloud.db.audit_recent()
    changed = [row for row in audit if row["action"] == "login.provider.changed"]
    assert changed and changed[0]["target"] == "wechat"
    assert "app_secret" in changed[0]["detail"] and "s3cr3t-value" not in changed[0]["detail"]
    methods_audit = [row for row in cloud.db.audit_recent() if row["action"] == "login.methods.changed"]
    assert methods_audit


def test_registry_helpers_authorize_url_validation_and_return():
    p = lp.provider("wechat")
    assert lp.PROVIDERS["wechat"] is p and p.name_zh == "微信" and p.name_en == "WeChat"
    assert [f.id for f in p.fields] == ["app_id", "app_secret", "external_base_url", "return_origins"]

    cfg = {"app_id": "wx123", "app_secret": "s", "external_base_url": "http://cloud.test"}
    url = p.authorize_url(cfg, "st4te", lp.callback_url(cfg))
    assert url.startswith("https://open.weixin.qq.com/connect/qrconnect?") and url.endswith("#wechat_redirect")
    assert "appid=wx123" in url and "state=st4te" in url
    assert "redirect_uri=http%3A%2F%2Fcloud.test%2Fv1%2Fauth%2Foauth%2Fwechat%2Fcallback" in url
    assert "scope=snsapi_login" in url
    assert lp.callback_url(cfg) == "http://cloud.test/v1/auth/oauth/wechat/callback"

    lp.validate_config(p, cfg)
    lp.validate_config(p, {**cfg, "external_base_url": "https://cloud.example.com"})
    for bad in (
        {**cfg, "external_base_url": "ftp://cloud.test"},
        {**cfg, "external_base_url": "http://cloud.test/"},
        {**cfg, "external_base_url": "https://cloud.example.com/path"},
        {**cfg, "external_base_url": "http://u:p@cloud.test"},
        {**cfg, "external_base_url": "http://cloud.test?a=1"},
        {**cfg, "external_base_url": "http://cloud.test#frag"},
        {**cfg, "external_base_url": "http://"},
        {**cfg, "return_origins": ["javascript:alert(1)"]},
        {**cfg, "return_origins": ["http://relay.test:8088/x"]},
        {**cfg, "return_origins": ["http://u:p@relay.test:8088"]},
        {**cfg, "return_origins": ["http://relay.test:99999"]},
        {**cfg, "app_id": ""},
        {**cfg, "app_secret": ""},
        {"app_id": "wx123", "app_secret": "s", "external_base_url": ""},
    ):
        try:
            lp.validate_config(p, bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted bad config {bad}")
    lp.validate_config(p, {"app_id": "", "app_secret": "", "external_base_url": ""}, enabled=False)

    # return whitelist: relative paths, allowed origins, loopback; anything else falls back
    origins = ["http://relay.test:8088"]
    for ok in (
        "/app/",
        "/#account",
        "http://relay.test:8088/x",
        "http://cloud.test/app/",
        "http://cloud.test:80/app/",
        "http://localhost:9000/",
        "http://127.0.0.1:9000/",
        "http://[::1]:9000/",
    ):
        assert lp.validate_return(ok, origins, "http://cloud.test") == ok
    for bad in ("//evil.test/x", "/\\evil.test", "https://evil.test/x", "javascript:alert(1)", "http://u@relay.test:8088/", ""):
        assert lp.validate_return(bad, origins, "http://cloud.test") == "http://relay.test:8088/"
    assert lp.validate_return("https://evil.test/x", [], "http://cloud.test/") == "http://cloud.test/app/"


def test_wechat_exchange_with_injected_transport():
    p = lp.provider("wechat")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.weixin.qq.com"
        if request.url.path == "/sns/oauth2/access_token":
            assert request.url.params["code"] == "good-code"
            assert request.url.params["appid"] == "wx123" and request.url.params["secret"] == "s"
            assert request.url.params["grant_type"] == "authorization_code"
            return httpx.Response(200, json={"access_token": "tok", "openid": "open-1", "unionid": "union-1"})
        if request.url.path == "/sns/userinfo":
            assert request.url.params["access_token"] == "tok" and request.url.params["openid"] == "open-1"
            assert request.url.params["lang"] == "zh_CN"
            return httpx.Response(200, json={"openid": "open-1", "nickname": "小明", "headimgurl": "https://img.example/a.png"})
        return httpx.Response(404)

    cfg = {"app_id": "wx123", "app_secret": "s", "external_base_url": "http://cloud.test"}
    ident = p.exchange("good-code", cfg, transport=httpx.MockTransport(handler))
    assert ident.provider_id == "wechat" and ident.subject == "union-1"
    assert ident.display_name == "小明" and ident.avatar_url == "https://img.example/a.png"

    def no_unionid(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sns/oauth2/access_token":
            return httpx.Response(200, json={"access_token": "tok", "openid": "open-2"})
        return httpx.Response(200, json={"openid": "open-2", "nickname": "x" * 40})

    ident = p.exchange("c", cfg, transport=httpx.MockTransport(no_unionid))
    assert ident.subject == "open-2" and len(ident.display_name) == 30

    def refused(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errcode": 40029, "errmsg": "invalid code"})

    try:
        p.exchange("bad", cfg, transport=httpx.MockTransport(refused))
    except lp.ProviderError as e:
        assert "bad" not in str(e)
    else:
        raise AssertionError("a refused code must raise ProviderError")


async def test_delete_account_removes_identities_and_oauth_rows():
    app, client, sender, up, cloud, settings = make()
    acct = await sign_up(client, sender, "13800138000", "pixel")
    aid = acct["account"]["id"]
    db = cloud.db
    with db.tx() as c:
        c.execute(
            "INSERT INTO account_identities(account_id, provider_id, subject_hash, created_at) VALUES (?,?,?,?)",
            (aid, "wechat", "subject-hash", 0),
        )
        c.execute(
            "INSERT INTO oauth_tickets(ticket_hash, provider_id, account_id, created_at, expires_at) VALUES (?,?,?,?,?)",
            ("th", "wechat", aid, 0, 0),
        )
        c.execute(
            "INSERT INTO oauth_links(link_hash, provider_id, account_id, created_at, expires_at) VALUES (?,?,?,?,?)",
            ("lh", "wechat", aid, 0, 0),
        )
    db.delete_account(aid)
    assert db._conn.execute("SELECT COUNT(*) FROM account_identities").fetchone()[0] == 0
    assert db._conn.execute("SELECT COUNT(*) FROM oauth_tickets").fetchone()[0] == 0
    assert db._conn.execute("SELECT COUNT(*) FROM oauth_links").fetchone()[0] == 0
