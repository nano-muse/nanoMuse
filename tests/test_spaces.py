from __future__ import annotations

from pathlib import Path

import pytest

from nanomuse.server.spaces import scan_spaces, valid_space_name


def test_space_names_are_single_unambiguous_segments() -> None:
    for name in ("catalog", "产品 目录", "2026-家計簿_v2", "cafe\u0301"):
        assert valid_space_name(name)
    for name in ("", " ", " a", "a ", ".", "..", ".a", "a/b", "a\\b", "a%2Fb", "a?", "a#", "a\n"):
        assert not valid_space_name(name)


def test_scan_only_direct_nonempty_pages(tmp_path: Path) -> None:
    assert scan_spaces(tmp_path) == []
    root = tmp_path / "spaces"
    for name in ("catalog", ".hidden", "nested/app", "other", "empty", "folder/index.html"):
        (root / name).mkdir(parents=True)
    for name in ("catalog", ".hidden", "nested/app"):
        (root / name / "index.html").write_text("page")
    (root / "other" / "page.html").touch()
    (root / "empty" / "index.html").touch()
    (root / "index.html").write_text("outside")
    assert [item["path"] for item in scan_spaces(tmp_path)] == ["spaces/catalog/index.html"]


def test_scan_does_not_follow_links(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    folder = workspace / "spaces" / "linked"
    folder.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "index.html").write_text("private")
    try:
        (folder / "index.html").symlink_to(outside / "index.html")
        (folder.parent / "alias").symlink_to(outside, target_is_directory=True)
        (tmp_path / "spaces").symlink_to(folder.parent, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    assert scan_spaces(workspace) == []
    assert scan_spaces(tmp_path) == []
