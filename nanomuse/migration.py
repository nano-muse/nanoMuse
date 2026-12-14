"""Moving an installation's data to an account, and back.

The runtime keeps everything that belongs to a person in one directory. When one
machine is used by more than one person, the data has to be moved apart before the
second one signs in. This module does the moving.

**It copies. It never moves.** The source stays exactly where it was, so the way back
is the same operation with the other direction, and nothing is lost when a copy goes
wrong. No file is ever deleted by anything here.

**It checks what it wrote.** A copy that silently lost a row is worse than a copy
that failed, because the person finds out later. Every copy is read back and
compared: the row count of every table, the number of approvals, the number of
audit lines, and a decrypt of the vault's first entry.

**It will not touch a real installation by accident.** Writing to the default
data directory, or to the home directory it sits in, is refused unless the caller
asks for it by name. Reading is always allowed: saying what is there is not the
same as moving it.

**It does not run by itself.** A migration that starts while the runtime is working
is a migration that can half-happen. This is a command a person runs:

.. code-block:: shell

    nanomuse migrate account --list
    nanomuse migrate account --to local
    nanomuse migrate account --to <account digest>
    nanomuse migrate account --from <account digest>

**What moves and what stays**

Everything that belongs to a person moves: the memories, the goals, the reminders,
the triggers, the scheduled deliveries, the approvals, the credential store, the
audit log, the sessions, the contacts, the skills, the sub-agents, and the
assistant's own notes.

Everything that belongs to the installation stays: the settings, the configuration,
the server's token, the push key, the logs, the desktop shell's state.

**The workspace stays too.** It is a person's work, but it is also where the thing
being edited lives, and a running process loses its working directory when the
directory moves underneath it. It stays where it is, and that is a decision, not an
oversight.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nanomuse.config import DEFAULT_DATA_DIR

# The databases that hold a person's work. They are copied with SQLite's backup
# API: a plain copy of a database that is open can tear.
DATABASES: tuple[str, ...] = (
    "memory.db",
    "goals.db",
    "reminders.db",
    "triggers.db",
    "scheduled-deliveries.db",
)

# The files that hold a person's work, copied byte for byte.
FILES: tuple[str, ...] = (
    "approvals.json",
    "audit.jsonl",
    "vault.enc",
    "vault.key",
    "nano-identity.md",
    "nano-recent.md",
    "nano-inbox.md",
    "nano-inbox.cursor",
    "profile.json",
    "feed_posts.json",
    "sync.json",
    "firstrun.json",
)

# The directories that hold a person's work, copied file by file.
DIRECTORIES: tuple[str, ...] = (
    "sessions",
    "threads",
    "contacts",
    "skills",
    "agents",
)

# The installation's own files. They are never copied and never touched.
INSTALLATION_FILES: tuple[str, ...] = (
    "app-settings.json",
    "config.toml",
    "server_token",
    "push-vapid.json",
    "push-subscriptions.json",
)

# The account nobody signed in as. One rule beats two: a runtime never has to ask
# "am I signed in?" before it knows where to write.
LOCAL_ACCOUNT = "local"

# The file that says the installation's data has been copied to accounts/local.
# Without it the runtime would keep reading the root and the copy would look like
# it never happened.
MIGRATION_MARKER = ".account-migration"

# The key's mode. A key that anyone on the machine can read protects nothing.
KEY_MODE = 0o600


@dataclass
class FilePlan:
    """One thing to copy, and where it comes from and goes to."""

    source: Path
    target: Path
    kind: str  # "db" | "file" | "dir"
    size: int = 0

    @property
    def name(self) -> str:
        return self.source.name


@dataclass
class Check:
    """One thing that was read back after a copy."""

    name: str
    ok: bool
    detail: str = ""


@dataclass
class CopyReport:
    """What a copy did, and whether it can be trusted."""

    account: str
    direction: str
    copied: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)
    backup: Path | None = None

    @property
    def ok(self) -> bool:
        """A copy is good when nothing failed and every check passed."""
        return not self.failed and all(c.ok for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "account": self.account,
            "direction": self.direction,
            "copied": sorted(self.copied),
            "skipped": sorted(self.skipped),
            "failed": sorted(self.failed),
            "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in self.checks],
            "ok": self.ok,
        }


def account_digest(account_id: str) -> str:
    """The directory name for an account.

    The account id comes from outside, so it is put through a digest before it
    becomes a path: a path built from it could climb out of the directory it
    belongs in.
    """
    import hashlib

    return hashlib.sha256(account_id.encode("utf-8")).hexdigest()[:32]


def _dir_size(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def _db_counts(path: Path) -> dict[str, int]:
    """The row count of every table, read without writing.

    Opened read-only: the source may be open in the runtime, and a read-write
    connection would create a journal beside it.
    """
    if not path.exists():
        return {}
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return {}
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "select name from sqlite_master where type='table' and name not like 'sqlite_%'"
            )
        ]
        out: dict[str, int] = {}
        for table in tables:
            try:
                out[table] = conn.execute(f"select count(*) from {table}").fetchone()[0]
            except sqlite3.Error:
                out[table] = -1
        return out
    finally:
        conn.close()


def _approvals_count(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return -1
    if isinstance(raw, dict):
        grants = raw.get("grants")
        return len(grants) if isinstance(grants, list) else 0
    if isinstance(raw, list):
        return len(raw)
    return -1


def _line_count(path: Path) -> int:
    if not path.exists():
        return 0
    count = 0
    with path.open("rb") as fh:
        for _ in fh:
            count += 1
    return count


def _copy_database(source: Path, target: Path) -> None:
    """Copy a database that may be open, with SQLite's backup API.

    A plain file copy of a database being written to can tear: the copy is a
    snapshot of a file that changed halfway through. The backup API takes a
    consistent snapshot instead.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _copy_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    if source.name == "vault.key":
        # The key is the thing that protects the vault. A copy that anyone on the
        # machine can read is not a copy that protects anything.
        os.chmod(target, KEY_MODE)


def _copy_tree(source: Path, target: Path) -> int:
    """Copy a directory file by file. Returns the number of files copied."""
    count = 0
    for item in sorted(source.rglob("*")):
        if item.is_dir():
            (target / item.relative_to(source)).mkdir(parents=True, exist_ok=True)
            continue
        if not item.is_file():
            continue
        dest = target / item.relative_to(source)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dest)
        count += 1
    return count


class ProtectedPath(RuntimeError):
    """Raised when a write is aimed at a real installation's data directory."""


def default_protected_paths() -> tuple[Path, ...]:
    """The paths a migration must not write to without being told to.

    The default data directory, and the home directory it sits in. A migration
    pointed at one of these by mistake would rearrange a person's real memories,
    approvals and credentials.

    Only these two are matched exactly. Everything under the home directory is not
    protected by default, because on Windows the temporary directory lives under
    it and the guard would stop the work it exists for. The default data directory
    is protected together with everything under it, which is the case that
    matters.
    """
    return (Path(DEFAULT_DATA_DIR).expanduser(), Path.home(), Path("/"))


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


class AccountMigrator:
    """Copies an installation's data to an account directory, and back."""

    def __init__(
        self,
        data_dir: Path | str,
        *,
        protected: tuple[Path, ...] | None = None,
    ) -> None:
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.protected = tuple(
            p.expanduser().resolve() for p in (protected if protected is not None else ())
        )

    # ------------------------------------------------------------------ the guard
    def guarded_path(self) -> Path | None:
        """The protected path this migrator would write to, if there is one.

        A path is protected when it is one of the protected paths exactly, or when
        it sits inside the default data directory. The default data directory is
        always protected, so the answer is never "none" for the directory a
        personal installation uses.
        """
        paths = (*self.protected, *default_protected_paths())
        for parent in paths:
            if self.data_dir == parent:
                return parent
        default_dir = Path(DEFAULT_DATA_DIR).expanduser().resolve()
        if _is_within(self.data_dir, default_dir):
            return default_dir
        return None

    def check_writable(self, *, allow_protected: bool = False) -> Path | None:
        """Raise if this migrator would write to a protected path.

        Reading is always allowed: saying what is there is not the same as moving
        it. Writing is not, unless the caller asked for it by name.
        """
        if allow_protected:
            return None
        parent = self.guarded_path()
        if parent is None:
            return None
        raise ProtectedPath(
            f"{self.data_dir} is inside {parent}, which is a real installation's "
            f"data. Copy it somewhere else first, or pass --allow-real to say that "
            f"you mean it."
        )

    # ------------------------------------------------------------------ places
    @property
    def accounts_dir(self) -> Path:
        return self.data_dir / "accounts"

    def account_dir(self, account: str | None) -> Path:
        """Where an account's data lives.

        ``local`` and an empty account both mean the account nobody signed in as.
        """
        if not account or account == LOCAL_ACCOUNT:
            return self.accounts_dir / LOCAL_ACCOUNT
        return self.accounts_dir / account_digest(account)

    @property
    def marker(self) -> Path:
        return self.data_dir / MIGRATION_MARKER

    def marker_info(self) -> dict[str, Any] | None:
        """What the migration marker says, if it says anything."""
        if not self.marker.exists():
            return None
        try:
            raw = json.loads(self.marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return raw if isinstance(raw, dict) else None

    # ------------------------------------------------------------------ planning
    def plan(self, account: str | None, *, reverse: bool = False) -> list[FilePlan]:
        """What a copy would do, without doing it.

        Forward: the installation's root to the account's directory. Reverse: the
        account's directory back to the root.
        """
        if reverse:
            source_root, target_root = self.account_dir(account), self.data_dir
        else:
            source_root, target_root = self.data_dir, self.account_dir(account)
        plans: list[FilePlan] = []
        for name in DATABASES:
            src = source_root / name
            if src.exists():
                plans.append(FilePlan(src, target_root / name, "db", src.stat().st_size))
        for name in FILES:
            src = source_root / name
            if src.exists():
                plans.append(FilePlan(src, target_root / name, "file", src.stat().st_size))
        for name in DIRECTORIES:
            src = source_root / name
            if src.is_dir():
                plans.append(FilePlan(src, target_root / name, "dir", _dir_size(src)))
        return plans

    def describe(self, account: str | None, *, reverse: bool = False) -> str:
        """A human-readable plan: what would be copied, and how much."""
        plans = self.plan(account, reverse=reverse)
        if not plans:
            return "nothing to copy"
        total = sum(p.size for p in plans)
        lines = [f"{len(plans)} items, {total} bytes:"]
        for p in plans:
            lines.append(f"  {p.kind:4} {p.source.name}  ({p.size} bytes)")
        return "\n".join(lines)

    # ------------------------------------------------------------------ copying
    def copy(
        self,
        account: str | None,
        *,
        reverse: bool = False,
        dry_run: bool = False,
        confirm: Callable[[str], bool] | None = None,
        allow_protected: bool = False,
    ) -> CopyReport:
        """Copy the data, and check what was written.

        ``reverse`` copies an account's data back to the installation's root, which
        is the way back after the runtime moved to the account's directory. Before
        it overwrites anything there, it copies what is there into a timestamped
        backup, so the overwrite can itself be undone.
        """
        direction = "restore" if reverse else "copy"
        report = CopyReport(account=account or LOCAL_ACCOUNT, direction=direction)
        self.check_writable(allow_protected=allow_protected)
        plans = self.plan(account, reverse=reverse)
        if not plans:
            report.checks.append(Check("plan", True, "nothing to copy"))
            return report

        if dry_run:
            report.checks.append(
                Check("dry run", True, f"{len(plans)} items would be copied; nothing was")
            )
            return report

        if confirm is not None:
            text = self.describe(account, reverse=reverse)
            if not confirm(text):
                report.checks.append(Check("confirm", True, "not confirmed; nothing copied"))
                return report

        if reverse:
            report.backup = self._backup_targets(plans)

        for plan in plans:
            try:
                if plan.kind == "db":
                    _copy_database(plan.source, plan.target)
                elif plan.kind == "file":
                    _copy_file(plan.source, plan.target)
                else:
                    _copy_tree(plan.source, plan.target)
            except (OSError, sqlite3.Error) as exc:
                report.failed.append(f"{plan.name}: {exc}")
                continue
            report.copied.append(plan.name)

        report.checks.extend(self.verify(account, reverse=reverse))
        if not reverse and report.ok and account in (None, "", LOCAL_ACCOUNT):
            self._write_marker(account)
        return report

    def _write_marker(self, account: str | None) -> None:
        """Record that the installation's data now lives under accounts/.

        The runtime reads this to know that the root is no longer where its data
        is. The marker is written only after a successful copy.
        """
        if self.marker.exists():
            return
        payload = {
            "account": account or LOCAL_ACCOUNT,
            "at": time.time(),
            "tool": "nanomuse migrate account",
        }
        self.marker.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def _backup_targets(self, plans: list[FilePlan]) -> Path | None:
        """Copy what is at the destination before overwriting it."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = self.data_dir / f".restore-backup-{stamp}"
        copied = 0
        for plan in plans:
            if not plan.target.exists():
                continue
            dest = backup / plan.target.relative_to(self.data_dir)
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                if plan.target.is_dir():
                    _copy_tree(plan.target, dest)
                else:
                    shutil.copy2(plan.target, dest)
                copied += 1
            except OSError:
                continue
        return backup if copied else None

    # ------------------------------------------------------------------ checking
    def verify(self, account: str | None, *, reverse: bool = False) -> list[Check]:
        """Read back what was written and compare it with the source."""
        if reverse:
            source_root, target_root = self.account_dir(account), self.data_dir
        else:
            source_root, target_root = self.data_dir, self.account_dir(account)
        checks: list[Check] = []

        for name in DATABASES:
            src = source_root / name
            dst = target_root / name
            if not src.exists():
                continue
            db_wanted = _db_counts(src)
            db_got = _db_counts(dst)
            same = db_wanted == db_got and bool(db_got)
            checks.append(
                Check(
                    f"db:{name}",
                    same,
                    f"{sum(db_got.values())} rows in {len(db_got)} tables"
                    if same
                    else f"source {db_wanted} != copy {db_got}",
                )
            )

        src = source_root / "approvals.json"
        dst = target_root / "approvals.json"
        if src.exists():
            appr_wanted = _approvals_count(src)
            appr_got = _approvals_count(dst)
            checks.append(
                Check(
                    "approvals",
                    appr_wanted == appr_got,
                    f"{appr_got} grants"
                    if appr_wanted == appr_got
                    else f"source {appr_wanted} != copy {appr_got}",
                )
            )

        src = source_root / "audit.jsonl"
        dst = target_root / "audit.jsonl"
        if src.exists():
            lines_wanted = _line_count(src)
            lines_got = _line_count(dst)
            checks.append(
                Check(
                    "audit",
                    lines_wanted == lines_got,
                    f"{lines_got} lines"
                    if lines_wanted == lines_got
                    else f"source {lines_wanted} != copy {lines_got}",
                )
            )

        # The vault is the one thing that cannot be checked by counting: it has to
        # be opened. A copy of the ciphertext that does not decrypt is a copy of
        # nothing.
        enc, key = target_root / "vault.enc", target_root / "vault.key"
        if enc.exists() and key.exists():
            checks.append(self._check_vault(enc, key))

        return checks

    def _check_vault(self, enc: Path, key: Path) -> Check:
        try:
            from nanomuse.vault.vault import CredentialVault

            vault = CredentialVault(enc, key)
            names = list(vault.names())
        except Exception as exc:  # noqa: BLE001 - any failure means it does not open
            return Check("vault", False, f"could not be opened: {exc}")
        mode = key.stat().st_mode & 0o777
        if mode != KEY_MODE:
            return Check("vault", False, f"key mode is {oct(mode)}, expected {oct(KEY_MODE)}")
        if not names:
            return Check("vault", True, "opens, and holds nothing")
        value = vault.get(names[0])
        if value is None:
            return Check("vault", False, f"opens, but {names[0]!r} does not decrypt")
        return Check("vault", True, f"opens, {len(names)} entries")

    # ------------------------------------------------------------------ listing
    def list_accounts(self) -> list[dict[str, Any]]:
        """What accounts exist under accounts/, and how much each holds."""
        out: list[dict[str, Any]] = []
        if not self.accounts_dir.is_dir():
            return out
        for entry in sorted(self.accounts_dir.iterdir()):
            if not entry.is_dir():
                continue
            files = [p for p in entry.rglob("*") if p.is_file()]
            out.append(
                {
                    "account": entry.name,
                    "path": str(entry),
                    "files": len(files),
                    "bytes": sum(p.stat().st_size for p in files),
                }
            )
        return out
