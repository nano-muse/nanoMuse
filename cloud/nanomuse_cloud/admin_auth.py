"""Multi-admin authentication and fine-grained RBAC for the admin console.

Supports named admin accounts (username + scrypt password, 256-bit bearer sessions,
brute-force lockout, forced first-login password change, last-super-admin protection,
and an immutable audit log) while staying 100% backwards-compatible with the legacy
deployment `CLOUD_ADMIN_TOKEN` (`X-Admin-Token`) for CLI/self-check scripts and initial
bootstrap.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import string
import time
import uuid
from dataclasses import dataclass
from typing import Any

from .db import Database
from .service import CloudError, check_password, hash_password

ADMIN_TOKEN_PREFIX = "nm_adm_"
ADMIN_SESSION_TTL_S = 7 * 86400
ADMIN_MIN_PASSWORD_LEN = 10
ADMIN_MAX_PASSWORD_LEN = 128
ADMIN_MAX_FAILED_LOGINS = 5
ADMIN_LOCKOUT_S = 15 * 60

_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,39}$")

ALL_PERMISSIONS: tuple[str, ...] = (
    "analytics.read",
    "users.read",
    "users.write",
    "data.read",
    "announcements.write",
    "system.read",
    "system.write",
    "admins.manage",
)

ROLE_PRESETS: dict[str, tuple[str, ...]] = {
    "super_admin": ALL_PERMISSIONS,
    "operator": (
        "analytics.read",
        "users.read",
        "users.write",
        "announcements.write",
        "system.read",
        "system.write",
    ),
    "support": (
        "analytics.read",
        "users.read",
        "users.write",
        "announcements.write",
    ),
    "analyst": (
        "analytics.read",
        "users.read",
        "data.read",
        "system.read",
    ),
    "custom": (),
}

VALID_ROLES = tuple(ROLE_PRESETS.keys())


def _now() -> int:
    return int(time.time())


def _sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def normalize_username(raw: object) -> str:
    username = str(raw or "").strip().lower()
    if not _USERNAME_RE.match(username):
        raise CloudError(
            400,
            "bad_username",
            "Username must be 3 to 40 characters of lowercase letters, digits, ., _ or -",
        )
    return username


def validate_password(raw: object) -> str:
    pw = str(raw or "")
    if len(pw) < ADMIN_MIN_PASSWORD_LEN:
        raise CloudError(
            400,
            "password_short",
            f"Password must be at least {ADMIN_MIN_PASSWORD_LEN} characters",
        )
    if len(pw) > ADMIN_MAX_PASSWORD_LEN:
        raise CloudError(400, "password_long", "Password is too long")
    if len(set(pw)) < 3:
        raise CloudError(400, "password_weak", "Password is too simple")
    return pw


def generate_one_time_password(length: int = 16) -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*-_"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        if (
            any(c.islower() for c in pw)
            and any(c.isupper() for c in pw)
            and any(c.isdigit() for c in pw)
            and any(c in "!@#$%^&*-_" for c in pw)
        ):
            return pw


def normalize_role_and_permissions(role_raw: object, perms_raw: object) -> tuple[str, list[str]]:
    role = str(role_raw or "analyst").strip().lower()
    if role not in ROLE_PRESETS:
        raise CloudError(400, "bad_role", f"Unknown role: {role}")
    if role == "super_admin":
        return "super_admin", list(ALL_PERMISSIONS)
    if role != "custom" and perms_raw is None:
        return role, list(ROLE_PRESETS[role])
    if perms_raw is None:
        raise CloudError(400, "bad_permissions", "Custom role requires explicit permissions")
    if not isinstance(perms_raw, list):
        raise CloudError(400, "bad_permissions", "permissions must be a list")
    cleaned: list[str] = []
    for p in perms_raw:
        ps = str(p or "").strip()
        if ps not in ALL_PERMISSIONS:
            raise CloudError(400, "bad_permissions", f"Unknown permission: {ps}")
        if ps not in cleaned:
            cleaned.append(ps)
    if not cleaned:
        raise CloudError(400, "bad_permissions", "Select at least one permission")
    # If the chosen permission set differs from a non-custom preset, store as custom.
    if role != "custom" and set(cleaned) != set(ROLE_PRESETS[role]):
        role = "custom"
    return role, cleaned


def _parse_perms(raw: str | None) -> list[str]:
    try:
        items = json.loads(raw or "[]")
    except ValueError:
        return []
    if not isinstance(items, list):
        return []
    return [p for p in items if isinstance(p, str) and p in ALL_PERMISSIONS]


@dataclass(frozen=True)
class AdminPrincipal:
    id: str
    username: str
    display_name: str
    role: str
    permissions: frozenset[str]
    must_change_password: bool = False
    via: str = "session"  # session | master_token

    def has(self, perm: str) -> bool:
        return perm in self.permissions

    def actor_label(self, header_actor: str | None = None) -> str:
        if self.via == "session":
            return f"admin:{self.username}"
        clean = (header_actor or "").strip()[:80]
        return clean or "master"

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "username": self.username,
            "display_name": self.display_name,
            "role": self.role,
            "permissions": sorted(self.permissions),
            "must_change_password": self.must_change_password,
            "via": self.via,
        }


class AdminAuth:
    """SQLite-backed admin users, bearer sessions, RBAC checks, and audit trail."""

    def __init__(self, db: Database, master_token: str = ""):
        self.db = db
        self.master_token = master_token or ""

    def has_admins(self) -> bool:
        reader = self.db.reader()
        with reader._lock:
            return int(reader._conn.execute("SELECT COUNT(*) FROM admin_users").fetchone()[0]) > 0

    def status(self) -> dict[str, Any]:
        has_admins = self.has_admins()
        return {
            "has_admins": has_admins,
            "master_token_enabled": bool(self.master_token) and not has_admins,
            "min_password_length": ADMIN_MIN_PASSWORD_LEN,
        }

    def _audit(
        self,
        c: sqlite3.Connection,
        actor: AdminPrincipal | None,
        action: str,
        target: str = "",
        detail: str = "",
        ip: str = "",
    ) -> None:
        c.execute(
            "INSERT INTO admin_audit_logs(ts, actor_id, actor_username, actor_role, ip, action, target, detail) VALUES (?,?,?,?,?,?,?,?)",
            (
                _now(),
                actor.id if actor else "",
                actor.username if actor else "",
                actor.role if actor else "",
                (ip or "")[:80],
                action[:80],
                target[:120],
                detail[:500],
            ),
        )

    def record_action(
        self,
        actor: AdminPrincipal,
        action: str,
        target: str = "",
        detail: str = "",
        ip: str = "",
    ) -> None:
        with self.db.tx() as c:
            self._audit(c, actor, action, target=target, detail=detail, ip=ip)

    def _row_to_public(self, r: sqlite3.Row, active_sessions: int = 0) -> dict[str, Any]:
        perms = _parse_perms(r["permissions"])
        if r["role"] == "super_admin":
            perms = list(ALL_PERMISSIONS)
        locked_until = int(r["locked_until"]) if r["locked_until"] else None
        return {
            "id": str(r["id"]),
            "username": str(r["username"]),
            "display_name": str(r["display_name"] or ""),
            "role": str(r["role"]),
            "permissions": perms,
            "disabled": bool(r["disabled"]),
            "must_change_password": bool(r["must_change_password"]),
            "failed_logins": int(r["failed_logins"] or 0),
            "locked_until": locked_until if locked_until and locked_until > _now() else None,
            "created_at": int(r["created_at"]),
            "updated_at": int(r["updated_at"]),
            "last_login_at": int(r["last_login_at"]) if r["last_login_at"] else None,
            "last_login_ip": str(r["last_login_ip"] or ""),
            "created_by": str(r["created_by"] or ""),
            "active_sessions": active_sessions,
        }

    def _issue_session(self, c: sqlite3.Connection, admin_id: str, ip: str = "", ua: str = "") -> tuple[str, int]:
        raw = ADMIN_TOKEN_PREFIX + secrets.token_urlsafe(32)
        t = _now()
        exp = t + ADMIN_SESSION_TTL_S
        c.execute(
            "INSERT INTO admin_sessions(token_hash, admin_id, created_at, last_seen_at, expires_at, ip, ua) VALUES (?,?,?,?,?,?,?)",
            (_sha256(raw), admin_id, t, t, exp, (ip or "")[:80], (ua or "")[:240]),
        )
        return raw, exp

    def _active_super_admins(self, c: sqlite3.Connection, exclude_id: str | None = None) -> int:
        rows = c.execute("SELECT id, role, permissions FROM admin_users WHERE disabled=0").fetchall()
        count = 0
        for r in rows:
            if exclude_id and str(r["id"]) == exclude_id:
                continue
            if str(r["role"]) == "super_admin" or "admins.manage" in _parse_perms(r["permissions"]):
                count += 1
        return count

    # -- authentication --

    def authenticate(
        self,
        raw_token: str | None,
        header_actor: str | None = None,
        *,
        allow_master_loopback_health: bool = False,
    ) -> AdminPrincipal:
        tok = (raw_token or "").strip()
        if not tok:
            raise CloudError(401, "admin", "admin token required")
        # 1. Master deployment token: permitted before any named admin is initialized, or on
        #    direct container-loopback /v1/admin/health checks (selfcheck.sh). Once named admin
        #    accounts exist, master-token login is disabled for console and API access.
        if self.master_token and secrets.compare_digest(tok.encode("utf-8"), self.master_token.encode("utf-8")):
            if self.has_admins() and not allow_master_loopback_health:
                raise CloudError(
                    401,
                    "master_token_disabled",
                    "Master token login is disabled once admin accounts are initialized; sign in with an admin account",
                )
            name = (header_actor or "").strip()[:60] or "master"
            return AdminPrincipal(
                id="master",
                username=name,
                display_name="Master Token",
                role="super_admin",
                permissions=frozenset(ALL_PERMISSIONS),
                must_change_password=False,
                via="master_token",
            )
        # 2. Admin bearer session token
        if not tok.startswith(ADMIN_TOKEN_PREFIX):
            raise CloudError(401, "admin", "invalid admin credentials")
        th = _sha256(tok)
        t = _now()
        reader = self.db.reader()
        with reader._lock:
            row = reader._conn.execute(
                """SELECT s.expires_at, s.revoked_at, s.last_seen_at, u.*
                   FROM admin_sessions s JOIN admin_users u ON u.id = s.admin_id
                   WHERE s.token_hash=?""",
                (th,),
            ).fetchone()
        if row is None or row["revoked_at"] is not None or int(row["expires_at"]) <= t:
            raise CloudError(401, "admin", "admin session expired")
        if row["disabled"]:
            raise CloudError(401, "admin", "admin account disabled")
        if t - int(row["last_seen_at"] or 0) >= 60:
            with self.db.tx() as c:
                c.execute("UPDATE admin_sessions SET last_seen_at=? WHERE token_hash=?", (t, th))
        perms = ALL_PERMISSIONS if row["role"] == "super_admin" else _parse_perms(row["permissions"])
        return AdminPrincipal(
            id=str(row["id"]),
            username=str(row["username"]),
            display_name=str(row["display_name"] or ""),
            role=str(row["role"]),
            permissions=frozenset(perms),
            must_change_password=bool(row["must_change_password"]),
            via="session",
        )

    def bootstrap(
        self,
        master_token: str,
        username: str,
        password: str,
        display_name: str = "",
        ip: str = "",
        ua: str = "",
    ) -> dict[str, Any]:
        if not self.master_token or not secrets.compare_digest((master_token or "").encode("utf-8"), self.master_token.encode("utf-8")):
            raise CloudError(401, "admin", "valid master token required to bootstrap")
        uname = normalize_username(username)
        pw = validate_password(password)
        dname = str(display_name or "").strip()[:80] or uname
        t = _now()
        aid = f"adm_{uuid.uuid4().hex[:16]}"
        pw_hash = hash_password(pw)
        with self.db.tx() as c:
            if int(c.execute("SELECT COUNT(*) FROM admin_users").fetchone()[0]) > 0:
                raise CloudError(409, "already_bootstrapped", "An admin account already exists")
            c.execute(
                """INSERT INTO admin_users
                   (id, username, display_name, password_hash, role, permissions, disabled, must_change_password,
                    created_at, updated_at, last_login_at, last_login_ip, created_by)
                   VALUES (?,?,?,?,?,?,0,0,?,?,?,?,?)""",
                (
                    aid,
                    uname,
                    dname,
                    pw_hash,
                    "super_admin",
                    json.dumps(list(ALL_PERMISSIONS)),
                    t,
                    t,
                    t,
                    (ip or "")[:80],
                    "bootstrap",
                ),
            )
            token, exp = self._issue_session(c, aid, ip=ip, ua=ua)
            principal = AdminPrincipal(
                id=aid,
                username=uname,
                display_name=dname,
                role="super_admin",
                permissions=frozenset(ALL_PERMISSIONS),
                must_change_password=False,
                via="session",
            )
            self._audit(c, principal, "admin.bootstrap", target=uname, detail="initial super_admin created", ip=ip)
        return {"token": token, "expires_at": exp, "admin": principal.to_public()}

    def login(self, username: str, password: str, ip: str = "", ua: str = "") -> dict[str, Any]:
        uname = str(username or "").strip().lower()
        pw = str(password or "")
        if not uname or not pw:
            raise CloudError(400, "bad_request", "username and password are required")
        t = _now()
        reader = self.db.reader()
        with reader._lock:
            row = reader._conn.execute("SELECT * FROM admin_users WHERE username=?", (uname,)).fetchone()
        if row is None:
            with self.db.tx() as c:
                self._audit(c, None, "admin.login_failed", target=uname, detail="unknown username", ip=ip)
            raise CloudError(401, "bad_credentials", "Invalid username or password")
        if row["disabled"]:
            with self.db.tx() as c:
                self._audit(c, None, "admin.login_failed", target=uname, detail="account disabled", ip=ip)
            raise CloudError(403, "admin_disabled", "This admin account has been disabled")
        if int(row["locked_until"] or 0) > t:
            retry_after = max(1, int(row["locked_until"]) - t)
            raise CloudError(
                429,
                "admin_locked",
                f"Too many failed attempts; try again in {retry_after}s",
                {"retry_after": retry_after},
            )
        # Verify scrypt outside the SQLite write lock.
        pw_ok = check_password(pw, str(row["password_hash"]))
        err: CloudError | None = None
        result: dict[str, Any] | None = None
        with self.db.tx() as c:
            cur = c.execute("SELECT * FROM admin_users WHERE id=?", (row["id"],)).fetchone()
            if cur is None:
                err = CloudError(401, "bad_credentials", "Invalid username or password")
            elif cur["disabled"]:
                self._audit(c, None, "admin.login_failed", target=uname, detail="account disabled", ip=ip)
                err = CloudError(403, "admin_disabled", "This admin account has been disabled")
            elif int(cur["locked_until"] or 0) > t:
                retry_after = max(1, int(cur["locked_until"]) - t)
                err = CloudError(
                    429,
                    "admin_locked",
                    f"Too many failed attempts; try again in {retry_after}s",
                    {"retry_after": retry_after},
                )
            elif not pw_ok:
                prev_fails = (
                    0
                    if (cur["locked_until"] is not None and int(cur["locked_until"]) <= t)
                    else int(cur["failed_logins"] or 0)
                )
                fails = prev_fails + 1
                lock = t + ADMIN_LOCKOUT_S if fails >= ADMIN_MAX_FAILED_LOGINS else None
                c.execute(
                    "UPDATE admin_users SET failed_logins=?, locked_until=? WHERE id=?",
                    (fails, lock, cur["id"]),
                )
                self._audit(
                    c,
                    None,
                    "admin.login_failed",
                    target=uname,
                    detail=f"wrong password ({fails}/{ADMIN_MAX_FAILED_LOGINS})",
                    ip=ip,
                )
                if lock is not None:
                    err = CloudError(
                        429,
                        "admin_locked",
                        f"Too many failed attempts; locked for {ADMIN_LOCKOUT_S // 60} minutes",
                        {"retry_after": ADMIN_LOCKOUT_S},
                    )
                else:
                    err = CloudError(401, "bad_credentials", "Invalid username or password")
            else:
                c.execute(
                    "UPDATE admin_users SET failed_logins=0, locked_until=NULL, last_login_at=?, last_login_ip=? WHERE id=?",
                    (t, (ip or "")[:80], cur["id"]),
                )
                token, exp = self._issue_session(c, str(cur["id"]), ip=ip, ua=ua)
                perms = ALL_PERMISSIONS if cur["role"] == "super_admin" else _parse_perms(cur["permissions"])
                principal = AdminPrincipal(
                    id=str(cur["id"]),
                    username=str(cur["username"]),
                    display_name=str(cur["display_name"] or ""),
                    role=str(cur["role"]),
                    permissions=frozenset(perms),
                    must_change_password=bool(cur["must_change_password"]),
                    via="session",
                )
                self._audit(c, principal, "admin.login", target=uname, ip=ip)
                result = {"token": token, "expires_at": exp, "admin": principal.to_public()}
        if err is not None:
            raise err
        assert result is not None
        return result

    def logout(self, raw_token: str, principal: AdminPrincipal, ip: str = "") -> None:
        if principal.via != "session":
            return
        th = _sha256(raw_token.strip())
        t = _now()
        with self.db.tx() as c:
            c.execute("UPDATE admin_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL", (t, th))
            self._audit(c, principal, "admin.logout", target=principal.username, ip=ip)

    def change_own_password(
        self,
        principal: AdminPrincipal,
        raw_token: str,
        current_password: str,
        new_password: str,
        ip: str = "",
    ) -> dict[str, Any]:
        if principal.via != "session":
            raise CloudError(400, "not_supported", "Master token does not have a user password")
        pw = validate_password(new_password)
        t = _now()
        cur_th = _sha256(raw_token.strip())
        reader = self.db.reader()
        with reader._lock:
            row = reader._conn.execute("SELECT password_hash FROM admin_users WHERE id=?", (principal.id,)).fetchone()
        if row is None:
            raise CloudError(404, "not_found", "Admin not found")
        if not check_password(str(current_password or ""), str(row["password_hash"])):
            raise CloudError(400, "password_wrong", "Current password is incorrect")
        new_hash = hash_password(pw)
        with self.db.tx() as c:
            if c.execute("SELECT 1 FROM admin_users WHERE id=?", (principal.id,)).fetchone() is None:
                raise CloudError(404, "not_found", "Admin not found")
            c.execute(
                "UPDATE admin_users SET password_hash=?, must_change_password=0, updated_at=? WHERE id=?",
                (new_hash, t, principal.id),
            )
            # Revoke other sessions of this admin, keep current session active
            c.execute(
                "UPDATE admin_sessions SET revoked_at=? WHERE admin_id=? AND token_hash<>? AND revoked_at IS NULL",
                (t, principal.id, cur_th),
            )
            self._audit(c, principal, "admin.password_changed", target=principal.username, ip=ip)
            updated = AdminPrincipal(
                id=principal.id,
                username=principal.username,
                display_name=principal.display_name,
                role=principal.role,
                permissions=principal.permissions,
                must_change_password=False,
                via="session",
            )
        return {"ok": True, "admin": updated.to_public()}

    # -- admin management (requires admins.manage) --

    def list_admins(self) -> dict[str, Any]:
        t = _now()
        reader = self.db.reader()
        with reader._lock:
            rows = reader._conn.execute("SELECT * FROM admin_users ORDER BY created_at ASC").fetchall()
            sess_counts = {
                str(r["admin_id"]): int(r["n"])
                for r in reader._conn.execute(
                    "SELECT admin_id, COUNT(*) AS n FROM admin_sessions WHERE revoked_at IS NULL AND expires_at>? GROUP BY admin_id",
                    (t,),
                ).fetchall()
            }
            admins = [self._row_to_public(r, sess_counts.get(str(r["id"]), 0)) for r in rows]
        return {
            "admins": admins,
            "roles": {k: list(v) for k, v in ROLE_PRESETS.items()},
            "all_permissions": list(ALL_PERMISSIONS),
        }

    def create_admin(
        self,
        actor: AdminPrincipal,
        username: str,
        display_name: str = "",
        password: str | None = None,
        role: str = "analyst",
        permissions: list[str] | None = None,
        must_change_password: bool = True,
        ip: str = "",
    ) -> dict[str, Any]:
        uname = normalize_username(username)
        dname = str(display_name or "").strip()[:80] or uname
        norm_role, norm_perms = normalize_role_and_permissions(role, permissions)
        generated_pw: str | None = None
        if password is None or str(password).strip() == "":
            generated_pw = generate_one_time_password()
            pw = generated_pw
            must_change = True
        else:
            pw = validate_password(password)
            must_change = bool(must_change_password)
        t = _now()
        aid = f"adm_{uuid.uuid4().hex[:16]}"
        pw_hash = hash_password(pw)
        with self.db.tx() as c:
            if c.execute("SELECT 1 FROM admin_users WHERE username=?", (uname,)).fetchone() is not None:
                raise CloudError(409, "username_taken", f"Username '{uname}' already exists")
            c.execute(
                """INSERT INTO admin_users
                   (id, username, display_name, password_hash, role, permissions, disabled, must_change_password,
                    created_at, updated_at, created_by)
                   VALUES (?,?,?,?,?,?,0,?,?,?,?)""",
                (
                    aid,
                    uname,
                    dname,
                    pw_hash,
                    norm_role,
                    json.dumps(norm_perms),
                    1 if must_change else 0,
                    t,
                    t,
                    actor.username,
                ),
            )
            self._audit(
                c,
                actor,
                "admin.created",
                target=uname,
                detail=f"role={norm_role} perms={','.join(norm_perms)}",
                ip=ip,
            )
            row = c.execute("SELECT * FROM admin_users WHERE id=?", (aid,)).fetchone()
            out: dict[str, Any] = {"admin": self._row_to_public(row, 0)}
            if generated_pw is not None:
                out["one_time_password"] = generated_pw
            return out

    def update_admin(
        self,
        actor: AdminPrincipal,
        admin_id: str,
        patch: dict[str, Any],
        ip: str = "",
    ) -> dict[str, Any]:
        t = _now()
        with self.db.tx() as c:
            row = c.execute("SELECT * FROM admin_users WHERE id=?", (admin_id,)).fetchone()
            if row is None:
                raise CloudError(404, "not_found", "Admin not found")
            new_dname = str(patch["display_name"]).strip()[:80] if "display_name" in patch else str(row["display_name"])
            if "role" in patch or "permissions" in patch:
                role_in = patch.get("role", row["role"])
                perms_in = (
                    patch["permissions"] if "permissions" in patch else (None if "role" in patch else _parse_perms(row["permissions"]))
                )
                new_role, new_perms = normalize_role_and_permissions(role_in, perms_in)
            else:
                new_role = str(row["role"])
                new_perms = _parse_perms(row["permissions"])
            new_disabled = bool(patch["disabled"]) if "disabled" in patch else bool(row["disabled"])
            new_must_change = bool(patch["must_change_password"]) if "must_change_password" in patch else bool(row["must_change_password"])

            # Protect against locking out the console (last active super_admin / self-demote / self-disable)
            if actor.id == admin_id and new_disabled:
                raise CloudError(409, "cannot_disable_self", "You cannot disable your own account")
            will_manage = not new_disabled and (new_role == "super_admin" or "admins.manage" in new_perms)
            if not will_manage and self._active_super_admins(c, exclude_id=admin_id) == 0:
                raise CloudError(409, "last_super_admin", "Cannot remove or disable the last active super admin")

            c.execute(
                """UPDATE admin_users
                   SET display_name=?, role=?, permissions=?, disabled=?, must_change_password=?, updated_at=?,
                       failed_logins=CASE WHEN ?=0 THEN 0 ELSE failed_logins END,
                       locked_until=CASE WHEN ?=0 THEN NULL ELSE locked_until END
                   WHERE id=?""",
                (
                    new_dname,
                    new_role,
                    json.dumps(new_perms),
                    1 if new_disabled else 0,
                    1 if new_must_change else 0,
                    t,
                    1 if new_disabled else 0,
                    1 if new_disabled else 0,
                    admin_id,
                ),
            )
            if new_disabled:
                c.execute("UPDATE admin_sessions SET revoked_at=? WHERE admin_id=? AND revoked_at IS NULL", (t, admin_id))
            self._audit(
                c,
                actor,
                "admin.updated",
                target=str(row["username"]),
                detail=f"role={new_role} disabled={new_disabled} perms={','.join(new_perms)}",
                ip=ip,
            )
            updated = c.execute("SELECT * FROM admin_users WHERE id=?", (admin_id,)).fetchone()
            sess = int(
                c.execute(
                    "SELECT COUNT(*) FROM admin_sessions WHERE admin_id=? AND revoked_at IS NULL AND expires_at>?",
                    (admin_id, t),
                ).fetchone()[0]
            )
            return {"admin": self._row_to_public(updated, sess)}

    def reset_password(
        self,
        actor: AdminPrincipal,
        admin_id: str,
        new_password: str | None = None,
        ip: str = "",
    ) -> dict[str, Any]:
        generated_pw: str | None = None
        if new_password is None or str(new_password).strip() == "":
            generated_pw = generate_one_time_password()
            pw = generated_pw
        else:
            pw = validate_password(new_password)
        t = _now()
        pw_hash = hash_password(pw)
        with self.db.tx() as c:
            row = c.execute("SELECT * FROM admin_users WHERE id=?", (admin_id,)).fetchone()
            if row is None:
                raise CloudError(404, "not_found", "Admin not found")
            c.execute(
                """UPDATE admin_users
                   SET password_hash=?, must_change_password=1, failed_logins=0, locked_until=NULL, updated_at=?
                   WHERE id=?""",
                (pw_hash, t, admin_id),
            )
            c.execute("UPDATE admin_sessions SET revoked_at=? WHERE admin_id=? AND revoked_at IS NULL", (t, admin_id))
            self._audit(c, actor, "admin.password_reset", target=str(row["username"]), ip=ip)
            updated = c.execute("SELECT * FROM admin_users WHERE id=?", (admin_id,)).fetchone()
            out: dict[str, Any] = {"admin": self._row_to_public(updated, 0)}
            if generated_pw is not None:
                out["one_time_password"] = generated_pw
            return out

    def revoke_sessions(self, actor: AdminPrincipal, admin_id: str, ip: str = "") -> dict[str, Any]:
        t = _now()
        with self.db.tx() as c:
            row = c.execute("SELECT * FROM admin_users WHERE id=?", (admin_id,)).fetchone()
            if row is None:
                raise CloudError(404, "not_found", "Admin not found")
            n = c.execute(
                "UPDATE admin_sessions SET revoked_at=? WHERE admin_id=? AND revoked_at IS NULL",
                (t, admin_id),
            ).rowcount
            self._audit(c, actor, "admin.sessions_revoked", target=str(row["username"]), detail=f"count={n}", ip=ip)
            return {"revoked": int(n)}

    def delete_admin(self, actor: AdminPrincipal, admin_id: str, ip: str = "") -> None:
        with self.db.tx() as c:
            row = c.execute("SELECT * FROM admin_users WHERE id=?", (admin_id,)).fetchone()
            if row is None:
                raise CloudError(404, "not_found", "Admin not found")
            if actor.id == admin_id:
                raise CloudError(409, "cannot_delete_self", "You cannot delete your own account")
            if self._active_super_admins(c, exclude_id=admin_id) == 0:
                raise CloudError(409, "last_super_admin", "Cannot delete the last active super admin")
            c.execute("DELETE FROM admin_sessions WHERE admin_id=?", (admin_id,))
            c.execute("DELETE FROM admin_users WHERE id=?", (admin_id,))
            self._audit(c, actor, "admin.deleted", target=str(row["username"]), ip=ip)

    def audit_logs(self, limit: int = 100, actor: str = "", action: str = "") -> list[dict[str, Any]]:
        lim = max(1, min(int(limit or 100), 500))
        clauses: list[str] = []
        args: list[Any] = []
        if actor.strip():
            clauses.append("actor_username LIKE ?")
            args.append(f"%{actor.strip().lower()}%")
        if action.strip():
            clauses.append("action LIKE ?")
            args.append(f"%{action.strip().lower()}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        reader = self.db.reader()
        with reader._lock:
            rows = reader._conn.execute(
                f"SELECT * FROM admin_audit_logs {where} ORDER BY id DESC LIMIT ?",
                (*args, lim),
            ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "ts": int(r["ts"]),
                "actor_id": str(r["actor_id"]),
                "actor_username": str(r["actor_username"]),
                "actor_role": str(r["actor_role"]),
                "ip": str(r["ip"]),
                "action": str(r["action"]),
                "target": str(r["target"]),
                "detail": str(r["detail"]),
            }
            for r in rows
        ]
