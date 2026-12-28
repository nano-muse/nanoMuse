"""Named HTML pages in one workspace, independent of the recent-files limit."""

from __future__ import annotations

import stat
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def valid_space_name(name: str) -> bool:
    """A single path segment, preserved exactly as written by the agent."""
    return (
        bool(name)
        and name[0].isalnum()
        and not name.endswith(" ")
        and all(c in " _-" or unicodedata.category(c)[0] in "LNM" for c in name)
    )


def scan_spaces(workspace: Path) -> list[dict[str, Any]]:
    root = workspace / "spaces"
    try:
        if not stat.S_ISDIR(root.lstat().st_mode):
            return []
        folders = list(root.iterdir())
    except OSError:
        return []

    entries = []
    for folder in folders:
        if not valid_space_name(folder.name):
            continue
        page = folder / "index.html"
        try:
            if not stat.S_ISDIR(folder.lstat().st_mode):
                continue
            info = page.lstat()
            if not stat.S_ISREG(info.st_mode) or not info.st_size:
                continue
            modified = datetime.fromtimestamp(info.st_mtime, UTC).isoformat(timespec="seconds")
        except (OSError, OverflowError, ValueError):
            continue  # Missing, unreadable or removed during the scan.
        entries.append(
            {
                "name": folder.name,
                "path": page.relative_to(workspace).as_posix(),
                "size": info.st_size,
                "modified": modified,
            }
        )
    return sorted(entries, key=lambda entry: entry["modified"], reverse=True)
