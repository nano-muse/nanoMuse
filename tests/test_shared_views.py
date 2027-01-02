"""In-process two-device tests, using the actual relay and runtime HTTP routes."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from cloud.nanomuse_cloud.api import create_app as relay_app
from cloud.nanomuse_cloud.config import Settings as RelaySettings
from cloud.nanomuse_cloud.db import Database
from cloud.nanomuse_cloud.identifiers import Identifier
from cloud.nanomuse_cloud.senders import LogSender
from cloud.nanomuse_cloud.service import Cloud
from nanomuse.cloud import CLOUD_KEY, CloudError
from nanomuse.config import Settings
from nanomuse.goals.store import GoalStore
from nanomuse.llm import MockLLM
from nanomuse.schema import MAIN_THREAD, now_iso
from nanomuse.server import create_app
from nanomuse.server.service import MuseService
from nanomuse.sync.views import SharedViews


@pytest.fixture
async def pair(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[MuseService, MuseService, Cloud]]:
    config = RelaySettings(database=":memory:", secret="fixture", public_base="https://relay.test")
    relay = Cloud(config, Database(":memory:"), LogSender())
    app = relay_app(config, relay)
    clients = []
    # Deliver messages on demand, including while the other endpoint is suspended.
    monkeypatch.setattr(SharedViews, "soon", lambda self: None)
    try:
        for name in ("home", "phone"):
            profile = settings.model_copy(deep=True)
            profile.hub.device_id = name
            profile.hub.enabled = False
            profile.data_dir = settings.data_dir / name
            profile.cloud.base_url = config.public_base
            profile.ensure_dirs()
            svc = MuseService(profile, llm=MockLLM([]))
            clients.append(svc)
            key, caller, _ = relay.sign_in(
                Identifier("phone", "fixture"),
                name,
                "code",
                hub_device_id=name,
                hub_device_kind="computer" if name == "home" else "phone",
            )
            svc.app.vault.set(CLOUD_KEY, key)
            svc.hub.data["cloud"] = {"account_id": caller.account_id}
            await svc.hub.cloud.close()
            svc.hub.cloud._client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app))
            await svc.sync.views.refresh()
        yield clients[0], clients[1], relay
    finally:
        for svc in clients:
            await svc.sync.stop()
            await svc.hub.cloud.close()
            await svc.stop()
            await svc.app.close()
        relay.db.close()


def _web(svc: MuseService) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(svc.settings, svc)),
        base_url="http://web.test",
        headers={"Authorization": "Bearer " + svc.token},
    )


async def test_text_only_no_backfill_or_secondary_delivery_and_offline_delete(pair) -> None:
    home, phone, relay = pair
    source, reader = home.sync.views, phone.sync.views
    post = {"id": "before", "title": "Title", "body": "Reading", "ts": now_iso()}
    source.finished(source.capture(), post)
    async with _web(phone) as web:
        r = await web.put(
            "/api/sync/views",
            json={"channel": "feed", "enabled": True, "revision": reader.view()["revision"]},
        )
        assert r.status_code == 200 and r.json()["feed"]
        await source.refresh()
        source.finished(source.capture(), dict(post, id="prepared", source_revisions=["local"]))
        source.finished(source.capture(), dict(post, id="new", prompt="local"))
        thread = home.threads[MAIN_THREAD]
        home.ui.begin_run(thread.id, background="Routine: private task instructions")
        home._finish_run(thread, "Check-in", "Quiet result", True, source.capture())
        home.ui.end_run(thread.id)
        await source.refresh()
        await reader.refresh()
        assert not source.view()["entries"]
        view = (await web.get("/api/sync/views")).json()
        assert {e["text"] for e in view["entries"]} == {"Reading", "Quiet result"}
        (quiet,) = [e for e in view["entries"] if e["quiet"]]
        assert quiet["device"] == "home" and "prompt" not in str(view)
        assert not quiet["title"] and "private task instructions" not in str(view)
        assert not phone.feed() and not phone.feed_posts()["posts"]
        assert not phone.app.goals.list() and not phone.threads[MAIN_THREAD].agent.messages
        relay.controls.set("sync", False)
        deleted = await web.post(
            "/api/sync/views/delete",
            json={"revision": view["revision"], "owner": "home", "id": quiet["id"]},
        )
        assert len(deleted.json()["entries"]) == 1
        with pytest.raises(CloudError, match="paused"):
            await reader.refresh()
        phone.sync.views = SharedViews(phone.sync)
        relay.controls.set("sync", True)
        await phone.sync.views.refresh()
        await source.refresh()
        assert not any(item["id"] == quiet["id"] for item in home.feed())
        assert not any(item["quiet"] for item in phone.sync.views.view()["entries"])
        await home.sync.set_enabled(False)
        assert not any(item["id"] == quiet["id"] for item in home.feed())


async def test_background_follows_the_canonical_chat_but_not_opted_out_sides(
    pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, phone, _ = pair
    source, reader = home.sync.views, phone.sync.views
    await source.configure(source.view()["revision"], "feed", True)
    # A new installation still has a provisional main id. Force the race
    # between its first background result and the main another device owns.
    for device in (home, phone):
        monkeypatch.setattr(device.sync, "pull_soon", lambda: None)
        monkeypatch.setattr(device.sync, "push_soon", lambda **kw: None)
    await phone.sync.push()
    cid = phone.sync.cid_of(MAIN_THREAD)
    assert cid and not home.sync.cid_of(MAIN_THREAD)
    home.sync.set_side_chats(False)
    side = home.create_thread("Private")
    for thread in (side, home.threads[MAIN_THREAD]):
        home.ui.begin_run(thread.id, background="Check-in")
        home._finish_run(thread, "Check-in", thread.id, True, source.capture())
        home.ui.end_run(thread.id)
    await source.refresh()
    await reader.refresh()
    (row,) = reader.view()["entries"]
    assert row["text"] == MAIN_THREAD and row["cid"] == cid
    await phone.sync.client.delete_conversation(cid)
    await reader.refresh()
    await source.refresh()
    assert not reader.view()["entries"]
    assert all(item["id"] != row["id"] for item in home.feed())


async def test_source_deletion_after_offline_restart_survives_later_feed_reset(pair) -> None:
    home, phone, _ = pair
    source, reader = home.sync.views, phone.sync.views
    await source.configure(source.view()["revision"], "feed", True)
    post = {"id": "plain", "title": "Title", "body": "Post", "ts": now_iso()}
    home._save_feed({"posts": [post]})
    source.finished(source.capture(), post)
    await source.refresh()
    await reader.refresh()
    assert reader.view()["entries"]
    home.sync.views = SharedViews(home.sync)
    assert home.delete_feed_post("plain")
    home.sync.views = SharedViews(home.sync)
    await home.sync.views.refresh()
    await reader.refresh()
    assert not reader.view()["entries"]
    post["id"] = "another"
    home._save_feed({"posts": [post]})
    source = home.sync.views
    source.finished(source.capture(), post)
    await source.refresh()
    await reader.refresh()
    reader.remove(reader.view()["revision"], "home", post["id"])
    await reader.refresh()
    await source.refresh()
    await source.configure(source.view()["revision"], "feed", False)
    assert not home.feed_posts()["posts"]


async def test_delete_stays_hidden_when_only_follow_up_get_fails(
    pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, phone, _ = pair
    source, reader = home.sync.views, phone.sync.views
    await source.configure(source.view()["revision"], "feed", True)
    for key in ("keep", "remove"):
        source.finished(source.capture(), {"id": key, "body": key, "ts": now_iso()})
    await source.refresh()
    await reader.refresh()
    request = phone.hub.cloud._request
    posted = False

    async def lose_refresh(method, path, *args, **kwargs):
        nonlocal posted
        if posted and method == "GET" and path.startswith("/v1/sync/feed"):
            raise CloudError(503, "offline", "Offline")
        response = await request(method, path, *args, **kwargs)
        if method == "POST" and path == "/v1/sync/feed":
            posted = True
        return response

    monkeypatch.setattr(phone.hub.cloud, "_request", lose_refresh)
    reader.remove(reader.view()["revision"], "home", "remove")
    with pytest.raises(CloudError):
        await reader.refresh()
    assert posted and [r["id"] for r in reader.view()["entries"]] == ["keep"]


async def test_remote_review_counts_retained_steps_and_keeps_other_goals_in_sync(pair) -> None:
    home, phone, _ = pair
    source, reader = home.sync.views, phone.sync.views
    store = home.app.goals
    long = store.create("Long", steps=[f"Step {i}" for i in range(100)])
    for i in range(1, 100):
        store.update_step(long.id, i, "done" if i < 99 else "skipped")
    store.propose(long.id, "Too many", ["A", "B"])
    other = store.create("Other")
    await source.configure(source.view()["revision"], "goals", True)
    await reader.refresh()
    remote = next(g for g in reader.view()["goals"] if g["id"] == long.id)
    assert len(remote["steps"]) == 100 and remote["proposal"] is None
    assert store.get(long.id).proposal["steps"] == ["A", "B"]

    # Exactly 100 still fits. The phone sees the new plan after accepting it.
    store.propose(long.id, "Fits", ["Last"])
    await source.refresh()
    await reader.refresh()
    view = reader.view()
    remote = next(g for g in view["goals"] if g["id"] == long.id)
    await reader.decide(
        view["revision"],
        {
            "owner": "home",
            "id": long.id,
            "seq": remote["seq"],
            "proposal_id": remote["proposal"]["id"],
            "decision": "accept",
        },
    )
    await source.refresh()
    await reader.refresh()
    remote = next(g for g in reader.view()["goals"] if g["id"] == long.id)
    assert len(remote["steps"]) == 100 and remote["steps"][-1]["title"] == "Last"
    assert not remote["decision"] and not remote["proposal"]

    # Editing past the limit locally withdraws only this goal, never a partial plan.
    store.add_step(long.id, "One more")
    store.update(other.id, title="Changed")
    await source.refresh()
    await reader.refresh()
    assert [g["title"] for g in reader.view()["goals"]] == ["Changed"]
    assert len(store.get(long.id).steps) == 101


@pytest.mark.parametrize("decision", ["accept", "reject"])
async def test_review_goes_to_owner_once_even_if_it_was_offline(pair, decision: str) -> None:
    home, phone, _ = pair
    source, reader = home.sync.views, phone.sync.views
    goal = home.app.goals.create("Plan", "Local details", ["One", "Two"])
    home.app.goals.update_step(goal.id, 1, "done")
    home.app.goals.propose(goal.id, "Rain", ["Umbrella"])
    await source.configure(source.view()["revision"], "goals", True)
    await reader.refresh()
    view = reader.view()
    (remote,) = view["goals"]
    assert not phone.app.goals.list() and "Local details" not in str(view)
    async with _web(phone) as web:
        reviewed = {
            "revision": view["revision"],
            "owner": "home",
            "id": goal.id,
            "seq": remote["seq"],
            "proposal_id": remote["proposal"]["id"],
            "decision": decision,
        }
        result = await web.post("/api/sync/views/decision", json=reviewed)
        assert result.json() == {"queued": True}
        await reader.refresh()
        assert reader.view()["goals"][0]["decision"] == decision
        assert home.app.goals.get(goal.id).proposal
        assert (await web.post("/api/sync/views/decision", json=reviewed)).status_code == 409
    await asyncio.gather(source.refresh(), source.refresh())
    updated = home.app.goals.get(goal.id)
    assert updated.proposal is None and updated.notes.count("Rain") == 1
    assert [step.title for step in updated.steps] == [
        "One",
        "Umbrella" if decision == "accept" else "Two",
    ]
    assert not any(t.busy for t in home.threads.values())
    await reader.refresh()
    assert reader.view()["goals"][0]["proposal"] is None
    await source.configure(source.view()["revision"], "goals", False)
    await reader.refresh()
    assert not reader.view()["goals"] and home.app.goals.get(goal.id)


@pytest.mark.parametrize("status", ["paused", "done", "cancelled"])
async def test_a_late_review_cannot_reactivate_an_inactive_goal(pair, status: str) -> None:
    home, phone, _ = pair
    source, reader = home.sync.views, phone.sync.views
    goal = home.app.goals.create("Review", steps=["Old"])
    home.app.goals.propose(goal.id, "Change", ["New"])
    await source.configure(source.view()["revision"], "goals", True)
    await reader.refresh()
    view = reader.view()
    (row,) = view["goals"]
    home.app.goals.set_status(goal.id, status)
    await reader.decide(
        view["revision"],
        {
            "owner": "home",
            "id": goal.id,
            "seq": row["seq"],
            "proposal_id": row["proposal"]["id"],
            "decision": "accept",
        },
    )
    await source.refresh()
    await reader.refresh()
    local = home.app.goals.get(goal.id)
    assert local.status == status and local.steps[0].title == "Old" and local.proposal
    (current,) = reader.view()["goals"]
    assert current["status"] == status and not current["proposal"] and not current["decision"]


@pytest.mark.parametrize("lost", ["before", "after"])
async def test_stopping_sharing_never_republishes_after_lost_request_or_receipt(
    pair, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    home, phone, _ = pair
    source, reader = home.sync.views, phone.sync.views
    home.app.goals.create("Plan")
    await source.configure(source.view()["revision"], "goals", True)
    await reader.refresh()
    assert reader.view()["goals"]
    request = home.hub.cloud._request

    async def intermittent(method, path, *args, **kwargs):
        if method == "PUT" and path == "/v1/sync/goals":
            if lost == "after":
                await request(method, path, *args, **kwargs)
            raise CloudError(503, "offline", "Offline")
        return await request(method, path, *args, **kwargs)

    monkeypatch.setattr(home.hub.cloud, "_request", intermittent)
    with pytest.raises(CloudError):
        await source.configure(source.view()["revision"], "goals", False)
    assert not source.view()["sharing"]
    home.app.goals.create("Do not share")
    monkeypatch.setattr(home.hub.cloud, "_request", request)
    home.sync.views = SharedViews(home.sync)
    await home.sync.views.refresh()
    await home.sync.views.refresh()
    await reader.refresh()
    assert not reader.view()["goals"] and not home.sync.views.view()["sharing"]


async def test_identical_replacement_is_not_approved_and_switch_discards_old_replies(pair) -> None:
    home, phone, relay = pair
    source, reader = home.sync.views, phone.sync.views
    goal = home.app.goals.create("Review")
    home.app.goals.propose(goal.id, "Same", ["Next"])
    await source.configure(source.view()["revision"], "goals", True)
    await reader.refresh()
    previous = reader.view()
    row = previous["goals"][0]
    await reader.decide(
        previous["revision"],
        {
            "owner": "home",
            "id": goal.id,
            "seq": row["seq"],
            "proposal_id": row["proposal"]["id"],
            "decision": "accept",
        },
    )
    home.app.goals.propose(goal.id, "Same", ["Next"])
    await source.refresh()
    await reader.refresh()
    assert home.app.goals.get(goal.id).proposal
    assert not reader.view()["goals"][0]["decision"]
    assert reader.view()["goals"][0]["proposal"]["id"] != row["proposal"]["id"]
    old = source.view()["revision"]
    await source.configure(old, "feed", True)
    capture = source.capture()
    source.finished(
        capture, {"id": "local", "title": "Private", "body": "Pending", "ts": now_iso()}
    )
    home.app.goals.create("Created just before switching, no refresh")
    key, caller, _ = relay.sign_in(
        Identifier("phone", "different"),
        "home",
        "code",
        hub_device_id="home",
        hub_device_kind="computer",
    )
    home.hub.account_epoch += 1
    home.hub.data["cloud"] = {"account_id": caller.account_id}
    home.app.vault.set(CLOUD_KEY, key)
    assert not source.view()["revision"]
    await source.refresh()
    await source.configure(source.view()["revision"], "goals", True)
    await source.configure(source.view()["revision"], "feed", True)
    source.finished(capture, {"id": "late", "body": "Late", "ts": now_iso()})
    with pytest.raises(CloudError):
        await source.configure(old, "goals", True)
    await source.refresh()
    with relay.db.tx() as db:
        for table in ("sync_goal_views", "sync_feed"):
            assert not db.execute(
                f"SELECT 1 FROM {table} WHERE account_id=?", (caller.account_id,)
            ).fetchone()


async def test_prior_account_owns_cli_goals_when_it_never_synced(pair) -> None:
    home, _, relay = pair
    home.sync.state["enabled"] = False
    cli = GoalStore(home.settings.goals_db)
    try:
        cli.create("Local CLI plan on account A")
    finally:
        cli.close()
    home.app.goals.create("Offline plan on account A")
    key, caller, _ = relay.sign_in(
        Identifier("phone", "different"),
        "home",
        "code",
        hub_device_id="home",
        hub_device_kind="computer",
    )
    await home.hub._signed_in({"api_key": key, "account": {"id": caller.account_id}})
    home.app.goals.create("Account B")
    home.sync.state["enabled"] = True
    source = home.sync.views
    await source.refresh()
    await source.configure(source.view()["revision"], "goals", True)
    snapshot = await home.hub.cloud._request("GET", "/v1/sync/goals", token=key)
    assert [r["title"] for r in snapshot["goals"]] == ["Account B"]


async def test_old_relay_leaves_local_features_available(
    pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _, _ = pair

    async def old(*args: Any, **kwargs: Any) -> dict:
        raise CloudError(404, "not_found", "Unavailable")

    monkeypatch.setattr(home.hub.cloud, "_request", old)
    await home.sync.views._run()
    assert not home.sync.views.view()["revision"] and not home.sync.views.capture()
    assert home.app.goals.create("Local").title == "Local"


@pytest.mark.parametrize("other_reenabled", [False, True])
async def test_offline_feed_opt_out_discards_unsent_text_but_not_another_opt_in(
    pair, monkeypatch: pytest.MonkeyPatch, other_reenabled: bool
) -> None:
    home, phone, _ = pair
    source, reader = home.sync.views, phone.sync.views
    await source.configure(source.view()["revision"], "feed", True)
    await reader.refresh()
    source.finished(source.capture(), {"id": "pending", "ts": now_iso(), "body": "Only here"})
    assert source.local["pending"]

    async def offline(*args, **kwargs):
        raise CloudError(503, "offline", "Offline")

    with monkeypatch.context() as m:
        m.setattr(home.hub.cloud, "_request", offline)
        with pytest.raises(CloudError):
            await source.configure(source.view()["revision"], "feed", False)
        assert not source.view()["feed"] and not source.capture() and not source.local["pending"]
    if other_reenabled:
        await reader.configure(reader.view()["revision"], "feed", False)
        await reader.configure(reader.view()["revision"], "feed", True)
    home.sync.views = SharedViews(home.sync)
    await home.sync.views.refresh()
    await reader.refresh()
    assert not reader.view()["entries"] and reader.view()["feed"] is other_reenabled
