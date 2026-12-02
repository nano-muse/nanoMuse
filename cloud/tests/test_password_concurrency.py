"""Password work reserves network capacity before slow, parallel hashing starts."""

from __future__ import annotations

import concurrent.futures
import threading

import pytest
from test_accounts import make

from nanomuse_cloud import service
from nanomuse_cloud.identifiers import parse
from nanomuse_cloud.service import CloudError


@pytest.mark.parametrize("account_kind", ["missing", "no_password", "wrong_password", "correct_password"])
def test_parallel_password_checks_reserve_capacity_before_hashing(monkeypatch, account_kind):
    _, _, _, _, cloud, _ = make(login_fail_per_ip_hour=1)
    ident = parse("holder@example.com")
    if account_kind != "missing":
        _, caller, _ = cloud.sign_in(ident, "test", "code")
        if account_kind != "no_password":
            cloud.db.set_password(caller.account_id, "test-hash")
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def slow_hash(*args):
        calls.append(args)
        entered.set()
        assert release.wait(5), "test did not release the password worker"
        return account_kind == "correct_password"

    monkeypatch.setattr(service, "hash_password", slow_hash)
    monkeypatch.setattr(service, "check_password", slow_hash)

    def login():
        try:
            cloud.login_password(ident, "test password", "test", "192.0.2.1")
        except CloudError as exc:
            return exc.code
        return "ok"

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        first = pool.submit(login)
        try:
            assert entered.wait(5)
            rest = [pool.submit(login) for _ in range(7)]
            assert [future.result(timeout=2) for future in rest] == ["locked"] * 7
            assert len(calls) == 1
        finally:
            release.set()
        assert first.result(timeout=5) == ("ok" if account_kind == "correct_password" else "bad_credentials")
    if account_kind == "correct_password":
        assert login() == "ok"  # a success refunded the pending slot, including behind NAT
        assert cloud._login_windows == {}
    else:
        assert login() == "locked"  # pending became one recorded failure atomically
        assert len(calls) == 1


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
def test_hash_error_or_interruption_releases_pending_capacity(monkeypatch, error):
    _, _, _, _, cloud, _ = make(login_fail_per_ip_hour=1)

    def broken_hash(_):
        raise error("interrupted hash")

    monkeypatch.setattr(service, "hash_password", broken_hash)
    for _ in range(2):
        with pytest.raises(error, match="interrupted hash"):
            cloud.login_password(parse("absent@example.com"), "test password", "test", "192.0.2.1")
        assert cloud._login_windows == {}


def test_password_hashing_does_not_hold_a_global_lock(monkeypatch):
    _, _, _, _, cloud, _ = make(login_fail_per_ip_hour=1)
    entered = threading.Event()
    release = threading.Event()
    serial = threading.Lock()
    calls = 0

    def slow_first_hash(_):
        nonlocal calls
        with serial:
            calls += 1
            first = calls == 1
        if first:
            entered.set()
            assert release.wait(5)
        return "unused"

    monkeypatch.setattr(service, "hash_password", slow_first_hash)

    def login(ip):
        with pytest.raises(CloudError) as caught:
            cloud.login_password(parse("absent@example.com"), "test password", "test", ip)
        return caught.value.code

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(login, "192.0.2.1")
        try:
            assert entered.wait(5)
            assert pool.submit(login, "192.0.2.2").result(timeout=2) == "bad_credentials"
        finally:
            release.set()
        assert first.result(timeout=5) == "bad_credentials"


def test_known_wrong_password_still_counts_if_database_failure_recording_fails(monkeypatch):
    _, _, _, _, cloud, _ = make(login_fail_per_ip_hour=1)
    ident = parse("holder@example.com")
    _, caller, _ = cloud.sign_in(ident, "test", "code")
    cloud.db.set_password(caller.account_id, "test-hash")
    monkeypatch.setattr(service, "check_password", lambda *_: False)

    def failed_recording(*_):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(cloud.db, "login_failed", failed_recording)
    with pytest.raises(RuntimeError, match="database unavailable"):
        cloud.login_password(ident, "wrong password", "test", "192.0.2.1")
    with pytest.raises(CloudError) as caught:
        cloud.login_password(ident, "wrong password", "test", "192.0.2.1")
    assert caught.value.code == "locked"


def test_password_network_state_is_bounded_without_resetting_live_limits(monkeypatch):
    _, _, _, _, cloud, _ = make(login_fail_per_ip_hour=1)
    monkeypatch.setattr(cloud, "LOGIN_IP_WINDOW_CAP", 2)
    clock = [10000]
    monkeypatch.setattr(service, "now", lambda: clock[0])
    calls = []
    monkeypatch.setattr(service, "hash_password", lambda value: calls.append(value) or "unused")

    def login(ip):
        with pytest.raises(CloudError) as caught:
            cloud.login_password(parse("absent@example.com"), "test password", "test", ip)
        return caught.value.code

    assert login("192.0.2.1") == "bad_credentials"
    assert login("192.0.2.2") == "bad_credentials"
    assert login("192.0.2.3") == "locked"
    assert login("192.0.2.1") == "locked"
    assert len(calls) == 2
    assert len(cloud._login_windows) == 2
    clock[0] += 3601
    assert login("192.0.2.3") == "bad_credentials"
    assert set(cloud._login_windows) == {"192.0.2.3"}


def test_disabled_network_limit_does_not_accumulate_state(monkeypatch):
    _, _, _, _, cloud, _ = make(login_fail_per_ip_hour=0)
    monkeypatch.setattr(service, "hash_password", lambda _: "unused")
    for _ in range(3):
        with pytest.raises(CloudError) as caught:
            cloud.login_password(parse("absent@example.com"), "test password", "test", "192.0.2.1")
        assert caught.value.code == "bad_credentials"
    assert cloud._login_windows == {}
