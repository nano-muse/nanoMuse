"""Tests for automated bulk-registration & black-market detection, blocking, and auto-disable."""

from __future__ import annotations

import httpx
import pytest
from test_cloud import APP_UA, sign_up

from nanomuse_cloud.anti_abuse import (
    is_excessive_subdomain,
    registrable_domain,
    signup_bot_ua,
)
from nanomuse_cloud.api import create_app
from nanomuse_cloud.config import QIANFAN_IMAGE, QIANFAN_MODELS, QIANFAN_VIDEO, Settings
from nanomuse_cloud.db import Database
from nanomuse_cloud.senders import LogSender
from nanomuse_cloud.service import Cloud

ADMIN = {"X-Admin-Token": "adm"}


def auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def make_stack(**overrides):
    defaults = dict(
        database=":memory:",
        secret="test-secret",
        admin_token="adm",
        upstream_key="test-upstream",
        github_collect=False,
        geoip_enabled=False,
        trusted_proxies="*",
        code_per_ip_hour=200,
        code_per_identifier_10m=10,
    )
    defaults.update(overrides)
    s = Settings(**defaults)
    sender = LogSender()
    db = Database(":memory:")
    cloud = Cloud(s, db, sender)

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "id": "cmpl-1",
                    "choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )
        if request.url.path == "/v2/musesteamer/images/generations":
            return httpx.Response(
                200,
                json={"data": [{"url": "https://qianfan-modelbuilder-img-gen.bj.bcebos.com/img.png"}]},
            )
        if request.url.host == "qianfan-modelbuilder-img-gen.bj.bcebos.com":
            return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nfake")
        if request.url.path == "/v2/mm/ernie/ernie-wizshot-me":
            return httpx.Response(200, json={"task_id": "vid-task-1"})
        return httpx.Response(200, json={})

    app = create_app(s, cloud, upstream_transport=httpx.MockTransport(respond))
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://cloud.test", headers=APP_UA)
    return app, client, sender, cloud, s


async def _register(client: httpx.AsyncClient, sender: LogSender, ident: str, *, ip: str = "", ua: str = "", invite: str = ""):
    headers: dict[str, str] = {}
    if ip:
        headers["X-Forwarded-For"] = ip
    if ua:
        headers["User-Agent"] = ua
    r1 = await client.post("/v1/auth/code", json={"identifier": ident}, headers=headers)
    if r1.status_code != 204:
        return r1, None
    code = sender.sent[-1][1]
    body = {"identifier": ident, "code": code, "device": "dev"}
    if invite:
        body["invite"] = invite
    r2 = await client.post("/v1/auth/verify", json=body, headers=headers)
    return r2, (r2.json() if r2.status_code == 200 else None)


def test_registrable_domain_and_excessive_subdomains():
    assert registrable_domain("fc.pointnexus.org") == "pointnexus.org"
    assert registrable_domain("u9.barconic.org") == "barconic.org"
    assert registrable_domain("mail.g-8.vactor1.us.ci") == "vactor1.us.ci"
    assert registrable_domain("kjh.mailings.live") == "mailings.live"
    assert registrable_domain("sub.company.co.uk") == "company.co.uk"
    assert registrable_domain("gmail.com") == "gmail.com"
    assert not is_excessive_subdomain("a.b.example.com")
    assert is_excessive_subdomain("a.b.c.d.e.f.kanhei.com")
    assert is_excessive_subdomain("gmail.aol.mail.webmail.hotmail.smtp.org.proton.gmail.com.io.kanhei.com")


def test_signup_bot_ua_precision():
    for bot in (
        "Python-urllib/3.12",
        "python-requests/2.32.0",
        "python-httpx/0.27.0",
        "curl/8.14.1",
        "Go-http-client/1.1",
        "Wget/1.21",
        "nanoMuseRegister/1.0",
        "nanoMuse-Pool-Worker/1.0",
        "Nox-Android/1.0.8",
        "RikkaHub-Android/1.0",
        "FBox/2.0",
        "Mozilla/5.0",
    ):
        assert signup_bot_ua(bot) != "", bot

    for legit in (
        "",
        "testclient",
        "node",
        "okhttp/4.12.0",
        "nanoMuse-Android/1.0.10",
        "nanoMuse-iOS/1.0.10",
        "nanoMuse-Desktop/1.0.10",
        "nanoMuse/1.0.10 (Android 15; Pixel 9)",
        "deepseek-harness/1.2.0",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120.0.0.0",
    ):
        assert signup_bot_ua(legit) == "", legit

    # Spoofing X-NanoMuse-Platform cannot exempt explicit bot/script UAs, while Node desktop passes
    assert signup_bot_ua("Mozilla/5.0", platform_hint="desktop") == "bare_mozilla"
    assert signup_bot_ua("python-requests/2.34.2", platform_hint="desktop") == "python-requests"
    assert signup_bot_ua("nanoMuse/1.0 (hospital-sign-in)") == "spoofed_nanomuse_1_0"
    assert signup_bot_ua("node", platform_hint="desktop") == ""


async def test_wildcard_subdomain_rotation_blocked_and_auto_disabled():
    app, client, sender, cloud, _ = make_stack(
        signup_per_domain_day=5,
        signup_per_ip_day=20,
        signup_per_ip_7d=50,
        auto_subdomain_min_accounts=4,
        auto_subdomain_min_distinct=3,
    )
    async with client:
        # Three distinct subdomains register from different public IPs
        for i, sub in enumerate(("aa", "bb", "cc"), start=1):
            r, data = await _register(client, sender, f"u{i}@{sub}.rotfarm.example", ip=f"45.33.32.{i}")
            assert r.status_code == 200, r.text
            assert data is not None
        # Fourth distinct subdomain triggers inline auto.subdomain_rotation:
        # all 4 cohort accounts are auto-disabled and rotfarm.example is auto-blocked!
        r4, _ = await _register(client, sender, "u4@dd.rotfarm.example", ip="45.33.32.4")
        assert r4.status_code == 403 and r4.json()["error"]["code"] == "account_disabled", r4.text
        assert "rotfarm.example" in cloud.abuse.dynamic_blocked_domains()
        # Any fifth attempt on yet another subdomain is immediately refused at /v1/auth/code
        r5, _ = await _register(client, sender, "u5@ee.rotfarm.example", ip="45.33.32.5")
        assert r5.status_code == 429 and r5.json()["error"]["code"] == "domain_limited"
    cloud.db.close()


async def test_subdomain_rotation_shares_per_domain_day_quota_even_when_auto_guard_off():
    app, client, sender, cloud, _ = make_stack(
        signup_per_domain_day=3,
        signup_per_ip_day=0,
        signup_per_ip_7d=0,
        auto_abuse_guard=False,
    )
    async with client:
        for i, sub in enumerate(("x1", "x2", "x3"), start=1):
            r, _ = await _register(client, sender, f"u{i}@{sub}.subcap.example", ip=f"45.33.33.{i}")
            assert r.status_code == 200, r.text
        # 4th account on a brand-new subdomain of the same base domain hits domain_limited
        r4, _ = await _register(client, sender, "u4@x4.subcap.example", ip="45.33.33.4")
        assert r4.status_code == 429 and r4.json()["error"]["code"] == "domain_limited"
    cloud.db.close()


async def test_signup_bot_ua_refused_for_new_accounts_only():
    app, client, sender, cloud, _ = make_stack()
    async with client:
        for bot_ua in ("Python-urllib/3.12", "curl/8.14.1", "nanoMuseRegister/1.0", "Mozilla/5.0"):
            r = await client.post("/v1/auth/code", json={"identifier": "bot@gmail.com"}, headers={"User-Agent": bot_ua})
            assert r.status_code == 403 and r.json()["error"]["code"] == "client_not_supported", (bot_ua, r.text)
        # Real app succeeds
        r, data = await _register(client, sender, "real@gmail.com", ua="nanoMuse-Android/1.0.10")
        assert r.status_code == 200 and data is not None
        # Existing account is not locked out of requesting a code
        r_exist = await client.post("/v1/auth/code", json={"identifier": "real@gmail.com"}, headers={"User-Agent": "curl/8.14.1"})
        assert r_exist.status_code == 204
    cloud.db.close()


async def test_per_ip_signup_cap_and_nat_headroom():
    app, client, sender, cloud, _ = make_stack(
        signup_per_ip_day=3,
        signup_per_ip_7d=6,
        signup_per_domain_day=50,
        auto_abuse_guard=False,
    )
    async with client:
        # Browser / throwaway-domain signups capped strictly at 3/day on a public IP
        browser_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0"
        for i in range(3):
            r, _ = await _register(client, sender, f"b{i}@gmail.com", ip="45.33.34.20", ua=browser_ua)
            assert r.status_code == 200, r.text
        r_over, _ = await _register(client, sender, "b3@gmail.com", ip="45.33.34.20", ua=browser_ua)
        assert r_over.status_code == 429 and r_over.json()["error"]["code"] == "ip_limited"

        # Official app on major mail provider gets 2x NAT headroom (6/day) on a campus IP
        for i in range(6):
            r, _ = await _register(client, sender, f"s{i}@gmail.com", ip="45.33.34.21", ua="nanoMuse-iOS/1.0.10")
            assert r.status_code == 200, r.text
        r_nat_over, _ = await _register(client, sender, "s6@gmail.com", ip="45.33.34.21", ua="nanoMuse-iOS/1.0.10")
        assert r_nat_over.status_code == 429 and r_nat_over.json()["error"]["code"] == "ip_limited"
    cloud.db.close()


async def test_apps_only_and_daily_media_cap_on_image_and_video(monkeypatch):
    monkeypatch.setenv("QIANFAN_API_KEY", "test-upstream")
    app, client, sender, cloud, _ = make_stack(
        models=QIANFAN_MODELS,
        upstream_base="https://qianfan.baidubce.com/v2",
        upstream_key="test-upstream",
        media_enabled=True,
        allowance_cny=0.0,  # open free promotion
        daily_media_cap_cny=5.0,
        allowed_identifiers="vip@gmail.com",
    )
    async with client:
        user = await sign_up(client, sender, "user@gmail.com", "phone")
        vip = await sign_up(client, sender, "vip@gmail.com", "mac")
        key = auth(user["api_key"])
        vip_key = auth(vip["api_key"])

        vid_body = {
            "model": QIANFAN_VIDEO,
            "prompt": "wave",
            "avatar_url": "https://materials.example/a.jpg",
            "reference_audio_url": "https://materials.example/a.wav",
            "duration": 4,
        }
        img_body = {"model": QIANFAN_IMAGE, "prompt": "a red apple", "size": "1024x1024"}

        # Script UA refused on BOTH images and videos when apps_only is on
        r_img_bot = await client.post("/v1/images/generations", json=img_body, headers={**key, "User-Agent": "Python-urllib/3.12"})
        assert r_img_bot.status_code == 403 and r_img_bot.json()["error"]["code"] == "client_not_supported"
        r_vid_bot = await client.post("/v1/videos/generations", json=vid_body, headers={**key, "User-Agent": "Python-urllib/3.12"})
        assert r_vid_bot.status_code == 403 and r_vid_bot.json()["error"]["code"] == "client_not_supported"

        # Desktop Node fetch (both 1.0.11 with X-NanoMuse-Platform and legacy 1.0.x bare `node`) is allowed
        r_desk = await client.post(
            "/v1/images/generations",
            json=img_body,
            headers={**key, "User-Agent": "node", "X-NanoMuse-Platform": "desktop"},
        )
        assert r_desk.status_code == 200, r_desk.text
        r_desk_legacy = await client.post(
            "/v1/images/generations",
            json=img_body,
            headers={**key, "User-Agent": "node"},
        )
        assert r_desk_legacy.status_code == 200, r_desk_legacy.text

        # First video (¥3.50 hold) fits under ¥5.00 daily media cap
        r_v1 = await client.post("/v1/videos/generations", json=vid_body, headers=key)
        assert r_v1.status_code == 200, r_v1.text
        # Second video (+¥3.50 -> ¥7.00 > ¥5.00) hits daily_media_cap even though allowance_cny=0!
        r_v2 = await client.post("/v1/videos/generations", json=vid_body, headers=key)
        assert r_v2.status_code == 429 and r_v2.json()["error"]["code"] == "daily_media_cap", r_v2.text

        # Chat still works for the user after hitting daily_media_cap
        r_chat = await client.post(
            "/v1/chat/completions",
            json={"model": QIANFAN_MODELS[0].id, "messages": [{"role": "user", "content": "hi"}]},
            headers=key,
        )
        assert r_chat.status_code == 200, r_chat.text

        # Member is exempt from both apps_only and daily_media_cap
        r_vip1 = await client.post("/v1/videos/generations", json=vid_body, headers={**vip_key, "User-Agent": "Python-urllib/3.12"})
        assert r_vip1.status_code == 200, r_vip1.text
        r_vip2 = await client.post("/v1/videos/generations", json=vid_body, headers={**vip_key, "User-Agent": "Python-urllib/3.12"})
        assert r_vip2.status_code == 200, r_vip2.text
    cloud.db.close()


async def test_detector_auto_disables_invite_farm_and_ip_farm_but_spares_legit_kol_and_members():
    app, client, sender, cloud, _ = make_stack(
        signup_per_domain_day=100,
        signup_per_ip_day=0,
        signup_per_ip_7d=0,
        auto_abuse_guard=False,  # create fixtures first, then run sweep explicitly
        allowed_identifiers="boss@gmail.com",
    )
    async with client:
        # 0. Member account must NEVER be auto-disabled even if sharing a bad IP
        boss = await sign_up(client, sender, "boss@gmail.com", "mac")
        boss_id = boss["account"]["id"]

        # 1. Legit KOL: 10 invitees from 10 distinct public IPs, major mail, all with Hub devices
        kol = await sign_up(client, sender, "kol@gmail.com", "iphone")
        kol_id = kol["account"]["id"]
        kol_code = kol["invite"]["code"]
        kol_kids = []
        for i in range(10):
            r, data = await _register(client, sender, f"fan{i}@gmail.com", ip=f"45.33.35.{50 + i}", invite=kol_code)
            assert r.status_code == 200
            kid_id = data["account"]["id"]
            kol_kids.append(kid_id)
            cloud.db.upsert_device(kid_id, f"dev-kol-{i}", "iPhone", "phone", "iOS", "1.0.10", "[]")

        # 2. Black-market invite farm: 8 throwaway invitees concentrated on 2 proxy IPs
        farmer = await sign_up(client, sender, "farmer@outlook.com", "android")
        farmer_id = farmer["account"]["id"]
        farmer_code = farmer["invite"]["code"]
        farm_kids = []
        for i in range(8):
            r, data = await _register(
                client,
                sender,
                f"f{i}@throwaway{i % 2}.biz",
                ip=f"47.92.211.{10 + (i % 2)}",
                invite=farmer_code,
            )
            assert r.status_code == 200
            farm_kids.append(data["account"]["id"])
        # Give the farmer some settled invite credit to verify automatic clawback
        with cloud.db.tx() as c:
            c.execute("UPDATE accounts SET grant_uy=grant_uy+20000000 WHERE id=?", (farmer_id,))
            c.execute(
                "INSERT INTO ledger(account_id, ts, kind, charged, extra) VALUES (?,?,?,?,?)",
                (farmer_id, 1, "credit", 0, '{"credit_uy": 20000000, "from": "invite", "friend": "test"}'),
            )

        # 3. Single-IP bulk farm on 47.92.211.99 (6 throwaway zero-device accounts) + 1 legit VPN user with device
        legit_vpn_r, legit_vpn_data = await _register(client, sender, "normalvpn@gmail.com", ip="47.92.211.99", ua="nanoMuse-iOS/1.0.10")
        assert legit_vpn_r.status_code == 200
        legit_vpn_id = legit_vpn_data["account"]["id"]
        cloud.db.upsert_device(legit_vpn_id, "dev-vpn-1", "iPhone", "phone", "iOS", "1.0.10", "[]")
        bulk_ids = []
        for i in range(6):
            r, data = await _register(
                client,
                sender,
                f"b{i}@bulkmail{i}.xyz",
                ip="47.92.211.99",
                ua="Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0",
            )
            assert r.status_code == 200
            bulk_ids.append(data["account"]["id"])

        # Dry-run via admin API first: finds both farms without disabling anyone yet
        r_dry = await client.post("/v1/admin/abuse/sweep", json={"dry_run": True, "since_days": 14}, headers=ADMIN)
        assert r_dry.status_code == 200, r_dry.text
        dry = r_dry.json()
        assert dry["matched"] >= 15 and dry["disabled"] == 0

        # Real sweep via admin API
        r_run = await client.post("/v1/admin/abuse/sweep", json={"dry_run": False, "since_days": 14}, headers=ADMIN)
        assert r_run.status_code == 200, r_run.text
        res = r_run.json()
        assert res["disabled"] >= 15
        assert res["reclaimed_cny"] == pytest.approx(20.0)

        # Verify: farmer + all 8 farm kids + all 6 bulk IP accounts are DISABLED
        assert cloud.db.account(farmer_id)["disabled"] == 1
        assert all(cloud.db.account(aid)["disabled"] == 1 for aid in farm_kids)
        assert all(cloud.db.account(aid)["disabled"] == 1 for aid in bulk_ids)

        # Verify ZERO false positives: boss, legit KOL + all 10 KOL fans, and legit VPN user are ALL ENABLED
        assert cloud.db.account(boss_id)["disabled"] == 0
        assert cloud.db.account(kol_id)["disabled"] == 0
        assert all(cloud.db.account(aid)["disabled"] == 0 for aid in kol_kids)
        assert cloud.db.account(legit_vpn_id)["disabled"] == 0

        # Admin auto-abuse view & dynamic domain endpoints work cleanly
        r_view = await client.get("/v1/admin/abuse/auto", headers=ADMIN)
        assert r_view.status_code == 200
        assert r_view.json()["static_blocked_domains"] > 50

        r_dom = await client.post(
            "/v1/admin/abuse/domains",
            json={"add": ["sub.badfarm.test", "gmail.com"]},  # gmail.com must be ignored (in allow list)
            headers=ADMIN,
        )
        assert r_dom.status_code == 200
        assert r_dom.json()["added"] == ["badfarm.test"]
        assert "gmail.com" not in r_dom.json()["dynamic_blocked_domains"]

        r_rm = await client.post("/v1/admin/abuse/domains", json={"remove": ["badfarm.test"]}, headers=ADMIN)
        assert r_rm.status_code == 200 and r_rm.json()["removed"] == ["badfarm.test"]
    cloud.db.close()
