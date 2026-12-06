"""Official plain-text notices, published by an operator and independent of chat history."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

from . import client
from .db import Database, now
from .service import CloudError

KEY = "announcements_v1"
MAX_ENABLED = 20
MAX_RECORDS = 100


def _bad(message: str) -> CloudError:
    return CloudError(400, "bad_request", message)


def _text(value: Any, field: str, limit: int) -> dict[str, str]:
    if not isinstance(value, dict):
        raise _bad(f"{field} needs English and Chinese text")
    out = {}
    for language in ("en", "zh"):
        text = value.get(language)
        if not isinstance(text, str) or not text.strip() or len(text) > limit:
            raise _bad(f"{field}.{language} must contain 1 to {limit} characters")
        if any(ord(c) < 32 and c not in "\n\t" for c in text):
            raise _bad(f"{field}.{language} contains control characters")
        out[language] = text.strip()
    return out


def validate(identifier: str, body: dict) -> dict:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", identifier):
        raise _bad("id must use 1 to 64 lowercase letters, digits, underscores or hyphens")
    expected = body.get("expected_revision")
    if type(expected) is not int or expected < 0:
        raise _bad("expected_revision must be a nonnegative integer, 0 for a new announcement")
    enabled = body.get("enabled")
    if type(enabled) is not bool:
        raise _bad("enabled must be true or false")
    start, end = body.get("published_at"), body.get("expires_at")
    if type(start) is not int or not 0 <= start <= 253402300799:
        raise _bad("published_at must be a Unix timestamp in seconds")
    if end is not None and (type(end) is not int or not start < end <= 253402300799):
        raise _bad("expires_at must be null or a Unix timestamp later than published_at")
    action = body.get("action")
    if action is not None:
        if not isinstance(action, dict):
            raise _bad("action must be null or an object")
        url = action.get("url")
        if not isinstance(url, str) or len(url) > 2048 or any(c.isspace() or ord(c) < 32 for c in url) or "\\" in url:
            raise _bad("action.url must be an HTTPS URL without credentials")
        try:
            parts = urlsplit(url)
            valid = parts.scheme == "https" and bool(parts.hostname) and parts.username is None and parts.password is None
            _ = parts.port
        except ValueError:
            valid = False
        if not valid:
            raise _bad("action.url must be an HTTPS URL without credentials")
        action = {"url": url, "label": _text(action.get("label"), "action.label", 80)}
    return {
        "id": identifier,
        "revision": expected + 1,
        "enabled": enabled,
        "published_at": start,
        "expires_at": end,
        "title": _text(body.get("title"), "title", 160),
        "body": _text(body.get("body"), "body", 4000),
        "action": action,
    }


class Announcements:
    def __init__(self, db: Database):
        self.db = db

    def list(self, *, admin: bool = False) -> dict:
        stored = self.db.settings_get(KEY)
        records = stored[0] if stored is not None else []
        timestamp = now()
        if not admin:
            records = [
                {k: v for k, v in item.items() if k not in ("enabled", "updated_at")}
                for item in records
                if item["enabled"] and item["published_at"] <= timestamp and (item["expires_at"] is None or timestamp < item["expires_at"])
            ]
        return {"announcements": sorted(records, key=lambda r: (r["published_at"], r["id"]), reverse=True), "server_time": timestamp}

    def put(self, identifier: str, body: dict, actor: str) -> dict:
        item = validate(identifier, body)
        timestamp = now()
        item["updated_at"] = timestamp
        # Reserve the write transaction before reading: two operators/processes cannot
        # both save from the same revision and silently overwrite one another.
        with self.db.tx() as c:
            c.execute("INSERT INTO settings(key,value,updated_at) VALUES (?, '[]', ?) ON CONFLICT(key) DO NOTHING", (KEY, timestamp))
            records = json.loads(c.execute("SELECT value FROM settings WHERE key=?", (KEY,)).fetchone()[0])
            previous = next((r for r in records if r["id"] == identifier), None)
            revision = previous["revision"] if previous else 0
            if revision != body["expected_revision"]:
                raise CloudError(409, "announcement_changed", "This announcement changed. Reload it before saving.")
            records = [r for r in records if r["id"] != identifier] + [item]
            if len(records) > MAX_RECORDS or sum(r["enabled"] for r in records) > MAX_ENABLED:
                raise _bad("Keep at most 100 announcements and 20 enabled announcements")
            c.execute("UPDATE settings SET value=?, updated_at=? WHERE key=?", (json.dumps(records, ensure_ascii=False), timestamp, KEY))
            c.execute(
                "INSERT INTO control_audit(ts,actor,ip,action,target,detail) VALUES (?,?,?,?,?,?)",
                (
                    timestamp,
                    actor[:80],
                    client.current().ip,
                    "announcement.changed",
                    identifier,
                    f"revision {item['revision']}, enabled={item['enabled']}",
                ),
            )
        return item
