"""Actions the host platform lends the assistant.

The assistant does more than talk. It can publish a piece of work on the platform the
user is on, list what they have published, invite someone to an event — the things a
person does *on the platform* rather than in the model.

Those actions live outside this runtime: the platform owns them, its rules, its
permissions and its rate limits. This module is the seam between the two, and it is
deliberately thin.

**What the platform hands over**
-------------------------------
A factory that builds a tool. The runtime calls it once, at start-up, when the
abilities are known:

.. code-block:: python

    from nanomuse.platform_actions import register

    register("publish_post", lambda: PublishPostTool(platform=platform))

**What the runtime does with it**
--------------------------------
Nothing on its own. A registered action reaches the model only when the grant holds
the ``platform`` capability — see :mod:`nanomuse/entitlements`. An ordinary account
never sees the action in the model's tool list, so the model cannot call it, and a
request to call it by name is refused by the Sentinel before anything happens.

That is the whole point of the seam: the platform decides which actions exist, the
grant decides who may use them, and this runtime never decides either.

**Why a registry and not a config file**
---------------------------------------
An action is a running object, not a setting: publishing a post opens a connection
and holds a credential. A file could name the actions, but it could not carry them,
and the names would drift from the code that serves them. The registry holds both at
once, and an action that is not registered does not exist as far as the model is
concerned.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from nanomuse.logger import logger

if TYPE_CHECKING:  # pragma: no cover - typing only
    from nanomuse.entitlements import Entitlements
    from nanomuse.tools.base import BaseTool

# The capability a registered action needs before the model is shown it.
PLATFORM_CAPABILITY = "platform"

ActionFactory = Callable[[], "BaseTool"]

_REGISTRY: dict[str, ActionFactory] = {}
_CAPABILITIES: dict[str, str] = {}


def register(
    name: str,
    factory: ActionFactory,
    *,
    capability: str = PLATFORM_CAPABILITY,
) -> None:
    """Offer an action to the assistant.

    Called by the host when it starts, before the tools are built. Registering the
    same name twice replaces the earlier factory: a host that re-registers means the
    newer one, and a warning says so rather than leaving the model looking at an
    action the host no longer serves.
    """
    if name in _REGISTRY:
        logger.warning("platform action '{}' already registered; replacing", name)
    _REGISTRY[name] = factory
    _CAPABILITIES[name] = capability


def unregister(name: str) -> None:
    """Withdraw an action."""
    _REGISTRY.pop(name, None)
    _CAPABILITIES.pop(name, None)


def registered() -> list[str]:
    """The names of the actions on offer, in a stable order."""
    return sorted(_REGISTRY)


def build(entitlements: Entitlements) -> list[BaseTool]:
    """The actions this runtime may offer the model.

    An action whose capability the grant does not hold is left out of the model's
    tool list entirely — not hidden behind a refusal, but absent. A model that cannot
    see an action does not spend turns being told it may not.
    """
    if not entitlements.allows(PLATFORM_CAPABILITY):
        return []
    tools: list[BaseTool] = []
    for name in sorted(_REGISTRY):
        capability = _CAPABILITIES.get(name, PLATFORM_CAPABILITY)
        if not entitlements.allows(capability):
            continue
        try:
            tool = _REGISTRY[name]()
        except Exception:  # noqa: BLE001 - one broken action must not sink the rest
            logger.exception("platform action '{}' failed to build", name)
            continue
        if tool is not None:
            tools.append(tool)
    return tools


def clear() -> None:
    """Forget every registered action. For tests."""
    _REGISTRY.clear()
    _CAPABILITIES.clear()
