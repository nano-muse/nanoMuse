"""Read-only copies of finished Feed text and owner-run goals, separate from chat.

Each small, bounded channel is a snapshot. A matching revision costs one indexed
lookup; otherwise clients replace the view, including removals, in one pass. A
proposal decision is a receipt for the owner, never a request to run a task.
"""

from __future__ import annotations

import json
import re
import sqlite3

from .db import SESSION_HUB_RESERVATION_PREFIX
from .service import HUB_DEVICE_ID, Caller, CloudError
from .sync import SyncStore, cut_text, valid_id

_ID = re.compile(r"[a-zA-Z0-9._:-]{1,128}")
FEED_LIMIT = 500
GOAL_BYTES = 4 * 1024 * 1024


def _bad() -> CloudError:
    return CloudError(400, "bad_view", "Check the shared entry and its fields")


def _id(value: object) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise _bad()
    return value


def _string(value: object, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise _bad()
    return value


def _items(value: object, limit: int) -> list[dict]:
    if not isinstance(value, list) or len(value) > limit or not all(isinstance(item, dict) for item in value):
        raise _bad()
    return value


def _device(caller: Caller, body: dict) -> str:
    """Only an authenticated Hub installation can publish or review a plan."""
    device = caller.hub_device_id
    if not HUB_DEVICE_ID.fullmatch(device) or device.startswith(SESSION_HUB_RESERVATION_PREFIX) or device != body.get("device"):
        raise CloudError(403, "device_mismatch", "Connect this device to the hub before sharing")
    return device


def _encode(content: dict) -> str:
    return json.dumps(content, ensure_ascii=False, separators=(",", ":"))


def _plan(item: dict) -> dict:
    steps = _items(item.get("steps"), 100)
    proposal = item.get("proposal")
    if proposal is not None:
        if not isinstance(proposal, dict) or not isinstance(proposal.get("steps"), list) or not 1 <= len(proposal["steps"]) <= 100:
            raise _bad()
        # Never abbreviate what the user is being asked to approve.
        proposal = {
            "id": _id(proposal.get("id")),
            "reason": _string(proposal.get("reason"), 2048),
            "steps": [_string(s, 1024) for s in proposal["steps"]],
        }
    return {
        "title": _string(item.get("title"), 1024),
        "status": _string(item.get("status"), 32),
        "steps": [{"title": _string(s.get("title"), 1024), "status": _string(s.get("status"), 32)} for s in steps],
        "proposal": proposal,
    }


class SharedViews:
    def __init__(self, sync: SyncStore):
        self.sync = sync

    def _state(self, c: sqlite3.Connection, account: str, channel: str, write: dict | None = None) -> dict:
        on = self.sync._enabled(c, account)
        row = c.execute("SELECT * FROM sync_views WHERE account_id=? AND channel=?", (account, channel)).fetchone()
        if row is None:
            c.execute("INSERT INTO sync_views VALUES (?,?,?,1,0)", (account, channel, int(channel == "goals")))
        state = {
            "account_id": account,
            "enabled": on and (bool(row["enabled"]) if row else channel == "goals"),
            "epoch": row["epoch"] if row else 1,
            "cursor": row["seq"] if row else 0,
        }
        if write is not None:
            if not state["enabled"]:
                raise CloudError(409, "sync_off", "Sharing is off")
            if type(write.get("epoch")) is not int or write["epoch"] != state["epoch"]:
                raise CloudError(409, "sync_reset", "Refresh after a change to data controls")
        return state

    def _advance(self, c: sqlite3.Connection, account: str, channel: str) -> int:
        seq = self.sync._next_seq(c, account)
        c.execute("UPDATE sync_views SET seq=? WHERE account_id=? AND channel=?", (seq, account, channel))
        return seq

    def get(self, account: str, channel: str, since: int = -1) -> dict:
        with self.sync.db.tx() as c:
            state = self._state(c, account, channel)
            field = "entries" if channel == "feed" else "goals"
            state["unchanged"] = state["enabled"] and since > 0 and since == state["cursor"]
            state[field] = []
            if state["unchanged"] or not state["enabled"]:
                return state
            names = self.sync._device_names(c, account)
            table = "sync_feed" if channel == "feed" else "sync_goal_views"
            rows = c.execute(f"SELECT * FROM {table} WHERE account_id=? ORDER BY seq DESC, rowid DESC", (account,)).fetchall()
        for row in rows:
            device = row["device"]
            item = json.loads(row["content"]) if row["content"] else {}
            item.update(id=row["id"], device=device, device_name=names.get(device) or device, seq=row["seq"])
            if channel == "feed":
                item["deleted"] = bool(row["deleted"])
            else:
                item["decision"] = row["decision"]
            state[field].append(item)
        return state

    def set_feed(self, caller: Caller, body: dict) -> dict:
        _device(caller, body)
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            raise _bad()
        account = caller.account_id
        with self.sync.db.tx() as c:
            state = self._state(c, account, "feed")
            if "epoch" in body and (type(body["epoch"]) is not int or body["epoch"] != state["epoch"]):
                raise CloudError(409, "sync_reset", "Refresh after a change to data controls")
            if enabled and not self.sync._enabled(c, account):
                raise CloudError(409, "sync_off", "Conversation sync is off")
            if enabled != state["enabled"]:
                c.execute("DELETE FROM sync_feed WHERE account_id=?", (account,))
                c.execute("UPDATE sync_views SET enabled=?, epoch=epoch+1 WHERE account_id=? AND channel='feed'", (int(enabled), account))
                self._advance(c, account, "feed")
        return self.get(account, "feed")

    @staticmethod
    def _entry(item: dict) -> tuple[str, str]:
        if item.get("kind") not in ("background", "post") or not isinstance(item.get("text"), str):
            raise _bad()
        if type(item.get("created_at")) is not int or not 0 < item["created_at"] < 253402300800:
            raise _bad()
        cid = valid_id(item.get("cid")) or ""
        if (item.get("cid") and not cid) or not item["text"].strip():
            raise _bad()
        text, truncated = cut_text(item["text"])
        content = {
            "kind": item["kind"],
            "text": text,
            # A background task's display name can include its instructions.
            "title": cut_text(item.get("title"), 512)[0] if item["kind"] == "post" else "",
            "quiet": item.get("quiet") is True,
            "created_at": item["created_at"],
            "truncated": truncated or item.get("truncated") is True,
            "cid": cid,
        }
        return cid, _encode(content)

    def publish_feed(self, caller: Caller, body: dict) -> dict:
        account, device = caller.account_id, _device(caller, body)
        entries = _items(body.get("entries"), 100)
        changes = 0
        with self.sync.db.tx() as c:
            seq = self._state(c, account, "feed", body)["cursor"]
            for item in entries:
                owner, key = _id(item.get("device", device)), _id(item.get("id"))
                deleted = item.get("deleted") is True
                if owner != device and not deleted:
                    raise CloudError(403, "not_owner", "Only the source device can publish an entry")
                old = c.execute("SELECT * FROM sync_feed WHERE account_id=? AND device=? AND id=?", (account, owner, key)).fetchone()
                if old and old["deleted"]:
                    continue  # A delayed push cannot resurrect a deletion.
                cid, content = ("", "") if deleted else self._entry(item)
                if (
                    cid
                    and c.execute("SELECT 1 FROM sync_conversations WHERE account_id=? AND cid=? AND deleted=1", (account, cid)).fetchone()
                ):
                    cid, content, deleted = "", "", True
                if old and old["content"] == content:
                    continue
                if not changes:
                    seq = self._advance(c, account, "feed")
                c.execute(
                    "INSERT OR REPLACE INTO sync_feed (account_id, device, id, cid, content, deleted, seq) VALUES (?,?,?,?,?,?,?)",
                    (account, owner, key, cid, content, int(deleted), seq),
                )
                changes += 1
            if changes:
                # No content in tombstones. Keep a bounded history for offline sources.
                for deleted, limit in [(0, FEED_LIMIT), (1, 2 * FEED_LIMIT)]:
                    c.execute(
                        "DELETE FROM sync_feed WHERE rowid IN (SELECT rowid FROM sync_feed WHERE account_id=? AND deleted=? "
                        "ORDER BY seq DESC, rowid DESC LIMIT -1 OFFSET ?)",
                        (account, deleted, limit),
                    )
            return {"cursor": seq, "changed": bool(changes)}

    def publish_goals(self, caller: Caller, body: dict) -> dict:
        account, device = caller.account_id, _device(caller, body)
        plans: dict[str, str] = {}
        for item in _items(body.get("goals"), 200):
            key = _id(item.get("id"))
            if key in plans or item.get("device", device) != device:
                raise _bad()
            plans[key] = _encode(_plan(item))
        with self.sync.db.tx() as c:
            seq = self._state(c, account, "goals", body)["cursor"]
            # A cancelled upload may arrive after a withdrawal, even when the
            # owner had never published before. Fence every complete replacement.
            if type(body.get("cursor")) is not int or body["cursor"] != seq:
                raise CloudError(409, "sync_reset", "Refresh shared goals before publishing changes")
            rows = c.execute("SELECT id, content FROM sync_goal_views WHERE account_id=? AND device=?", (account, device))
            old = {row["id"]: row["content"] for row in rows}
            if plans and old == plans:
                return {"cursor": seq, "changed": False}
            other = c.execute(
                "SELECT count(*), coalesce(sum(length(CAST(content AS BLOB))),0) FROM sync_goal_views WHERE account_id=? AND device!=?",
                (account, device),
            ).fetchone()
            if other[0] + len(plans) > 1000 or other[1] + sum(len(plan.encode()) for plan in plans.values()) > GOAL_BYTES:
                raise CloudError(413, "goal_limit", "Too many shared goal details")
            seq = self._advance(c, account, "goals")
            c.executemany(
                "DELETE FROM sync_goal_views WHERE account_id=? AND device=? AND id=?",
                [(account, device, key) for key in old.keys() - plans.keys()],
            )
            # Leave ALL unchanged rows intact, especially decisions the source has
            # not seen yet. A changed plan cannot inherit a previous approval.
            c.executemany(
                "INSERT OR REPLACE INTO sync_goal_views (account_id,device,id,content,seq) VALUES (?,?,?,?,?)",
                [(account, device, key, plan, seq) for key, plan in plans.items() if plan != old.get(key)],
            )
            return {"cursor": seq, "changed": True}

    def decide(self, caller: Caller, body: dict) -> dict:
        account, device = caller.account_id, _device(caller, body)
        owner, key, proposal = _id(body.get("owner")), _id(body.get("id")), _id(body.get("proposal_id"))
        decision, reviewed = body.get("decision"), body.get("seq")
        if owner == device or decision not in ("accept", "reject") or type(reviewed) is not int:
            raise _bad()
        with self.sync.db.tx() as c:
            self._state(c, account, "goals", body)
            row = c.execute("SELECT * FROM sync_goal_views WHERE account_id=? AND device=? AND id=?", (account, owner, key)).fetchone()
            current = (json.loads(row["content"]).get("proposal") or {}).get("id") if row else None
            if current != proposal:
                raise CloudError(409, "proposal_changed", "This proposal is no longer pending")
            if row["decision"] == decision and row["reviewed_seq"] == reviewed:
                return {"cursor": row["seq"], "changed": False, "queued": True}
            if row["seq"] != reviewed or row["decision"]:
                raise CloudError(409, "proposal_changed", "Refresh to see the latest plan or decision")
            seq = self._advance(c, account, "goals")
            c.execute(
                "UPDATE sync_goal_views SET decision=?, reviewed_seq=?, seq=? WHERE account_id=? AND device=? AND id=?",
                (decision, reviewed, seq, account, owner, key),
            )
            return {"cursor": seq, "changed": True, "queued": True}
