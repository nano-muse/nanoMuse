"""Calendar-local vault key selection and reference accounting.

Calendar feeds added from the app or CLI keep their link in the vault and store
a placeholder in app-settings.json. The legacy key is derived from the display
name, which is lossy for non-ASCII names, punctuation, and letter case. This
module keeps new writes from overwriting or deleting a key that is still used
by another calendar source or another settings field.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from nanomuse.vault import PLACEHOLDER_RE

_PLACEHOLDER_ONLY = re.compile(r"^\s*\{\{\s*vault:([A-Za-z0-9_.-]+)\s*\}\}\s*$")


def legacy_calendar_vault_key(name: str, prefix: str = "CALENDAR_") -> str:
    """The key older releases derived from a calendar feed's display name."""
    return prefix + (re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_") or "FEED")


def feed_placeholder_key(feed: Any) -> str | None:
    """The vault key named by a feed's recorded URL placeholder, if any."""
    if isinstance(feed, Mapping):
        url = feed.get("url")
    else:
        url = getattr(feed, "url", None)
    if not isinstance(url, str):
        return None
    match = _PLACEHOLDER_ONLY.fullmatch(url)
    return match.group(1) if match and match.group(1).startswith("CALENDAR_") else None


def _scan(value: Any, keys: set[str]) -> None:
    if isinstance(value, str):
        keys.update(PLACEHOLDER_RE.findall(value))
    elif isinstance(value, Mapping):
        for item in value.values():
            _scan(item, keys)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            _scan(item, keys)
    elif hasattr(value, "model_dump"):
        _scan(value.model_dump(mode="json"), keys)


def _app_calendar_feeds(app_data: Any) -> list[Any]:
    if not isinstance(app_data, Mapping):
        return []
    calendar = app_data.get("calendar")
    if not isinstance(calendar, Mapping):
        return []
    feeds = calendar.get("feeds")
    return list(feeds) if isinstance(feeds, list) else []


def calendar_toml_feeds(settings: Any, app_data: Any) -> list[Any]:
    """Feeds loaded from config.toml, including ones hidden by a same-name app feed.

    load_settings captures the pre-app list. For manually built Settings in
    callers and tests, infer it by removing names owned by app-settings.json.
    """
    captured = getattr(settings, "_toml_calendar_feeds", None)
    if captured is not None:
        return list(captured)
    app_names = {
        str(feed.get("name") or "").strip()
        for feed in _app_calendar_feeds(app_data)
        if isinstance(feed, Mapping)
    }
    configured = getattr(getattr(settings, "connectors", None), "calendar", None)
    feeds = getattr(configured, "feeds", None) or []
    return [feed for feed in feeds if str(getattr(feed, "name", "")).strip() not in app_names]


def referenced_vault_keys(
    app_data: Any,
    settings: Any,
    toml_feeds: list[Any],
    *,
    skip_app_feed_name: str | None = None,
) -> set[str]:
    """Every vault key referenced by app data, other settings, and raw TOML feeds."""
    keys: set[str] = set()
    calendar = dict(app_data.get("calendar") or {})
    calendar["feeds"] = [
        f
        for f in _app_calendar_feeds(app_data)
        if skip_app_feed_name is None
        or not isinstance(f, Mapping)
        or f.get("name") != skip_app_feed_name
    ]
    _scan({**app_data, "calendar": calendar}, keys)
    # Avoid counting the merged list twice, but keep shadowed TOML subscriptions.
    _scan(settings.model_dump(mode="json", exclude={"connectors": {"calendar": {"feeds"}}}), keys)
    _scan(toml_feeds, keys)
    return keys


def allocate_calendar_vault_key(
    name: str,
    app_data: Any,
    settings: Any,
    toml_feeds: list[Any],
    existing: list[str],
) -> str:
    """Choose a key that does not overwrite a reference belonging to another entry."""
    blocked = referenced_vault_keys(
        app_data,
        settings,
        toml_feeds,
        skip_app_feed_name=name,
    )
    old = next(
        (
            feed
            for feed in _app_calendar_feeds(app_data)
            if isinstance(feed, Mapping) and feed.get("name") == name
        ),
        None,
    )
    recorded = feed_placeholder_key(old)
    if recorded and recorded not in blocked:
        return recorded
    blocked.update(existing)
    base = legacy_calendar_vault_key(name)
    if base not in blocked:
        return base
    number = 2
    while f"{base}_{number}" in blocked:
        number += 1
    return f"{base}_{number}"


__all__ = [
    "allocate_calendar_vault_key",
    "calendar_toml_feeds",
    "feed_placeholder_key",
    "legacy_calendar_vault_key",
    "referenced_vault_keys",
]
