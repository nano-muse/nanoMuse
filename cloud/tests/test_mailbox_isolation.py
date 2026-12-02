"""Code and password authentication preserve provider-defined mailbox identities."""

from __future__ import annotations

import pytest
from test_accounts import auth, make
from test_cloud import sign_up

from nanomuse_cloud.identifiers import parse


@pytest.mark.parametrize("tag_first", [False, True])
async def test_non_gmail_tagged_mailboxes_keep_separate_accounts_and_passwords(tag_first):
    base = "team@independent.example"
    tagged = "team+separate@independent.example"
    _, client, sender, _, cloud, _ = make(allowed_identifiers=base)
    addresses = (tagged, base) if tag_first else (base, tagged)
    async with client:
        accounts = {}
        for address in addresses:
            accounts[address] = await sign_up(client, sender, address)
            assert sender.sent[-1][0].value == address
            assert accounts[address]["created"] is True
        first, second = (accounts[address] for address in addresses)
        assert first["account"]["id"] != second["account"]["id"]

        base_id = accounts[base]["account"]["id"]
        base_key = accounts[base]["api_key"]
        tagged_key = accounts[tagged]["api_key"]
        r = await client.post("/v1/auth/password", headers=auth(base_key), json={"password": "original password 1"})
        assert r.status_code == 204
        before = cloud.db.account(base_id)["password_hash"]

        # A fresh code allows setting/resetting only the mailbox's own password.
        r = await client.post("/v1/auth/password", headers=auth(tagged_key), json={"password": "separate password 2"})
        assert r.status_code == 204
        assert cloud.db.account(base_id)["password_hash"] == before
        for address, password in ((base, "original password 1"), (tagged, "separate password 2")):
            r = await client.post("/v1/auth/login", json={"identifier": address, "password": password})
            assert r.status_code == 200
            assert r.json()["account"]["id"] == accounts[address]["account"]["id"]

        r = await client.post("/v1/auth/login", json={"identifier": tagged, "password": "original password 1"})
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "bad_credentials"
        # Existing sessions and stored account identities are not migrated or revoked.
        for address, account in accounts.items():
            r = await client.get("/v1/me", headers=auth(account["api_key"]))
            assert r.status_code == 200
            assert r.json()["account"]["id"] == account["account"]["id"]
            assert r.json()["account"]["member"] is (address == base)
            assert cloud.db.account(account["account"]["id"])["id_hash"] == parse(address).hash(cloud.s.hmac_key)


async def test_tagged_mailbox_cannot_use_base_account_to_bypass_paused_signups():
    _, client, sender, _, cloud, _ = make()
    base = "team@independent.example"
    tagged = "team+separate@independent.example"
    async with client:
        account = await sign_up(client, sender, base)
        # Also exercise a code issued before the operator paused new registrations.
        requested = await client.post("/v1/auth/code", json={"identifier": tagged})
        assert requested.status_code == 204
        delivered, code = sender.sent[-1]
        assert delivered.value == tagged
        cloud.controls.set("signups", False)
        r = await client.post("/v1/auth/verify", json={"identifier": tagged, "code": code})
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "signup_closed"
        sent = len(sender.sent)
        r = await client.post("/v1/auth/code", json={"identifier": tagged})
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "signup_closed"
        assert len(sender.sent) == sent
        again = await sign_up(client, sender, base)
        assert again["created"] is False
        assert again["account"]["id"] == account["account"]["id"]
