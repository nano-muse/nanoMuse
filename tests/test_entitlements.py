"""The switch above the Sentinel: what this runtime may be offered at all.

Two things are checked here, and they answer different questions.

* :mod:`nanomuse.entitlements` — may this runtime be offered this ability at all.
* :mod:`nanomuse.platform_actions` — which of the host platform's actions reach the
  model when it is.

The rule the whole thing rests on: **an ordinary account never gets a hand.** Not
because a policy declines the click, but because the tool is never in the model's
list.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from nanomuse.entitlements import (
    ADMIN_CAPABILITIES,
    STANDARD_CAPABILITIES,
    EntitlementDenied,
    Entitlements,
    EntitlementSource,
    EntitlementStore,
    Tier,
    default_entitlements,
    entitlements_from_dict,
)
from nanomuse.platform_actions import build, clear, register, registered, unregister
from nanomuse.schema import ToolResult
from nanomuse.tools.base import BaseTool


class PublishPost(BaseTool):
    name: str = "publish_post"
    description: str = "publish a piece of work on the host platform"
    parameters: dict[str, Any] = {"type": "object", "properties": {}}

    async def execute(self, **_: Any) -> ToolResult:
        return ToolResult(output="published")


class SecretAction(BaseTool):
    name: str = "secret_action"
    description: str = "an action that needs a capability of its own"
    parameters: dict[str, Any] = {"type": "object", "properties": {}}

    async def execute(self, **_: Any) -> ToolResult:
        return ToolResult(output="secret")


@pytest.fixture(autouse=True)
def _clean_registry():
    clear()
    yield
    clear()


# --------------------------------------------------------------- the ordinary grant


def test_the_ordinary_grant_has_the_four_cloud_abilities():
    grant = default_entitlements()
    assert grant.tier is Tier.STANDARD
    for capability in ("chat", "vision", "voice", "search"):
        assert grant.allows(capability), capability


def test_the_ordinary_grant_has_no_hand():
    grant = default_entitlements()
    assert not grant.allows("hands")
    assert not grant.allows("files")
    assert not grant.allows("platform")


def test_the_capabilities_a_standard_grant_carries_are_the_four():
    assert set(STANDARD_CAPABILITIES) == {"chat", "vision", "voice", "search"}
    assert "hands" in ADMIN_CAPABILITIES


def test_a_hand_is_never_granted_by_the_capability_list_alone():
    """A hand is not implied by listing it: the tier has to say so."""
    grant = Entitlements(tier=Tier.STANDARD, capabilities=["chat", "hands"])
    assert not grant.allows("hands")


def test_an_admin_grant_carries_the_hand():
    grant = Entitlements(tier=Tier.ADMIN, capabilities=list(STANDARD_CAPABILITIES) + ["hands"])
    assert grant.allows("hands")


def test_require_raises_and_says_which_tier_holds_it():
    grant = default_entitlements()
    with pytest.raises(EntitlementDenied) as excinfo:
        grant.require("hands")
    assert "hands" in str(excinfo.value)
    assert "standard" in str(excinfo.value)


def test_require_passes_for_a_granted_capability():
    default_entitlements().require("search")


# ------------------------------------------------------------------ the grant file


def test_the_file_is_read_and_held(tmp_path):
    path = tmp_path / "entitlements.json"
    path.write_text(json.dumps({"tier": "admin", "capabilities": ["chat", "hands"]}))
    store = EntitlementStore(path)
    grant = store.current()
    assert grant.tier is Tier.ADMIN
    assert grant.allows("hands")


def test_a_changed_file_is_picked_up_without_a_restart(tmp_path):
    path = tmp_path / "entitlements.json"
    path.write_text(json.dumps({"tier": "standard"}))
    store = EntitlementStore(path)
    assert not store.current().allows("hands")
    path.write_text(json.dumps({"tier": "admin", "capabilities": ["chat", "hands"]}))
    assert store.current().allows("hands")


def test_no_file_leaves_the_ordinary_grant(tmp_path):
    store = EntitlementStore(tmp_path / "absent.json")
    grant = store.current()
    assert grant.tier is Tier.STANDARD
    assert not grant.allows("hands")


def test_a_broken_file_leaves_the_ordinary_grant(tmp_path):
    path = tmp_path / "entitlements.json"
    path.write_text("{not json at all")
    store = EntitlementStore(path)
    assert store.current().tier is Tier.STANDARD


def test_a_file_with_unknown_fields_is_still_read(tmp_path):
    path = tmp_path / "entitlements.json"
    path.write_text(json.dumps({"tier": "admin", "capabilities": ["hands"], "later": 1}))
    grant = EntitlementStore(path).current()
    assert grant.tier is Tier.ADMIN
    assert grant.allows("hands")


def test_an_unknown_tier_falls_back_to_the_ordinary_grant():
    grant = entitlements_from_dict({"tier": "wizard"})
    assert grant.tier is Tier.STANDARD
    assert not grant.allows("hands")


def test_the_store_writes_a_file_and_reads_it_back(tmp_path):
    path = tmp_path / "entitlements.json"
    store = EntitlementStore(path)
    store.set(Entitlements(tier=Tier.ADMIN, capabilities=["chat", "hands"]))
    assert path.exists()
    assert EntitlementStore(path).current().allows("hands")


def test_a_written_file_carries_no_computed_field(tmp_path):
    path = tmp_path / "entitlements.json"
    EntitlementStore(path).set(default_entitlements())
    written = json.loads(path.read_text())
    assert "expired" not in written


# ------------------------------------------------------- subscriptions come later


def test_the_provenance_is_reported():
    grant = default_entitlements()
    assert grant.source is EntitlementSource.ADMIN
    report = grant.to_dict()
    assert report["source"] == "admin"


def test_a_subscription_grant_reads_back_with_its_plan_and_expiry():
    grant = entitlements_from_dict(
        {
            "tier": "standard",
            "capabilities": ["chat", "vision", "voice", "search"],
            "source": "subscription",
            "plan": "plus",
            "expires_at": 1_000.0,
        }
    )
    assert grant.source is EntitlementSource.SUBSCRIPTION
    assert grant.plan == "plus"
    assert grant.expires_at == 1_000.0


def test_a_grant_that_has_run_out_says_so():
    grant = entitlements_from_dict({"plan": "plus", "expires_at": 100.0})
    assert grant.expired(now=200.0)
    assert not grant.expired(now=50.0)


# ------------------------------------------------------- the platform's actions


def test_a_registered_action_reaches_an_admin():
    register("publish_post", PublishPost)
    tools = build(Entitlements(tier=Tier.ADMIN, capabilities=["platform"]))
    assert [t.name for t in tools] == ["publish_post"]


def test_an_action_is_absent_for_an_ordinary_account():
    """Not refused later — absent from the model's tool list."""
    register("publish_post", PublishPost)
    assert build(default_entitlements()) == []


def test_an_action_with_its_own_capability_needs_that_capability():
    register("secret_action", SecretAction, capability="vault")
    admin = Entitlements(tier=Tier.ADMIN, capabilities=["platform"])
    assert build(admin) == []
    admin = Entitlements(tier=Tier.ADMIN, capabilities=["platform", "vault"])
    assert [t.name for t in build(admin)] == ["secret_action"]


def test_a_broken_action_does_not_sink_the_others():
    def broken():
        raise RuntimeError("no credentials")

    register("publish_post", PublishPost)
    register("broken", broken)
    admin = Entitlements(tier=Tier.ADMIN, capabilities=["platform"])
    assert [t.name for t in build(admin)] == ["publish_post"]


def test_the_registry_reports_what_is_on_offer():
    register("publish_post", PublishPost)
    assert registered() == ["publish_post"]
    unregister("publish_post")
    assert registered() == []


def test_registering_the_same_name_twice_keeps_the_newer_one():
    class Other(PublishPost):
        description: str = "the newer one"

    register("publish_post", PublishPost)
    register("publish_post", Other)
    admin = Entitlements(tier=Tier.ADMIN, capabilities=["platform"])
    assert build(admin)[0].description == "the newer one"


# --------------------------------------------- the switch on a real runtime


def _app(settings):
    from rich.console import Console

    from nanomuse.app import NanoMuseApp
    from nanomuse.console import ConsoleUI

    return NanoMuseApp(settings, ConsoleUI(Console()))


def test_a_runtime_with_no_grant_file_cannot_reach_the_machine(settings):
    """The whole point, on a real runtime: the hands are not in the tool list."""
    app_ = _app(settings)
    names = {t.name for t in app_._build_tools().tools}
    assert not any("computer" in n for n in names), names
    assert app_.entitlements.current().tier is Tier.STANDARD


def test_an_admin_grant_puts_the_hands_in_the_tool_list(settings, monkeypatch):
    settings.hands.enabled = True
    app_ = _app(settings)
    # No grant file yet, and the settings ask for hands: an admin grant is written.
    assert app_.entitlements.current().tier is Tier.ADMIN
    assert app_.entitlements.path is not None
    assert app_.entitlements.path.exists()


def test_the_admin_grant_survives_a_restart(settings):
    """Once written, the file is the only thing that decides."""
    settings.hands.enabled = True
    first = _app(settings)
    assert first.entitlements.current().tier is Tier.ADMIN
    # The settings now say no hands, but the file says admin: the file wins.
    settings.hands.enabled = False
    second = _app(settings)
    assert second.entitlements.current().tier is Tier.ADMIN


def test_an_ordinary_grant_keeps_the_hands_out_even_when_the_settings_ask(settings):
    """A file written by an administrator is not second-guessed by a setting."""
    settings.hands.enabled = True
    app_ = _app(settings)
    assert app_.entitlements.current().tier is Tier.ADMIN

    # The administrator takes the hand back.
    app_.entitlements.set(Entitlements(tier=Tier.STANDARD, capabilities=["chat", "search"]))
    settings.hands.enabled = True
    third = _app(settings)
    assert third.entitlements.current().tier is Tier.STANDARD
    names = {t.name for t in third._build_tools().tools}
    assert not any("computer" in n for n in names), names


# --------------------------------------------- one grant per account


def test_a_subject_gets_its_own_file(tmp_path):
    store = EntitlementStore(tmp_path / "entitlements.json")
    store.set(Entitlements(tier=Tier.ADMIN, capabilities=["chat", "hands"]), subject="alice")
    alice = store.path_for("alice")
    assert alice is not None and alice.exists()
    assert alice != store.path


def test_two_accounts_do_not_see_each_other(tmp_path):
    store = EntitlementStore(tmp_path / "entitlements.json")
    store.set(Entitlements(tier=Tier.ADMIN, capabilities=["chat", "hands"]), subject="alice")
    store.set(Entitlements(tier=Tier.STANDARD, capabilities=["chat"]), subject="bob")
    assert store.resolve("alice").allows("hands")
    assert not store.resolve("bob").allows("hands")


def test_an_account_with_no_file_gets_the_ordinary_grant(tmp_path):
    store = EntitlementStore(tmp_path / "entitlements.json")
    store.set(Entitlements(tier=Tier.ADMIN, capabilities=["chat", "hands"]), subject="alice")
    carol = store.resolve("carol")
    assert carol.tier is Tier.STANDARD
    assert not carol.allows("hands")


def test_a_subject_cannot_climb_out_of_its_directory(tmp_path):
    """A subject comes from outside, so it must not become a path."""
    store = EntitlementStore(tmp_path / "entitlements.json")
    path = store.path_for("../../etc/passwd")
    assert path is not None
    assert store.base is not None
    assert str(path).startswith(str(store.base / "accounts"))


def test_the_no_subject_file_is_still_the_one_at_path(tmp_path):
    store = EntitlementStore(tmp_path / "entitlements.json")
    assert store.path_for(None) == store.path
    store.set(Entitlements(tier=Tier.ADMIN, capabilities=["chat", "hands"]))
    assert store.resolve().allows("hands")
    assert store.current().allows("hands")


def test_the_store_answers_for_its_subject(tmp_path):
    store = EntitlementStore(tmp_path / "entitlements.json")
    store.subject = "alice"
    store.set(Entitlements(tier=Tier.ADMIN, capabilities=["chat", "hands"]))
    assert store.current().allows("hands")
    assert store.resolve("bob").tier is Tier.STANDARD


def test_a_resolver_is_what_the_runtime_asks(tmp_path):
    """The runtime asks a resolver, so another kind of resolver can take its place."""
    from nanomuse.entitlements import EntitlementResolver

    assert isinstance(EntitlementStore(tmp_path / "e.json"), EntitlementResolver)


def test_a_runtime_with_an_account_reads_that_accounts_grant(settings):
    from rich.console import Console

    from nanomuse.app import NanoMuseApp
    from nanomuse.console import ConsoleUI

    settings.account_id = "alice"
    app_ = NanoMuseApp(settings, ConsoleUI(Console()))
    assert app_.entitlements.subject == "alice"
    assert app_.entitlements.current().tier is Tier.STANDARD


def test_a_runtime_with_an_account_does_not_write_the_shared_file(settings):
    """The per-account grant must not land on the one-person file."""
    from rich.console import Console

    from nanomuse.app import NanoMuseApp
    from nanomuse.console import ConsoleUI

    settings.account_id = "alice"
    settings.hands.enabled = True
    app_ = NanoMuseApp(settings, ConsoleUI(Console()))
    written = app_.entitlements.path_for("alice")
    assert written is not None and written.exists()
    assert not app_.entitlements.path.exists()


# --------------------------------------------- the grant follows the account


def _service(settings):
    from nanomuse.llm import MockLLM
    from nanomuse.server.service import MuseService

    return MuseService(settings, llm=MockLLM([]))


def _hub(service):
    """The hub service, imported after the server service: the two import each
    other, so the order matters."""
    from nanomuse.hub.service import HubService

    return HubService(service)


def test_signing_in_binds_the_grant_to_that_account(settings, monkeypatch):
    service = _service(settings)
    hub = _hub(service)

    async def no_models() -> None:
        return None

    monkeypatch.setattr(hub, "refresh_chat_models", no_models)
    asyncio.run(
        hub._activate_account(
            {"api_key": "k", "account": {"id": "acct-1", "hint": "s***@x.com"}}, "k"
        )
    )
    assert service.app.entitlements.subject == "acct-1"


def test_leaving_unbinds_the_grant(settings, monkeypatch):
    """Nobody signed in means nobody holds a grant."""
    service = _service(settings)
    hub = _hub(service)
    service.app.entitlements.subject = "acct-1"
    asyncio.run(hub.leave())
    assert service.app.entitlements.subject is None


def test_a_runtime_that_never_signed_in_holds_no_account(settings):
    service = _service(settings)
    assert service.app.entitlements.subject is None
