"""Append-only JSONL audit trail of everything the agent did (and was refused).

Signing is opt-in (``[sentinel] audit_signing``, or ``signing=True`` here): with it
on, every entry carries a hash-chain link (``seq``, ``prev``, ``entry_hash``) signed
with HMAC-SHA256, so a line edited, deleted or reordered after the fact is found by
:meth:`AuditLog.verify`. With it off, entries are plain, the way they were before
signing existed, and no key is read or made. Verification is not governed by the
switch: a log with signed entries is checked against its key either way. The chain
is tamper-evident, not unforgeable: the Sentinel and the agent share one trust
domain (D1), so anyone who holds the device and the signing key can re-sign a whole
chain. The key therefore never lives in the vault key file: it is injected, read
from the OS keychain, or kept in its own ``audit.key`` file next to the log, and the
design (``docs/sentinel.md``) says this boundary out loud. Lines written before
signing existed, or while it was off, carry no hash fields and verify as
``unsigned``; they are still readable by :meth:`AuditLog.tail`.

Each log keeps the key source it started with. A signed entry records its
``key_source`` (and, for the keychain, the account name), and opening the log
resolves that source again instead of whatever the machine offers now: setting up
a second data directory in the system keychain must not change how the first
directory's log opens. Keychain entries are named per log, derived from the log's
path, so two data directories never share one entry. Logs signed before this
binding existed record no source; for them an ``audit.key`` beside the log wins,
then this log's own keychain entry, then the old shared keychain entry, which is
only ever read for a log that already has signed entries and never adopted by a
fresh one.

Appends are coordinated across instances and processes: each append takes an
exclusive lock on a sidecar lock file and re-reads the chain tail under it, so
two writers interleaving appends to one file produce a single chain that
verifies, instead of two forks chained onto the same stale tail.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import stat
import sys
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Protocol

from nanomuse.private import keep_private

_ZERO_HASH = "0" * 64
_LOCK_WAIT_S = 30.0
_TAIL_SCAN_BLOCK = 65536
_AUDIT_KEY_ENV = "NANOMUSE_AUDIT_KEY"
_KEYRING_SERVICE = "nanoMuse"
# The account every log shared before key sources were bound per log. It is
# still read for a log whose signed entries predate the binding, and never
# written or adopted by a fresh log.
_LEGACY_KEYRING_ACCOUNT = "audit-signing-key"

# Security identifiers no audit key may be open to, in string form. Only the
# file's owner (and the machine's own accounts, which the DACL walk below
# leaves alone) may read the key.
_BROAD_WINDOWS_SIDS = frozenset(
    {
        "S-1-1-0",  # Everyone
        "S-1-5-11",  # Authenticated Users
        "S-1-5-32-545",  # Users
        "S-1-5-32-546",  # Guests
        "S-1-5-7",  # Anonymous
        "S-1-5-4",  # Interactive
        "S-1-5-2",  # Network
        "S-1-5-6",  # Service
    }
)


def _windows_key_file_is_private(key_file: Path) -> bool:
    """True when the file's DACL grants nothing to a broad group.

    Windows has no mode bits: a file written 0600 still reports 0666, so the
    POSIX check cannot run there and every key read was refused. The DACL is
    read instead, through GetNamedSecurityInfo, and any access-allowed entry
    naming a broad group refuses the file. A DACL that cannot be read at all
    fails closed: the caller refuses the key rather than trusting a file it
    could not check. This runs only on Windows; it is never called on POSIX,
    where the mode bits say what the DACL would.
    """
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.windll.advapi32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    se_file_object = 1
    dacl_security_information = 0x00000004
    acl_size_information = 2
    access_allowed_ace_type = 0
    access_allowed_callback_ace_type = 9

    class AclSizeInfo(ctypes.Structure):
        _fields_ = [
            ("AceCount", wintypes.DWORD),
            ("AclBytesInUse", wintypes.DWORD),
            ("AclBytesFree", wintypes.DWORD),
        ]

    advapi32.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi32.GetSecurityDescriptorDacl.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.BOOL),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.BOOL),
    ]
    advapi32.GetSecurityDescriptorDacl.restype = wintypes.BOOL
    advapi32.GetAclInformation.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    advapi32.GetAclInformation.restype = wintypes.BOOL
    advapi32.GetAce.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetAce.restype = wintypes.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.LPWSTR),
    ]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    descriptor = ctypes.c_void_p()
    try:
        error = advapi32.GetNamedSecurityInfoW(
            os.fspath(key_file),
            se_file_object,
            dacl_security_information,
            None,
            None,
            ctypes.byref(ctypes.c_void_p()),
            None,
            ctypes.byref(descriptor),
        )
        if error != 0 or not descriptor:
            return False
        present = wintypes.BOOL()
        defaulted = wintypes.BOOL()
        dacl = ctypes.c_void_p()
        if not advapi32.GetSecurityDescriptorDacl(
            descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
        ):
            return False
        if not present or not dacl:
            return False  # no DACL: everyone may read
        info = AclSizeInfo()
        if not advapi32.GetAclInformation(
            dacl, ctypes.byref(info), ctypes.sizeof(info), acl_size_information
        ):
            return False
        for index in range(info.AceCount):
            ace = ctypes.c_void_p()
            if not advapi32.GetAce(dacl, index, ctypes.byref(ace)):
                return False
            ace_type = ctypes.cast(ace, ctypes.POINTER(ctypes.c_ubyte)).contents.value
            if ace_type not in (access_allowed_ace_type, access_allowed_callback_ace_type):
                continue  # a deny entry grants nothing
            ace_address = ace.value
            if ace_address is None:
                return False
            sid = ctypes.c_void_p(ace_address + 8)  # ACE header (4) + access mask (4)
            text_holder = ctypes.pointer(wintypes.LPWSTR())
            if not advapi32.ConvertSidToStringSidW(sid, text_holder):
                return False
            text = text_holder.contents
            try:
                sid_string = text.value
            finally:
                kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
            if sid_string in _BROAD_WINDOWS_SIDS:
                return False
        return True
    except Exception:  # noqa: BLE001 - an unreadable DACL fails closed, never open
        return False
    finally:
        if descriptor:
            kernel32.LocalFree(descriptor)


def _lock_windows(fh: IO[str]) -> None:
    """An exclusive lock on the file's first byte, through the C runtime's ``locking``.

    Windows has no ``flock``. ``LK_NBLCK`` asks once and raises instead of
    retrying the way ``LK_LOCK`` does, which leaves the waiting here, where it
    can end in an error instead of a hang. This mirrors the token store's lock
    in ``nanomuse.llm.chatgpt``.
    """
    import msvcrt

    fh.seek(0)
    deadline = time.monotonic() + _LOCK_WAIT_S
    while True:
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
            return
        except OSError as exc:
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"another process held the audit log lock for {_LOCK_WAIT_S:.0f}s"
                ) from exc
            time.sleep(0.05)


def _unlock_windows(fh: IO[str]) -> None:
    """The release half of :func:`_lock_windows`; closing the file releases it as well."""
    import msvcrt

    try:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
    except OSError:
        pass


def _key_file_is_private(key_file: Path) -> bool:
    """True when no account but the owner can read ``key_file``.

    POSIX checks the mode bits, the way the file was written. Windows has no
    mode bits, so the DACL is read instead (see
    :func:`_windows_key_file_is_private`)."""
    platform = sys.platform  # through a name: mypy would otherwise drop the other platform's branch
    if platform == "win32":
        return _windows_key_file_is_private(key_file)
    return stat.S_IMODE(key_file.stat().st_mode) & 0o077 == 0


def _truncate(value: Any, limit: int = 500) -> Any:
    if isinstance(value, str):
        return (
            value if len(value) <= limit else value[:limit] + f"... [+{len(value) - limit} chars]"
        )
    if isinstance(value, dict):
        return {k: _truncate(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [_truncate(v, limit) for v in value[:50]]
    return value


def channel_of(tool: str) -> str:
    """Which rung of the ladder a tool call is (docs/gui.md): ``gui`` for the phone's screen,
    ``browser`` for the in-app or Playwright browser, ``web`` for plain fetches and search,
    ``cli`` for shell and Python, ``device`` for the phone's own capabilities, ``api`` for MCP
    servers and connectors, ``local`` for everything that stays in the workspace and memory.
    Recorded with every ``tool_call`` so the Activity view can show how much of the work needed
    the screen."""
    if tool.startswith(("phone_", "computer_")):
        return "gui"
    if tool.startswith("browser"):
        return "browser"
    if tool in ("web_fetch", "web_search"):
        return "web"
    if tool in ("shell", "python_execute"):
        return "cli"
    if tool.startswith("device__"):
        return "device"
    if "__" in tool or tool in ("send_email", "read_emails", "calendar", "contacts"):
        return "api"
    return "local"


class AuditSigner(Protocol):
    """Signs audit entries. The key is the caller's: an injected signer (tests, embedding),
    the OS keychain, or the dedicated key file. Nothing here reads the vault key."""

    def sign(self, payload: bytes) -> str: ...

    def verify(self, payload: bytes, tag: str) -> bool: ...


@dataclass(frozen=True)
class HmacSigner:
    """HMAC-SHA256 over the canonical entry bytes."""

    key: bytes

    def sign(self, payload: bytes) -> str:
        return hmac.new(self.key, payload, hashlib.sha256).hexdigest()

    def verify(self, payload: bytes, tag: str) -> bool:
        try:
            expected = hmac.new(self.key, payload, hashlib.sha256).hexdigest()
        except Exception:  # noqa: BLE001 - a bad key is a failed verification, not a crash
            return False
        return hmac.compare_digest(expected, tag)


@dataclass
class AuditReport:
    """What :meth:`AuditLog.verify` found. ``ok`` is False when any line is corrupt or
    broken; unsigned (pre-signing) lines do not fail verification."""

    ok: bool
    checked: int = 0
    unsigned: int = 0
    corrupt: list[dict[str, Any]] = field(default_factory=list)
    broken: list[dict[str, Any]] = field(default_factory=list)
    last_seq: int = 0


def _canonical(entry: dict[str, Any]) -> bytes:
    """The bytes a hash covers: every field but ``entry_hash`` itself, keys sorted,
    so the same entry always hashes the same way whatever order it was built in."""
    payload = {k: v for k, v in entry.items() if k != "entry_hash"}
    return json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True, default=str
    ).encode("utf-8")


class AuditLog:
    def __init__(
        self,
        path: Path,
        session_id: str | None = None,
        signer: AuditSigner | None = None,
        key_id: str = "1",
        signing: bool | None = None,
    ):
        self.path = Path(path)
        self.session_id = session_id
        self.key_id = key_id
        # Signing is opt-in: a plain AuditLog writes plain entries and never
        # touches a key. Passing a signer is itself the opt-in, unless the
        # caller says signing=False, in which case the signer is kept for
        # verification only. Verification ignores the switch either way.
        self.signing = signer is not None if signing is None else signing
        self.key_source: str | None = "injected" if signer is not None else None
        self.key_account: str | None = None
        self._signer = signer
        self._lock = threading.Lock()
        self._chain: tuple[int, str] | None = None

    # ------------------------------------------------------------------ key
    def _key_file(self) -> Path:
        return self.path.with_name("audit.key")

    def _read_key_file(self) -> bytes | None:
        key_file = self._key_file()
        if not key_file.exists():
            return None
        if not _key_file_is_private(key_file):
            raise PermissionError(
                f"audit signing key {key_file} is readable by others; "
                "tighten it to 0600 (POSIX) or restrict its access list "
                "(Windows) or move it to the OS keychain"
            )
        try:
            key = bytes.fromhex(key_file.read_text("utf-8").strip())
        except ValueError:
            raise ValueError(f"audit signing key {key_file} is not hex") from None
        if len(key) != 32:
            raise ValueError(f"audit signing key {key_file} must be 32 bytes")
        return key

    def _write_key_file(self, key: bytes) -> None:
        key_file = self._key_file()
        key_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return
        try:
            os.write(fd, key.hex().encode("ascii"))
        finally:
            os.close(fd)
        keep_private(key_file)

    def _keyring_account(self) -> str:
        """This log's own keychain account, derived from its resolved path.

        Two data directories derive two accounts, so setting the second one
        up in the system keychain creates its own entry and cannot change
        how the first directory's log opens. The digest keeps the path
        itself out of the keychain listing."""
        digest = hashlib.sha256(str(self.path.resolve()).encode("utf-8")).hexdigest()
        return f"audit-signing-key-{digest[:16]}"

    @staticmethod
    def _keyring_module() -> Any | None:
        try:
            import keyring  # type: ignore[import-not-found]
        except ImportError:
            return None
        return keyring

    def _keyring_key(self, keyring: Any, account: str) -> bytes | None:
        """The 32-byte key stored under ``account``, or None when there is no
        usable entry: no backend, no entry, or a value that is not a key."""
        try:
            stored = keyring.get_password(_KEYRING_SERVICE, account)
        except Exception:  # noqa: BLE001 - no keychain backend: the caller falls through
            return None
        if not isinstance(stored, str) or not stored:
            return None
        try:
            key = bytes.fromhex(stored.strip())
        except ValueError:
            return None
        return key if len(key) == 32 else None

    def _adopt(self, key: bytes, source: str, account: str | None = None) -> AuditSigner:
        self._signer = HmacSigner(key)
        self.key_source = source
        self.key_account = account
        return self._signer

    def _resolve_signer(
        self,
        create: bool,
        recorded: dict[str, Any] | None = None,
        has_signed: bool = False,
    ) -> AuditSigner | None:
        """The signing key for this log, keeping the source it started with.

        An injected signer and ``NANOMUSE_AUDIT_KEY`` are explicit operator
        choices and win over everything. Otherwise the source recorded in
        the last signed entry (``recorded``) is resolved again: a log that
        started on its ``audit.key`` file keeps reading that file even after
        another data directory has set itself up in the system keychain,
        and a log that started in the keychain reads its own account. A
        recorded source that is no longer available resolves to None rather
        than quietly switching to a different key, which would fail every
        existing entry or fork the chain onto a new key.

        Entries signed before the source was recorded carry no hint. For
        those, and for a fresh log, the order is: the ``audit.key`` file
        beside the log, this log's own keychain entry, and, only when the
        log already has signed entries, the old shared keychain entry. A
        fresh log never adopts the shared entry: it makes its own keychain
        entry, or its own ``audit.key`` when no keychain is available.
        ``create`` allows that fresh key to be made (writing); verify never
        creates one, and neither does appending to a log that already has
        signed entries, so a missing key is reported instead of silently
        minting a replacement the old entries cannot verify against."""
        if self._signer is not None:
            return self._signer
        env_key = os.environ.get(_AUDIT_KEY_ENV)
        if env_key:
            try:
                key = bytes.fromhex(env_key.strip())
            except ValueError:
                raise ValueError(f"{_AUDIT_KEY_ENV} must be 64 hex characters") from None
            if len(key) != 32:
                raise ValueError(f"{_AUDIT_KEY_ENV} must be 64 hex characters")
            return self._adopt(key, "env")
        recorded_source = recorded.get("key_source") if recorded else None
        if recorded_source == "file":
            file_key = self._read_key_file()
            return self._adopt(file_key, "file") if file_key is not None else None
        if recorded_source == "keyring":
            account = recorded.get("key_account") if recorded else None
            if not isinstance(account, str) or not account:
                account = _LEGACY_KEYRING_ACCOUNT
            keyring = self._keyring_module()
            stored_key = self._keyring_key(keyring, account) if keyring is not None else None
            return self._adopt(stored_key, "keyring", account) if stored_key else None
        if recorded_source in ("env", "injected"):
            # Signed with a key only the operator supplied. Without it now
            # there is nothing to resolve: do not substitute another source.
            return None
        file_key = self._read_key_file()
        if file_key is not None:
            return self._adopt(file_key, "file")
        keyring = self._keyring_module()
        account = self._keyring_account()
        if keyring is not None:
            stored_key = self._keyring_key(keyring, account)
            if stored_key is not None:
                return self._adopt(stored_key, "keyring", account)
            if has_signed:
                legacy = self._keyring_key(keyring, _LEGACY_KEYRING_ACCOUNT)
                if legacy is not None:
                    return self._adopt(legacy, "keyring", _LEGACY_KEYRING_ACCOUNT)
        if create and not has_signed:
            if keyring is not None:
                fresh = os.urandom(32)
                try:
                    keyring.set_password(_KEYRING_SERVICE, account, fresh.hex())
                except Exception:  # noqa: BLE001 - fall through to the file
                    pass
                else:
                    return self._adopt(fresh, "keyring", account)
            fresh = os.urandom(32)
            self._write_key_file(fresh)
            # A sibling writer may have won the race to create the file
            # under the same append lock discipline: read back what is
            # there so this writer signs with the key the file holds.
            written = self._read_key_file()
            return self._adopt(written if written is not None else fresh, "file")
        return None

    # ------------------------------------------------------------------ chain state
    def _scan_chain(self) -> tuple[int, str, dict[str, Any] | None]:
        """The last signed entry's (seq, hash, entry), read from the tail each call.

        The entry itself rides along so the caller can resolve the key source
        the log recorded when it was signed, instead of guessing from what
        the machine offers now.

        The tail is never trusted from this instance's cache: another instance
        or process may have appended since the cache was taken, and chaining
        onto a stale tail forks the chain, so the file in its current state is
        the only source. A caller that means to append to the tail it read
        must hold :meth:`_append_lock` across the read and the write, or the
        tail can still move between the two. Unsigned lines do not move the
        chain: the sequence counts signed entries."""
        seq, prev = 0, _ZERO_HASH
        last_signed: dict[str, Any] | None = None
        # Read backwards in blocks until the last signed entry turns
        # up: the work under the append lock stays bounded by the
        # tail, however large the log has grown. Unsigned or damaged
        # lines at the tail do not move the chain, so the scan keeps
        # going past them, one block further back at a time.
        try:
            size = self.path.stat().st_size
        except OSError:
            size = 0
        if size:
            with self.path.open("rb") as fh:
                remaining = size
                carry = b""
                while remaining > 0:
                    step = min(_TAIL_SCAN_BLOCK, remaining)
                    remaining -= step
                    fh.seek(remaining)
                    chunk = fh.read(step) + carry
                    lines = chunk.split(b"\n")
                    # The first piece may be the tail of a line that
                    # starts in the previous block; carry it back
                    # unless this block reaches the start of the file.
                    carry = lines[0] if remaining else b""
                    complete = lines[1:] if remaining else lines
                    for raw in reversed(complete):
                        try:
                            entry = json.loads(raw.decode("utf-8", "replace"))
                        except json.JSONDecodeError:
                            continue
                        if (
                            isinstance(entry, dict)
                            and isinstance(entry.get("entry_hash"), str)
                            and isinstance(entry.get("seq"), int)
                        ):
                            seq, prev = entry["seq"], entry["entry_hash"]
                            last_signed = entry
                            remaining = 0
                            break
        self._chain = (seq, prev)
        return seq, prev, last_signed

    # ------------------------------------------------------------------ append lock
    def _lock_file_path(self) -> Path:
        return self.path.with_name(self.path.name + ".lock")

    @contextmanager
    def _append_lock(self) -> Iterator[None]:
        """An exclusive lock on the log's sidecar lock file, held across one append.

        The lock file sits beside the log (``audit.jsonl.lock``) and is never
        written to: it exists so instances and processes that share nothing
        but the file system can take turns appending, the way the token store
        in ``nanomuse.llm.chatgpt`` locks ``chatgpt.lock`` beside its data
        file. The mechanism is picked by what the platform provides:
        ``flock`` where ``fcntl`` exists (POSIX), the C runtime's ``locking``
        where it does not (Windows). Picking by capability rather than by
        the platform name also keeps the lock working in the key-file tests
        that simulate Windows on a POSIX host by patching ``sys.platform``.
        The audit data file itself is not locked, so readers (``tail``,
        ``verify``) are not blocked by a writer.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = self._lock_file_path().open("a+", encoding="utf-8")
        try:
            self._lock_file(fh)
            yield
        finally:
            self._unlock_file(fh)

    @staticmethod
    def _lock_file(fh: IO[str]) -> None:
        try:
            import fcntl
        except ImportError:  # Windows has no fcntl
            _lock_windows(fh)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)  # type: ignore[attr-defined]

    @staticmethod
    def _unlock_file(fh: IO[str]) -> None:
        try:
            try:
                import fcntl
            except ImportError:  # Windows has no fcntl
                _unlock_windows(fh)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)  # type: ignore[attr-defined]
        except OSError:
            pass  # closing the file releases the lock either way
        finally:
            fh.close()

    # ------------------------------------------------------------------ write / read
    def record(self, event: str, **fields: Any) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "event": event,
        }
        if self.session_id:
            entry["session"] = self.session_id
        entry.update(_truncate(fields))
        # The threading lock orders threads sharing this one instance; the
        # file lock orders instances and processes sharing the file. The
        # chain tail is re-read and the signer resolved inside the file
        # lock, so an entry always chains onto the tail that is current when
        # it is written, the key source the log recorded is the one resolved,
        # and a key file created by a sibling writer is the key this writer
        # reads rather than a second key minted in the race.
        with self._lock, self._append_lock():
            if self.signing:
                seq, prev, last_signed = self._scan_chain()
                signer = self._resolve_signer(
                    create=True, recorded=last_signed, has_signed=last_signed is not None
                )
                if signer is None:
                    raise RuntimeError(
                        "no audit signing key is available for this log "
                        f"(recorded source: {(last_signed or {}).get('key_source') or 'none'}, "
                        f"{_AUDIT_KEY_ENV}, OS keychain or {_key_file_name(self.path)}); "
                        "refusing to mint a replacement key the signed entries "
                        "cannot verify against"
                    )
                entry["seq"] = seq + 1
                entry["prev"] = prev
                entry["key_id"] = self.key_id
                entry["key_source"] = self.key_source
                if self.key_source == "keyring" and self.key_account:
                    entry["key_account"] = self.key_account
                entry["entry_hash"] = signer.sign(_canonical(entry))
                self._chain = (entry["seq"], entry["entry_hash"])
            line = json.dumps(entry, ensure_ascii=False, default=str)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return entry

    def tail(self, n: int = 20) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with self.path.open("r", encoding="utf-8") as fh:
            lines = deque(fh, maxlen=n)
        out = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    def verify(self) -> AuditReport:
        """Check every line's hash-chain link. A line whose content, timestamp or hash
        was changed, a deleted middle line (the ``prev``/``seq`` link breaks) and a
        reordered pair are all reported as broken, with the line number. Deleting
        lines off the tail leaves no trace in the chain itself (the last ``seq`` is
        reported so a caller that knows how many entries there were can notice)."""
        if not self.path.exists():
            return AuditReport(ok=True)
        with self.path.open("r", encoding="utf-8") as fh:
            raw_lines = fh.readlines()
        parsed: list[tuple[dict[str, Any] | None, bool]] = []
        signed_present = False
        for line in raw_lines:
            line = line.strip()
            if not line:
                parsed.append((None, True))
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                parsed.append((None, False))
                continue
            if isinstance(entry, dict) and "entry_hash" in entry:
                signed_present = True
            parsed.append((entry if isinstance(entry, dict) else None, True))
        signer: AuditSigner | None = None
        if signed_present:
            # The switch does not govern verification: signed entries are
            # checked against the key source the log recorded, signing on
            # or off, so turning signing off never orphans an old chain.
            recorded = next(
                (
                    entry
                    for entry, _ in reversed(parsed)
                    if entry is not None and "entry_hash" in entry
                ),
                None,
            )
            signer = self._resolve_signer(create=False, recorded=recorded, has_signed=True)
            if signer is None:
                raise RuntimeError(
                    "no audit signing key is available (injected signer, "
                    f"{_AUDIT_KEY_ENV}, OS keychain or {_key_file_name(self.path)}); "
                    "the signed entries cannot be checked on this machine"
                )
        report = AuditReport(ok=True)
        expected_prev = _ZERO_HASH
        expected_seq: int | None = None
        for number, (entry, is_json) in enumerate(parsed, start=1):
            if entry is None:
                if not is_json:
                    report.corrupt.append({"line": number, "reason": "not valid JSON"})
                elif raw_lines[number - 1].strip():
                    report.corrupt.append({"line": number, "reason": "not a JSON object"})
                continue
            if "entry_hash" not in entry:
                report.unsigned += 1
                continue
            report.checked += 1
            reasons: list[str] = []
            tag = entry.get("entry_hash")
            if not isinstance(tag, str):
                reasons.append("entry_hash must be a string")
            elif signer is not None and not signer.verify(_canonical(entry), tag):
                reasons.append("entry_hash does not match the entry")
            if entry.get("prev") != expected_prev:
                reasons.append("prev does not match the previous entry")
            seq = entry.get("seq")
            if not isinstance(seq, int) or isinstance(seq, bool):
                reasons.append("seq must be an integer")
            elif expected_seq is not None and seq != expected_seq:
                reasons.append(f"seq gap: expected {expected_seq}, found {seq}")
            if reasons:
                report.broken.append({"line": number, "reasons": reasons})
            if isinstance(tag, str):
                expected_prev = tag
            if isinstance(seq, int) and not isinstance(seq, bool):
                expected_seq = seq + 1
                report.last_seq = seq
        report.ok = not report.corrupt and not report.broken
        return report


def _key_file_name(path: Path) -> str:
    return str(path.with_name("audit.key"))


def _main(argv: list[str] | None = None) -> int:
    """``python -m nanomuse.sentinel.audit --verify <path>``: print the verification
    summary and exit non-zero when a line is corrupt or broken."""
    parser = argparse.ArgumentParser(prog="nanomuse.sentinel.audit")
    parser.add_argument("--verify", metavar="PATH", required=True, help="audit log to check")
    args = parser.parse_args(argv)
    path = Path(args.verify)
    if not path.exists():
        print(f"audit verify: cannot verify: audit log not found: {path}")
        return 2
    log = AuditLog(path)
    try:
        report = log.verify()
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"audit verify: cannot verify audit log {path}: {exc}")
        return 2
    print(
        f"audit verify: ok={report.ok} checked={report.checked} "
        f"unsigned={report.unsigned} corrupt={len(report.corrupt)} "
        f"broken={len(report.broken)} last_seq={report.last_seq}"
    )
    for item in report.corrupt:
        print(f"  corrupt line {item['line']}: {item['reason']}")
    for item in report.broken:
        print(f"  broken line {item['line']}: {'; '.join(item['reasons'])}")
    return 0 if report.ok else 1


__all__ = ["AuditLog", "AuditReport", "AuditSigner", "HmacSigner", "channel_of"]


if __name__ == "__main__":
    raise SystemExit(_main())
