"""Tests for multi-device living document sync in the Python runtime."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from nanomuse.cloud import CloudError
from nanomuse.hub.docs_sync import DocsSyncEngine
from nanomuse.persona_docs import PersonaDocStore, doc_sha256


class _FakeCloud:
    def __init__(self) -> None:
        self.api_key = "nm_test"
        self.docs: dict[str, dict[str, Any]] = {}
        self.rev = 0
        self.not_found = False
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    async def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        token: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        self.calls.append((method, path, body))
        if self.not_found:
            raise CloudError(404, "not_found", "Not Found")
        if method == "GET" and path.startswith("/v1/me/docs"):
            return {"rev": self.rev, "docs": list(self.docs.values())}
        if method == "PUT" and path.startswith("/v1/me/docs/"):
            name = path.rsplit("/", 1)[-1]
            assert body is not None
            base_rev = body.get("base_rev")
            existing = self.docs.get(name)
            if base_rev is not None and existing is not None and existing["rev"] != base_rev:
                raise CloudError(
                    409,
                    "doc_conflict",
                    "stale base_rev",
                    extra={"current": existing},
                )
            content = str(body["content"])
            self.rev += 1
            entry = {
                "name": name,
                "rev": self.rev,
                "content": content,
                "sha256": doc_sha256(content),
                "updated_at": 1_700_000_000.0 + self.rev,
                "device": str(body.get("device") or ""),
                "changed": True,
            }
            self.docs[name] = entry
            return entry
        raise AssertionError(f"unexpected request {method} {path}")


@pytest.mark.asyncio
async def test_docs_sync_pulls_pushes_and_merges_memory_conflict(tmp_path: Path) -> None:
    cloud = _FakeCloud()
    cloud.rev = 1
    cloud.docs["soul"] = {
        "name": "soul",
        "rev": 1,
        "content": "Concise and warm.\n",
        "sha256": doc_sha256("Concise and warm.\n"),
        "updated_at": 1_700_000_001.0,
        "device": "phone-1",
    }

    store = PersonaDocStore(tmp_path)
    store.write("user", "- Address as Lin\n", notify=False)
    engine = DocsSyncEngine(cloud, store, device_id="pc-1")

    assert await engine.sync_all() is True
    assert store.read("soul").strip() == "Concise and warm."
    assert "user" in cloud.docs
    assert "Address as Lin" in cloud.docs["user"]["content"]

    # Simulate remote MEMORY update while local writes a different bullet.
    cloud.rev = 5
    cloud.docs["memory"] = {
        "name": "memory",
        "rev": 5,
        "content": "# Memory\n- Prefers dark theme\n",
        "sha256": doc_sha256("# Memory\n- Prefers dark theme\n"),
        "updated_at": 1_700_000_005.0,
        "device": "phone-1",
    }
    engine.revs["memory"] = 2
    store.write("memory", "# Memory\n- Uses macOS\n", notify=False)
    assert await engine.push("memory") is True
    merged = store.read("memory")
    assert "Prefers dark theme" in merged
    assert "Uses macOS" in merged
    assert cloud.docs["memory"]["rev"] == 6


@pytest.mark.asyncio
async def test_docs_sync_stops_quietly_on_404_and_resets_on_forget(tmp_path: Path) -> None:
    cloud = _FakeCloud()
    cloud.not_found = True
    store = PersonaDocStore(tmp_path)
    store.write("soul", "Stay brief.\n", notify=False)
    engine = DocsSyncEngine(cloud, store, device_id="pc-1")

    assert await engine.sync_all() is False
    assert engine.unsupported is True
    assert len(cloud.calls) == 1
    assert await engine.push("soul") is False
    assert len(cloud.calls) == 1

    engine.forget()
    assert engine.unsupported is False
    assert engine.since_rev == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("user", ["- Address as Lin\n", "- Address as Lin"])
async def test_pull_does_not_overwrite_an_unsent_edit_with_a_known_revision(
    tmp_path: Path,
    user: str,
) -> None:
    cloud = _FakeCloud()
    cloud.rev = 2
    soul = "Concise and warm.\n"
    cloud.docs["soul"] = {
        "name": "soul",
        "rev": 1,
        "content": soul,
        "sha256": doc_sha256(soul),
        "updated_at": 1_700_000_001.0,
        "device": "phone-1",
    }
    cloud.docs["user"] = {
        "name": "user",
        "rev": 2,
        "content": user,
        "sha256": doc_sha256(user),
        "updated_at": 1_700_000_002.0,
        "device": "phone-1",
    }
    store = PersonaDocStore(tmp_path)
    engine = DocsSyncEngine(cloud, store, device_id="pc-1")
    assert await engine.sync_all() is True

    # The edit is written locally while its debounced push has not run yet.
    store.write("user", store.read("user") + "- Uses metric units\n", notify=False)
    # Another device saves a different document. The docs frame makes this
    # device pull from rev 0, which includes the unchanged USER.md revision.
    cloud.rev = 3
    changed_soul = "Concise, warm, no exclamation marks.\n"
    cloud.docs["soul"] = {
        "name": "soul",
        "rev": 3,
        "content": changed_soul,
        "sha256": doc_sha256(changed_soul),
        "updated_at": 1_700_000_003.0,
        "device": "phone-1",
    }
    assert await engine.sync_all() is True

    assert "metric" in store.read("user")
    assert "metric" in cloud.docs["user"]["content"]
    assert store.read("soul") == changed_soul


@pytest.mark.asyncio
async def test_doc_upload_does_not_hide_a_delayed_frame_for_another_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cloud = _FakeCloud()
    store = PersonaDocStore(tmp_path)
    engine = DocsSyncEngine(cloud, store, device_id="desk")
    # Another client changed SOUL. Its frame arrives after our newer USER write.
    await cloud._request(
        "PUT", "/v1/me/docs/soul", {"content": "Short replies.", "device": "phone"}
    )
    store.write("user", "Use metric units.", notify=False)
    assert await engine.push("user")
    assert engine.revs["user"] == 2
    notices: list[bool] = []
    monkeypatch.setattr(engine, "pull_soon", lambda: notices.append(True))
    engine.on_frame({"device": "phone", "rev": 1})
    assert notices == [True]
    assert await engine.pull()
    assert store.read("soul").strip() == "Short replies."
    engine.on_frame({"device": "phone", "rev": 1})
    assert notices == [True]
