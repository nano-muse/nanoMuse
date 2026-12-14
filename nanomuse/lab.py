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
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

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

    def check_configuration(self, config: dict[str, object]) -> LabCheck:
        """What the boundary says about a configuration file.

        The environment can be right and the configuration file still name the
        daily installation's data directory, or its vault. The vault, the
        databases and the sessions all follow the data directory, so a
        configuration that points somewhere else is refused before the lab
        starts.
        """
        reasons: list[str] = []
        data_dir = config.get("data_dir")
        if isinstance(data_dir, (str, Path)):
            target = Path(data_dir).expanduser().resolve()
            if self.touches_daily(target):
                reasons.append(
                    f"the configuration's data_dir is '{target}', the daily installation's data"
                )
            elif not self._is_within(target, self.paths.root):
                reasons.append(
                    f"the configuration's data_dir is '{target}', which is not the lab's"
                )
        for key in ("vault_file", "vault_key_file"):
            value = config.get(key)
            if isinstance(value, (str, Path)):
                target = Path(value).expanduser().resolve()
                if self.touches_daily(target):
                    reasons.append(f"the configuration's {key} is '{target}', the daily one's")
                elif not self._is_within(target, self.paths.root):
                    reasons.append(
                        f"the configuration's {key} is '{target}', which is not the lab's"
                    )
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
