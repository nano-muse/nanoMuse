"""Rate limits count admitted work, including failed and cancelled provider calls."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from test_allowance import make
from test_cloud import APP_UA, sign_up

from nanomuse_cloud.api import create_app
from nanomuse_cloud.config import ModelSpec, Settings
from nanomuse_cloud.db import Database
from nanomuse_cloud.senders import LogSender
from nanomuse_cloud.service import Caller, Cloud, CloudError


def account(db: Database, name: str = "test-account") -> str:
    return db.create_account(name, "email", "fixture", 0, account_id=name)["id"]


def test_window_survives_restart_and_expires_at_sixty_seconds(tmp_path):
    path = str(tmp_path / "cloud.db")
    db = Database(path)
    aid = account(db)
    assert db.admit_request(aid, 1, at=1000) == 0
    db.close()
    db = Database(path)
    assert db.admit_request(aid, 1, at=1000) == 60
    assert db.admit_request(aid, 1, at=1059) == 1
    assert db.admit_request(aid, 1, at=1060) == 0
    assert db.requests_since(aid, 0) == 0  # Admission is not a charge.
    assert [tuple(row) for row in db._conn.execute("SELECT account_id, ts FROM request_admissions")] == [(aid, 1060)]
    db.close()


def test_existing_database_gains_the_window_and_account_deletion_clears_it(tmp_path):
    path = str(tmp_path / "cloud.db")
    db = Database(path)
    aid = account(db)
    db._conn.execute("DROP TABLE request_admissions")
    db.close()
    db = Database(path)
    assert db.account(aid) is not None
    assert db.admit_request(aid, 1, at=1000) == 0
    db.delete_account(aid)
    assert db._conn.execute("SELECT COUNT(*) FROM request_admissions").fetchone()[0] == 0
    db.close()


def test_expired_accounts_are_removed_and_disabled_limits_do_not_write():
    db = Database(":memory:")
    first, second = account(db, "first"), account(db, "second")
    assert db.admit_request(first, 1, at=1000) == 0
    assert db.admit_request(second, 1, at=1060) == 0
    assert [row[0] for row in db._conn.execute("SELECT account_id FROM request_admissions")] == [second]
    for _ in range(3):
        assert db.admit_request(first, 0, at=1060) == 0
    assert db._conn.execute("SELECT COUNT(*) FROM request_admissions").fetchone()[0] == 1
    db.close()


def test_two_database_connections_cannot_admit_the_last_slot_together(tmp_path):
    path = str(tmp_path / "cloud.db")
    first = Database(path)
    aid = account(first)
    second = Database(path)
    barrier = threading.Barrier(2)

    def admit(db: Database) -> int:
        barrier.wait(timeout=2)
        return db.admit_request(aid, 1, at=1000)

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(admit, (first, second))) == [0, 60]
    first.close()
    second.close()


def test_budget_check_and_inflight_reservation_are_atomic_between_threads(monkeypatch):
    settings = Settings(database=":memory:", secret="test-only", per_minute_requests=0, max_in_flight=1, allowance_cny=10)
    db = Database(":memory:")
    aid = account(db)
    caller = Caller("test-key", aid, "email", "fixture", 0, 0, 1000, member=True)
    cloud = Cloud(settings, db, LogSender())
    original = cloud._check_budget
    barrier = threading.Barrier(4)

    def slow_check(*args, **kwargs):
        original(*args, **kwargs)
        time.sleep(0.02)  # Yield between the check and the reservation.

    monkeypatch.setattr(cloud, "_check_budget", slow_check)

    def admit(index: int) -> str:
        barrier.wait(timeout=2)
        try:
            cloud.check_budget(caller, request_id=str(index))
        except CloudError as error:
            return error.code
        return "accepted"

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(admit, range(4)))
    assert results.count("accepted") == 1
    assert results.count("too_many_in_flight") == 3
    assert cloud.in_flight.count(aid) == 1


def relay(upstream, **overrides):
    options = dict(
        database=":memory:",
        secret="test-only",
        upstream_base="https://upstream.invalid/v1",
        upstream_key="test-only",
        models=(ModelSpec("test-chat", "Test", "test-chat"),),
        per_minute_requests=1,
        max_in_flight=8,
        chat_concurrency=4,
        chat_retries=0,
        chat_retry_base_s=0,
        record_turns=False,
        improve_default=False,
        github_collect=False,
    )
    options.update(overrides)
    settings = Settings(**options)
    sender = LogSender()
    cloud = Cloud(settings, Database(":memory:"), sender)
    app = create_app(settings, cloud, upstream_transport=httpx.MockTransport(upstream))
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://cloud.test", headers=APP_UA)
    return client, sender, cloud


def prompt(stream=False):
    return {"model": "test-chat", "messages": [{"role": "user", "content": "hello"}], "stream": stream}


def reply(stream=False):
    usage = {"prompt_tokens": 1, "completion_tokens": 1}
    if stream:
        frame = {"choices": [{"delta": {"content": "ok"}}], "usage": usage}
        return httpx.Response(200, content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n")
    return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": usage})


def assert_limited(response):
    assert response.status_code == 429
    error = response.json()["error"]
    assert error["code"] == "rate_limited"
    assert 1 <= error["retry_after"] <= 60
    assert response.headers["retry-after"] == str(error["retry_after"])


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failure", ["400", "timeout", "success"])
async def test_failed_and_successful_admissions_share_the_same_limit(stream, failure):
    calls = []

    def upstream(request):
        calls.append(request)
        if failure == "400":
            return httpx.Response(400, json={"error": {"message": "invalid request"}})
        if failure == "timeout":
            raise httpx.ReadTimeout("test timeout", request=request)
        return reply(stream)

    client, sender, cloud = relay(upstream)
    async with client:
        signed = await sign_up(client, sender, identifier="rate@example.org")
        headers = {"Authorization": "Bearer " + signed["api_key"]}
        result = await client.post("/v1/chat/completions", headers=headers, json=prompt(stream))
        assert result.status_code == (200 if stream or failure == "success" else 400 if failure == "400" else 502)
        assert_limited(await client.post("/v1/chat/completions", headers=headers, json=prompt(stream)))
        assert len(calls) == 1
        assert cloud.in_flight.count(cloud.authenticate(signed["api_key"]).account_id) == 0


@pytest.mark.parametrize("stream", [False, True])
async def test_cancelling_before_output_does_not_refund_admission(stream):
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def upstream(request):
        calls.append(request)
        entered.set()
        await release.wait()
        return reply(stream)

    client, sender, _ = relay(upstream)
    async with client:
        signed = await sign_up(client, sender, identifier="rate@example.org")
        headers = {"Authorization": "Bearer " + signed["api_key"]}
        task = asyncio.create_task(client.post("/v1/chat/completions", headers=headers, json=prompt(stream)))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        assert_limited(await client.post("/v1/chat/completions", headers=headers, json=prompt(stream)))
        assert len(calls) == 1


async def test_an_unfinished_request_already_consumes_a_rate_slot():
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def upstream(request):
        calls.append(request)
        entered.set()
        await release.wait()
        return reply()

    client, sender, _ = relay(upstream)
    async with client:
        signed = await sign_up(client, sender, identifier="rate@example.org")
        headers = {"Authorization": "Bearer " + signed["api_key"]}
        first = asyncio.create_task(client.post("/v1/chat/completions", headers=headers, json=prompt()))
        await asyncio.wait_for(entered.wait(), 2)
        try:
            for response in await asyncio.gather(*(client.post("/v1/chat/completions", headers=headers, json=prompt()) for _ in range(3))):
                assert_limited(response)
        finally:
            release.set()
        assert (await first).status_code == 200 and len(calls) == 1


@pytest.mark.parametrize("stream", [False, True])
async def test_provider_retries_count_once_and_zero_disables_limit(stream):
    calls = []

    def upstream(request):
        calls.append(request)
        return httpx.Response(503, json={"error": {"message": "busy"}}) if len(calls) == 1 else reply(stream)

    for limit in (1, 0):
        calls.clear()
        client, sender, cloud = relay(upstream, per_minute_requests=limit, chat_retries=1)
        async with client:
            signed = await sign_up(client, sender, identifier="rate@example.org")
            headers = {"Authorization": "Bearer " + signed["api_key"]}
            first = await client.post("/v1/chat/completions", headers=headers, json=prompt(stream))
            assert first.status_code == 200 and len(calls) == 2
            second = await client.post("/v1/chat/completions", headers=headers, json=prompt(stream))
            if limit:
                assert_limited(second)
                assert len(calls) == 2
            else:
                assert second.status_code == 200 and len(calls) == 3
                assert cloud.db._conn.execute("SELECT COUNT(*) FROM request_admissions").fetchone()[0] == 0


@pytest.mark.parametrize("first_kind", ["chat", "image", "video"])
async def test_account_window_is_shared_across_keys_and_model_endpoints(first_kind):
    _, client, sender, upstream, _ = make(per_minute_requests=1, record_turns=False)
    requests = {
        "chat": ("/v1/chat/completions", {"model": "deepseek-v4.1-flash", "messages": [{"role": "user", "content": "hello"}]}),
        "image": ("/v1/images/generations", {"model": "qwen-image-3.0", "prompt": "blue"}),
        "video": ("/api/v1/services/aigc/video-generation/video-synthesis", {"model": "wan2.2-t2v-plus", "input": {"prompt": "blue"}}),
    }
    async with client:
        one = await sign_up(client, sender, identifier="shared@example.org", device="first")
        two = await sign_up(client, sender, identifier="shared@example.org", device="second")
        first_auth = {"Authorization": "Bearer " + one["api_key"]}
        second_auth = {"Authorization": "Bearer " + two["api_key"]}
        path, payload = requests[first_kind]
        result = await client.post(path, headers=first_auth, json=payload)
        assert result.status_code == 200, result.text
        sent = len(upstream.state.requests)
        for path, payload in requests.values():
            assert_limited(await client.post(path, headers=second_auth, json=payload))
        assert len(upstream.state.requests) == sent


def test_admit_request_turns_deleted_account_race_into_401():
    settings = Settings(database=":memory:", secret="test-only", per_minute_requests=5, max_in_flight=4, allowance_cny=10)
    db = Database(":memory:")
    aid = account(db, "doomed")
    caller = Caller("test-key", aid, "email", "fixture", 0, 0, 1000, member=True)
    cloud = Cloud(settings, db, LogSender())
    db.delete_account(aid)
    assert db.admit_request(aid, 5, at=1000) == -1
    with pytest.raises(CloudError) as exc:
        cloud.check_budget(caller, request_id="req-1")
    assert exc.value.status == 401
    assert exc.value.code == "invalid_key"
    assert cloud.in_flight.count(aid) == 0
    db.close()
