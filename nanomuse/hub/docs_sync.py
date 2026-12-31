"""Multi-device sync for living Markdown documents (``SOUL.md``, ``USER.md``, ``MEMORY.md``,
``IDENTITY.md``, ``AGENTS.md``) via nanoMuse Cloud ``/v1/me/docs`` and Hub ``docs`` frames."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any

from nanomuse.cloud import CloudClient, CloudError
from nanomuse.logger import logger
from nanomuse.persona_docs import (
    DOC_NAMES,
    PersonaDocStore,
    doc_sha256,
    merge_memory_markdown,
    stored_doc_text,
)

if TYPE_CHECKING:
    from nanomuse.hub.service import HubService

PUSH_DELAY_S = 1.2


class DocsSyncEngine:
    """Pull/push engine bridging :class:`PersonaDocStore` and ``/v1/me/docs``."""

    def __init__(
        self,
        cloud: CloudClient,
        store: PersonaDocStore,
        *,
        device_id: str,
        signed_in: Any = None,
    ) -> None:
        self.cloud = cloud
        self.store = store
        self.device_id = device_id
        self._signed_in = signed_in
        self.since_rev: int = 0
        self.revs: dict[str, int] = {}
        self.hashes: dict[str, str] = {}
        self._too_large_hashes: dict[str, str] = {}
        self.unsupported: bool = False
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._debounce: dict[str, asyncio.Task[None]] = {}

    def _is_signed_in(self) -> bool:
        if callable(self._signed_in):
            return bool(self._signed_in())
        return bool(self.cloud.api_key)

    def forget(self) -> None:
        for task in list(self._debounce.values()):
            task.cancel()
        self._debounce.clear()
        self.since_rev = 0
        self.revs.clear()
        self.hashes.clear()
        self._too_large_hashes.clear()
        self.unsupported = False

    async def stop(self) -> None:
        tasks = [*self._debounce.values(), *self._tasks]
        self._debounce.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def on_frame(self, frame: dict[str, Any]) -> None:
        device = str(frame.get("device") or "")
        if device and device == self.device_id:
            return
        rev = int(frame.get("rev") or 0)
        if rev > 0 and rev <= self.since_rev:
            return
        self.pull_soon()

    def pull_soon(self) -> None:
        if self.unsupported or not self._is_signed_in():
            return
        try:
            task: asyncio.Task[Any] = asyncio.create_task(self.sync_all(), name="docs-sync-pull")
        except RuntimeError:
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def schedule_push(self, name: str) -> None:
        if self.unsupported or not self._is_signed_in() or name not in DOC_NAMES:
            return
        prev = self._debounce.pop(name, None)
        if prev is not None:
            prev.cancel()

        async def _later() -> None:
            await asyncio.sleep(PUSH_DELAY_S)
            await self.push(name)

        try:
            task = asyncio.create_task(_later(), name=f"docs-sync-push-{name}")
        except RuntimeError:
            return
        self._debounce[name] = task
        task.add_done_callback(
            lambda t: self._debounce.pop(name, None) if self._debounce.get(name) is t else None
        )

    async def sync_all(self) -> bool:
        """Pull remote docs and push any local non-empty docs missing or newer on the relay."""
        if self.unsupported or not self._is_signed_in():
            return False
        async with self._lock:
            ok = await self._pull_locked(force=True)
            if not ok:
                return False
            for name in DOC_NAMES:
                doc = self.store.get(name)
                if not doc.content.strip():
                    continue
                if self.hashes.get(name) == doc.sha256 and self.revs.get(name, 0) > 0:
                    continue
                await self._push_locked(name)
            return True

    async def pull(self, *, force: bool = False) -> bool:
        if self.unsupported or not self._is_signed_in():
            return False
        async with self._lock:
            return await self._pull_locked(force=force)

    async def push(self, name: str) -> bool:
        if self.unsupported or not self._is_signed_in() or name not in DOC_NAMES:
            return False
        async with self._lock:
            return await self._push_locked(name)

    async def _pull_locked(self, *, force: bool) -> bool:
        since = 0 if force else self.since_rev
        try:
            data = await self.cloud._request("GET", f"/v1/me/docs?since_rev={since}&meta=false")
        except CloudError as exc:
            if exc.status in (404, 405):
                self.unsupported = True
                logger.debug("docs sync: relay does not expose /v1/me/docs yet")
                return False
            logger.warning("docs sync pull failed: {}", exc)
            return False
        rev = int(data.get("rev") or 0)
        if rev > self.since_rev:
            self.since_rev = rev
        for item in data.get("docs") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            if name not in DOC_NAMES or not isinstance(item.get("content"), str):
                continue
            remote_text = str(item["content"])
            remote_rev = int(item.get("rev") or 0)
            remote_sha = str(item.get("sha256") or doc_sha256(remote_text))
            remote_ts = float(item.get("updated_at") or 0.0)
            # Our own write may be newer than this pull's cursor. Its echo must
            # not undo an edit still waiting for the debounce timer.
            known = self.revs.get(name, 0)
            if remote_rev < known:
                continue
            # A document from a phone can lack the final newline added on disk.
            # Compare with the saved baseline, not the current (possibly edited) file.
            baseline = self.hashes.get(name)
            if (
                remote_rev == known
                and baseline
                and (remote_sha == baseline or doc_sha256(stored_doc_text(remote_text)) == baseline)
            ):
                continue
            self.revs[name] = remote_rev
            local = self.store.get(name)
            if local.sha256 == remote_sha:
                self.hashes[name] = remote_sha
                continue
            if (
                name == "memory"
                and local.content.strip()
                and self.hashes.get("memory") != local.sha256
            ):
                merged = merge_memory_markdown(local.content, remote_text)
                with contextlib.suppress(ValueError):
                    self.store.write("memory", merged, mode="replace", notify=False)
                self.hashes["memory"] = remote_sha
                continue
            if local.content.strip() and local.updated_at > remote_ts and name not in self.hashes:
                # First sync with a newer local file: let sync_all push it against remote_rev.
                continue
            with contextlib.suppress(ValueError):
                written = self.store.write(name, remote_text, mode="replace", notify=False)
                self.hashes[name] = written.sha256
        return True

    async def _push_locked(self, name: str) -> bool:
        local = self.store.get(name)
        if not local.content.strip():
            return False
        if self.hashes.get(name) == local.sha256 and self.revs.get(name, 0) > 0:
            return True
        if self._too_large_hashes.get(name) == local.sha256:
            return False
        payload: dict[str, Any] = {"content": local.content, "device": self.device_id}
        if name in self.revs:
            payload["base_rev"] = self.revs[name]
        try:
            saved = await self.cloud._request("PUT", f"/v1/me/docs/{name}", payload)
        except CloudError as exc:
            if exc.status in (404, 405):
                self.unsupported = True
                return False
            if exc.status == 400 and exc.code == "no_secrets_in_docs":
                logger.warning("docs sync skipped {}: contains secret-like token", name)
                return False
            if exc.status == 413 or exc.code == "too_large":
                self._too_large_hashes[name] = local.sha256
                logger.warning("docs sync skipped {}: exceeds relay size limit until edited", name)
                return False
            if exc.status == 409 and exc.code == "doc_conflict":
                return await self._resolve_conflict(name, local, exc.extra.get("current"))
            logger.warning("docs sync push {} failed: {}", name, exc)
            return False
        self._too_large_hashes.pop(name, None)
        self._record_saved(name, saved, local.sha256)
        return True

    async def _resolve_conflict(self, name: str, local: Any, current: Any) -> bool:
        if not isinstance(current, dict):
            return False
        remote_rev = int(current.get("rev") or 0)
        remote_text = str(current.get("content") or "")
        remote_ts = float(current.get("updated_at") or 0.0)
        self.revs[name] = remote_rev
        if name == "memory":
            merged = merge_memory_markdown(local.content, remote_text)
            written = self.store.write("memory", merged, mode="replace", notify=False)
            saved = await self.cloud._request(
                "PUT",
                "/v1/me/docs/memory",
                {"content": written.content, "device": self.device_id, "base_rev": remote_rev},
            )
            self._record_saved("memory", saved, written.sha256)
            return True
        if remote_ts >= local.updated_at:
            with contextlib.suppress(ValueError):
                written = self.store.write(name, remote_text, mode="replace", notify=False)
                self.hashes[name] = written.sha256
            return True
        saved = await self.cloud._request(
            "PUT",
            f"/v1/me/docs/{name}",
            {"content": local.content, "device": self.device_id, "base_rev": remote_rev},
        )
        self._record_saved(name, saved, local.sha256)
        return True

    def _record_saved(self, name: str, saved: dict[str, Any], fallback_sha: str) -> None:
        rev = int(saved.get("rev") or 0)
        self.revs[name] = rev
        self.hashes[name] = str(saved.get("sha256") or fallback_sha)
        # Only a collection read advances since_rev. A later local write says
        # nothing about changes that were made to other documents in the meantime.


class DocsSync(DocsSyncEngine):
    """HubService-bound wrapper that stays in lockstep with sign-in and ``app.docs``."""

    def __init__(self, hub: HubService) -> None:
        self.hub = hub
        store = getattr(hub.svc.app, "docs", None) or PersonaDocStore(hub.settings.data_dir)
        super().__init__(
            hub.cloud,
            store,
            device_id=hub.device_id,
            signed_in=lambda: hub.signed_in,
        )
        store.on_change(self.schedule_push)

    async def sync_all(self) -> bool:
        self.device_id = self.hub.device_id
        self.cloud.api_key = self.hub._key()
        return await super().sync_all()

    async def pull(self, *, force: bool = False) -> bool:
        self.device_id = self.hub.device_id
        self.cloud.api_key = self.hub._key()
        return await super().pull(force=force)

    async def push(self, name: str) -> bool:
        self.device_id = self.hub.device_id
        self.cloud.api_key = self.hub._key()
        return await super().push(name)
