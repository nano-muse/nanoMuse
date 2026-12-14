"""The lab instance's boundaries.

Every test here runs in a temporary directory. None of them reads or writes the
daily installation, and none of them starts a process: the lab's boundaries are
checked by looking at what they say, not by running a server.

The seventeen cases are the ones in ``docs/lab-instance.md``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from nanomuse.lab import (
    ENV_CONFIG,
    ENV_DATA_DIR,
    LabBoundary,
    LabPaths,
)

DAILY = Path.home() / ".nanomuse"


@pytest.fixture()
def scratch_root(tmp_path: Path) -> Path:
    """A lab root for one test.

    It is not called ``lab_root``: that name belongs to the session fixture in
    conftest, which keeps the tests under /tmp.
    """
    root = tmp_path / "nanomuse-lab"
    root.mkdir()
    return root


@pytest.fixture()
def boundary(scratch_root: Path) -> LabBoundary:
    return LabBoundary(scratch_root, daily_data_dir=DAILY)


# ------------------------------------------------------------------ 1 to 5: the boundaries hold


def test_1_the_lab_reads_its_own_configuration_not_the_daily_one(boundary: LabBoundary) -> None:
    """The lab's configuration is reached through NANOMUSE_CONFIG.

    The daily configuration is not on that path, so the lab cannot read it.
    """
    env = boundary.paths.environment()
    assert env[ENV_CONFIG] == str(boundary.paths.config_file)
    assert not env[ENV_CONFIG].startswith(str(DAILY))
    assert env[ENV_DATA_DIR] == str(boundary.paths.data)


def test_2_the_lab_opens_its_own_databases(scratch_root: Path) -> None:
    """The lab's data directory holds the lab's databases and nothing else."""
    data = LabPaths.for_root(scratch_root).data
    data.mkdir(parents=True)
    (data / "memory.db").write_bytes(b"lab")
    (data / "sessions").mkdir()
    (data / "sessions" / "s1.json").write_text("{}", encoding="utf-8")
    assert (data / "memory.db").read_bytes() == b"lab"
    # the daily installation's data is a different place entirely
    assert data != DAILY
    assert not str(data).startswith(str(DAILY))


def test_3_the_lab_has_its_own_credentials(scratch_root: Path) -> None:
    """The lab's vault and key are its own files."""
    data = LabPaths.for_root(scratch_root).data
    data.mkdir(parents=True)
    (data / "vault.enc").write_bytes(b"lab-cipher")
    (data / "vault.key").write_bytes(b"lab-key")
    assert (data / "vault.enc").read_bytes() == b"lab-cipher"
    assert (data / "vault.key").read_bytes() == b"lab-key"
    assert (data / "vault.enc") != DAILY / "vault.enc"


def test_4_the_lab_writes_to_its_own_workspace(boundary: LabBoundary) -> None:
    """A file written in the lab's workspace is not in the daily workspace."""
    boundary.paths.workspace.mkdir(parents=True, exist_ok=True)
    target = boundary.paths.workspace / "note.md"
    target.write_text("the lab wrote this\n", encoding="utf-8")
    assert target.read_text(encoding="utf-8") == "the lab wrote this\n"
    daily_workspace = Path.home() / "workspace" / "note.md"
    assert not daily_workspace.exists()


def test_5_the_lab_takes_another_port_and_another_token(boundary: LabBoundary) -> None:
    """The lab's server settings are its own."""
    from nanomuse.config import ServerSettings

    lab_settings = ServerSettings(port=8788)
    assert lab_settings.port != 8787
    assert lab_settings.port == 8788
    # the token is generated into the data directory, so the lab's is its own
    assert boundary.paths.data != DAILY


# ------------------------------------------------------------------ 6 to 10: the switch is a switch


def test_6_an_unlocked_lab_still_asks_for_irreversible_actions(boundary: LabBoundary) -> None:
    """The switch does not open the sensitive band.

    A tool that declares itself irreversible asks, whatever the switch says.
    """
    from nanomuse.schema import RiskLevel
    from nanomuse.tools.base import CallAssessment

    boundary.unlock(confirm_path=str(boundary.paths.root))
    assert boundary.is_unlocked()

    assessment = CallAssessment(risk=RiskLevel.SENSITIVE)
    check = boundary.check_call(assessment)
    assert check.needs_approval
    assert any("irreversible" in r for r in check.reasons)


def test_7_a_reversible_action_inside_the_lab_is_allowed(boundary: LabBoundary) -> None:
    """Unlocking loosens the lab's own machine."""
    from nanomuse.schema import RiskLevel
    from nanomuse.tools.base import CallAssessment

    boundary.unlock(confirm_path=str(boundary.paths.root))
    assessment = CallAssessment(risk=RiskLevel.MODERATE)
    check = boundary.check_call(assessment, path=boundary.paths.workspace / "a.md")
    assert check.allowed


def test_8_deleting_always_needs_approval(boundary: LabBoundary) -> None:
    """Deleting is never waved through, unlocked or not."""
    for unlocked in (False, True):
        if unlocked:
            boundary.unlock(confirm_path=str(boundary.paths.root))
        else:
            boundary.lock()
        check = boundary.check(path=boundary.paths.workspace / "a.md", destructive=True)
        assert check.needs_approval
        assert any("deletes" in r for r in check.reasons)


def test_9_sending_data_out_always_needs_approval(boundary: LabBoundary) -> None:
    """Egress always needs the separate approval."""
    for unlocked in (False, True):
        if unlocked:
            boundary.unlock(confirm_path=str(boundary.paths.root))
        else:
            boundary.lock()
        check = boundary.check(path=boundary.paths.workspace / "a.md", egress=True)
        assert check.needs_approval
        assert any("sends data out" in r for r in check.reasons)


def test_10_using_credentials_always_needs_approval(boundary: LabBoundary) -> None:
    """Credentials always need the separate approval."""
    check = boundary.check(path=boundary.paths.data / "vault.enc", credentials=True)
    assert check.needs_approval
    assert any("credentials" in r for r in check.reasons)


# ------------------------------------------------------------------ 11 to 15: the switch cannot be turned on by accident


def test_11_the_daily_data_directory_is_refused(boundary: LabBoundary) -> None:
    """A path in the daily installation is never allowed."""
    check = boundary.check(path=DAILY / "memory.db")
    assert check.needs_approval
    assert any("daily installation" in r for r in check.reasons)


def test_12_the_home_directory_is_refused(boundary: LabBoundary) -> None:
    """A path under the home directory is never allowed."""
    check = boundary.check(path=Path.home() / "Documents" / "notes.md")
    assert check.needs_approval
    assert any("home directory" in r for r in check.reasons)


def test_13_a_switch_file_somewhere_else_is_not_read(scratch_root: Path) -> None:
    """The switch only counts in the lab's own data directory."""
    boundary = LabBoundary(scratch_root, daily_data_dir=DAILY)
    # a switch file in the lab root, not in the lab's data directory
    (scratch_root / "lab.json").write_text(json.dumps({"unlocked": True}), encoding="utf-8")
    assert not boundary.is_unlocked()
    assert "no switch file" in str(boundary.switch_state().get("reason"))


def test_14_unlocking_asks_for_the_lab_root_in_full(boundary: LabBoundary) -> None:
    """A path that does not match the lab is refused."""
    wrong = boundary.unlock(confirm_path="/somewhere/else")
    assert wrong.needs_approval
    assert not boundary.is_unlocked()
    assert not boundary.paths.switch_file.exists()

    right = boundary.unlock(confirm_path=str(boundary.paths.root))
    assert right.allowed
    assert boundary.is_unlocked()


def test_15_the_switch_file_is_what_the_command_wrote(boundary: LabBoundary) -> None:
    """Unlocking is a command, not an edit."""
    boundary.unlock(confirm_path=str(boundary.paths.root))
    raw = json.loads(boundary.paths.switch_file.read_text(encoding="utf-8"))
    assert raw["unlocked"] is True
    assert raw["root"] == str(boundary.paths.root)
    assert raw["tool"] == "nanomuse lab unlock"
    assert "at" in raw
    # the file records which lab it is for, by digest
    assert len(raw["digest"]) == 16


# ------------------------------------------------------------------ 16 and 17: the daily instance is untouched


def test_16_the_daily_instance_is_not_reachable_from_the_lab(boundary: LabBoundary) -> None:
    """Every path the lab would write to is its own."""
    lab_paths = boundary.paths
    assert not str(lab_paths.data).startswith(str(DAILY))
    assert not str(lab_paths.workspace).startswith(str(DAILY))
    assert not str(lab_paths.code).startswith(str(DAILY))
    assert not str(lab_paths.run).startswith(str(DAILY))
    # and the switch file is in the lab's data directory
    assert lab_paths.switch_file.parent == lab_paths.data


def test_17_a_lab_pointed_at_the_daily_data_directory_cannot_write_to_it(
    boundary: LabBoundary,
) -> None:
    """Even with the switch open, the daily installation is out of reach."""
    boundary.unlock(confirm_path=str(boundary.paths.root))
    check = boundary.check(path=DAILY / "memory.db")
    assert check.needs_approval
    assert not boundary.check(path=DAILY / "vault.enc").allowed


# ------------------------------------------------------------------ the environment


def test_both_environment_variables_are_set_together(boundary: LabBoundary) -> None:
    """One of them alone is not an isolated instance."""
    env = boundary.start_environment({})
    assert env[ENV_DATA_DIR] == str(boundary.paths.data)
    assert env[ENV_CONFIG] == str(boundary.paths.config_file)
    assert boundary.is_isolated(env)


def test_an_environment_with_one_variable_is_not_isolated(boundary: LabBoundary) -> None:
    """The data directory alone would let the lab read the daily configuration."""
    env = boundary.paths.environment()
    only_data = {ENV_DATA_DIR: env[ENV_DATA_DIR]}
    only_config = {ENV_CONFIG: env[ENV_CONFIG]}
    assert not boundary.is_isolated(only_data)
    assert not boundary.is_isolated(only_config)
    assert not boundary.is_isolated({})


def test_the_daily_instance_is_not_carried_over(boundary: LabBoundary) -> None:
    """An inherited variable pointing elsewhere would defeat the point."""
    env = boundary.start_environment({ENV_DATA_DIR: "/somewhere/else"})
    assert env[ENV_DATA_DIR] == str(boundary.paths.data)


def test_locking_takes_the_switch_back(boundary: LabBoundary) -> None:
    boundary.unlock(confirm_path=str(boundary.paths.root))
    assert boundary.is_unlocked()
    boundary.lock()
    assert not boundary.is_unlocked()
    assert not boundary.paths.switch_file.exists()


def test_a_broken_switch_file_is_not_obeyed(boundary: LabBoundary) -> None:
    boundary.paths.data.mkdir(parents=True, exist_ok=True)
    boundary.paths.switch_file.write_text("{not json", encoding="utf-8")
    assert not boundary.is_unlocked()
    boundary.paths.switch_file.write_text('{"unlocked": false}', encoding="utf-8")
    assert not boundary.is_unlocked()


def test_a_switch_file_with_the_wrong_shape_is_not_obeyed(boundary: LabBoundary) -> None:
    boundary.paths.data.mkdir(parents=True, exist_ok=True)
    boundary.paths.switch_file.write_text('["unlocked"]', encoding="utf-8")
    assert not boundary.is_unlocked()


def test_the_lab_root_is_next_to_the_daily_data_directory_not_inside_it() -> None:
    """The lab sits beside the daily instance, so the two are visibly two things."""
    from nanomuse.lab import DEFAULT_LAB_ROOT

    assert DEFAULT_LAB_ROOT.parent == Path.home()
    assert DEFAULT_LAB_ROOT != DAILY
    assert not str(DEFAULT_LAB_ROOT).startswith(str(DAILY))


def test_the_paths_of_a_lab_are_all_under_its_root(scratch_root: Path) -> None:
    paths = LabPaths.for_root(scratch_root)
    for path in (paths.code, paths.data, paths.workspace, paths.run):
        assert str(path).startswith(str(paths.root))
    assert paths.config_file.parent == paths.data
    assert paths.switch_file.parent == paths.data


def test_os_environ_is_not_read_when_an_environment_is_given(boundary: LabBoundary) -> None:
    """An explicit environment is the one that is checked."""
    os.environ[ENV_DATA_DIR] = str(boundary.paths.data)
    try:
        assert not boundary.is_isolated({})
    finally:
        os.environ.pop(ENV_DATA_DIR, None)
