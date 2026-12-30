"""The migration between an installation's data and an account's data.

The rules these tests hold it to:

- it copies, it never moves: the source stays where it was
- it never deletes anything
- it checks what it wrote, and says so when a check fails
- it leaves the installation's own files alone
- it leaves the workspace alone
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from nanomuse.migration import (
    DATABASES,
    FILES,
    INSTALLATION_FILES,
    LOCAL_ACCOUNT,
    AccountMigrator,
    account_digest,
)

# ------------------------------------------------------------------ a fake installation


def _write_db(path: Path, table: str, rows: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE IF NOT EXISTS {table} (id INTEGER PRIMARY KEY, v TEXT)")
    for i in range(rows):
        conn.execute(f"INSERT INTO {table} (v) VALUES (?)", (f"row-{i}",))
    conn.commit()
    conn.close()


def _write_vault(data_dir: Path) -> None:
    from nanomuse.vault.vault import CredentialVault

    vault = CredentialVault(data_dir / "vault.enc", data_dir / "vault.key")
    vault.set("LLM_API_KEY", "sk-test-value")


def make_installation(root: Path) -> Path:
    """A data directory that looks like a real one: a person's work and the
    installation's own files, side by side."""
    data_dir = root / ".nanomuse"
    data_dir.mkdir(parents=True, exist_ok=True)

    _write_db(data_dir / "memory.db", "memories", 3)
    _write_db(data_dir / "goals.db", "goals", 2)
    _write_db(data_dir / "reminders.db", "reminders", 1)
    _write_db(data_dir / "triggers.db", "triggers", 0)
    _write_db(data_dir / "scheduled-deliveries.db", "scheduled_deliveries", 4)

    (data_dir / "approvals.json").write_text(
        json.dumps({"version": 1, "grants": [{"key": "shell"}, {"key": "email"}]}),
        encoding="utf-8",
    )
    (data_dir / "audit.jsonl").write_text('{"a":1}\n{"a":2}\n{"a":3}\n', encoding="utf-8")
    (data_dir / "nano-identity.md").write_text("# I am called Muse\n", encoding="utf-8")
    (data_dir / "nano-recent.md").write_text("we spoke on Tuesday\n", encoding="utf-8")
    (data_dir / "nano-inbox.md").write_text("a message\n", encoding="utf-8")
    (data_dir / "nano-inbox.cursor").write_text("42", encoding="utf-8")
    (data_dir / "profile.json").write_text('{"name":"a person"}', encoding="utf-8")
    (data_dir / "feed_posts.json").write_text('[{"post":"one"}]', encoding="utf-8")
    (data_dir / "sync.json").write_text('{"cursor":"9"}', encoding="utf-8")
    (data_dir / "firstrun.json").write_text('{"seen":true}', encoding="utf-8")
    _write_vault(data_dir)

    sessions = data_dir / "sessions"
    sessions.mkdir(exist_ok=True)
    (sessions / "s1.json").write_text('{"id":"s1"}', encoding="utf-8")
    (sessions / "s2.json").write_text('{"id":"s2"}', encoding="utf-8")

    # the installation's own files: these must never be copied
    (data_dir / "app-settings.json").write_text('{"model":"x"}', encoding="utf-8")
    (data_dir / "config.toml").write_text("key = 'value'\n", encoding="utf-8")
    (data_dir / "server_token").write_text("secret-token\n", encoding="utf-8")
    (data_dir / "push-vapid.json").write_text('{"k":"v"}', encoding="utf-8")
    (data_dir / "logs").mkdir(exist_ok=True)
    (data_dir / "logs" / "run.log").write_text("log line\n", encoding="utf-8")

    # the workspace: a decision, not an oversight
    (data_dir / "workspace").mkdir(exist_ok=True)
    (data_dir / "workspace" / "draft.md").write_text("a draft\n", encoding="utf-8")

    # something that is not the runtime's at all
    (data_dir / "someone-elses-script.py").write_text("print('hi')\n", encoding="utf-8")
    return data_dir


@pytest.fixture()
def installation(tmp_path: Path) -> Path:
    return make_installation(tmp_path)


# ------------------------------------------------------------------ planning


def test_the_plan_covers_the_persons_data(installation: Path) -> None:
    plan = AccountMigrator(installation).plan(LOCAL_ACCOUNT)
    names = {p.name for p in plan}
    for name in DATABASES:
        assert name in names, f"{name} should be copied"
    assert "approvals.json" in names
    assert "audit.jsonl" in names
    assert "vault.enc" in names and "vault.key" in names
    assert "nano-identity.md" in names
    assert "sessions" in names


def test_the_plan_leaves_the_installations_files_alone(installation: Path) -> None:
    plan = AccountMigrator(installation).plan(LOCAL_ACCOUNT)
    names = {p.name for p in plan}
    for name in INSTALLATION_FILES:
        assert name not in names, f"{name} belongs to the installation"
    assert "logs" not in names
    assert "someone-elses-script.py" not in names


def test_the_plan_leaves_the_workspace_alone(installation: Path) -> None:
    """The workspace stays: a decision, not an oversight."""
    plan = AccountMigrator(installation).plan(LOCAL_ACCOUNT)
    assert "workspace" not in {p.name for p in plan}


def test_the_account_directory_is_a_digest_of_the_account_id(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    path = migrator.account_dir("acct-1")
    assert path.parent == migrator.accounts_dir
    assert path.name == account_digest("acct-1")
    assert len(path.name) == 32


def test_an_account_id_cannot_climb_out_of_the_accounts_directory(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    path = migrator.account_dir("../../etc")
    assert path.parent == migrator.accounts_dir


def test_local_is_its_own_directory(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    assert migrator.account_dir(LOCAL_ACCOUNT).name == LOCAL_ACCOUNT
    assert migrator.account_dir(None).name == LOCAL_ACCOUNT
    assert migrator.account_dir("").name == LOCAL_ACCOUNT


# ------------------------------------------------------------------ copying


def test_copying_moves_nothing_and_deletes_nothing(installation: Path) -> None:
    migrator = AccountMigrator(installation)

    def root_entries() -> list[str]:
        # the marker and accounts/ are the migration's own doing
        return sorted(
            p.name
            for p in installation.iterdir()
            if p.name not in (migrator.marker.name, migrator.accounts_dir.name)
        )

    before = root_entries()
    report = migrator.copy(LOCAL_ACCOUNT)
    assert report.ok, report.to_dict()
    assert root_entries() == before
    for name in ("memory.db", "goals.db", "approvals.json", "vault.enc", "vault.key"):
        assert (installation / name).exists(), f"{name} must still be there after a copy"


def test_the_copy_is_complete(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    report = migrator.copy(LOCAL_ACCOUNT)
    assert report.ok, report.to_dict()
    dest = migrator.account_dir(LOCAL_ACCOUNT)
    for name in DATABASES + FILES:
        assert (dest / name).exists(), f"{name} was not copied"
    assert (dest / "sessions" / "s1.json").exists()
    assert (dest / "sessions" / "s2.json").exists()


def test_the_copy_is_checked(installation: Path) -> None:
    """Every copy is read back: the counts of the databases, the approvals, the
    audit lines and the vault."""
    migrator = AccountMigrator(installation)
    report = migrator.copy(LOCAL_ACCOUNT)
    names = {c.name for c in report.checks}
    assert "db:memory.db" in names
    assert "db:goals.db" in names
    assert "approvals" in names
    assert "audit" in names
    assert "vault" in names
    assert all(c.ok for c in report.checks), [c for c in report.checks if not c.ok]


def test_a_failed_check_is_reported_as_a_failure(installation: Path) -> None:
    """A copy that lost a row must not report success.

    The copy itself is good here. What is checked is the check: when the copy and
    the source disagree afterwards, the verification has to say so.
    """
    migrator = AccountMigrator(installation)
    migrator.copy(LOCAL_ACCOUNT)
    dest = migrator.account_dir(LOCAL_ACCOUNT)
    _write_db(dest / "memory.db", "memories", 99)  # the copy is replaced afterwards
    checks = migrator.verify(LOCAL_ACCOUNT)
    failed = [c for c in checks if not c.ok]
    assert failed and failed[0].name == "db:memory.db"


def test_the_vault_key_keeps_its_mode(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    migrator.copy(LOCAL_ACCOUNT)
    key = migrator.account_dir(LOCAL_ACCOUNT) / "vault.key"
    assert key.stat().st_mode & 0o777 == 0o600


def test_the_vault_opens_after_the_copy(installation: Path) -> None:
    from nanomuse.vault.vault import CredentialVault

    migrator = AccountMigrator(installation)
    migrator.copy(LOCAL_ACCOUNT)
    dest = migrator.account_dir(LOCAL_ACCOUNT)
    vault = CredentialVault(dest / "vault.enc", dest / "vault.key")
    assert vault.get("LLM_API_KEY") == "sk-test-value"


def test_copying_twice_is_the_same_as_copying_once(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    first = migrator.copy(LOCAL_ACCOUNT)
    second = migrator.copy(LOCAL_ACCOUNT)
    assert first.ok and second.ok
    assert second.copied == first.copied
    assert second.ok


def test_an_unconfirmed_copy_does_nothing(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    report = migrator.copy(LOCAL_ACCOUNT, confirm=lambda text: False)
    assert not migrator.account_dir(LOCAL_ACCOUNT).exists()
    assert report.copied == []


def test_a_dry_run_copies_nothing(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    migrator.copy(LOCAL_ACCOUNT, dry_run=True)
    assert not migrator.account_dir(LOCAL_ACCOUNT).exists()


def test_the_marker_is_written_only_after_a_good_copy(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    assert migrator.marker_info() is None
    migrator.copy(LOCAL_ACCOUNT)
    info = migrator.marker_info()
    assert info is not None
    assert info["account"] == LOCAL_ACCOUNT


def test_the_marker_is_not_written_when_the_copy_failed(installation: Path) -> None:
    """The marker says the data now lives under accounts/. It must not be written
    by a copy that did not work."""
    migrator = AccountMigrator(installation)
    dest = migrator.account_dir(LOCAL_ACCOUNT)
    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o500)  # the copy cannot write into it
    try:
        report = migrator.copy(LOCAL_ACCOUNT)
    finally:
        os.chmod(dest, 0o700)
    assert not report.ok
    assert report.failed
    assert migrator.marker_info() is None


def test_a_database_that_is_open_is_copied_consistently(installation: Path) -> None:
    """The backup API takes a snapshot; a plain copy of a file being written to
    can tear."""
    conn = sqlite3.connect(installation / "memory.db")
    try:
        conn.execute("INSERT INTO memories (v) VALUES ('live')")
        conn.commit()
        migrator = AccountMigrator(installation)
        report = migrator.copy(LOCAL_ACCOUNT)
        assert report.ok, report.to_dict()
        dest = migrator.account_dir(LOCAL_ACCOUNT) / "memory.db"
        check = sqlite3.connect(f"file:{dest}?mode=ro", uri=True)
        try:
            rows = check.execute("select count(*) from memories").fetchone()[0]
        finally:
            check.close()
        assert rows == 4
    finally:
        conn.close()


# ------------------------------------------------------------------ the way back


def test_restoring_copies_the_accounts_data_back(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    migrator.copy(LOCAL_ACCOUNT)
    # the installation's data changes after the copy, as it would in real life
    _write_db(installation / "memory.db", "memories", 99)
    report = migrator.copy(LOCAL_ACCOUNT, reverse=True)
    assert report.ok, report.to_dict()
    conn = sqlite3.connect(f"file:{installation / 'memory.db'}?mode=ro", uri=True)
    try:
        rows = conn.execute("select count(*) from memories").fetchone()[0]
    finally:
        conn.close()
    assert rows == 3, "the account's data should be back"


def test_restoring_backs_up_what_it_overwrites(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    migrator.copy(LOCAL_ACCOUNT)
    _write_db(installation / "memory.db", "memories", 99)
    report = migrator.copy(LOCAL_ACCOUNT, reverse=True)
    assert report.backup is not None
    assert report.backup.exists()
    assert (report.backup / "memory.db").exists()


def test_restoring_leaves_the_accounts_copy_in_place(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    migrator.copy(LOCAL_ACCOUNT)
    migrator.copy(LOCAL_ACCOUNT, reverse=True)
    dest = migrator.account_dir(LOCAL_ACCOUNT)
    assert (dest / "memory.db").exists()
    assert (dest / "vault.enc").exists()


def test_restoring_does_not_touch_the_installations_files(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    migrator.copy(LOCAL_ACCOUNT)
    (installation / "app-settings.json").write_text('{"model":"changed"}', encoding="utf-8")
    (installation / "server_token").write_text("other-token\n", encoding="utf-8")
    migrator.copy(LOCAL_ACCOUNT, reverse=True)
    assert json.loads((installation / "app-settings.json").read_text())["model"] == "changed"
    assert (installation / "server_token").read_text() == "other-token\n"


def test_restoring_does_not_touch_the_workspace(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    migrator.copy(LOCAL_ACCOUNT)
    migrator.copy(LOCAL_ACCOUNT, reverse=True)
    assert (installation / "workspace" / "draft.md").exists()


# ------------------------------------------------------------------ listing


def test_listing_shows_the_accounts_and_how_much_each_holds(installation: Path) -> None:
    migrator = AccountMigrator(installation)
    migrator.copy(LOCAL_ACCOUNT)
    accounts = migrator.list_accounts()
    assert [a["account"] for a in accounts] == [LOCAL_ACCOUNT]
    assert accounts[0]["files"] > 0
    assert accounts[0]["bytes"] > 0


def test_listing_an_empty_installation_is_empty(installation: Path) -> None:
    assert AccountMigrator(installation).list_accounts() == []


def test_describing_the_plan_says_what_would_move(installation: Path) -> None:
    text = AccountMigrator(installation).describe(LOCAL_ACCOUNT)
    assert "memory.db" in text
    assert "bytes" in text


# ------------------------------------------------------------------ the guard


def test_a_real_installations_data_directory_is_refused(tmp_path: Path) -> None:
    """Pointed at the real one by mistake, the migration must refuse to run."""
    from nanomuse.config import DEFAULT_DATA_DIR
    from nanomuse.migration import ProtectedPath

    migrator = AccountMigrator(DEFAULT_DATA_DIR)
    with pytest.raises(ProtectedPath) as exc:
        migrator.copy(LOCAL_ACCOUNT)
    assert str(DEFAULT_DATA_DIR) in str(exc.value)


def test_the_home_directory_is_refused() -> None:
    from nanomuse.migration import ProtectedPath

    migrator = AccountMigrator(Path.home())
    with pytest.raises(ProtectedPath):
        migrator.copy(LOCAL_ACCOUNT)


def test_a_directory_inside_the_real_one_is_refused() -> None:
    """Not only the directory itself: anything under it."""
    from nanomuse.config import DEFAULT_DATA_DIR
    from nanomuse.migration import ProtectedPath

    migrator = AccountMigrator(DEFAULT_DATA_DIR / "accounts" / "local")
    with pytest.raises(ProtectedPath):
        migrator.copy(LOCAL_ACCOUNT)


def test_the_root_is_refused() -> None:
    from nanomuse.migration import ProtectedPath

    migrator = AccountMigrator("/")
    with pytest.raises(ProtectedPath):
        migrator.copy(LOCAL_ACCOUNT)


def test_a_refused_copy_writes_nothing(tmp_path: Path) -> None:
    """The guard is checked before anything is written."""
    from nanomuse.config import DEFAULT_DATA_DIR
    from nanomuse.migration import ProtectedPath

    migrator = AccountMigrator(DEFAULT_DATA_DIR)
    with pytest.raises(ProtectedPath):
        migrator.copy(LOCAL_ACCOUNT)
    # the real directory has no accounts/ from this call
    assert not (DEFAULT_DATA_DIR / "accounts" / "local" / ".account-migration").exists()


def test_the_refusal_can_be_asked_for_by_name(tmp_path: Path) -> None:
    """There is a way through, and it has to be said out loud."""
    from nanomuse.config import DEFAULT_DATA_DIR
    from nanomuse.migration import ProtectedPath

    migrator = AccountMigrator(DEFAULT_DATA_DIR)
    # without the flag it is refused
    with pytest.raises(ProtectedPath):
        migrator.copy(LOCAL_ACCOUNT)
    # with it, the guard stands down
    assert migrator.check_writable(allow_protected=True) is None


def test_a_temporary_directory_is_not_refused(tmp_path: Path) -> None:
    """The guard must not stop the work it exists for."""
    migrator = AccountMigrator(tmp_path)
    assert migrator.guarded_path() is None
    report = migrator.copy(LOCAL_ACCOUNT)
    assert report.ok, report.to_dict()


def test_a_temporary_directory_under_a_temporary_home_is_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard follows the default data directory, not the whole home directory.

    On Windows the temporary directory lives under the home directory, so a guard
    that covered all of it would stop the work it exists for.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr("nanomuse.migration.DEFAULT_DATA_DIR", home / ".nanomuse")
    migrator = AccountMigrator(tmp_path / "somewhere-else")
    assert migrator.guarded_path() is None


def test_reading_a_real_directory_is_allowed() -> None:
    """Saying what is there is not the same as moving it."""
    from nanomuse.config import DEFAULT_DATA_DIR

    migrator = AccountMigrator(DEFAULT_DATA_DIR)
    migrator.plan(LOCAL_ACCOUNT)  # does not raise
    migrator.describe(LOCAL_ACCOUNT)  # does not raise
    migrator.list_accounts()  # does not raise


def test_a_restoration_into_a_real_directory_is_refused() -> None:
    """The way back writes to the root, so it is guarded as well."""
    from nanomuse.config import DEFAULT_DATA_DIR
    from nanomuse.migration import ProtectedPath

    migrator = AccountMigrator(DEFAULT_DATA_DIR)
    with pytest.raises(ProtectedPath):
        migrator.copy(LOCAL_ACCOUNT, reverse=True)
