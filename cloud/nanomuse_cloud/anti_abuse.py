"""Automated bulk-registration and black-market abuse detection and mitigation.

Layered defenses that protect the relay without false-positiving legitimate users:

1. Registrable base-domain extraction (eTLD+1) and excessive-subdomain rejection,
   closing the wildcard-subdomain loophole (``fc.pointnexus.org``, ``u9.pointnexus.org``).
2. Explicit signup bot / bulk-registrar User-Agent detection (``Python-urllib``,
   ``curl``, ``Go-http-client``, ``nanoMuseRegister``, ``nanoMuse-Pool-Worker``,
   bare ``Mozilla/5.0``), while always permitting real nanoMuse apps, the desktop
   Node runtime, real browsers, and local tests.
3. Dynamic runtime domain blocklist stored in the SQLite ``settings`` table under
   ``abuse.blocked_domains`` so newly caught bulk-registration base domains are
   immediately blocked at ``/v1/auth/code`` across restarts.
4. High-precision automated cohort detector (``AbuseDetector``) running inline after
   suspicious sign-ups and periodically in the background:
   - Single-IP bulk-registration farms
   - Subdomain-rotation / disposable-domain farms (also auto-blocks the base domain)
   - Invite-credit farming rings (clawback + disable inviter & abusive invitees)
   - Headless script / pool-worker accounts

Members (``unlimited=1`` or ``ALLOWED_IDENTIFIERS``) and reviewer accounts
(``REVIEW_ADDRESSES``) are never auto-disabled. Every automatic disable writes
explicit ``account.disabled``, ``abuse.auto_disabled`` and ``control_audit`` lines
and is 100% reversible via ``/v1/admin/disable``.
"""

from __future__ import annotations

import ipaddress
import logging
import time
from collections import defaultdict
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .service import Cloud

log = logging.getLogger("nanomuse_cloud.anti_abuse")

DYNAMIC_BLOCK_SETTINGS_KEY = "abuse.blocked_domains"

# Multi-label public suffixes and free-subdomain DNS platforms commonly used for
# subdomain rotation. Treating a free-DNS platform like ``us.ci`` or ``dpdns.org`` as
# a 2-label public suffix groups ``g-1.vactor1.us.ci`` and ``g-8.vactor1.us.ci`` under
# ``vactor1.us.ci`` without ever blocking unrelated users on the same platform.
MULTI_PART_PUBLIC_SUFFIXES: frozenset[str] = frozenset(
    {
        "ac.id",
        "ac.jp",
        "ac.kr",
        "ac.uk",
        "biz.id",
        "cc.cd",
        "co.id",
        "co.in",
        "co.jp",
        "co.kr",
        "co.nz",
        "co.th",
        "co.uk",
        "co.za",
        "com.au",
        "com.br",
        "com.cn",
        "com.hk",
        "com.mx",
        "com.my",
        "com.sg",
        "com.tr",
        "com.tw",
        "com.ua",
        "com.vn",
        "ddns.net",
        "de5.net",
        "dpdns.org",
        "duckdns.org",
        "edu.au",
        "edu.cn",
        "edu.hk",
        "edu.pl",
        "edu.tw",
        "ee.cd",
        "eu.cc",
        "eu.org",
        "ggff.net",
        "go.id",
        "gov.cn",
        "gov.uk",
        "my.id",
        "ne.jp",
        "net.au",
        "net.cn",
        "or.id",
        "or.jp",
        "org.au",
        "org.cn",
        "org.uk",
        "pp.ua",
        "web.id",
        "qzz.io",
        "uk.to",
        "us.ci",
        "us.to",
    }
)

# Automation / bulk-registrar User-Agent prefixes that should never open new free
# accounts. Real nanoMuse clients (nanoMuse-Android, nanoMuse-iOS, nanoMuse-Desktop,
# nanoMuse/, deepseek-harness, node, okhttp) and full browser UAs are never listed here.
_SIGNUP_BOT_PREFIXES: tuple[tuple[str, str], ...] = (
    ("python-urllib", "Python-urllib"),
    ("python-requests", "python-requests"),
    ("python-httpx", "python-httpx"),
    ("openai/", "OpenAI-SDK"),
    ("opencode/", "opencode"),
    ("curl/", "curl"),
    ("go-http-client", "Go-http-client"),
    ("wget/", "Wget"),
    ("scrapy/", "Scrapy"),
    ("aiohttp/", "aiohttp"),
    ("libwww-perl", "libwww-perl"),
    ("nanomuseregister", "nanoMuseRegister"),
    ("nanomuse-pool-worker", "nanoMuse-Pool-Worker"),
    ("nox-android", "Nox-Android"),
    ("rikkahub", "RikkaHub"),
    ("fbox/", "FBox"),
    ("nanomuse-app/", "nanoMuse-app"),
)

# High-confidence bulk/pool UAs that are auto-disabled on zero-device email accounts
# even without a non-major email domain. Generic CLI tools (`curl`, `python-requests`)
# additionally require a non-major domain or multi-account IP cluster to avoid touching
# a single developer testing their own account.
_STRICT_FARM_BOT_TAGS: frozenset[str] = frozenset(
    {
        "Python-urllib",
        "nanoMuseRegister",
        "nanoMuse-Pool-Worker",
        "Go-http-client",
        "Wget",
        "Scrapy",
        "Nox-Android",
        "RikkaHub",
        "FBox",
        "nanoMuse-app",
        "opencode",
        "OpenAI-SDK",
        "bare_mozilla",
        "spoofed_nanomuse_1_0",
    }
)

# Maximum email domain labels / length accepted for new sign-ups (catches spoofed
# chains like `gmail.aol.mail.webmail.hotmail.smtp.org.proton.gmail.com.io.kanhei.com`).
MAX_SIGNUP_DOMAIN_LABELS = 5
MAX_SIGNUP_DOMAIN_LEN = 64


def registrable_domain(domain: str) -> str:
    """Return the lower-cased registrable base domain (eTLD+1) of an e-mail domain."""
    d = (domain or "").strip().lower().strip(".")
    if not d or "." not in d:
        return d
    parts = [p for p in d.split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    tail2 = ".".join(parts[-2:])
    if tail2 in MULTI_PART_PUBLIC_SUFFIXES:
        return ".".join(parts[-3:]) if len(parts) >= 3 else tail2
    return tail2


def is_excessive_subdomain(domain: str) -> bool:
    """Whether ``domain`` has an abnormally deep subdomain chain or length typical of
    disposable catch-all spoofing (e.g. 6+ labels or >64 chars)."""
    d = (domain or "").strip().lower().strip(".")
    if not d:
        return False
    if len(d) > MAX_SIGNUP_DOMAIN_LEN:
        return True
    parts = [p for p in d.split(".") if p]
    return len(parts) > MAX_SIGNUP_DOMAIN_LABELS


def is_public_ip(ip: str) -> bool:
    """Whether ``ip`` is a global routable IPv4/IPv6 address (never loopback/private/testclient)."""
    raw = (ip or "").strip()
    if not raw:
        return False
    try:
        addr = ipaddress.ip_address(raw.split("%")[0])
    except ValueError:
        return False
    return bool(addr.is_global)


def signup_bot_ua(ua: str, platform_hint: str = "", *, channel: str = "email") -> str:
    """Return a non-empty bot signature name if ``ua`` is an unmistakable automation or
    bulk-registration client, else ``""``.

    Empty strings (internal calls/tests), ``testclient``, real nanoMuse apps, the desktop
    Node fetch runtime, and full browsers are never flagged here. Spoofing
    ``X-NanoMuse-Platform`` never exempts an explicit bot/script User-Agent. Carrier-verified
    mainland ``phone`` sign-ups only reject explicit bulk-registrar / emulator pool signatures.
    """
    s = (ua or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low == "mozilla/5.0":
        return "bare_mozilla" if channel == "email" else ""
    if low in ("nanomuse/1.0", "nanomuse/1.0 (android)", "nanomuse/1.0 (hospital-sign-in)"):
        return "spoofed_nanomuse_1_0"
    for prefix, tag in _SIGNUP_BOT_PREFIXES:
        if low.startswith(prefix):
            if channel == "phone" and tag not in (
                "nanoMuseRegister",
                "nanoMuse-Pool-Worker",
                "Nox-Android",
                "RikkaHub",
                "FBox",
                "nanoMuse-app",
                "opencode",
            ):
                return ""
            return tag
    if platform_hint:
        return ""
    return ""


def hint_domain(hint: str) -> str:
    """Extract the lower-cased domain from an account hint (``a***@example.com``)."""
    if not hint or "@" not in hint:
        return ""
    return hint.rpartition("@")[2].strip().lower()


def is_non_major_domain(domain: str, allow_set: frozenset[str]) -> bool:
    """True when ``domain`` is a non-empty e-mail domain outside ``allow_set`` (neither
    exact domain nor its registrable base domain is a well-known / operator-allowed provider)."""
    d = (domain or "").strip().lower().strip(".")
    if not d:
        return False
    base = registrable_domain(d)
    return d not in allow_set and base not in allow_set


def _is_native_app_ua(ua: str) -> bool:
    """Whether ``ua`` looks like an official mobile/desktop app client (higher NAT headroom).
    Recognizes ``nanoMuse-Android/``, ``nanoMuse-iOS/``, ``nanoMuse-Desktop/``,
    ``deepseek-harness/``, and ``nanoMuse/<ver> (<os> ...)`` with an OS bracket — while
    excluding bare spoofed ``nanoMuse/1.0`` strings that omit the OS bracket."""
    s = (ua or "").strip()
    if s.startswith(("nanoMuse-Android/", "nanoMuse-iOS/", "nanoMuse-Desktop/", "deepseek-harness/")):
        return True
    if s.startswith("nanoMuse/") and "(" in s and ")" in s:
        inner = s[s.find("(") + 1 : s.find(")")].strip().lower()
        return inner.startswith(("ios", "iphone", "ipad", "android", "macos", "mac os", "darwin", "windows", "linux"))
    return False


def ip_signup_cap(base_limit: int, *, channel: str, ua: str, domain: str, allow_set: frozenset[str]) -> int:
    """Compute the effective per-IP new-account limit for a sign-up request.

    Mainland carrier-verified phone sign-ups and official mobile/desktop apps using major
    mail providers get 2x headroom so shared campus/office Wi-Fi NATs are not disrupted,
    while headless/browser/throwaway-domain sign-ups face the strict base limit.
    """
    if base_limit <= 0:
        return 0
    if channel == "phone":
        return base_limit * 2
    if _is_native_app_ua(ua) and not is_non_major_domain(domain, allow_set):
        return base_limit * 2
    return base_limit


class AbuseDetector:
    """Automated black-market account detector and auto-disabler.

    Evaluates strictly indexed queries over recent enabled accounts and disables
    confirmed bulk-registration rings, subdomain-rotation farms, invite-credit farms,
    and headless script-UA accounts while protecting members, reviewers, mainland phone
    users, and legitimate KOLs / shared NATs.
    """

    def __init__(self, cloud: Cloud):
        self.cloud = cloud

    # -- dynamic blocked domains (persisted in SQLite settings table) -----------------------

    def dynamic_blocked_domains(self) -> frozenset[str]:
        row = self.cloud.db.settings_get(DYNAMIC_BLOCK_SETTINGS_KEY)
        if row is None or not isinstance(row[0], list):
            return frozenset()
        return frozenset(str(x).strip().lower().lstrip("@") for x in row[0] if isinstance(x, str) and x.strip())

    def add_blocked_domains(self, domains: list[str] | set[str], *, actor: str = "auto.abuse", reason: str = "") -> list[str]:
        """Add registrable base domains to the dynamic runtime blocklist (never blocking
        any domain in ``signup_domain_allow_set``). Returns the newly added domains."""
        allow = self.cloud.s.signup_domain_allow_set
        current = set(self.dynamic_blocked_domains())
        added: list[str] = []
        for raw in domains:
            d = str(raw or "").strip().lower().lstrip("@").strip(".")
            if not d or "." not in d:
                continue
            base = registrable_domain(d)
            if not base or base in allow or d in allow:
                continue
            if base not in current:
                current.add(base)
                added.append(base)
        if added:
            self.cloud.db.settings_put(DYNAMIC_BLOCK_SETTINGS_KEY, sorted(current))
            detail = f"+{len(added)} domain(s): {', '.join(added[:8])}" + (f" · {reason}" if reason else "")
            self.cloud.db.add_event("", "abuse.domain_blocked", detail[:200])
            self.cloud.db.audit_add(actor, "abuse.domain_block", added[0][:80], detail[:300])
            log.warning("anti_abuse: auto-blocked domain(s): %s", detail)
        return sorted(added)

    def remove_blocked_domains(self, domains: list[str] | set[str], *, actor: str = "console") -> list[str]:
        current = set(self.dynamic_blocked_domains())
        removed: list[str] = []
        for raw in domains:
            d = str(raw or "").strip().lower().lstrip("@").strip(".")
            if d in current:
                current.remove(d)
                removed.append(d)
        if removed:
            self.cloud.db.settings_put(DYNAMIC_BLOCK_SETTINGS_KEY, sorted(current) if current else None)
            detail = f"-{len(removed)} domain(s): {', '.join(removed[:8])}"
            self.cloud.db.add_event("", "abuse.domain_unblocked", detail[:200])
            self.cloud.db.audit_add(actor, "abuse.domain_unblock", removed[0][:80], detail[:300])
        return sorted(removed)

    # -- cohort scanning and automatic mitigation -------------------------------------------

    def _exempt(self, row: Any) -> bool:
        """Members (flagged or listed) and app-store reviewers are never auto-disabled."""
        if bool(row["unlimited"]):
            return True
        id_hash = str(row["id_hash"] or "")
        return id_hash in self.cloud.member_hashes or id_hash in self.cloud.review_hashes

    def _rdb(self):
        """Read-only database handle when available so cohort scans never contend with writes."""
        reads = getattr(self.cloud, "reads", None)
        return reads.db if reads is not None else self.cloud.db

    def _account_snapshot(self, since: int, *, focus_ip: str = "", focus_inviter: str = "") -> list[dict[str, Any]]:
        """Load enabled non-exempt accounts relevant to the scan, enriched with device count
        and first-seen User-Agent, using strictly indexed queries."""
        rdb = self._rdb()
        rows = rdb.recent_enabled_accounts(since, focus_ip=focus_ip, focus_inviter=focus_inviter)
        if not rows:
            return []
        ids = [str(r["id"]) for r in rows]
        dev_counts = rdb.device_counts_for(ids)
        first_uas = rdb.first_ua_for(ids)
        out: list[dict[str, Any]] = []
        for r in rows:
            if self._exempt(r):
                continue
            aid = str(r["id"])
            dom = hint_domain(str(r["hint"] or ""))
            ua = first_uas.get(aid) or str(r["last_ua"] or "")
            out.append(
                {
                    "id": aid,
                    "channel": str(r["channel"] or ""),
                    "hint": str(r["hint"] or ""),
                    "domain": dom,
                    "base_domain": registrable_domain(dom) if dom else "",
                    "first_ip": str(r["first_ip"] or "").strip(),
                    "ua": ua,
                    "created_at": int(r["created_at"] or 0),
                    "invited_by": str(r["invited_by"] or ""),
                    "devices": int(dev_counts.get(aid, 0)),
                }
            )
        return out

    def sweep(
        self,
        *,
        since_days: int = 14,
        dry_run: bool = False,
        actor: str = "auto.abuse",
        focus_ip: str = "",
        focus_base_domain: str = "",
        focus_inviter: str = "",
    ) -> dict[str, Any]:
        """Scan recent enabled accounts for confirmed black-market patterns and auto-disable
        them (or report findings when ``dry_run=True``)."""
        s = self.cloud.s
        now_ts = int(time.time())
        since = now_ts - max(1, since_days) * 86400
        d1 = now_ts - 86400
        d7 = now_ts - 7 * 86400
        allow_set = s.signup_domain_allow_set

        accounts = self._account_snapshot(
            since,
            focus_ip=focus_ip if (focus_ip and not focus_base_domain and not focus_inviter) else "",
            focus_inviter=focus_inviter if (focus_inviter and not focus_ip and not focus_base_domain) else "",
        )
        # Map of account_id -> (rule, detail)
        to_disable: dict[str, tuple[str, str]] = {}
        domains_to_block: set[str] = set()
        inviters_to_clawback: dict[str, str] = {}
        findings: list[dict[str, Any]] = []

        def mark(aid: str, rule: str, detail: str) -> None:
            if aid not in to_disable:
                to_disable[aid] = (rule, detail)

        # ---- Rule 1: Single-IP bulk-registration farm ------------------------------------
        by_ip: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for a in accounts:
            if a["channel"] == "email" and is_public_ip(a["first_ip"]):
                if focus_ip and a["first_ip"] != focus_ip:
                    continue
                by_ip[a["first_ip"]].append(a)

        for ip, group in by_ip.items():
            g24 = [a for a in group if a["created_at"] >= d1]
            g7 = [a for a in group if a["created_at"] >= d7]
            # Fast-path catch for tight disposable zero-device bursts (e.g. 4+ accounts/24h
            # from one IP all on non-major domains with zero registered devices).
            strict_disposable_24h = (
                len(g24) >= min(4, s.auto_ip_farm_24h)
                and all(is_non_major_domain(a["domain"], allow_set) for a in g24)
                and all(a["devices"] == 0 for a in g24)
            )
            cohort = g24 if (len(g24) >= s.auto_ip_farm_24h or strict_disposable_24h) else (g7 if len(g7) >= s.auto_ip_farm_7d else None)
            if cohort is None:
                continue
            n = len(cohort)
            non_major = [a for a in cohort if is_non_major_domain(a["domain"], allow_set)]
            zero_dev = [a for a in cohort if a["devices"] == 0]
            non_native = [a for a in cohort if not _is_native_app_ua(a["ua"])]
            non_major_share = len(non_major) / n
            zero_dev_share = len(zero_dev) / n
            non_native_share = len(non_native) / n

            is_farm = (
                strict_disposable_24h
                or non_major_share >= 0.80
                or (zero_dev_share >= 0.70 and (non_major_share >= 0.50 or non_native_share >= 0.80))
            )
            if not is_farm:
                continue
            if strict_disposable_24h:
                for a in cohort:
                    if a["base_domain"] and is_non_major_domain(a["domain"], allow_set):
                        domains_to_block.add(a["base_domain"])

            # Only disable the burst accounts that fit the farm profile (if a legitimate
            # native-app user on a major email domain like Gmail happens to share a VPN exit,
            # leave them untouched even at signup before their Hub device registers).
            victim_ids = []
            for a in cohort:
                if not is_non_major_domain(a["domain"], allow_set) and _is_native_app_ua(a["ua"]):
                    continue
                detail = f"ip={ip} burst={n} non_major={non_major_share:.0%} zero_dev={zero_dev_share:.0%}"
                mark(a["id"], "auto.ip_bulk_farm", detail)
                victim_ids.append(a["id"])
            if victim_ids:
                findings.append(
                    {
                        "rule": "auto.ip_bulk_farm",
                        "key": ip,
                        "count": len(victim_ids),
                        "detail": f"n={n}, non_major={non_major_share:.0%}, zero_dev={zero_dev_share:.0%}",
                    }
                )

        # ---- Rule 2: Subdomain-rotation & disposable-domain farm -------------------------
        by_base: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for a in accounts:
            if a["channel"] != "email" or not a["base_domain"]:
                continue
            if not is_non_major_domain(a["domain"], allow_set):
                continue
            if focus_base_domain and a["base_domain"] != focus_base_domain:
                continue
            if a["created_at"] >= d7:
                by_base[a["base_domain"]].append(a)

        for base, group in by_base.items():
            n = len(group)
            distinct_subs = {a["domain"] for a in group if a["domain"] != base}
            zero_dev_share = sum(1 for a in group if a["devices"] == 0) / n
            uniq_ips = {a["first_ip"] for a in group if is_public_ip(a["first_ip"])}

            subdomain_rot = n >= s.auto_subdomain_min_accounts and len(distinct_subs) >= s.auto_subdomain_min_distinct
            domain_burst = n >= s.auto_domain_burst_7d and len(uniq_ips) > 0 and (zero_dev_share >= 0.70 or len(uniq_ips) <= 3)
            if not (subdomain_rot or domain_burst):
                continue

            reason = (
                f"base={base} subs={len(distinct_subs)} n={n}"
                if subdomain_rot
                else f"base={base} n={n} zero_dev={zero_dev_share:.0%} ips={len(uniq_ips)}"
            )
            domains_to_block.add(base)
            for a in group:
                mark(a["id"], "auto.subdomain_rotation", reason)
            findings.append({"rule": "auto.subdomain_rotation", "key": base, "count": n, "detail": reason})

        # ---- Rule 3: Invite-credit farming ring ------------------------------------------
        by_inviter: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for a in accounts:
            if a["invited_by"] and a["invited_by"] != "deleted":
                if focus_inviter and a["invited_by"] != focus_inviter:
                    continue
                by_inviter[a["invited_by"]].append(a)

        for inviter_id, kids in by_inviter.items():
            k24 = [a for a in kids if a["created_at"] >= d1]
            k7 = [a for a in kids if a["created_at"] >= d7]
            cohort = k24 if len(k24) >= s.auto_invite_farm_24h else (k7 if len(k7) >= s.auto_invite_farm_7d else None)
            if cohort is None:
                continue
            n = len(cohort)
            inviter_row = self.cloud.db.account(inviter_id)
            inviter_ip = str(inviter_row["first_ip"] or "").strip() if inviter_row is not None else ""
            inviter_exempt = inviter_row is not None and self._exempt(inviter_row)

            non_major_share = sum(1 for a in cohort if a["channel"] == "email" and is_non_major_domain(a["domain"], allow_set)) / n
            zero_dev_share = sum(1 for a in cohort if a["devices"] == 0) / n
            non_native_share = sum(1 for a in cohort if not _is_native_app_ua(a["ua"])) / n

            ip_counts: dict[str, int] = defaultdict(int)
            for a in cohort:
                if is_public_ip(a["first_ip"]):
                    ip_counts[a["first_ip"]] += 1
            public_n = sum(ip_counts.values())
            uniq_ip_ratio = (len(ip_counts) / public_n) if public_n else 1.0
            shared_ip_kids = sum(c for c in ip_counts.values() if c >= 2)
            same_ip_as_inviter = sum(1 for a in cohort if is_public_ip(inviter_ip) and a["first_ip"] == inviter_ip)
            max_single_ip_24h = max(
                (sum(1 for a in k24 if a["first_ip"] == ip) for ip in {a["first_ip"] for a in k24 if is_public_ip(a["first_ip"])}),
                default=0,
            )

            sig_disposable_clustered = public_n > 0 and non_major_share >= 0.60 and (uniq_ip_ratio <= 0.45 or max_single_ip_24h >= 4)
            sig_zero_dev_pool = (
                public_n > 0
                and zero_dev_share >= 0.70
                and non_native_share >= 0.70
                and (non_major_share >= 0.25 or shared_ip_kids >= 3 or same_ip_as_inviter >= 2)
            )
            sig_same_ip_burst = max_single_ip_24h >= 5 or same_ip_as_inviter >= 4

            if not (sig_disposable_clustered or sig_zero_dev_pool or sig_same_ip_burst):
                continue

            detail = (
                f"inviter={inviter_id[:8]} kids={n} non_major={non_major_share:.0%} "
                f"zero_dev={zero_dev_share:.0%} uniq_ip={uniq_ip_ratio:.0%}"
            )
            if not inviter_exempt:
                inviters_to_clawback[inviter_id] = detail
                if inviter_row is not None and not inviter_row["disabled"]:
                    mark(inviter_id, "auto.invite_farm", detail)
            for a in cohort:
                if a["channel"] == "phone" and a["devices"] > 0 and not sig_same_ip_burst:
                    continue
                mark(a["id"], "auto.invite_farm", detail)
            findings.append(
                {"rule": "auto.invite_farm", "key": inviter_id[:8], "count": len(cohort) + (0 if inviter_exempt else 1), "detail": detail}
            )

        # ---- Rule 4: Headless script / pool-worker UA accounts ---------------------------
        if not focus_inviter:
            bot_hits = 0
            for a in accounts:
                if a["created_at"] < d7 or a["channel"] != "email":
                    continue
                if focus_ip and a["first_ip"] != focus_ip:
                    continue
                if focus_base_domain and a["base_domain"] != focus_base_domain:
                    continue
                tag = signup_bot_ua(a["ua"])
                if not tag:
                    continue
                # Explicit Nox/RikkaHub/FBox emulators are disabled even with a virtual device;
                # generic script UAs require devices == 0.
                if tag in ("Nox-Android", "RikkaHub", "FBox"):
                    mark(a["id"], "auto.script_ua_farm", f"ua={tag}")
                    bot_hits += 1
                    continue
                if a["devices"] > 0:
                    continue
                if tag in _STRICT_FARM_BOT_TAGS or is_non_major_domain(a["domain"], allow_set):
                    mark(a["id"], "auto.script_ua_farm", f"ua={tag} domain={a['domain'] or '-'}")
                    bot_hits += 1
            if bot_hits:
                findings.append(
                    {"rule": "auto.script_ua_farm", "key": "bot_ua", "count": bot_hits, "detail": f"{bot_hits} headless bot account(s)"}
                )

        # ---- Rule 5: Tainted inviters (most invitees already disabled for abuse) ---------
        if not focus_ip and not focus_base_domain:
            rdb = self._rdb()
            for row in rdb.tainted_inviters(min_disabled=4, min_ratio=0.75, focus_inviter=focus_inviter):
                if self._exempt(row):
                    continue
                inv_id = str(row["id"])
                dis_n = int(row["dis_inv"] or 0)
                tot_n = int(row["tot_inv"] or 0)
                detail = f"inviter={inv_id[:8]} disabled_invitees={dis_n}/{tot_n}"
                inviters_to_clawback[inv_id] = detail
                mark(inv_id, "auto.tainted_inviter", detail)
                findings.append({"rule": "auto.tainted_inviter", "key": inv_id[:8], "count": 1, "detail": detail})

        # ---- Rule 6: Active stockpiled API-proxy / headless resale pools (72h calls) -----
        if not focus_ip and not focus_base_domain and not focus_inviter:
            rdb = self._rdb()
            blocked_all = s.signup_domain_block_set | self.dynamic_blocked_domains()
            d3 = now_ts - 3 * 86400
            call_rows = rdb.recent_call_abuse_candidates(d3)
            if call_rows:
                cand_ids = [str(r["account_id"]) for r in call_rows]
                cand_devs = rdb.device_counts_for(cand_ids)
                # Group zero-device non-major-domain callers by active last_ip to catch rotating
                # proxy pools even when each stockpiled account was registered months earlier.
                by_proxy_ip: dict[str, list[dict[str, Any]]] = defaultdict(list)
                parsed: list[dict[str, Any]] = []
                for r in call_rows:
                    if self._exempt(r):
                        continue
                    aid = str(r["account_id"])
                    dom = hint_domain(str(r["hint"] or ""))
                    base = registrable_domain(dom) if dom else ""
                    devs = int(cand_devs.get(aid, 0))
                    ip = str(r["last_ip"] or "").strip()
                    item = {
                        "id": aid,
                        "channel": str(r["channel"] or ""),
                        "domain": dom,
                        "base": base,
                        "devs": devs,
                        "ip": ip,
                        "calls": int(r["calls"] or 0),
                        "browser_calls": int(r["browser_calls"] or 0),
                        "refused_cns": int(r["refused_cns"] or 0),
                        "non_major": str(r["channel"] or "") == "email" and is_non_major_domain(dom, allow_set),
                    }
                    parsed.append(item)
                    if devs == 0 and item["non_major"] and is_public_ip(ip):
                        by_proxy_ip[ip].append(item)

                proxy_hits = 0
                for item in parsed:
                    aid = item["id"]
                    reason = ""
                    if item["devs"] == 0 and item["browser_calls"] >= 10:
                        reason = f"browser_proxy calls={item['browser_calls']} devs=0 ip={item['ip'] or '-'}"
                    elif item["devs"] == 0 and item["non_major"] and item["base"] in blocked_all and item["calls"] >= 3:
                        reason = f"blocked_domain={item['base']} calls={item['calls']} devs=0"
                    elif item["refused_cns"] >= 10 and (item["non_major"] or item["devs"] == 0):
                        reason = f"client_probe refused={item['refused_cns']} devs={item['devs']}"
                    elif item["ip"] and len(by_proxy_ip.get(item["ip"], ())) >= 3 and item["devs"] == 0 and item["non_major"]:
                        reason = f"proxy_ip_pool ip={item['ip']} accts={len(by_proxy_ip[item['ip']])}"
                    if reason:
                        mark(aid, "auto.api_proxy_pool", reason)
                        proxy_hits += 1
                        if item["non_major"] and item["base"]:
                            domains_to_block.add(item["base"])
                if proxy_hits:
                    findings.append(
                        {
                            "rule": "auto.api_proxy_pool",
                            "key": "proxy_pool",
                            "count": proxy_hits,
                            "detail": f"{proxy_hits} headless API proxy account(s)",
                        }
                    )

        # ---- Execute mitigations unless dry_run ------------------------------------------
        disabled_ids: list[str] = []
        blocked_added: list[str] = []
        reclaimed_uy = 0

        if not dry_run:
            if domains_to_block:
                blocked_added = self.add_blocked_domains(domains_to_block, actor=actor, reason="auto subdomain/bulk domain farm")
            for inviter_id, detail in inviters_to_clawback.items():
                try:
                    reclaimed_uy += self.cloud.db.clawback_invite(inviter_id, note=f"auto invite farm ({detail[:120]})")
                except Exception as e:  # noqa: BLE001
                    log.warning("anti_abuse: clawback failed for %s: %s", inviter_id[:8], e)
            for aid, (rule, detail) in to_disable.items():
                if self.cloud.auto_disable_account(aid, rule=rule, detail=detail, actor=actor):
                    disabled_ids.append(aid)
            if disabled_ids or blocked_added:
                log.warning(
                    "anti_abuse: sweep disabled %d account(s), blocked %d domain(s), reclaimed ¥%.2f",
                    len(disabled_ids),
                    len(blocked_added),
                    self.cloud.s.uy_to_cny(reclaimed_uy),
                )

        return {
            "dry_run": dry_run,
            "scanned": len(accounts),
            "matched": len(to_disable),
            "disabled": len(disabled_ids),
            "disabled_ids": disabled_ids if dry_run else disabled_ids[:100],
            "domains_to_block": sorted(domains_to_block),
            "domains_blocked": blocked_added,
            "reclaimed_cny": self.cloud.s.uy_to_cny(reclaimed_uy),
            "findings": findings,
        }

    def evaluate_after_signup(
        self,
        *,
        ip: str,
        domain: str,
        invited_by: str,
        ua: str = "",
    ) -> dict[str, Any] | None:
        """Fast inline post-signup trigger: runs a focused sweep only when the just-created
        account's IP, base domain, inviter, or UA crosses a suspicious threshold."""
        s = self.cloud.s
        if not s.auto_abuse_guard:
            return None
        base = registrable_domain(domain) if domain and is_non_major_domain(domain, s.signup_domain_allow_set) else ""
        check_ip = ip if is_public_ip(ip) else ""
        check_inviter = invited_by if (invited_by and invited_by != "deleted") else ""
        bot_tag = signup_bot_ua(ua)
        now_ts = int(time.time())

        trigger_ip = ""
        if check_ip:
            n7 = self.cloud.db.signups_from_ip_since(check_ip, now_ts - 7 * 86400)
            if n7 >= min(4, s.auto_ip_farm_24h, s.auto_ip_farm_7d):
                trigger_ip = check_ip

        trigger_base = ""
        if base:
            n7 = self.cloud.db.signups_from_base_domain_since(base, now_ts - 7 * 86400)
            if n7 >= min(s.auto_subdomain_min_accounts, s.auto_domain_burst_7d):
                trigger_base = base

        trigger_inviter = ""
        if check_inviter:
            n7 = self.cloud.db.invitees_since(check_inviter, now_ts - 7 * 86400)
            if n7 >= min(s.auto_invite_farm_24h, s.auto_invite_farm_7d):
                trigger_inviter = check_inviter

        if not (trigger_ip or trigger_base or trigger_inviter or bot_tag):
            return None

        return self.sweep(
            since_days=7,
            dry_run=False,
            actor="auto.abuse.signup",
            focus_ip=trigger_ip if not (trigger_base or trigger_inviter or bot_tag) else "",
            focus_base_domain=trigger_base if not (trigger_ip or trigger_inviter or bot_tag) else "",
            focus_inviter=trigger_inviter if not (trigger_ip or trigger_base or bot_tag) else "",
        )
