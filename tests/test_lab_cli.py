"""The lab's command line.

Every test here runs against a directory under /tmp. The lab is unlocked and
locked inside those directories and nowhere else: the tests never touch the
daily installation, and they never start a process.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nanomuse.cli import app
from nanomuse.lab import (
    ApprovalCard,
    ApprovalScope,
    LabBoundary,
    LabGrants,
    Verdict,
    is_temporary,
    lab_preflight,
)

DAILY = Path.home() / ".nanomuse"
DAILY_WORKSPACE = Path.home() / "workspace"
runner = CliRunner()


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    """A lab root under /tmp.

    ``tmp_path`` is under /tmp on every platform the tests run on; the check
    below makes sure of it rather than assuming it.
    """
    assert is_temporary(tmp_path), f"the test directory must be under /tmp, not {tmp_path}"
    return tmp_path / "nanomuse-lab"


def unlock(root: Path, confirm: str | None = None) -> object:
    return runner.invoke(
        app,
        ["lab", "unlock", "--lab-root", str(root), *(["--confirm", confirm] if confirm else [])],
    )


# ------------------------------------------------------------------ the root is printed first


def test_unlock_prints_the_absolute_root_before_anything_else(root: Path) -> None:
    """Whoever runs this sees which lab they are about to touch."""
    result = unlock(root, confirm=str(root))
    assert result.exit_code == 0
    assert str(root.resolve()) in result.output.replace("\n", "")
    flat = result.output.replace("\n", "")
    assert flat.index(str(root.resolve())) < flat.index("unlocked")


def test_status_prints_the_absolute_root(root: Path) -> None:
    result = runner.invoke(app, ["lab", "status", "--lab-root", str(root)])
    assert result.exit_code == 0
    assert str(root.resolve()) in result.output.replace("\n", "")


def test_the_root_is_printed_even_when_the_unlock_is_refused() -> None:
    """A refusal still says which lab it was about."""
    outside = Path.home() / "not-temporary-lab"
    result = unlock(outside, confirm=str(outside))
    assert result.exit_code != 0
    assert str(outside.resolve()) in result.output.replace("\n", "")


# ------------------------------------------------------------------ a lab outside /tmp is refused


def test_a_lab_outside_a_temporary_directory_is_refused() -> None:
    """Only a temporary root can be unlocked."""
    outside = Path.home() / "not-temporary-lab"
    result = unlock(outside, confirm=str(outside))
    assert result.exit_code != 0
    assert "not under a temporary directory" in result.output.replace("\n", " ")
    assert not (outside / "data" / "lab.json").exists()


def test_the_daily_installation_cannot_be_unlocked(root: Path) -> None:
    """The daily installation is not a temporary directory."""
    result = unlock(DAILY, confirm=str(DAILY))
    assert result.exit_code != 0
    assert "not under a temporary directory" in result.output.replace("\n", " ")


def test_a_lab_root_is_required() -> None:
    """There is no default, for the same reason the migration tool has none."""
    result = runner.invoke(app, ["lab", "unlock"])
    assert result.exit_code != 0


# ------------------------------------------------------------------ the confirmation


def test_unlocking_asks_for_the_absolute_path(root: Path) -> None:
    """A slip does not unlock the wrong lab."""
    result = unlock(root, confirm="/somewhere/else")
    assert result.exit_code != 0
    assert "does not match" in result.output.replace("\n", " ")
    assert not (root / "data" / "lab.json").exists()


def test_unlocking_with_the_right_path_works(root: Path) -> None:
    result = unlock(root, confirm=str(root.resolve()))
    assert result.exit_code == 0
    assert (root / "data" / "lab.json").exists()


def test_the_lock_takes_the_unlock_back(root: Path) -> None:
    unlock(root, confirm=str(root.resolve()))
    result = runner.invoke(app, ["lab", "lock", "--lab-root", str(root)])
    assert result.exit_code == 0
    assert not (root / "data" / "lab.json").exists()


def test_the_status_says_whether_the_lab_is_unlocked(root: Path) -> None:
    locked = runner.invoke(app, ["lab", "status", "--lab-root", str(root)])
    assert "locked" in locked.output.replace("\n", " ")
    unlock(root, confirm=str(root.resolve()))
    unlocked = runner.invoke(app, ["lab", "status", "--lab-root", str(root)])
    assert "unlocked" in unlocked.output.replace("\n", " ")


# ------------------------------------------------------------------ the vault stays in the lab


def test_a_configuration_that_points_at_the_daily_data_directory_is_refused(root: Path) -> None:
    """The environment being right is not enough on its own."""
    data = root / "data"
    data.mkdir(parents=True)
    (data / "config.toml").write_text(f'data_dir = "{DAILY}"\n', encoding="utf-8")
    result = unlock(root, confirm=str(root.resolve()))
    assert result.exit_code != 0
    assert "data_dir" in result.output.replace("\n", " ")
    assert not (data / "lab.json").exists()


def test_a_configuration_that_names_the_daily_vault_is_refused(root: Path) -> None:
    """Naming the daily vault outright is refused too."""
    data = root / "data"
    data.mkdir(parents=True)
    (data / "config.toml").write_text(
        f'[agent]\nworkspace = "{DAILY_WORKSPACE}"\n', encoding="utf-8"
    )
    result = unlock(root, confirm=str(root.resolve()))
    assert result.exit_code != 0
    assert "agent.workspace" in result.output.replace("\n", " ")


def test_a_configuration_with_an_extra_root_in_the_home_directory_is_refused(
    root: Path,
) -> None:
    """An extra root would let the file tool reach outside the lab."""
    data = root / "data"
    data.mkdir(parents=True)
    (data / "config.toml").write_text(
        f'[agent]\nextra_roots = ["{Path.home() / "Documents"}"]\n', encoding="utf-8"
    )
    result = unlock(root, confirm=str(root.resolve()))
    assert result.exit_code != 0
    assert "agent.extra_roots[0]" in result.output.replace("\n", " ")


def test_a_configuration_that_points_the_audit_log_at_the_daily_one_is_refused(root: Path) -> None:
    """The audit log would be the daily one, and it would be written to."""
    data = root / "data"
    data.mkdir(parents=True)
    (data / "config.toml").write_text(
        f'[sentinel]\naudit_file = "{DAILY / "audit.jsonl"}"\n', encoding="utf-8"
    )
    result = unlock(root, confirm=str(root.resolve()))
    assert result.exit_code != 0
    assert "sentinel.audit_file" in result.output.replace("\n", " ")


def test_the_vault_cannot_be_pointed_at_the_daily_one(root: Path) -> None:
    """The vault's path follows the data directory, so it cannot be the daily one."""
    from nanomuse.config import Settings

    settings = Settings(data_dir=root.resolve() / "data")
    assert settings.vault_file == root.resolve() / "data" / "vault.enc"
    assert settings.vault_file != DAILY / "vault.enc"


def test_an_environment_that_points_at_the_daily_data_directory_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The environment is checked the same way."""
    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(DAILY))
    result = unlock(root, confirm=str(root.resolve()))
    assert result.exit_code != 0
    assert "NANOMUSE_DATA_DIR" in result.output.replace("\n", " ")


def test_an_environment_that_points_at_the_daily_configuration_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A daily configuration in the environment is not the lab's."""
    monkeypatch.setenv("NANOMUSE_CONFIG", str(DAILY / "config.toml"))
    result = unlock(root, confirm=str(root.resolve()))
    assert result.exit_code != 0
    assert "NANOMUSE_CONFIG" in result.output.replace("\n", " ")


def test_the_labs_own_environment_is_accepted(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lab's own variables pass."""
    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(root.resolve() / "data"))
    monkeypatch.setenv("NANOMUSE_CONFIG", str(root.resolve() / "data" / "config.toml"))
    result = unlock(root, confirm=str(root.resolve()))
    assert result.exit_code == 0


def test_the_vault_is_under_the_labs_own_data(root: Path) -> None:
    """After an unlock, the vault the lab would use is its own."""
    from nanomuse.config import Settings

    unlock(root, confirm=str(root.resolve()))
    settings = Settings(data_dir=root.resolve() / "data")
    assert settings.vault_file == (root.resolve() / "data" / "vault.enc")
    assert settings.vault_key_file == (root.resolve() / "data" / "vault.key")
    assert settings.vault_file != DAILY / "vault.enc"


# ------------------------------------------------------------------ the six hard stops


def test_the_six_hard_stops_hold_even_when_the_lab_is_unlocked(root: Path) -> None:
    """Six kinds of action, each approved on its own, unlocked or not."""
    boundary = LabBoundary(root, daily_data_dir=DAILY)
    cases = {
        "the daily memories": {"path": DAILY / "memory.db"},
        "the daily vault": {"path": DAILY / "vault.enc", "credentials": True},
        "the daily sessions": {"path": DAILY / "sessions" / "s1.json"},
        "the home directory": {"path": Path.home()},
        "a deletion": {"path": root / "workspace" / "a.md", "destructive": True},
        "the shell": {"risk_sensitive": True},
        "sending data out": {"egress": True},
        "a credential": {"credentials": True},
    }
    for unlocked in (False, True):
        if unlocked:
            boundary.unlock(confirm_path=str(boundary.paths.root))
        else:
            boundary.lock()
        for name, kwargs in cases.items():
            check = boundary.check(**kwargs)
            assert check.verdict is Verdict.NEEDS_APPROVAL, f"{name} was allowed"


def test_the_lab_cannot_reach_the_daily_instance_after_an_unlock(root: Path) -> None:
    """The unlock does not open a way into the daily installation."""
    unlock(root, confirm=str(root.resolve()))
    boundary = LabBoundary(root, daily_data_dir=DAILY)
    assert boundary.is_unlocked()
    for target in (
        DAILY / "memory.db",
        DAILY / "vault.enc",
        DAILY / "vault.key",
        DAILY / "sessions",
        Path.home() / "workspace",
    ):
        assert boundary.check(path=target).verdict is Verdict.NEEDS_APPROVAL


# ------------------------------------------------------------------ the approval card


def test_an_approval_card_names_what_it_is_for() -> None:
    """A card without a target is a blanket, and a blanket is not an approval."""
    card = ApprovalCard(
        tool="shell",
        reason="the command deletes a file",
        path="/tmp/lab/workspace/a.md",
        scope=ApprovalScope.BOUNDED,
        expires_at=time.time() + 60,
    )
    assert card.target() == "/tmp/lab/workspace/a.md"
    assert card.path == "/tmp/lab/workspace/a.md"
    assert card.destination is None
    assert card.credential is None


def test_a_bounded_approval_has_to_name_a_target_and_have_an_end() -> None:
    with pytest.raises(ValueError, match="path, a destination or a credential"):
        ApprovalCard(
            tool="shell", reason="x", scope=ApprovalScope.BOUNDED, expires_at=time.time() + 60
        )
    with pytest.raises(ValueError, match="end time"):
        ApprovalCard(
            tool="shell",
            reason="x",
            path="/tmp/a.md",
            scope=ApprovalScope.BOUNDED,
        )


def test_there_is_no_scope_that_lasts_forever() -> None:
    """A grant that lasts until the installation is deleted is not a scope."""
    assert [s.value for s in ApprovalScope] == ["once", "bounded"]
    assert not hasattr(ApprovalScope, "ALWAYS")
    with pytest.raises(ValueError, match="not a scope an approval may have"):
        grants = LabGrants()
        grants.grant(ApprovalCard(tool="shell", reason="x", scope="always"))  # type: ignore[arg-type]


def test_a_one_off_approval_is_not_kept() -> None:
    grants = LabGrants()
    grants.grant(ApprovalCard(tool="shell", reason="x", path="/tmp/a.md"))
    assert grants.live() == []


def test_a_bounded_approval_is_kept_until_its_end() -> None:
    grants = LabGrants()
    now = time.time()
    grants.grant(
        ApprovalCard(
            tool="web_fetch",
            reason="fetch",
            destination="example.com",
            scope=ApprovalScope.BOUNDED,
            granted_at=now,
            expires_at=now + 60,
        )
    )
    assert len(grants.live(now)) == 1
    assert grants.covers("web_fetch", destination="example.com")
    assert not grants.covers("web_fetch", destination="example.org")
    assert grants.live(now + 120) == []


def test_a_second_approval_for_the_same_thing_replaces_the_first() -> None:
    grants = LabGrants()
    now = time.time()
    for end in (now + 60, now + 120):
        grants.grant(
            ApprovalCard(
                tool="web_fetch",
                reason="fetch",
                destination="example.com",
                scope=ApprovalScope.BOUNDED,
                granted_at=now,
                expires_at=end,
            )
        )
    live = grants.live(now)
    assert len(live) == 1
    assert live[0].expires_at == now + 120


def test_an_approval_cannot_end_before_it_was_granted() -> None:
    with pytest.raises(ValueError, match="cannot end before"):
        ApprovalCard(
            tool="shell",
            reason="x",
            path="/tmp/a.md",
            scope=ApprovalScope.BOUNDED,
            granted_at=1000,
            expires_at=999,
        )


# ------------------------------------------------------------------ the preflight


def test_the_preflight_refuses_a_root_outside_a_temporary_directory() -> None:
    check = lab_preflight(Path.home() / "not-temporary-lab")
    assert check.verdict is Verdict.NEEDS_APPROVAL
    assert "not under a temporary directory" in check.reasons[0]


def test_the_preflight_passes_for_a_temporary_root(tmp_path: Path) -> None:
    check = lab_preflight(tmp_path / "nanomuse-lab")
    assert check.allowed


def test_the_preflight_refuses_a_configuration_that_points_elsewhere(tmp_path: Path) -> None:
    root = tmp_path / "nanomuse-lab"
    data = root / "data"
    data.mkdir(parents=True)
    (data / "config.toml").write_text(f'data_dir = "{DAILY}"\n', encoding="utf-8")
    check = lab_preflight(root)
    assert check.verdict is Verdict.NEEDS_APPROVAL


def test_the_preflight_refuses_an_environment_that_points_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(DAILY))
    check = lab_preflight(tmp_path / "nanomuse-lab")
    assert check.verdict is Verdict.NEEDS_APPROVAL


def test_the_preflight_reports_the_first_thing_that_is_wrong() -> None:
    """One reason at a time, so the person is not given a list to sort out."""
    outside = Path.home() / "not-temporary-lab"
    check = lab_preflight(outside)
    assert len(check.reasons) == 1
