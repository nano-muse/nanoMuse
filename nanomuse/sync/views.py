"""Device-authored Feed and goal views. Nothing pulled here becomes a local run.

Capture at the point where a new result is committed, never by scanning a timeline.
Only consent, local ownership and pending deliveries need to survive a restart. The
remote cache is replaced from the relay, not written into the Feed or goals store.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, Any

from nanomuse.cloud import CloudError
from nanomuse.logger import logger
from nanomuse.private import keep_private
from nanomuse.schema import MAIN_THREAD

if TYPE_CHECKING:
    from nanomuse.goals.store import Goal
    from nanomuse.server.service import Thread
    from nanomuse.sync.engine import ConversationSync

Row = dict[str, Any]
FEED_LIMIT = 500
TEXT_BYTES = 16 * 1024
PLAN_STEPS = 100


def _digest(*values: object) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def plan_view(goal: Goal) -> Row | None:
    """Keep an unrepresentable plan local without stalling all the other goals."""
    if (
        len(goal.steps) > PLAN_STEPS
        or any(not s.title.strip() or len(s.title) > 1024 for s in goal.steps)
        or not goal.title.strip()
        or len(goal.title) > 1024
    ):
        return None
    plan: Row = {
        "id": goal.id,
        "title": goal.title,
        "status": goal.status,
        "steps": [{"title": step.title, "status": step.status} for step in goal.steps],
        "proposal": None,
    }
    p = goal.proposal
    # accept_proposal replaces only the unfinished steps. A remote decision
    # must leave a complete plan that the owner can send back to the reviewer.
    kept = sum(s.status in ("done", "skipped") for s in goal.steps)
    if (
        goal.status == "active"
        and p
        and 1 <= len(p["steps"]) <= PLAN_STEPS - kept
        and all(step.strip() and len(step) <= 1024 for step in p["steps"])
    ):
        plan["proposal"] = {
            "id": _digest(plan, p),
            "reason": p["reason"],
            "steps": p["steps"],
        }
    return plan


class SharedViews:
    def __init__(self, sync: ConversationSync) -> None:
        self.sync = sync
        self.svc = sync.svc
        self.hub = self.svc.hub
        self.path = self.svc.data_dir / "shared-views.json"
        self.data: Row = {"accounts": {}}
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._again = False
        self._scope = ""
        self._cache: dict[str, Row] = {}
        self._unsupported = False
        if self.path.exists():
            try:
                state = json.loads(self.path.read_text("utf-8"))
                if not isinstance(state, dict) or not isinstance(state.get("accounts"), dict):
                    raise ValueError
                self.data = state
            except (ValueError, OSError):
                # Never infer consent from a damaged ledger.
                self._unsupported = True
                logger.warning("Cannot read the sharing ledger. Keeping activity local.")

    def _save(self) -> None:
        with NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
            tmp = Path(f.name)
        try:
            keep_private(tmp)
            tmp.write_text(json.dumps(self.data, ensure_ascii=False), "utf-8")
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)

    def _account(self) -> str:
        return str((self.hub.data.get("cloud") or {}).get("account_id") or "")

    def goal_owner(self, account: str = "") -> str:
        """Local ownership is fixed even before the first sync or while sync is off."""
        account = account or self._account()
        return _digest(self.hub.cloud.base_url, account, self.hub.device_id) if account else ""

    def _identity(self) -> str:
        if (
            self._unsupported
            or self.sync._stopped
            or self.hub.account_transition.locked()
            or not self.sync.active
            or not self._account()
        ):
            return ""
        return self.goal_owner()

    def _current(self) -> bool:
        return bool(self._scope and self._identity() == self._scope)

    def reset(self, *, wipe: bool = False) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = None
        self._cache.clear()
        if wipe and self._scope:
            self.data["accounts"].pop(self._scope, None)
            self._save()
        self._scope = ""
        self.svc.bus.publish({"kind": "shared_views"})

    @property
    def local(self) -> Row:
        record: Row = self.data["accounts"].setdefault(self._scope, {})
        return record

    def capture(self) -> tuple[str, int, int] | None:
        if (
            self._current()
            and self._cache.get("feed", {}).get("enabled")
            and self.local.get("feed")
        ):
            return self._scope, self.hub.account_epoch, self.local["feed_epoch"]
        return None

    def finished(
        self, capture: tuple[str, int, int] | None, row: Row, thread: Thread | None = None
    ) -> None:
        if not capture or capture != self.capture() or not row.get("id"):
            return
        if thread is not None:
            if (
                not self.sync._eligible(thread)
                or row.get("type") != "assistant"
                or row.get("source") != "background"
                or row.get("via_device")
                or not row.get("final")
            ):
                return
        elif any(k in row for k in ("basis", "source_revisions", "anchor_revision")):
            return
        text = str(row.get("text" if thread else "body") or "").strip()
        if not text:
            return
        # Background labels contain reminder prompts, calendar titles, and mail
        # subjects. Share only the final answer, never the label or prompt.
        title = "" if thread else str(row.get("title") or "")
        raw = text.encode()
        item: Row = {
            "id": row["id"],
            "kind": "background" if thread else "post",
            "title": title.encode()[:512].decode("utf-8", "ignore"),
            "text": raw[:TEXT_BYTES].decode("utf-8", "ignore"),
            "truncated": len(raw) > TEXT_BYTES,
            "quiet": bool(row.get("quiet")),
            "created_at": int(datetime.fromisoformat(row["ts"]).timestamp()),
        }
        if thread and thread.id in self.sync.state["titles"]:
            item["cid"] = self.sync.cid_of(thread.id) or ""
        self.local.setdefault("sent", {})[row["id"]] = thread.id if thread else ""
        self._queue(self.local, self.hub.device_id, [item])

    def _queue(self, local: Row, device: str, rows: list[Row]) -> None:
        if not rows:
            return
        pending = local.setdefault("pending", {})
        for row in rows:
            pending[_digest(device, row["id"])] = dict(row, device=device)
        # Bound offline text to the same window as the relay. A long outage
        # must not evict a pending deletion or let it wait behind bulk uploads.
        if len(pending) > FEED_LIMIT:
            texts = [k for k, r in pending.items() if not r.get("deleted")]
            for key in texts[:-FEED_LIMIT]:
                local["sent"].pop(pending.pop(key)["id"], None)
        try:
            self._save()
        except OSError:
            logger.warning("Could not persist the pending Feed change. Will retry in this session.")
        self.soon()

    def remove_local(self, item_id: str) -> None:
        # An offline restart has no hydrated view yet. Deletions still belong
        # to the signed-in owner and must supersede any pending publication.
        local = self.data["accounts"].get(self._identity(), {})
        if item_id in local.get("sent", {}):
            self._queue(local, self.hub.device_id, [{"id": item_id, "deleted": True}])

    def thread_deleted(self, thread_id: str) -> None:
        local = self.data["accounts"].get(self._identity(), {})
        rows = [
            {"id": key, "deleted": True}
            for key, owner in local.get("sent", {}).items()
            if owner == thread_id
        ]
        self._queue(local, self.hub.device_id, rows)

    def _deleted(self, device: str, key: str) -> bool:
        return bool(self.local.get("pending", {}).get(_digest(device, key), {}).get("deleted"))

    def _visible(self, channel: str) -> list[Row]:
        if not self._current() or (channel == "feed" and not self.local.get("feed")):
            return []
        field = "entries" if channel == "feed" else "goals"
        return [
            row
            for row in self._cache.get(channel, {}).get(field, [])
            if row["device"] != self.hub.device_id
            and not row.get("deleted")
            and (channel != "feed" or not self._deleted(row["device"], row["id"]))
        ]

    def view(self) -> Row:
        active = self._current() and bool(self._cache)
        return {
            "account_id": self._account() if active else "",
            "revision": self._revision() if active else "",
            "feed": active and bool(self.local.get("feed")),
            "sharing": active and bool(self.local.get("sharing")),
            "entries": self._visible("feed"),
            "goals": self._visible("goals"),
        }

    def _revision(self) -> str:
        return _digest(
            self._scope,
            self.hub.account_epoch,
            self.local.get("feed_epoch"),
            self.local.get("goals_epoch"),
        )

    def _check(self, revision: str) -> None:
        if not (self._current() and self._cache and revision and revision == self._revision()):
            raise CloudError(409, "view_changed", "Refresh the current account before continuing")

    def remove(self, revision: str, owner: str, item_id: str) -> None:
        self._check(revision)
        if not any(r["device"] == owner and r["id"] == item_id for r in self._visible("feed")):
            raise CloudError(409, "view_changed", "This entry is no longer available")
        self._queue(self.local, owner, [{"id": item_id, "deleted": True}])
        self.svc.bus.publish({"kind": "shared_views"})

    def soon(self) -> None:
        if self.sync._stopped or not self.sync.enabled or not self._account():
            return
        if self._task and not self._task.done():
            self._again = True
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._task = loop.create_task(self._run(), name="shared-views")
        self.sync._keep(self._task)

    async def _run(self) -> None:
        while True:
            self._again = False
            try:
                await self.refresh()
            except CloudError as exc:
                if exc.status == 404 or exc.code in ("sync_off", "sync_reset"):
                    had_view = bool(self._cache)
                    self._cache.clear()
                    if exc.status == 404:
                        self._scope = ""
                    if had_view:
                        self.svc.bus.publish({"kind": "shared_views"})
                logger.debug("Shared views: {}", exc.code)
            except Exception as exc:  # noqa: BLE001
                # A failure in an optional channel cannot take down conversation sync.
                logger.warning("Cannot refresh shared views ({})", type(exc).__name__)
            if not self._again:
                return

    async def _call(self, method: str, channel: str, body: Row | None = None) -> Row:
        epoch = self.hub.account_epoch
        scope = self._scope
        if not self._current():
            raise CloudError(409, "view_changed", "Refresh the current account")
        if body is not None:
            body = dict(body, device=self.hub.device_id)
        response = await self.hub.cloud._request(
            method, "/v1/sync/" + channel, body, token=self.hub._key()
        )
        if (
            not self._current()
            or self.hub.account_epoch != epoch
            or self._scope != scope
            or (
                (method == "GET" or (method == "PUT" and channel == "feed"))
                and response.get("account_id") != self._account()
            )
        ):
            raise CloudError(409, "view_changed", "Refresh the current account")
        return response

    async def _read(self, channel: str, snapshot: Row | None = None) -> None:
        old = self._cache.get(channel)
        if snapshot is None:
            query = f"?since={old['cursor']}" if old else ""
            snapshot = await self._call("GET", channel + query)
        if snapshot.get("unchanged") and old:
            if all(old[k] == snapshot.get(k) for k in ("epoch", "cursor", "enabled")):
                return
            snapshot = await self._call("GET", channel)
        field = "entries" if channel == "feed" else "goals"
        if (
            not isinstance(snapshot.get(field), list)
            or type(snapshot.get("epoch")) is not int
            or type(snapshot.get("cursor")) is not int
            or type(snapshot.get("enabled")) is not bool
        ):
            raise CloudError(502, "bad_response", "The shared view was incomplete")
        local = self.local
        marker = channel + "_epoch"
        reset = local.get(marker) != snapshot["epoch"] or not snapshot["enabled"]
        if reset:
            local[marker] = snapshot["epoch"]
            if channel == "feed":
                local.update(pending={}, sent={}, feed=snapshot["enabled"])
                local.pop("stop_feed", None)
            else:
                local["sharing"] = False
                local.pop("withdraw", None)
        if channel == "feed" and not reset:
            # Only an explicit tombstone hides the local original. Falling off
            # the 500-entry relay window is not a deletion.
            mine = {r["id"]: r for r in snapshot["entries"] if r["device"] == self.hub.device_id}
            sent = local["sent"]
            pending = local["pending"]
            removed = {k: sent[k] for k, r in mine.items() if r.get("deleted") and k in sent}
            if removed:
                self.svc.remove_shared_feed(removed)
                for key in removed:
                    pending.pop(_digest(self.hub.device_id, key), None)
            queued = {r["id"] for r in pending.values() if r["device"] == self.hub.device_id}
            local["sent"] = {
                k: v for k, v in sent.items() if k not in removed and (k in mine or k in queued)
            }
        self._cache[channel] = snapshot
        if snapshot != old:
            self._save()
            self.svc.bus.publish({"kind": "shared_views"})

    def _feed_batch(self, pending: Row) -> Row:
        batch: Row = {}
        for key, row in sorted(pending.items(), key=lambda x: not x[1].get("deleted")):
            thread_id = self.local["sent"].get(row["id"])
            if thread_id and not row.get("deleted"):
                thread = self.svc.threads.get(thread_id)
                if not thread or not self.sync._eligible(thread):
                    # The person removed the chat or turned side chats off
                    # before it could be delivered.
                    pending.pop(key)
                    continue
                if not row.get("cid"):
                    # A provisional main id can be redirected to another
                    # device's existing main. Wait for the title receipt.
                    if thread_id not in self.sync.state["titles"]:
                        continue
                    cid = self.sync.cid_of(thread_id)
                    if not cid and not (thread_id == MAIN_THREAD and row["quiet"]):
                        continue
                    row["cid"] = cid or ""
            batch[key] = row
            if len(batch) == 100:
                break
        return batch

    async def _flush_feed(self) -> None:
        if self.local.get("stop_feed"):
            await self._set_feed(False)
            return
        pending = self.local.get("pending", {})
        capture = self.capture()
        if not capture or not pending:
            return
        waited = False
        while pending:
            size = len(pending)
            batch = self._feed_batch(pending)
            if len(pending) != size:
                self._save()
            if not batch:
                if not pending or waited:
                    break
                waited = True
                await self.sync.push()
                if capture != self.capture():
                    return
                continue
            await self._call(
                "POST", "feed", {"epoch": self.local["feed_epoch"], "entries": list(batch.values())}
            )
            # A lost follow-up GET cannot resurrect an acknowledged deletion
            # from the old snapshot. Keep the old cursor until a real pull.
            gone = {(r["device"], r["id"]) for r in batch.values() if r.get("deleted")}
            if gone:
                snapshot = self._cache["feed"]
                snapshot["entries"] = [
                    r for r in snapshot["entries"] if (r["device"], r["id"]) not in gone
                ]
            for key, item in batch.items():
                if pending.get(key) is item:
                    del pending[key]
            self._save()
        await self._read("feed")

    async def _publish_plans(self, sharing: bool, *, configure: bool = False) -> None:
        snapshot = self._cache.get("goals")
        if not snapshot or not snapshot["enabled"]:
            raise CloudError(409, "sync_off", "Conversation sync is off")
        goals = self.svc.app.goals.shared_goals(self._scope) if sharing else []
        plans = [plan for goal in goals if (plan := plan_view(goal)) is not None]
        if configure:
            # Persist the safe outcome *before* a request can be lost. If a PUT
            # took effect but we never got its reply, only retry a withdrawal.
            self.local.update(sharing=False, withdraw=True)
            self._save()
        await self._call(
            "PUT",
            "goals",
            {"epoch": snapshot["epoch"], "cursor": snapshot["cursor"], "goals": plans},
        )
        if configure or not sharing:
            self.local["sharing"] = sharing
            self.local.pop("withdraw", None)
            self._save()
        if configure:
            # A further GET is not part of the write's acknowledgement.
            self.soon()
        else:
            await self._read("goals")

    async def _reconcile_goals(self) -> None:
        snapshot = self._cache["goals"]
        if not snapshot["enabled"]:
            return
        if self.local.get("withdraw"):
            await self._publish_plans(False)
            return
        if not self.local.get("sharing"):
            return
        goals = self.svc.app.goals.shared_goals(self._scope)
        owned = {r["id"]: r for r in snapshot["goals"] if r["device"] == self.hub.device_id}
        changed = False
        for goal in goals:
            plan = plan_view(goal)
            if plan is None:
                continue
            row = owned.pop(goal.id, None)
            if not row or any(row.get(k) != value for k, value in plan.items()):
                changed = True
                continue
            decision = row.get("decision")
            if plan["proposal"] and decision in ("accept", "reject"):
                if self.svc.app.goals.review_shared_proposal(goal, accept=decision == "accept"):
                    self.svc.bus.publish({"kind": "goals"})
                changed = True
        if changed or owned:  # Removed or no longer shareable.
            await self._publish_plans(True)

    async def refresh(self) -> None:
        async with self._lock:
            scope = self._identity()
            if not scope:
                return
            if scope != self._scope:
                self._cache.clear()
                self._scope = scope
            # Separate channel failures, especially an offline Feed deletion,
            # must not keep the owner from collecting a queued decision.
            try:
                await self._read("goals")
                await self._reconcile_goals()
            finally:
                if self._current() and self._scope == scope:
                    await self._read("feed")
                    await self._flush_feed()

    async def configure(self, revision: str, channel: str, enabled: bool) -> None:
        async with self._lock:
            self._check(revision)
            try:
                if channel == "feed":
                    if not enabled:
                        # Stop collecting immediately. On reconnect, only withdraw
                        # the generation that was visible when the user tapped off.
                        self.local.update(stop_feed=True, feed=False, pending={})
                        self._save()
                    await self._set_feed(enabled)
                else:
                    if not enabled:
                        self.local.update(sharing=False, withdraw=True)
                        self._save()
                    await self._read("goals")
                    self._check(revision)
                    await self._publish_plans(enabled, configure=True)
            finally:
                self.svc.bus.publish({"kind": "shared_views"})

    async def _set_feed(self, enabled: bool) -> None:
        if "feed" not in self._cache:
            raise CloudError(409, "view_changed", "Refresh the Feed before changing sharing")
        body = {"enabled": enabled, "epoch": self._cache["feed"]["epoch"]}
        await self._read("feed", await self._call("PUT", "feed", body))
        if self.local.pop("stop_feed", None):
            self.local["feed"] = enabled
            self._save()

    async def decide(self, revision: str, body: Row) -> None:
        async with self._lock:
            self._check(revision)
            if not any(
                r["device"] == body["owner"]
                and r["id"] == body["id"]
                and r["seq"] == body["seq"]
                and not r["decision"]
                and (r.get("proposal") or {}).get("id") == body["proposal_id"]
                for r in self._visible("goals")
            ):
                raise CloudError(409, "proposal_changed", "This proposal is no longer pending")
            try:
                await self._call(
                    "POST", "goals/decision", dict(body, epoch=self.local["goals_epoch"])
                )
            finally:
                self.soon()
