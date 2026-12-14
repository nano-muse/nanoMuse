"""What this runtime may do, and who said so.

Two questions this module answers, and they are not the same question:

* :mod:`nanomuse.sentinel` asks *may this one action run right now* — the mouse, the
  shell, a mail send, one call at a time, with the user's approval where it needs it.
* This module asks *may this runtime be offered this kind of ability at all* — a
  capability granted to an account, an installation or a session, before any action
  is even in view.

The first is a gate on a running agent. This is the switch above it.

**Why it exists**
----------------
The desktop runtime can drive the machine it runs on: it moves the mouse, types, takes
the screen. That is a fine thing for the person who installed it and a completely
different thing to hand to a stranger. The runtime that talks to the web, to a relay or
to a phone has no business moving anyone's cursor, and the difference should not live
in a comment, a flag in someone's shell profile, or the absence of an operator
process that happened not to be running.

So the abilities are named, and named ones are switched:

* ``chat``    — talking to the model.
* ``vision``  — looking at a picture the user sent.
* ``voice``   — speech in, speech out.
* ``search``  — finding things on the web.
* ``hands``   — driving the machine: mouse, keyboard, screen. **Administrators only.**
* ``files``   — reading and writing the workspace beyond the agent's own notes.
* ``platform`` — the actions the host platform lends the assistant (see
  :mod:`nanomuse.platform_actions`).

``standard`` — the ordinary user: the first four, all of them served from the cloud.
The machine is never touched, because the machine is never given a hand.

``admin`` — the operator of an installation: everything ``standard`` has, plus the
hands, the files and the platform's actions.

**Who holds the switch**
-----------------------
An administrator edits one file and the runtime reads it. Nothing in the agent's
reach can widen it: the agent has no tool that writes the entitlements file, and a
runtime whose file says ``standard`` cannot reach a hand even if an operator process
happens to be listening.

**Subscriptions come later**
---------------------------
``source`` and ``plan`` exist for the day the switch stops being a file and starts
being a purchase. They are read and reported today and never written, so the shape
of the answer a billing system will give is already in place: a plan name, an expiry,
and the capabilities that plan carries. A subscription tier is nothing but a set of
capabilities, and the set is already the unit this module speaks in.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from enum import Enum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field

# The abilities an ordinary account has. Everything here is served from the cloud:
# the runtime never reaches the user's machine to answer a question.
STANDARD_CAPABILITIES: tuple[str, ...] = ("chat", "vision", "voice", "search")

# What an administrator adds.
ADMIN_CAPABILITIES: tuple[str, ...] = ("hands", "files", "platform")

# The abilities that reach the machine the runtime sits on. They are the ones a
# stranger must never be given, so they are named apart and never implied by a tier
# that was not asked for.
DEVICE_CAPABILITIES: frozenset[str] = frozenset({"hands"})


class Tier(str, Enum):
    """How much a runtime is allowed to reach for."""

    STANDARD = "standard"
    ADMIN = "admin"


class EntitlementSource(str, Enum):
    """Who granted the abilities, and so who to ask when they change."""

    ADMIN = "admin"
    # For the day the switch is a purchase rather than a file. Read and reported
    # today, never written: see the module docstring.
    SUBSCRIPTION = "subscription"


class Entitlements(BaseModel):
    """The abilities one runtime holds, and the provenance of the grant."""

    tier: Tier = Tier.STANDARD
    capabilities: list[str] = Field(default_factory=lambda: list(STANDARD_CAPABILITIES))
    source: EntitlementSource = EntitlementSource.ADMIN
    # The day a subscription stands in: which plan bought these abilities, and when
    # it runs out. Unused while an administrator holds the switch.
    plan: str = ""
    expires_at: float | None = None

    def allows(self, capability: str) -> bool:
        """May this runtime use ``capability``?"""
        if capability in DEVICE_CAPABILITIES and self.tier is not Tier.ADMIN:
            # A hand is never granted by accident: the tier has to be the one that
            # says so, whatever the capability list happens to contain.
            return False
        return capability in self.capabilities

    def expired(self, now: float | None = None) -> bool:
        """Has the grant run out?"""
        if self.expires_at is None:
            return False
        return (now if now is not None else time.time()) >= self.expires_at

    def require(self, capability: str) -> None:
        """Raise unless ``capability`` is granted.

        The message says which tier holds it, so a person reading the log knows
        whether to change the file or to ask for an account.
        """
        if self.allows(capability):
            return
        raise EntitlementDenied(
            f"this runtime is not allowed to use '{capability}' "
            f"(tier: {self.tier.value}, source: {self.source.value})"
        )

    def to_dict(self) -> dict[str, Any]:
        """A plain report of the grant, safe to show a person."""
        return {
            "tier": self.tier.value,
            "capabilities": sorted(self.capabilities),
            "source": self.source.value,
            "plan": self.plan,
            "expires_at": self.expires_at,
            "expired": self.expired(),
        }


class EntitlementDenied(RuntimeError):
    """The runtime asked for an ability its grant does not carry."""


def default_entitlements() -> Entitlements:
    """The grant a runtime with no file gets: an ordinary user, cloud only."""
    return Entitlements()


def entitlements_from_dict(data: dict[str, Any]) -> Entitlements:
    """Read a grant from a mapping, ignoring what it does not understand.

    A file written by a later version may carry fields this one has never heard of;
    an unknown field is not a reason to refuse the whole grant.
    """
    known = {
        "tier": data.get("tier", Tier.STANDARD.value),
        "capabilities": list(data.get("capabilities") or STANDARD_CAPABILITIES),
        "source": data.get("source", EntitlementSource.ADMIN.value),
        "plan": str(data.get("plan") or ""),
        "expires_at": data.get("expires_at"),
    }
    try:
        return Entitlements(**known)
    except Exception:
        # A broken file must not leave a runtime with no abilities at all and no
        # way to say why: fall back to the ordinary grant, which touches nothing.
        return default_entitlements()


@runtime_checkable
class EntitlementResolver(Protocol):
    """Who says what a runtime may do.

    The runtime asks this and nothing else about where the answer comes from. Today
    the answer comes from a file the administrator wrote. The day the switch becomes
    a purchase, it comes from whatever the billing service says, and the runtime
    does not change: it asks, and it is told.

    A resolver is asked **per subject** — the account it is answering for. That is
    the whole point: one resolver serving many accounts must never answer for the
    wrong one, so ``subject`` is a required argument rather than an attribute of
    the resolver. A resolver that cannot tell accounts apart cannot be used here.
    """

    def resolve(self, subject: str | None = None) -> Entitlements:
        """The grant in force for ``subject``."""
        ...


class EntitlementStore:
    """The administrator's file, read on demand.

    The file is re-read when it changes, so switching a runtime from ``standard`` to
    ``admin`` does not need a restart, and switching it back does not either.

    **One subject, or many.** With no subject the grant is the one file at ``path``:
    a runtime with an installation of its own, one person, one grant. With a subject
    the file is looked for under ``<base>/accounts/<subject>/entitlements.json``, so
    one installation can hold a grant per account without any of them seeing
    another's. ``path`` is the no-subject file and ``path_for`` is the other one.
    """

    def __init__(self, path: Path | None = None, *, base: Path | None = None) -> None:
        self.path = Path(path) if path else None
        # Where the per-account files live. Defaults to the no-subject file's
        # directory, so a runtime with one file keeps one file.
        self.base = Path(base) if base else (self.path.parent if self.path else None)
        self._cached: Entitlements | None = None
        self._stamp: float | None = None
        self._cache_key: tuple[Path | None, float | None] | None = None

    def _mtime(self) -> float | None:
        if self.path is None or not self.path.exists():
            return None
        try:
            return self.path.stat().st_mtime
        except OSError:
            return None

    def path_for(self, subject: str | None = None) -> Path | None:
        """Where the grant for ``subject`` lives.

        No subject means the file this store was built with. A subject means a file
        of its own under ``<base>/accounts/<subject>/``. The subject is put through
        a digest rather than used as a path, because a subject comes from outside
        (a relay will hand one over) and a path built from it could climb out of
        the directory it belongs in.
        """
        if not subject:
            return self.path
        if self.base is None:
            return None
        digest = hashlib.sha256(subject.encode("utf-8")).hexdigest()[:32]
        return self.base / "accounts" / digest / "entitlements.json"

    def resolve(self, subject: str | None = None) -> Entitlements:
        """The grant in force for ``subject``."""
        path = self.path_for(subject)
        if path is None:
            return default_entitlements()
        return self._read(path)

    def _read(self, path: Path) -> Entitlements:
        stamp: float | None = None
        if path.exists():
            try:
                stamp = path.stat().st_mtime
            except OSError:
                stamp = None
        key = (path, stamp)
        if stamp is not None and self._cached is not None and key == self._cache_key:
            return self._cached
        grant = default_entitlements()
        if stamp is not None:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    grant = entitlements_from_dict(raw)
            except (OSError, ValueError):
                # An unreadable or malformed file leaves the ordinary grant in
                # place. Failing closed matters more here than failing loudly:
                # the file is the administrator's, and they will see the log.
                grant = default_entitlements()
        self._cached = grant
        self._stamp = stamp
        self._cache_key = key
        return grant

    def current(self) -> Entitlements:
        """The grant in force right now, for the runtime's own subject."""
        return self.resolve(self.subject)

    def set(self, grant: Entitlements, subject: str | None = None) -> None:
        """Write the grant. This is what an administrator calls.

        With no subject the grant goes to the file this store was built with; with
        one it goes to that subject's own file.
        """
        path = self.path_for(subject if subject is not None else self.subject)
        if path is None:
            raise RuntimeError("this runtime has no entitlements file to write")
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = grant.to_dict()
        payload.pop("expired", None)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self._cached = None
        self._stamp = None
        self._cache_key = None

    subject: str | None = None
    """The account this store answers for. Empty means one person, one file."""


def default_entitlements_path(data_dir: Path | str | None = None) -> Path:
    """Where the grant lives when nobody says otherwise."""
    base = Path(data_dir) if data_dir else Path(os.environ.get("NANOMUSE_DATA_DIR", "./data"))
    return base / "entitlements.json"
