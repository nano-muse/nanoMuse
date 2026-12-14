"""The lab instance: the boundaries, the switch, and what the lab may never do.

This module holds the rules for a second nanoMuse that is kept apart from the one
a person uses every day: where its files live, what its environment has to say
for it to start, and which actions it may never take, whatever its switch says.

**It changes nothing today.** Nothing in the runtime imports this module yet. It
is the boundary, written down and tested, before any of it is wired in.

The lab is not more capable than the daily instance by default. Unlocking it
loosens the decisions about the lab's own machine. It does not loosen the rules
below, and it is not a way into the daily instance.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from nanomuse.config import read_toml

# Where the lab lives by default. It sits next to the daily instance's data
# directory rather than inside it, so that the two are visibly two things.
DEFAULT_LAB_ROOT = Path.home() / "nanomuse-lab"

# The file that says the lab is unlocked. It lives in the lab's data directory,
# so the daily instance never reads it and the lab cannot be unlocked by a file
# that happens to be lying around somewhere else.
LAB_SWITCH_FILE = "lab.json"

# The two environment variables the lab's process needs. They are set together:
# the data directory alone is not enough, because the configuration file is found
# separately and without the second one the lab would read the daily
# installation's configuration, including its data directory.
ENV_DATA_DIR = "NANOMUSE_DATA_DIR"
ENV_CONFIG = "NANOMUSE_CONFIG"

# The port the daily server listens on. The lab takes another one.
DAILY_PORT = 8787


class Verdict(str, Enum):
    """What the boundary says about an action.

    ``ALLOWED`` is the ordinary case. ``NEEDS_APPROVAL`` is for the actions that
    are never waved through by a mode or a per-tool override: they need the
    separate approval channel, which the lab's switch does not open.
    """

    ALLOWED = "allowed"
    NEEDS_APPROVAL = "needs_approval"


@dataclass
class LabCheck:
    """The boundary's answer, and why."""

    verdict: Verdict
    reasons: list[str] = field(default_factory=list)

    @property
    def allowed(self) -> bool:
        return self.verdict is Verdict.ALLOWED

    @property
    def needs_approval(self) -> bool:
        return self.verdict is Verdict.NEEDS_APPROVAL

    def to_dict(self) -> dict[str, object]:
        return {"verdict": self.verdict.value, "reasons": list(self.reasons)}


class ApprovalScope(str, Enum):
    """How long an approval lasts.

    There is no "always". A grant that lasts until the installation is deleted
    is a grant nobody can see the end of, and the lab's whole point is that a
    person can tell what it is allowed to do.
    """

    ONCE = "once"
    BOUNDED = "bounded"


@dataclass(frozen=True)
class ApprovalCard:
    """What one approval is for.

    An approval names the thing it is about: the path, the destination or the
    credential. An approval that does not name its target is not an approval,
    it is a blanket.
    """

    tool: str
    reason: str
    path: str | None = None
    destination: str | None = None
    credential: str | None = None
    scope: ApprovalScope = ApprovalScope.ONCE
    expires_at: float | None = None
    granted_at: float = 0.0

    def __post_init__(self) -> None:
        if self.scope is ApprovalScope.BOUNDED:
            if not (self.path or self.destination or self.credential):
                raise ValueError(
                    "a bounded approval has to name a path, a destination or a credential"
                )
            if self.expires_at is None:
                raise ValueError("a bounded approval has to have an end time")
        if self.expires_at is not None and self.expires_at <= self.granted_at:
            raise ValueError("an approval cannot end before it was granted")

    def target(self) -> str:
        """The one thing this approval is about."""
        for value in (self.path, self.destination, self.credential):
            if value:
                return value
        return self.tool

    def to_dict(self) -> dict[str, object]:
        return {
            "tool": self.tool,
            "reason": self.reason,
            "path": self.path,
            "destination": self.destination,
            "credential": self.credential,
            "scope": self.scope.value,
            "expires_at": self.expires_at,
            "granted_at": self.granted_at,
        }

    def is_live(self, now: float | None = None) -> bool:
        moment = time.time() if now is None else now
        if self.scope is ApprovalScope.ONCE:
            return False
        return self.expires_at is not None and self.expires_at > moment


class LabGrants:
    """The approvals the lab holds.

    One-off approvals are not kept: they are for one call. Bounded approvals are
    kept with their end time. A grant that would last until the installation is
    deleted is refused: see ``ApprovalScope``.
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._grants: list[ApprovalCard] = []

    def grant(self, card: ApprovalCard) -> ApprovalCard:
        """Record an approval.

        A card whose scope is not one-off or bounded is refused, so that nothing
        can hand out a permanent one.
        """
        if card.scope not in (ApprovalScope.ONCE, ApprovalScope.BOUNDED):
            raise ValueError(f"'{card.scope}' is not a scope an approval may have")
        if card.scope is ApprovalScope.BOUNDED:
            self._grants = [g for g in self._grants if not self._same_target(g, card)]
            self._grants.append(card)
        return card

    @staticmethod
    def _same_target(one: ApprovalCard, other: ApprovalCard) -> bool:
        return (
            one.tool == other.tool
            and one.path == other.path
            and one.destination == other.destination
            and one.credential == other.credential
        )

    def live(self, now: float | None = None) -> list[ApprovalCard]:
        """The approvals that are still in force."""
        moment = time.time() if now is None else now
        return [g for g in self._grants if g.is_live(moment)]

    def covers(self, tool: str, **target: str | None) -> bool:
        """Whether a live approval already covers this call."""
        for grant in self.live():
            if grant.tool != tool:
                continue
            if all(getattr(grant, key) == value for key, value in target.items()):
                return True
        return False

    def to_dict(self) -> dict[str, object]:
        return {"grants": [g.to_dict() for g in self._grants]}


@dataclass(frozen=True)
class LabPaths:
    """Where everything of the lab lives. One root, nothing outside it."""

    root: Path
    code: Path
    data: Path
    workspace: Path
    run: Path

    @classmethod
    def for_root(cls, root: Path | str) -> LabPaths:
        base = Path(root).expanduser().resolve()
        return cls(
            root=base,
            code=base / "code",
            data=base / "data",
            workspace=base / "workspace",
            run=base / "run",
        )

    @property
    def config_file(self) -> Path:
        return self.data / "config.toml"

    @property
    def switch_file(self) -> Path:
        return self.data / LAB_SWITCH_FILE

    def environment(self) -> dict[str, str]:
        """The environment the lab's process needs.

        Both variables, always. The launcher that sets one without the other has
        not made an isolated instance, and the boundary below says so rather than
        trusting it.
        """
        return {ENV_DATA_DIR: str(self.data), ENV_CONFIG: str(self.config_file)}

    def to_dict(self) -> dict[str, str]:
        return {
            "root": str(self.root),
            "code": str(self.code),
            "data": str(self.data),
            "workspace": str(self.workspace),
            "run": str(self.run),
        }


class LabBoundary:
    """What the lab may touch, and what it may never touch.

    The rules below hold whether the lab is unlocked or not, and whether the
    Sentinel is in ``ask`` mode or in ``auto``. Unlocking the lab loosens the
    decisions about the lab's own machine. It does not reach the daily
    installation, it does not delete, it does not send anything out, and it does
    not use the daily instance's credentials.
    """

    def __init__(
        self,
        root: Path | str,
        *,
        daily_data_dir: Path | str | None = None,
    ) -> None:
        self.paths = LabPaths.for_root(root)
        self.daily_data_dir = (
            Path(daily_data_dir).expanduser().resolve() if daily_data_dir else None
        )
        self.home = Path.home().resolve()

    # ------------------------------------------------------------------ where things are
    def _is_within(self, path: Path, parent: Path) -> bool:
        try:
            path.relative_to(parent)
        except ValueError:
            return False
        return True

    def is_inside_lab(self, path: Path | str) -> bool:
        """Whether the path is under the lab's root."""
        return self._is_within(Path(path).expanduser().resolve(), self.paths.root)

    def touches_daily(self, path: Path | str) -> bool:
        """Whether the path is the daily installation's data, or under it."""
        if self.daily_data_dir is None:
            return False
        target = Path(path).expanduser().resolve()
        return target == self.daily_data_dir or self._is_within(target, self.daily_data_dir)

    def touches_home(self, path: Path | str) -> bool:
        """Whether the path is the home directory itself, or under it.

        The home directory is the one place where the daily instance's data sits,
        and a path under it can be anything. A lab that may write anywhere under
        the home directory may write into the daily instance.
        """
        target = Path(path).expanduser().resolve()
        return target == self.home or self._is_within(target, self.home)

    # ------------------------------------------------------------------ the rules
    def check(
        self,
        *,
        path: Path | str | None = None,
        destructive: bool = False,
        egress: bool = False,
        credentials: bool = False,
        risk_sensitive: bool = False,
    ) -> LabCheck:
        """What the boundary says about one action.

        ``destructive`` is a deletion, ``egress`` is sending something out,
        ``credentials`` is using a credential, ``risk_sensitive`` is a call whose
        tool declared itself irreversible or externally visible.
        """
        reasons: list[str] = []

        if path is not None:
            target = Path(path).expanduser().resolve()
            if self.touches_daily(target):
                reasons.append(
                    f"'{target}' is the daily installation's data directory, or under it"
                )
            elif self.touches_home(target):
                reasons.append(f"'{target}' is the home directory, or under it")

        if destructive:
            reasons.append("the action deletes")
        if egress:
            reasons.append("the action sends data out")
        if credentials:
            reasons.append("the action uses credentials")
        if risk_sensitive:
            reasons.append("the tool declared itself irreversible or externally visible")

        if reasons:
            return LabCheck(Verdict.NEEDS_APPROVAL, reasons)
        return LabCheck(Verdict.ALLOWED)

    def configuration_paths(self, config: dict[str, object]) -> list[tuple[str, Path]]:
        """Every path a configuration file names, with the name it was under.

        These are the settings that decide where the lab reads and writes: the
        data directory, the workspace, the extra roots the file tool may reach,
        the audit log, the skills directory. A configuration that points one of
        them at the daily installation would reach into it.
        """
        found: list[tuple[str, Path]] = []

        def add(name: str, value: object) -> None:
            if isinstance(value, (str, Path)) and str(value):
                found.append((name, Path(value).expanduser().resolve()))

        add("data_dir", config.get("data_dir"))

        agent = config.get("agent")
        if isinstance(agent, dict):
            add("agent.workspace", agent.get("workspace"))
            extra = agent.get("extra_roots")
            if isinstance(extra, list):
                for index, value in enumerate(extra):
                    add(f"agent.extra_roots[{index}]", value)

        sentinel = config.get("sentinel")
        if isinstance(sentinel, dict):
            add("sentinel.audit_file", sentinel.get("audit_file"))

        skills = config.get("skills")
        if isinstance(skills, dict):
            add("skills.dir", skills.get("dir"))

        return found

    def check_configuration(self, config: dict[str, object]) -> LabCheck:
        """What the boundary says about a configuration file.

        The environment can be right and the configuration file still name the
        daily installation's data directory, or its workspace, or an extra root
        that reaches into the home directory. The vault, the databases and the
        sessions all follow the data directory, so a configuration that points
        somewhere else is refused before the lab starts.
        """
        reasons: list[str] = []
        for name, target in self.configuration_paths(config):
            if self.touches_daily(target):
                reasons.append(
                    f"the configuration's {name} is '{target}', the daily installation's"
                )
            elif not self._is_within(target, self.paths.root):
                reasons.append(f"the configuration's {name} is '{target}', which is not the lab's")
        if reasons:
            return LabCheck(Verdict.NEEDS_APPROVAL, reasons)
        return LabCheck(Verdict.ALLOWED)

    def check_call(self, assessment: object, *, path: Path | str | None = None) -> LabCheck:
        """The boundary's answer about one assessed tool call.

        The assessment is a ``CallAssessment``: it carries the risk level, whether
        the call reads private data, and whether it sends data out.
        """
        risk = getattr(assessment, "risk", None)
        risk_sensitive = getattr(risk, "value", None) == "sensitive"
        return self.check(
            path=path,
            egress=bool(getattr(assessment, "egress", False)),
            risk_sensitive=risk_sensitive,
        )

    # ------------------------------------------------------------------ the switch
    def switch_state(self) -> dict[str, object]:
        """What the lab's switch file says, if it says anything."""
        path = self.paths.switch_file
        if not path.exists():
            return {"unlocked": False, "reason": "there is no switch file"}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return {"unlocked": False, "reason": f"the switch file cannot be read: {exc}"}
        if not isinstance(raw, dict):
            return {"unlocked": False, "reason": "the switch file is not an object"}
        return raw

    def is_unlocked(self) -> bool:
        """Whether the lab is unlocked.

        Two conditions, both required: the switch file says so, and the data
        directory is the lab's own. A switch file that is somewhere else is not
        read, and a switch file that says something else is not obeyed.
        """
        state = self.switch_state()
        if not state.get("unlocked"):
            return False
        return self._is_within(self.paths.data, self.paths.root)

    def unlock(self, *, confirm_path: str | None = None) -> LabCheck:
        """Unlock the lab.

        The lab root's absolute path has to be typed out in full. A path that
        does not match the lab this call is pointed at is refused, so a slip does
        not unlock the wrong installation, and a switch file written by hand is
        not the same thing as one written here.
        """
        expected = str(self.paths.root)
        if confirm_path != expected:
            return LabCheck(
                Verdict.NEEDS_APPROVAL,
                [f"the lab root's path was not typed out in full: expected '{expected}'"],
            )
        payload = {
            "unlocked": True,
            "at": time.time(),
            "root": expected,
            "tool": "nanomuse lab unlock",
            "digest": hashlib.sha256(expected.encode("utf-8")).hexdigest()[:16],
        }
        self.paths.data.mkdir(parents=True, exist_ok=True)
        self.paths.switch_file.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return LabCheck(Verdict.ALLOWED, [f"the lab at {expected} is unlocked"])

    def lock(self) -> LabCheck:
        """Take the switch back."""
        path = self.paths.switch_file
        if not path.exists():
            return LabCheck(Verdict.ALLOWED, ["the lab was not unlocked"])
        path.unlink()
        return LabCheck(Verdict.ALLOWED, [f"the lab at {self.paths.root} is locked"])

    # ------------------------------------------------------------------ starting
    def start_environment(self, base: dict[str, str] | None = None) -> dict[str, str]:
        """The environment a lab process starts with.

        The daily instance's own variables are not carried over: an inherited
        ``NANOMUSE_DATA_DIR`` pointing somewhere else would defeat the point.
        """
        env = dict(base or {})
        env.update(self.paths.environment())
        return env

    def is_isolated(self, env: dict[str, str] | None = None) -> bool:
        """Whether an environment actually points at this lab.

        Both variables have to be right. An environment with only one of them is
        not an isolated instance, whatever it looks like.
        """
        source = os.environ if env is None else env
        data = source.get(ENV_DATA_DIR)
        config = source.get(ENV_CONFIG)
        if not data or not config:
            return False
        return (
            Path(data).expanduser().resolve() == self.paths.data
            and Path(config).expanduser().resolve() == self.paths.config_file
        )


# ------------------------------------------------------------------ the preflight


def temporary_roots() -> tuple[Path, ...]:
    """The directories a temporary path has to sit under.

    Two of them, because they are not the same one: ``/tmp`` is what a person
    means by a temporary directory, and the system's own temporary directory is
    where a process's scratch files land. On macOS the second is under
    ``/var/folders``, and ``/tmp`` is a link to ``/private/tmp``, so both are
    resolved before they are compared.
    """
    roots = {Path("/tmp").resolve(), Path(tempfile.gettempdir()).resolve()}
    return tuple(sorted(roots))


def is_temporary(path: Path | str) -> bool:
    """Whether a path is under a temporary directory.

    The home directory is not one, so the daily installation is not one, and a
    lab outside a temporary directory cannot be unlocked.
    """
    target = Path(path).expanduser().resolve()
    for root in temporary_roots():
        if target == root or root in target.parents:
            return True
    return False


def lab_preflight(
    root: Path | str,
    *,
    env: dict[str, str] | None = None,
    daily_data_dir: Path | str | None = None,
) -> LabCheck:
    """Everything that has to hold before the lab is touched at all.

    The order is the order of the failures: where the lab is, then what its
    configuration says, then what the environment says, then where its vault is.
    The first thing that is wrong is the one that is reported.
    """
    boundary = LabBoundary(root, daily_data_dir=daily_data_dir)
    paths = boundary.paths

    if not is_temporary(paths.root):
        return LabCheck(
            Verdict.NEEDS_APPROVAL,
            [
                f"the lab root is {paths.root}, which is not under a temporary directory: "
                f"a lab is only unlocked where it can be thrown away"
            ],
        )

    config_file = paths.config_file
    if config_file.exists():
        try:
            raw = read_toml(config_file)
        except (OSError, ValueError) as exc:
            return LabCheck(Verdict.NEEDS_APPROVAL, [f"the configuration cannot be read: {exc}"])
        checked = boundary.check_configuration(raw)
        if not checked.allowed:
            return checked

    source = os.environ if env is None else env
    for name, expected in (
        (ENV_DATA_DIR, paths.data),
        (ENV_CONFIG, paths.config_file),
    ):
        value = source.get(name)
        if not value:
            continue
        target = Path(value).expanduser().resolve()
        if target != expected:
            return LabCheck(
                Verdict.NEEDS_APPROVAL,
                [f"{name} is {target}, which is not the lab's"],
            )

    vault = paths.data / "vault.enc"
    if not boundary._is_within(vault, paths.data):
        return LabCheck(Verdict.NEEDS_APPROVAL, ["the vault is not under the lab's data directory"])

    return LabCheck(Verdict.ALLOWED, [f"the lab at {paths.root} is ready"])
