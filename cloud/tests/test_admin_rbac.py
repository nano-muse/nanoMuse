"""Multi-admin username+password authentication, fine-grained RBAC, lockout, forced
password change, last-super-admin protection, audit log, and master-token backwards
compatibility."""

from __future__ import annotations

from test_accounts import make

from nanomuse_cloud.admin_auth import ALL_PERMISSIONS

MASTER = {"X-Admin-Token": "admin"}


def tok_hdr(token: str) -> dict[str, str]:
    return {"X-Admin-Token": token}


async def test_bootstrap_login_rbac_and_master_token_compatibility():
    app, client, sender, up, cloud, settings = make()

    # Initial status: no named admins yet, master token enabled
    st = (await client.get("/v1/admin/auth/status")).json()
    assert st["has_admins"] is False and st["master_token_enabled"] is True

    # Legacy master token still works as virtual super_admin
    me_master = (await client.get("/v1/admin/auth/me", headers=MASTER)).json()
    assert me_master["admin"]["via"] == "master_token"
    assert set(me_master["permissions"]) == set(ALL_PERMISSIONS)

    # Wrong master token cannot bootstrap
    r = await client.post(
        "/v1/admin/auth/bootstrap",
        json={"master_token": "wrong", "username": "boss", "password": "SuperPassword123!"},
    )
    assert r.status_code == 401

    # Valid bootstrap creates first super_admin and returns a live session token
    r = await client.post(
        "/v1/admin/auth/bootstrap",
        headers=MASTER,
        json={"username": "Boss", "display_name": "Founder", "password": "SuperPassword123!"},
    )
    assert r.status_code == 200, r.text
    boot = r.json()
    boss_tok = boot["token"]
    assert boss_tok.startswith("nm_adm_")
    assert boot["admin"]["username"] == "boss" and boot["admin"]["role"] == "super_admin"

    # Second bootstrap is refused
    r = await client.post(
        "/v1/admin/auth/bootstrap",
        headers=MASTER,
        json={"username": "other", "password": "SuperPassword123!"},
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "already_bootstrapped"
    st_after = (await client.get("/v1/admin/auth/status")).json()
    assert st_after["has_admins"] is True and st_after["master_token_enabled"] is False

    # Once named admins exist, master-token login is refused on console & API routes
    for path in ("/v1/admin/auth/me", "/v1/admin/overview", "/v1/admin/admins"):
        refused = await client.get(path, headers=MASTER)
        assert refused.status_code == 401 and refused.json()["error"]["code"] == "master_token_disabled", (path, refused.text)
    # Forwarded external requests to /v1/admin/health with master token are also refused
    ext_health = await client.get("/v1/admin/health", headers={**MASTER, "X-Forwarded-For": "203.0.113.10"})
    assert ext_health.status_code == 401 and ext_health.json()["error"]["code"] == "master_token_disabled"
    # Direct container-loopback /v1/admin/health (selfcheck.sh) remains allowed
    local_health = await client.get("/v1/admin/health", headers=MASTER)
    assert local_health.status_code == 200

    # Super admin creates an analyst with auto-generated one-time password
    r = await client.post(
        "/v1/admin/admins",
        headers=tok_hdr(boss_tok),
        json={"username": "alice", "display_name": "Alice Analyst", "role": "analyst"},
    )
    assert r.status_code == 200, r.text
    created = r.json()
    alice_id = created["admin"]["id"]
    otp = created["one_time_password"]
    assert len(otp) >= 12 and created["admin"]["must_change_password"] is True

    # Alice logs in with OTP -> must_change_password blocks other routes with 403
    login = (await client.post("/v1/admin/auth/login", json={"username": "alice", "password": otp})).json()
    alice_tok = login["token"]
    assert login["admin"]["must_change_password"] is True
    blocked = await client.get("/v1/admin/overview", headers=tok_hdr(alice_tok))
    assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "password_change_required"

    # Alice changes her own password -> unlocks her permitted endpoints
    pw_res = await client.post(
        "/v1/admin/auth/password",
        headers=tok_hdr(alice_tok),
        json={"current_password": otp, "new_password": "AliceNewPassword!99"},
    )
    assert pw_res.status_code == 200 and pw_res.json()["admin"]["must_change_password"] is False

    # Analyst CAN read analytics/users/data/system
    assert (await client.get("/v1/admin/overview", headers=tok_hdr(alice_tok))).status_code == 200
    assert (await client.get("/v1/admin/accounts", headers=tok_hdr(alice_tok))).status_code == 200
    assert (await client.get("/v1/admin/data", headers=tok_hdr(alice_tok))).status_code == 200
    assert (await client.get("/v1/admin/controls", headers=tok_hdr(alice_tok))).status_code == 200

    # Analyst CANNOT write users, write system settings, write announcements, or manage admins
    for method, path, body in (
        ("POST", "/v1/admin/settings", {"signup_open": False}),
        ("POST", "/v1/admin/controls/sync", {"enabled": False}),
        ("PUT", "/v1/admin/nudges", {"reset": True}),
        ("GET", "/v1/admin/admins", None),
        ("POST", "/v1/admin/disable", {"account_id": "x", "disabled": True}),
    ):
        r = await client.request(method, path, headers=tok_hdr(alice_tok), json=body)
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden", (method, path, r.status_code, r.text)

    # Custom role with only announcements.write can read & update announcements, nothing else
    r = await client.post(
        "/v1/admin/admins",
        headers=tok_hdr(boss_tok),
        json={
            "username": "comms",
            "password": "CommsPassword123!",
            "role": "custom",
            "permissions": ["announcements.write"],
            "must_change_password": False,
        },
    )
    assert r.status_code == 200
    comms_tok = (await client.post("/v1/admin/auth/login", json={"username": "comms", "password": "CommsPassword123!"})).json()["token"]
    assert (await client.get("/v1/admin/announcements", headers=tok_hdr(comms_tok))).status_code == 200
    assert (await client.get("/v1/admin/accounts", headers=tok_hdr(comms_tok))).status_code == 403
    assert (await client.get("/v1/admin/data", headers=tok_hdr(comms_tok))).status_code == 403

    # Last super_admin protection: cannot self-disable, self-delete, or demote last super_admin
    boss_id = boot["admin"]["id"]
    assert (await client.put(f"/v1/admin/admins/{boss_id}", headers=tok_hdr(boss_tok), json={"disabled": True})).status_code == 409
    assert (await client.put(f"/v1/admin/admins/{boss_id}", headers=tok_hdr(boss_tok), json={"role": "analyst"})).status_code == 409
    assert (await client.delete(f"/v1/admin/admins/{boss_id}", headers=tok_hdr(boss_tok))).status_code == 409

    # Session revocation immediately invalidates Alice's token
    rev = await client.post(f"/v1/admin/admins/{alice_id}/revoke-sessions", headers=tok_hdr(boss_tok), json={})
    assert rev.status_code == 200 and rev.json()["revoked"] == 1
    assert (await client.get("/v1/admin/overview", headers=tok_hdr(alice_tok))).status_code == 401

    # Audit log captures bootstrap, admin creation, login, password change, revocation
    logs = (await client.get("/v1/admin/audit-logs", headers=tok_hdr(boss_tok))).json()["logs"]
    actions = {row["action"] for row in logs}
    assert {"admin.bootstrap", "admin.created", "admin.login", "admin.password_changed", "admin.sessions_revoked"} <= actions

    # Logout invalidates boss session
    assert (await client.post("/v1/admin/auth/logout", headers=tok_hdr(boss_tok))).status_code == 204
    assert (await client.get("/v1/admin/auth/me", headers=tok_hdr(boss_tok))).status_code == 401


async def test_admin_login_brute_force_lockout():
    app, client, sender, up, cloud, settings = make()
    await client.post(
        "/v1/admin/auth/bootstrap",
        headers=MASTER,
        json={"username": "rootadmin", "password": "RootPassword123!"},
    )
    for i in range(4):
        r = await client.post("/v1/admin/auth/login", json={"username": "rootadmin", "password": "WrongPassword99"})
        assert r.status_code == 401, i
    r5 = await client.post("/v1/admin/auth/login", json={"username": "rootadmin", "password": "WrongPassword99"})
    assert r5.status_code == 429 and r5.json()["error"]["code"] == "admin_locked"
    # Even the right password is refused while locked
    r6 = await client.post("/v1/admin/auth/login", json={"username": "rootadmin", "password": "RootPassword123!"})
    assert r6.status_code == 429 and r6.json()["error"]["code"] == "admin_locked"
