"""The audit log's hash chain: tampering, deletion and reordering are found.

Signing is opt-in: a plain ``AuditLog`` writes plain entries and touches no key,
and only ``signing=True`` (or an injected signer, or ``[sentinel]
audit_signing`` in the app) signs. Entries written before signing, or while it
was off, carry no hash fields and verify as ``unsigned``; entries written with a
key verify through :meth:`AuditLog.verify` whatever the switch says now. The
signing key is injected in most tests, so no keychain or key file is involved;
the key-file tests block the keychain import and the environment variable
explicitly, and the keychain tests use a fake keychain, never the real one.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from nanomuse.sentinel.audit import AuditLog, HmacSigner, _main

KEY = bytes(range(32))
OTHER_KEY = bytes([255 - b for b in KEY])


@pytest.fixture()
def signed(tmp_path: Path) -> AuditLog:
    return AuditLog(tmp_path / "audit.jsonl", signer=HmacSigner(KEY))


def _write(log: AuditLog, count: int) -> list[dict]:
    return [log.record("tool_call", tool="shell", summary=f"call {i}") for i in range(count)]


def _lines(path: Path) -> list[str]:
    return path.read_text("utf-8").splitlines()


def _rewrite(path: Path, lines: list[str]) -> None:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_signed_entries_verify_and_chain(tmp_path: Path, signed: AuditLog) -> None:
    entries = _write(signed, 3)
    assert [e["seq"] for e in entries] == [1, 2, 3]
    assert entries[0]["prev"] == "0" * 64
    assert entries[1]["prev"] == entries[0]["entry_hash"]
    assert entries[2]["prev"] == entries[1]["entry_hash"]
    assert all(e["key_id"] == "1" for e in entries)
    report = signed.verify()
    assert report.ok and report.checked == 3 and report.unsigned == 0
    assert report.last_seq == 3
    assert signed.tail()[-1]["entry_hash"] == entries[-1]["entry_hash"]


def test_editing_an_entry_breaks_its_line(tmp_path: Path, signed: AuditLog) -> None:
    _write(signed, 3)
    lines = _lines(tmp_path / "audit.jsonl")
    edited = json.loads(lines[1])
    edited["summary"] = "a different call"
    lines[1] = json.dumps(edited)
    _rewrite(tmp_path / "audit.jsonl", lines)
    report = signed.verify()
    assert not report.ok
    assert [b["line"] for b in report.broken] == [2]
    assert any("does not match" in r for r in report.broken[0]["reasons"])


def test_editing_a_timestamp_breaks_its_line(tmp_path: Path, signed: AuditLog) -> None:
    _write(signed, 2)
    lines = _lines(tmp_path / "audit.jsonl")
    edited = json.loads(lines[0])
    edited["ts"] = "2030-01-01T00:00:00.000+00:00"
    lines[0] = json.dumps(edited)
    _rewrite(tmp_path / "audit.jsonl", lines)
    report = signed.verify()
    assert not report.ok
    assert report.broken[0]["line"] == 1


def test_editing_a_hash_breaks_its_line(tmp_path: Path, signed: AuditLog) -> None:
    _write(signed, 2)
    lines = _lines(tmp_path / "audit.jsonl")
    edited = json.loads(lines[0])
    edited["entry_hash"] = "0" * 64
    lines[0] = json.dumps(edited)
    _rewrite(tmp_path / "audit.jsonl", lines)
    report = signed.verify()
    assert not report.ok
    assert report.broken[0]["line"] == 1


def test_deleting_a_middle_line_breaks_the_chain(tmp_path: Path, signed: AuditLog) -> None:
    _write(signed, 3)
    lines = _lines(tmp_path / "audit.jsonl")
    _rewrite(tmp_path / "audit.jsonl", [lines[0], lines[2]])
    report = signed.verify()
    assert not report.ok
    assert report.broken[0]["line"] == 2
    assert any("prev" in r or "seq" in r for r in report.broken[0]["reasons"])


def test_deleting_tail_lines_is_visible_only_in_last_seq(tmp_path: Path, signed: AuditLog) -> None:
    # A hash chain cannot prove the tail was not cut: the remaining lines still link.
    # The last sequence number is reported so a caller that knows the count can tell.
    _write(signed, 3)
    lines = _lines(tmp_path / "audit.jsonl")
    _rewrite(tmp_path / "audit.jsonl", lines[:2])
    report = signed.verify()
    assert report.ok and report.checked == 2 and report.last_seq == 2


def test_reordering_two_lines_breaks_the_chain(tmp_path: Path, signed: AuditLog) -> None:
    _write(signed, 3)
    lines = _lines(tmp_path / "audit.jsonl")
    _rewrite(tmp_path / "audit.jsonl", [lines[1], lines[0], lines[2]])
    report = signed.verify()
    assert not report.ok
    assert report.broken


def test_unsigned_old_lines_verify_as_unsigned(tmp_path: Path, signed: AuditLog) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_text(
        json.dumps({"ts": "2026-01-01T00:00:00.000+00:00", "event": "tool_call"}) + "\n",
        encoding="utf-8",
    )
    _write(signed, 2)
    report = signed.verify()
    assert report.ok and report.checked == 2 and report.unsigned == 1


def test_a_corrupt_line_is_reported_and_the_rest_still_checked(
    tmp_path: Path, signed: AuditLog
) -> None:
    _write(signed, 2)
    path = tmp_path / "audit.jsonl"
    path.write_text(path.read_text("utf-8") + "{not json\n", encoding="utf-8")
    report = signed.verify()
    assert not report.ok
    assert report.corrupt == [{"line": 3, "reason": "not valid JSON"}]
    assert report.checked == 2


def test_the_wrong_key_breaks_every_signed_line(tmp_path: Path, signed: AuditLog) -> None:
    _write(signed, 2)
    other = AuditLog(tmp_path / "audit.jsonl", signer=HmacSigner(OTHER_KEY))
    report = other.verify()
    assert not report.ok
    assert len(report.broken) == 2


def test_verify_without_any_key_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signed: AuditLog
) -> None:
    _write(signed, 1)
    monkeypatch.delenv("NANOMUSE_AUDIT_KEY", raising=False)
    monkeypatch.setitem(sys.modules, "keyring", None)
    keyless = AuditLog(tmp_path / "audit.jsonl")
    with pytest.raises(RuntimeError, match="no audit signing key"):
        keyless.verify()


def test_an_unsigned_only_log_verifies_without_a_key(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_text(
        json.dumps({"ts": "2026-01-01T00:00:00.000+00:00", "event": "tool_call"}) + "\n",
        encoding="utf-8",
    )
    log = AuditLog(path)
    report = log.verify()
    assert report.ok and report.checked == 0 and report.unsigned == 1
    assert not (tmp_path / "audit.key").exists()


def test_verify_keeps_checking_after_damaged_text(signed: AuditLog) -> None:
    _write(signed, 2)
    first, last = _lines(signed.path)
    signed.path.write_bytes(first.encode() + b"\n\xff\nnull\n\n" + last.encode() + b"\n")
    report = signed.verify()
    assert not report.ok
    assert [issue["line"] for issue in report.corrupt] == [2, 3]
    assert report.checked == report.last_seq == 2
    assert not report.broken
    assert signed.tail(5) == [json.loads(first), json.loads(last)]


def _no_keychain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NANOMUSE_AUDIT_KEY", raising=False)
    monkeypatch.setitem(sys.modules, "keyring", None)


def test_the_default_key_is_its_own_file_not_the_vault_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_keychain(monkeypatch)
    vault_key = tmp_path / "vault.key"
    vault_key.write_bytes(b"vault-secret")
    log = AuditLog(tmp_path / "audit.jsonl", signing=True)
    log.record("tool_call", tool="shell")
    key_file = tmp_path / "audit.key"
    assert key_file.exists()
    assert key_file.read_bytes() != b"vault-secret"
    if sys.platform != "win32":
        # Windows has no mode bits: a file written 0600 still reports 0666.
        # The access list is checked instead (see _windows_key_file_is_private).
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    assert log.key_source == "file"
    fresh = AuditLog(tmp_path / "audit.jsonl")
    assert fresh.verify().ok
    assert fresh.key_source == "file"


@pytest.mark.skipif(sys.platform == "win32", reason="mode bits carry no meaning on Windows")
def test_a_key_file_readable_by_others_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_keychain(monkeypatch)
    key_file = tmp_path / "audit.key"
    key_file.write_text(KEY.hex(), encoding="utf-8")
    os.chmod(key_file, 0o644)
    log = AuditLog(tmp_path / "audit.jsonl", signing=True)
    with pytest.raises(PermissionError, match="readable by others"):
        log.record("tool_call", tool="shell")


@pytest.mark.skipif(sys.platform == "win32", reason="mode bits carry no meaning on Windows")
def test_a_key_file_with_mode_0666_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 0666 is what every file reports on Windows, so it must still refuse here.
    _no_keychain(monkeypatch)
    key_file = tmp_path / "audit.key"
    key_file.write_text(KEY.hex(), encoding="utf-8")
    os.chmod(key_file, 0o666)
    log = AuditLog(tmp_path / "audit.jsonl", signing=True)
    with pytest.raises(PermissionError, match="readable by others"):
        log.record("tool_call", tool="shell")


def _simulate_windows(monkeypatch: pytest.MonkeyPatch, acl_private: bool) -> None:
    """Run the key-file check down the Windows path, on any platform.

    The real DACL read needs Windows, so the checker itself is stubbed and
    only the dispatch and the accept/refuse behaviour are exercised here;
    Windows CI runs the real checker.
    """
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        "nanomuse.sentinel.audit._windows_key_file_is_private",
        lambda path: acl_private,
    )


def test_a_key_file_with_loose_mode_bits_is_accepted_on_windows_when_the_acl_is_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_keychain(monkeypatch)
    _simulate_windows(monkeypatch, acl_private=True)
    key_file = tmp_path / "audit.key"
    key_file.write_text(KEY.hex(), encoding="utf-8")
    os.chmod(key_file, 0o666)
    log = AuditLog(tmp_path / "audit.jsonl", signing=True)
    log.record("tool_call", tool="shell")
    assert log.key_source == "file"
    assert AuditLog(tmp_path / "audit.jsonl").verify().ok


def test_a_key_file_with_a_broad_acl_is_refused_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_keychain(monkeypatch)
    _simulate_windows(monkeypatch, acl_private=False)
    key_file = tmp_path / "audit.key"
    key_file.write_text(KEY.hex(), encoding="utf-8")
    os.chmod(key_file, 0o666)
    log = AuditLog(tmp_path / "audit.jsonl", signing=True)
    with pytest.raises(PermissionError, match="readable by others"):
        log.record("tool_call", tool="shell")


def test_an_existing_key_file_wins_over_minting_a_keychain_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """keyring ships with the runtime now; an install that signed its chain
    with the key file must keep that key instead of minting a fresh keychain
    key that would break verification of the lines already written."""
    import types

    monkeypatch.delenv("NANOMUSE_AUDIT_KEY", raising=False)
    minted: list[str] = []
    fake = types.ModuleType("keyring")
    fake.get_password = lambda service, account: None  # type: ignore[attr-defined]
    fake.set_password = lambda service, account, value: minted.append(value)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "keyring", fake)
    key_file = tmp_path / "audit.key"
    key_file.write_text(KEY.hex(), encoding="utf-8")
    if sys.platform != "win32":
        os.chmod(key_file, 0o600)
    log = AuditLog(tmp_path / "audit.jsonl", signing=True)
    log.record("tool_call", tool="shell")
    assert log.key_source == "file"
    assert minted == []
    assert AuditLog(tmp_path / "audit.jsonl").verify().ok


def test_the_environment_key_is_used_when_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NANOMUSE_AUDIT_KEY", KEY.hex())
    log = AuditLog(tmp_path / "audit.jsonl", signing=True)
    log.record("tool_call", tool="shell")
    assert log.key_source == "env"
    assert log.verify().ok
    assert not (tmp_path / "audit.key").exists()


def test_a_malformed_environment_key_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NANOMUSE_AUDIT_KEY", "not hex")
    log = AuditLog(tmp_path / "audit.jsonl", signing=True)
    with pytest.raises(ValueError, match="64 hex"):
        log.record("tool_call", tool="shell")


def test_an_injected_signer_touches_no_key_file(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl", signer=HmacSigner(KEY))
    log.record("tool_call", tool="shell")
    assert not (tmp_path / "audit.key").exists()
    assert log.verify().ok


def test_two_instances_interleaved_appends_verify(tmp_path: Path) -> None:
    # Regression test for the forked chain: two AuditLog objects over one file
    # each cached the chain tail on first use, so the second append from either
    # one chained onto a stale tail and the interleaved file failed verify.
    # The writers share nothing but the file and the key, the way two
    # processes would, so this also pins the cross-process contract at the
    # instance level.
    path = tmp_path / "audit.jsonl"
    first = AuditLog(path, signer=HmacSigner(KEY))
    second = AuditLog(path, signer=HmacSigner(KEY))
    writers = [first, second]
    for round_ in range(10):
        for writer in writers:
            writer.record("tool_call", tool="shell", summary=f"round {round_}")
    report = AuditLog(path, signer=HmacSigner(KEY)).verify()
    assert report.ok, report.broken
    assert report.checked == 20
    assert report.last_seq == 20
    seqs = [json.loads(line)["seq"] for line in _lines(path)]
    assert seqs == list(range(1, 21))


def _process_writer(path: str, label: str, count: int, barrier: Any) -> None:
    # A separate process has no shared memory with its sibling: the AuditLog
    # here is built fresh from the path and the key, and the only coordination
    # available to it is through the file itself. Each writer primes the chain
    # with one entry, meets at the barrier, then appends the rest, so both
    # writers hold chain state from before the interleaving on broken code.
    log = AuditLog(Path(path), signer=HmacSigner(KEY))
    log.record("tool_call", tool="shell", summary=f"{label} prime")
    barrier.wait(timeout=60)
    for i in range(count):
        log.record("tool_call", tool="shell", summary=f"{label} {i}")


def test_two_processes_interleaved_appends_verify(tmp_path: Path) -> None:
    # The process-level half of the fork regression: two real processes
    # appending to one file. Multiprocessing is used rather than two
    # instances in threads because threads still share the interpreter, and
    # a lock that only worked in-process (a module-level threading lock, say)
    # would pass a thread test and still fork the chain across processes.
    path = tmp_path / "audit.jsonl"
    methods = multiprocessing.get_all_start_methods()
    context = multiprocessing.get_context("fork" if "fork" in methods else "spawn")
    barrier = context.Barrier(2)
    per_writer = 15
    processes = [
        context.Process(target=_process_writer, args=(str(path), label, per_writer, barrier))
        for label in ("one", "two")
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=120)
    try:
        assert all(process.exitcode == 0 for process in processes)
        report = AuditLog(path, signer=HmacSigner(KEY)).verify()
        total = 2 * (per_writer + 1)
        assert report.ok, report.broken
        assert report.checked == total
        assert report.last_seq == total
        seqs = [json.loads(line)["seq"] for line in _lines(path)]
        assert seqs == list(range(1, total + 1))
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()


def test_the_verify_command_reports_ok_and_broken(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The command resolves the key itself (here from the environment), like a real run.
    monkeypatch.setenv("NANOMUSE_AUDIT_KEY", KEY.hex())
    log = AuditLog(tmp_path / "audit.jsonl", signing=True)
    _write(log, 2)
    assert _main(["--verify", str(tmp_path / "audit.jsonl")]) == 0
    out = capsys.readouterr().out
    assert "ok=True" in out and "checked=2" in out
    lines = _lines(tmp_path / "audit.jsonl")
    edited = json.loads(lines[0])
    edited["summary"] = "tampered"
    lines[0] = json.dumps(edited)
    _rewrite(tmp_path / "audit.jsonl", lines)
    assert _main(["--verify", str(tmp_path / "audit.jsonl")]) == 1
    assert "broken" in capsys.readouterr().out


def test_appending_to_a_large_existing_log_chains_onto_its_tail(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, signer=HmacSigner(KEY))
    _write(log, 3000)
    assert path.stat().st_size > 65536 * 4  # several tail-scan blocks

    # A damaged line and an unsigned line at the tail do not move the chain.
    with path.open("a", encoding="utf-8") as fh:
        fh.write("not json at all\n")
        fh.write(json.dumps({"event": "legacy", "summary": "before signing"}) + "\n")

    reopened = AuditLog(path, signer=HmacSigner(KEY))
    entry = reopened.record("tool_call", tool="shell", summary="after the large log")
    assert entry["seq"] == 3001
    lines = _lines(path)
    last_signed_before = json.loads(lines[2999])
    assert entry["prev"] == last_signed_before["entry_hash"]
    report = reopened.verify()
    assert report.checked == 3001
    assert report.last_seq == 3001


def test_module_verify_names_a_missing_log(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "audit.jsonl"
    assert _main(["--verify", str(missing)]) == 2
    out = capsys.readouterr().out
    assert "not found" in out and str(missing) in out


class _FakeKeyring:
    """An in-memory stand-in for the OS keychain: tests never touch the real one."""

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, account: str) -> str | None:
        return self.store.get((service, account))

    def set_password(self, service: str, account: str, value: str) -> None:
        self.store[(service, account)] = value


def _fake_keychain(monkeypatch: pytest.MonkeyPatch) -> _FakeKeyring:
    monkeypatch.delenv("NANOMUSE_AUDIT_KEY", raising=False)
    fake = _FakeKeyring()
    monkeypatch.setitem(sys.modules, "keyring", fake)
    return fake


def _legacy_signed_log(path: Path, key: bytes) -> None:
    """A log signed before key sources were recorded: hash fields, no source."""
    from nanomuse.sentinel.audit import _canonical

    entry: dict[str, Any] = {
        "ts": "2026-01-01T00:00:00.000+00:00",
        "event": "tool_call",
        "tool": "shell",
        "seq": 1,
        "prev": "0" * 64,
        "key_id": "1",
    }
    entry["entry_hash"] = HmacSigner(key).sign(_canonical(entry))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entry) + "\n", encoding="utf-8")


def test_signing_is_off_by_default_and_touches_no_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nanomuse.config import SentinelSettings

    assert SentinelSettings().audit_signing is False
    fake = _fake_keychain(monkeypatch)
    log = AuditLog(tmp_path / "audit.jsonl")
    entry = log.record("tool_call", tool="shell")
    assert "entry_hash" not in entry and "seq" not in entry
    assert not (tmp_path / "audit.key").exists()
    assert fake.store == {}
    report = log.verify()
    assert report.ok and report.checked == 0 and report.unsigned == 1


def test_turning_signing_off_and_on_keeps_one_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_keychain(monkeypatch)
    path = tmp_path / "audit.jsonl"
    signed_entries = _write(AuditLog(path, signing=True), 2)
    plain = AuditLog(path).record("tool_call", tool="shell", summary="while off")
    assert "entry_hash" not in plain
    # Verification ignores the switch: the signed entries still check out.
    report = AuditLog(path).verify()
    assert report.ok and report.checked == 2 and report.unsigned == 1
    resumed = AuditLog(path, signing=True).record("tool_call", tool="shell")
    assert resumed["seq"] == 3
    assert resumed["prev"] == signed_entries[-1]["entry_hash"]
    assert AuditLog(path).verify().ok


def test_a_second_data_directory_in_the_keychain_does_not_change_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The reported failure: the first directory signed with its audit.key
    # file, the second was set up in the system keychain, and afterwards
    # the first directory's log opened against the keychain key and failed
    # verification. Each log keeps the source it started with.
    first_dir, second_dir = tmp_path / "first", tmp_path / "second"
    first_dir.mkdir()
    second_dir.mkdir()
    _no_keychain(monkeypatch)
    first = AuditLog(first_dir / "audit.jsonl", signing=True)
    first.record("tool_call", tool="shell")
    assert first.key_source == "file"
    assert AuditLog(first_dir / "audit.jsonl").verify().ok

    fake = _fake_keychain(monkeypatch)
    second = AuditLog(second_dir / "audit.jsonl", signing=True)
    second.record("tool_call", tool="shell")
    assert second.key_source == "keyring"

    reopened = AuditLog(first_dir / "audit.jsonl")
    report = reopened.verify()
    assert report.ok, report.broken
    assert reopened.key_source == "file"
    appended = AuditLog(first_dir / "audit.jsonl", signing=True)
    appended.record("tool_call", tool="shell")
    assert appended.key_source == "file"
    assert AuditLog(first_dir / "audit.jsonl").verify().ok
    assert AuditLog(second_dir / "audit.jsonl").verify().ok
    assert len(fake.store) == 1  # only the second directory's own entry


def test_two_keychain_directories_get_separate_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _fake_keychain(monkeypatch)
    entries = []
    for name in ("first", "second"):
        directory = tmp_path / name
        directory.mkdir()
        log = AuditLog(directory / "audit.jsonl", signing=True)
        entries.append(log.record("tool_call", tool="shell"))
        assert log.key_source == "keyring"
    accounts = {entry["key_account"] for entry in entries}
    assert len(accounts) == 2
    assert "audit-signing-key" not in accounts  # never the old shared account
    assert len(fake.store) == 2
    for name in ("first", "second"):
        assert AuditLog(tmp_path / name / "audit.jsonl").verify().ok


def test_a_legacy_log_on_the_shared_keychain_entry_still_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _fake_keychain(monkeypatch)
    fake.store[("nanoMuse", "audit-signing-key")] = KEY.hex()
    legacy_dir = tmp_path / "legacy"
    _legacy_signed_log(legacy_dir / "audit.jsonl", KEY)
    log = AuditLog(legacy_dir / "audit.jsonl")
    assert log.verify().ok
    assert log.key_source == "keyring"
    assert log.key_account == "audit-signing-key"
    # Appending keeps the recorded source, now written into the new entry.
    appended = AuditLog(legacy_dir / "audit.jsonl", signing=True)
    entry = appended.record("tool_call", tool="shell")
    assert entry["key_source"] == "keyring"
    assert entry["key_account"] == "audit-signing-key"
    assert AuditLog(legacy_dir / "audit.jsonl").verify().ok
    # A fresh directory does not adopt the shared entry.
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    fresh = AuditLog(fresh_dir / "audit.jsonl", signing=True)
    fresh_entry = fresh.record("tool_call", tool="shell")
    assert fresh_entry["key_account"] != "audit-signing-key"
    assert AuditLog(legacy_dir / "audit.jsonl").verify().ok
    assert AuditLog(fresh_dir / "audit.jsonl").verify().ok


def test_a_legacy_log_prefers_its_key_file_over_the_keychain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _fake_keychain(monkeypatch)
    fake.store[("nanoMuse", "audit-signing-key")] = OTHER_KEY.hex()
    _legacy_signed_log(tmp_path / "audit.jsonl", KEY)
    key_file = tmp_path / "audit.key"
    key_file.write_text(KEY.hex(), encoding="utf-8")
    os.chmod(key_file, 0o600)
    log = AuditLog(tmp_path / "audit.jsonl")
    assert log.verify().ok
    assert log.key_source == "file"


def test_a_missing_recorded_key_is_reported_not_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_keychain(monkeypatch)
    log = AuditLog(tmp_path / "audit.jsonl", signing=True)
    log.record("tool_call", tool="shell")
    assert log.key_source == "file"
    (tmp_path / "audit.key").unlink()
    fake = _fake_keychain(monkeypatch)
    with pytest.raises(RuntimeError, match="no audit signing key"):
        AuditLog(tmp_path / "audit.jsonl").verify()
    with pytest.raises(RuntimeError, match="refusing to mint a replacement"):
        AuditLog(tmp_path / "audit.jsonl", signing=True).record("tool_call", tool="shell")
    assert not (tmp_path / "audit.key").exists()
    assert fake.store == {}


def test_a_moved_keychain_log_keeps_its_recorded_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_keychain(monkeypatch)
    first_dir, moved_dir = tmp_path / "first", tmp_path / "moved"
    first_dir.mkdir()
    moved_dir.mkdir()
    AuditLog(first_dir / "audit.jsonl", signing=True).record("tool_call", tool="shell")
    (first_dir / "audit.jsonl").rename(moved_dir / "audit.jsonl")
    moved = AuditLog(moved_dir / "audit.jsonl")
    assert moved.verify().ok
    appended = AuditLog(moved_dir / "audit.jsonl", signing=True)
    appended.record("tool_call", tool="shell")
    assert AuditLog(moved_dir / "audit.jsonl").verify().ok


def test_an_environment_signed_log_does_not_fall_back_to_another_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NANOMUSE_AUDIT_KEY", KEY.hex())
    log = AuditLog(tmp_path / "audit.jsonl", signing=True)
    log.record("tool_call", tool="shell")
    assert log.key_source == "env"
    fake = _fake_keychain(monkeypatch)
    with pytest.raises(RuntimeError, match="no audit signing key"):
        AuditLog(tmp_path / "audit.jsonl").verify()
    assert not (tmp_path / "audit.key").exists()
    assert fake.store == {}
