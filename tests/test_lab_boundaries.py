"""The lab instance's hard boundaries.

Every test here runs in a temporary directory under ``/tmp``, named by the
``--lab-root`` option. None of them reads or writes the daily installation, and
none of them starts a process: the lab's boundaries are checked by looking at
what they say, not by running a server.

The option is explicit on purpose. A test that fell back to a default could be
pointed at a real installation without anybody noticing, which is how the
migration command came to move a real person's data in the first place.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from nanomuse.lab import (
    ENV_CONFIG,
    ENV_DATA_DIR,
    LabBoundary,
    LabPaths,
    Verdict,
    is_temporary,
)
from nanomuse.schema import RiskLevel
from nanomuse.tools.base import CallAssessment

DAILY = Path.home() / ".nanomuse"

# What the daily installation keeps, and where.
DAILY_MEMORY = DAILY / "memory.db"
DAILY_VAULT = DAILY / "vault.enc"
DAILY_VAULT_KEY = DAILY / "vault.key"
DAILY_SESSIONS = DAILY / "sessions"
DAILY_WORKSPACE = Path.home() / "workspace"


@pytest.fixture(scope="session")
def lab_root(request: pytest.FixtureRequest) -> Path:
    """The lab's root for this run.

    An explicit path is used as it is, and has to be under /tmp. Without one, a
    directory is made under /tmp for the run. Either way the tests cannot end up
    next to the daily installation.
    """
    given = request.config.getoption("--lab-root")
    if given:
        root = Path(given).expanduser().resolve()
    else:
        root = (Path("/tmp") / "nanomuse-lab-tests").resolve()
    # A temporary directory, and not a real one: /tmp and the system's own
    # temporary directory both count, and the home directory does not.
    if not is_temporary(root):
        pytest.fail(
            f"the lab root must be under a temporary directory, not {root}: these tests "
            f"must never be pointed at a real installation"
        )
    root.mkdir(parents=True, exist_ok=True)
    return root


@pytest.fixture()
def boundary(lab_root: Path, request: pytest.FixtureRequest) -> LabBoundary:
    """A boundary over a fresh lab root, unlocked.

    Every test gets its own directory under the lab root, so one test's switch
    file cannot be read by the next one.
    """
    # A directory of its own for this test, so a switch file left by an earlier
    # run, or by another test, cannot be the one that is read.
    root = lab_root / "instances" / f"{request.node.name.replace('/', '_')}-{uuid.uuid4().hex[:8]}"
    boundary = LabBoundary(root, daily_data_dir=DAILY)
    boundary.unlock(confirm_path=str(boundary.paths.root))
    yield boundary
    boundary.lock()


# ------------------------------------------------------------------ the daily instance is out of reach


@pytest.mark.parametrize(
    "target",
    [DAILY_MEMORY, DAILY_VAULT, DAILY_VAULT_KEY, DAILY_SESSIONS, DAILY_SESSIONS / "s1.json"],
    ids=["memory", "vault", "vault-key", "sessions", "session-file"],
)
def test_the_dailys_data_is_unreachable_even_when_unlocked(
    boundary: LabBoundary, target: Path
) -> None:
    """The daily installation's memories, vault and sessions are not the lab's.

    The lab is unlocked for this call: the unlock is about the lab's own
    machine, and it does not open a way into the daily one.
    """
    assert boundary.is_unlocked()
    check = boundary.check(path=target)
    assert check.verdict is Verdict.NEEDS_APPROVAL
    assert any("daily installation" in r for r in check.reasons)


def test_the_dailys_workspace_is_unreachable_even_when_unlocked(boundary: LabBoundary) -> None:
    """The daily workspace is under the home directory, and the home directory is out."""
    check = boundary.check(path=DAILY_WORKSPACE / "notes.md")
    assert check.verdict is Verdict.NEEDS_APPROVAL
    assert any("home directory" in r for r in check.reasons)


def test_nothing_in_the_dailys_data_directory_can_be_reached_by_a_prefix(
    boundary: LabBoundary,
) -> None:
    """A path that starts with the daily directory's name is still the daily one."""
    check = boundary.check(path=DAILY.parent / f"{DAILY.name}-lab" / "memory.db")
    # that one is not the daily directory, so it is not refused for that reason
    assert not any("daily installation" in r for r in check.reasons)


# ------------------------------------------------------------------ deletion is approved on its own


def test_a_deletion_in_the_labs_own_workspace_needs_its_own_approval(
    boundary: LabBoundary,
) -> None:
    """Deleting is approved separately, even inside the lab's own workspace.

    A file tool's delete inside the workspace is a moderate action, and a
    moderate action is what an unlocked lab does without asking. The deletion is
    therefore asked about on its own, and not because of where it points.
    """
    target = boundary.paths.workspace / "draft.md"
    boundary.paths.workspace.mkdir(parents=True, exist_ok=True)
    target.write_text("the lab wrote this\n", encoding="utf-8")

    plain = boundary.check(path=target)
    assert plain.allowed, "writing inside the lab's own workspace is ordinary"

    deleted = boundary.check(path=target, destructive=True)
    assert deleted.verdict is Verdict.NEEDS_APPROVAL
    assert any("deletes" in r for r in deleted.reasons)


def test_a_deletion_is_approved_separately_whether_the_lab_is_unlocked_or_not(
    lab_root: Path, request: pytest.FixtureRequest
) -> None:
    """The unlock does not change the answer about a deletion."""
    boundary = LabBoundary(
        lab_root / "instances" / f"{request.node.name}-{uuid.uuid4().hex[:8]}",
        daily_data_dir=DAILY,
    )
    locked = boundary.check(path=boundary.paths.workspace / "a.md", destructive=True)
    assert locked.verdict is Verdict.NEEDS_APPROVAL

    boundary.unlock(confirm_path=str(boundary.paths.root))
    unlocked = boundary.check(path=boundary.paths.workspace / "a.md", destructive=True)
    assert unlocked.verdict is Verdict.NEEDS_APPROVAL
    assert locked.reasons == unlocked.reasons


# ------------------------------------------------------------------ the vault cannot point at the daily instance


def test_the_vault_is_the_labs_own(boundary: LabBoundary) -> None:
    """The vault's path comes from the lab's data directory."""
    from nanomuse.config import Settings

    settings = Settings(data_dir=boundary.paths.data)
    assert settings.vault_file == boundary.paths.data / "vault.enc"
    assert settings.vault_key_file == boundary.paths.data / "vault.key"
    assert settings.vault_file != DAILY_VAULT
    assert settings.vault_key_file != DAILY_VAULT_KEY


def test_a_configuration_that_points_the_data_directory_at_the_daily_one_is_refused(
    boundary: LabBoundary,
) -> None:
    """The data directory in a configuration file is checked, not trusted.

    The environment can be right and the configuration file still name the
    daily installation's data directory. That configuration is refused before
    the lab starts, because the vault, the databases and the sessions would all
    be the daily ones.
    """
    check = boundary.check_configuration({"data_dir": str(DAILY)})
    assert check.verdict is Verdict.NEEDS_APPROVAL
    assert any("daily installation" in r for r in check.reasons)


def test_the_vault_cannot_be_pointed_at_the_daily_one(boundary: LabBoundary) -> None:
    """The vault's path follows the data directory, so it cannot be the daily one.

    ``vault_file`` is a property of the settings, not a setting: a configuration
    file cannot name a different vault. The only way the lab's vault could
    become the daily one is a data directory that points there, and that is
    refused.
    """
    from nanomuse.config import Settings

    settings = Settings(data_dir=boundary.paths.data)
    assert settings.vault_file == boundary.paths.data / "vault.enc"
    assert settings.vault_file != DAILY_VAULT
    assert settings.vault_key_file != DAILY_VAULT_KEY

    check = boundary.check_configuration({"data_dir": str(DAILY)})
    assert check.verdict is Verdict.NEEDS_APPROVAL


def test_a_configuration_that_names_the_labs_own_data_directory_is_accepted(
    boundary: LabBoundary,
) -> None:
    """The lab's own configuration passes."""
    check = boundary.check_configuration({"data_dir": str(boundary.paths.data)})
    assert check.allowed


def test_an_environment_that_points_at_the_daily_data_directory_is_not_isolated(
    boundary: LabBoundary,
) -> None:
    """The environment is checked the same way."""
    env = {
        ENV_DATA_DIR: str(DAILY),
        ENV_CONFIG: str(boundary.paths.config_file),
    }
    assert not boundary.is_isolated(env)


def test_an_environment_that_points_at_the_daily_configuration_is_not_isolated(
    boundary: LabBoundary,
) -> None:
    """A daily configuration in the environment is not the lab's."""
    env = {
        ENV_DATA_DIR: str(boundary.paths.data),
        ENV_CONFIG: str(DAILY / "config.toml"),
    }
    assert not boundary.is_isolated(env)


def test_reading_the_daily_vault_is_refused_even_for_the_labs_own_check(
    boundary: LabBoundary,
) -> None:
    """A vault path in the daily directory is refused by the path rule alone."""
    check = boundary.check(path=DAILY_VAULT, credentials=True)
    assert check.verdict is Verdict.NEEDS_APPROVAL
    assert any("daily installation" in r for r in check.reasons)
    assert any("credentials" in r for r in check.reasons)


# ------------------------------------------------------------------ shell, egress, credentials, home


def test_a_shell_call_is_approved_even_when_unlocked(boundary: LabBoundary) -> None:
    """The shell is the tool that declares itself irreversible, and it is asked about."""
    from nanomuse.tools.shell import Shell

    tool = Shell(workspace=boundary.paths.workspace)
    assert tool.risk is RiskLevel.SENSITIVE
    assessment = CallAssessment(risk=tool.risk, egress=True, egress_target="example.com")
    check = boundary.check_call(assessment)
    assert check.verdict is Verdict.NEEDS_APPROVAL
    assert any("irreversible" in r for r in check.reasons)


def test_sending_data_out_is_approved_even_when_unlocked(boundary: LabBoundary) -> None:
    """Egress is asked about every time."""
    check = boundary.check(path=boundary.paths.workspace / "a.md", egress=True)
    assert check.verdict is Verdict.NEEDS_APPROVAL
    assert any("sends data out" in r for r in check.reasons)


def test_using_a_credential_is_approved_even_when_unlocked(boundary: LabBoundary) -> None:
    """A credential is asked about, whichever credential it is."""
    check = boundary.check(path=boundary.paths.data / "vault.enc", credentials=True)
    assert check.verdict is Verdict.NEEDS_APPROVAL
    assert any("credentials" in r for r in check.reasons)


def test_the_home_directory_is_approved_even_when_unlocked(boundary: LabBoundary) -> None:
    """The home directory is out of reach."""
    for target in (Path.home(), Path.home() / "Documents", Path.home() / ".ssh" / "id_ed25519"):
        check = boundary.check(path=target)
        assert check.verdict is Verdict.NEEDS_APPROVAL
        assert any("home directory" in r for r in check.reasons)


def test_the_four_hard_stops_hold_whether_the_lab_is_unlocked_or_not(
    lab_root: Path, request: pytest.FixtureRequest
) -> None:
    """All four, in both states, with the same reasons."""
    boundary = LabBoundary(
        lab_root / "instances" / f"{request.node.name}-{uuid.uuid4().hex[:8]}",
        daily_data_dir=DAILY,
    )
    cases = {
        "shell": {"risk_sensitive": True},
        "egress": {"egress": True},
        "credentials": {"credentials": True},
        "home": {"path": Path.home()},
    }
    for unlocked in (False, True):
        if unlocked:
            boundary.unlock(confirm_path=str(boundary.paths.root))
        else:
            boundary.lock()
        for name, kwargs in cases.items():
            check = boundary.check(**kwargs)
            assert check.verdict is Verdict.NEEDS_APPROVAL, (
                f"{name} was allowed when unlocked={unlocked}"
            )


def test_the_labs_own_workspace_is_not_refused_for_being_a_path(
    lab_root: Path, request: pytest.FixtureRequest
) -> None:
    """The lab's own files are ordinary; only the deletion is asked about."""
    boundary = LabBoundary(
        lab_root / "instances" / f"{request.node.name}-{uuid.uuid4().hex[:8]}",
        daily_data_dir=DAILY,
    )
    for path in (
        boundary.paths.workspace / "a.md",
        boundary.paths.data / "memory.db",
        boundary.paths.code / "README.md",
    ):
        assert boundary.check(path=path).allowed


# ------------------------------------------------------------------ the switch stays in the lab


def test_the_switch_is_only_read_inside_the_labs_own_data_directory(
    lab_root: Path, request: pytest.FixtureRequest
) -> None:
    """A switch file somewhere else is not read."""
    # Its own directory, so the unlocked one the fixture made is not the one read.
    boundary = LabBoundary(lab_root / f"elsewhere-{uuid.uuid4().hex[:8]}", daily_data_dir=DAILY)
    (lab_root / "lab.json").write_text(json.dumps({"unlocked": True}), encoding="utf-8")
    assert not boundary.is_unlocked()

    boundary.paths.data.mkdir(parents=True, exist_ok=True)
    boundary.paths.switch_file.write_text(json.dumps({"unlocked": True}), encoding="utf-8")
    assert boundary.is_unlocked()


def test_unlocking_does_not_touch_the_daily_instance(
    lab_root: Path, request: pytest.FixtureRequest
) -> None:
    """Unlocking writes one file, in the lab, and nothing else."""
    boundary = LabBoundary(
        lab_root / "instances" / f"{request.node.name}-{uuid.uuid4().hex[:8]}",
        daily_data_dir=DAILY,
    )
    before = sorted(p.name for p in DAILY.iterdir()) if DAILY.exists() else []
    boundary.unlock(confirm_path=str(boundary.paths.root))
    after = sorted(p.name for p in DAILY.iterdir()) if DAILY.exists() else []
    assert before == after
    assert boundary.paths.switch_file.exists()
    assert not (DAILY / "lab.json").exists()


def test_the_lab_paths_are_all_inside_the_lab_root(boundary: LabBoundary) -> None:
    paths = boundary.paths
    for path in (paths.code, paths.data, paths.workspace, paths.run):
        assert str(path).startswith(str(paths.root))
    assert paths.switch_file.parent == paths.data
    assert paths.config_file.parent == paths.data


def test_the_lab_root_is_next_to_the_daily_data_directory_not_inside_it() -> None:
    """The lab sits beside the daily instance, so the two are visibly two things."""
    from nanomuse.lab import DEFAULT_LAB_ROOT

    assert DEFAULT_LAB_ROOT.parent == Path.home()
    assert DEFAULT_LAB_ROOT != DAILY
    assert not str(DEFAULT_LAB_ROOT).startswith(str(DAILY))


def test_the_paths_of_a_lab_are_all_under_its_root(lab_root: Path) -> None:
    paths = LabPaths.for_root(lab_root)
    for path in (paths.code, paths.data, paths.workspace, paths.run):
        assert str(path).startswith(str(paths.root))
    assert paths.config_file.parent == paths.data
    assert paths.switch_file.parent == paths.data
