from __future__ import annotations

from test_accounts import auth, make
from test_cloud import sign_up


async def test_switches_close_password_and_code_routes():
    app, client, sender, up, cloud, settings = make()
    first = await sign_up(client, sender, "13800138000", "pixel")
    key = first["api_key"]
    assert (await client.post("/v1/auth/password", json={"password": "correct horse 1"}, headers=auth(key))).status_code == 204

    cloud.db.settings_put("login_password", False)
    cloud.db.settings_put("login_phone_code", False)
    cloud.s = cloud._with_overrides(cloud.env, cloud.db.settings_all())

    r = await client.post("/v1/auth/login", json={"identifier": "13800138000", "password": "correct horse 1", "device": "mac"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "login_method_disabled"
    r = await client.post("/v1/auth/code", json={"identifier": "13900139000"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "login_method_disabled"
    r = await client.post("/v1/auth/code", json={"identifier": "new@example.com"})
    assert r.status_code == 204  # e-mail code still on
    ident, code = sender.sent[-1]
    r = await client.post("/v1/auth/verify", json={"identifier": "new@example.com", "code": code, "device": "pixel"})
    assert r.status_code == 200  # the e-mail code channel is still on
    r = await client.post("/v1/auth/verify", json={"identifier": "13900139000", "code": "123456", "device": "pixel"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "login_method_disabled"

    cfg = (await client.get("/v1/config")).json()
    assert cfg["login_methods"] == {"password": False, "phone_code": False, "email_code": True}


async def test_switch_defaults_come_from_environment_and_clear_restores_them():
    app, client, sender, up, cloud, settings = make(login_password=False)
    cfg = (await client.get("/v1/config")).json()
    assert cfg["login_methods"] == {"password": False, "phone_code": True, "email_code": True}
    cloud.db.settings_put("login_password", True)
    cloud.s = cloud._with_overrides(cloud.env, cloud.db.settings_all())
    assert (await client.get("/v1/config")).json()["login_methods"]["password"] is True
    cloud.db.settings_put("login_password", None)
    cloud.s = cloud._with_overrides(cloud.env, cloud.db.settings_all())
    assert (await client.get("/v1/config")).json()["login_methods"]["password"] is False
