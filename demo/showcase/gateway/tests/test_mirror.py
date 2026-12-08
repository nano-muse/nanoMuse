"""The mirror box's two scripts, run against a temporary directory: the traffic tally keeps
every line across a roll of the log, and the release mirror never shows half a package."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import os
import sqlite3
import sys
import urllib.parse
from pathlib import Path
from types import ModuleType

import pytest

MIRROR = Path(__file__).resolve().parents[2] / "mirror"


def load(name: str, **env: str) -> ModuleType:
    """Import a mirror script by path (``release-sync.py`` is not an importable name) with
    its environment set first, since both read theirs at import time."""
    for k, v in env.items():
        os.environ[k] = v
    spec = importlib.util.spec_from_file_location(f"mirror_{name}", MIRROR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def traffic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    logs = tmp_path / "caddy"
    logs.mkdir()
    monkeypatch.setenv("TRAFFIC_LOG_DIR", str(logs))
    monkeypatch.setenv("TRAFFIC_LOG_NAME", "site.log")
    monkeypatch.setenv("TRAFFIC_DB", str(tmp_path / "traffic.db"))
    mod = load("traffic")
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(mod.SCHEMA)
    return mod, logs, conn


def lines(mod: ModuleType, conn: sqlite3.Connection) -> list[bytes]:
    return list(mod.read_new_lines(conn))


def roll(logs: Path, name: str, when: float) -> Path:
    """What Caddy does: the current file is renamed, a new empty one takes its place."""
    rolled = logs / name
    (logs / "site.log").rename(rolled)
    os.utime(rolled, (when, when))
    (logs / "site.log").write_bytes(b"")
    return rolled


def test_the_lines_of_a_rolled_log_are_read_once_and_in_order(traffic):
    mod, logs, conn = traffic
    now = 1_700_000_000.0
    current = logs / "site.log"
    current.write_bytes(b"a1\na2\n")
    assert lines(mod, conn) == [b"a1\n", b"a2\n"]
    # more is written, then the file rolls: the rest of the old file is read from the copy
    current.write_bytes(b"a1\na2\na3\n")
    roll(logs, "site-2024-01-01T00-00-00.000.log", now - 300)
    current.write_bytes(b"b1\n")
    assert lines(mod, conn) == [b"a3\n", b"b1\n"]
    # two rolls between two runs: the middle file used to be lost
    current.write_bytes(b"b1\nb2\n")
    roll(logs, "site-2024-01-01T01-00-00.000.log", now - 200)
    current.write_bytes(b"c1\nc2\n")
    roll(logs, "site-2024-01-01T02-00-00.000.log", now - 100)
    current.write_bytes(b"d1")  # not finished yet: next run
    assert lines(mod, conn) == [b"b2\n", b"c1\n", b"c2\n"]
    current.write_bytes(b"d1\n")
    assert lines(mod, conn) == [b"d1\n"]
    assert lines(mod, conn) == []


def test_a_rolled_file_that_is_gone_loses_only_itself(traffic):
    mod, logs, conn = traffic
    now = 1_700_000_000.0
    current = logs / "site.log"
    current.write_bytes(b"a1\n")
    assert lines(mod, conn) == [b"a1\n"]
    mod.set_state(conn, "last_run", str(int(now - 1000)))
    # the file that was current then has been rolled and then removed (past roll_keep);
    # one older rolled file is from before the last run and was tallied by it already
    older = logs / "site-2023-12-31T00-00-00.000.log"
    older.write_bytes(b"old\n")
    os.utime(older, (now - 5000, now - 5000))
    current.write_bytes(b"a1\na2\n")
    gone = roll(logs, "site-2024-01-01T00-00-00.000.log", now - 500)
    held = gone.open("rb")  # keeps the inode taken, so no new file here gets the saved number
    gone.unlink()
    current.write_bytes(b"b1\n")
    roll(logs, "site-2024-01-01T01-00-00.000.log", now - 100)
    gz = logs / "site-2024-01-01T01-30-00.000.log.gz"
    gz.write_bytes(b"not read\n")
    os.utime(gz, (now - 50, now - 50))
    current.write_bytes(b"c1\n")
    assert lines(mod, conn) == [b"b1\n", b"c1\n"]
    held.close()


def test_a_truncated_log_is_read_from_the_top(traffic):
    mod, logs, conn = traffic
    current = logs / "site.log"
    current.write_bytes(b"a1\na2\na3\n")
    assert len(lines(mod, conn)) == 3
    current.write_bytes(b"z\n")
    assert lines(mod, conn) == [b"z\n"]


class Body(io.BytesIO):
    """What urlopen hands back: a readable that is also a context manager."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def test_a_download_is_a_dot_file_until_it_is_whole(tmp_path: Path, monkeypatch):
    rs = load("release-sync")
    seen: list[str] = []

    def fake_urlopen(req, timeout=0):
        seen.append(sorted(p.name for p in tmp_path.iterdir()).__repr__())
        return Body(b"PACKAGE")

    monkeypatch.setattr(rs.urllib.request, "urlopen", fake_urlopen)
    dst = tmp_path / "nanoMuse-1.0.apk"
    assert rs.part_of(dst).name == ".nanoMuse-1.0.apk.part"
    rs.download("https://example.invalid/a.apk", dst, len(b"PACKAGE"))
    assert dst.read_bytes() == b"PACKAGE"
    assert [p.name for p in tmp_path.iterdir()] == ["nanoMuse-1.0.apk"]
    # a size that does not match leaves nothing behind, visible or hidden
    with pytest.raises(OSError):
        rs.download("https://example.invalid/b.apk", tmp_path / "b.apk", 3)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["nanoMuse-1.0.apk"]
    # nor does a connection that breaks
    monkeypatch.setattr(
        rs.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError())
    )
    with pytest.raises(OSError):
        rs.download("https://example.invalid/c.apk", tmp_path / "c.apk", 0)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["nanoMuse-1.0.apk"]


def test_the_releases_list_must_be_a_list(monkeypatch):
    rs = load("release-sync")
    monkeypatch.setattr(
        rs.urllib.request,
        "urlopen",
        lambda *a, **k: Body(b'{"message": "API rate limit exceeded"}'),
    )
    with pytest.raises(ValueError):
        rs.releases()
    monkeypatch.setattr(
        rs.urllib.request,
        "urlopen",
        lambda *a, **k: Body(
            b'[{"tag_name": "v2", "published_at": "2024-02-01T00:00:00Z"}, "odd",'
            b' {"tag_name": "v1", "published_at": "2024-01-01T00:00:00Z", "draft": true}]'
        ),
    )
    assert [r["tag_name"] for r in rs.releases()] == ["v2"]


LATEST_YML = """version: {version}
files:
  - url: {name}
    sha512: {sha512}
    size: {size}
path: {name}
sha512: {sha512}
releaseDate: '2026-10-14T00:00:00.000Z'
"""


def windows_set(folder: Path, version: str, installer: bytes, blockmap: bool = True) -> str:
    """What the Windows build attaches to a release, written into a tag's folder: the
    installer, its .blockmap and latest.yml with the installer's SHA-512. Returns the name."""
    name = f"nanoMuse-Desktop-{version}-win-x64.exe"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(installer)
    if blockmap:
        (folder / f"{name}.blockmap").write_bytes(b"blocks")
    sha512 = base64.b64encode(hashlib.sha512(installer).digest()).decode()
    yml = LATEST_YML.format(version=version, name=name, sha512=sha512, size=len(installer))
    (folder / "latest.yml").write_text(yml)
    return name


def test_the_update_metadata_is_read_in_both_shapes():
    rs = load("release-sync")
    text = LATEST_YML.format(version="1.0.5", name="a%20b.exe", sha512="c2hh", size=3)
    assert rs.update_metadata(text) == ("a b.exe", "c2hh")
    assert rs.update_metadata("path: only.exe\nsha512: 'YWJj'\n") == ("only.exe", "YWJj")
    assert rs.update_metadata("version: 1.0.5\nfiles: []\n") is None
    assert rs.update_metadata("<html>not found</html>") is None


def test_the_windows_feed_moves_only_to_a_complete_set(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("WWW_ROOT", str(tmp_path))
    rs = load("release-sync")
    root = tmp_path / "dl"
    tags: list[str] = []
    monkeypatch.setattr(
        rs, "releases", lambda: [{"tag_name": t, "published_at": f"2026-{t[1:]}"} for t in tags]
    )
    monkeypatch.setattr(rs, "sync_release", lambda rel, root: [])

    def index() -> dict:
        return json.loads((root / "index.json").read_text())

    # one release with the whole set: the feed is it
    tags[:] = ["v1"]
    windows_set(root / "v1", "1.0.1", b"ONE")
    assert rs.main() == 0
    assert os.readlink(root / "latest") == "v1" and os.readlink(root / "win") == "v1"
    assert index()["win"] == "v1"
    # a newer release whose Windows build has not finished (no blockmap yet): latest moves,
    # the feed stays on the release whose set is whole
    tags[:] = ["v2", "v1"]
    windows_set(root / "v2", "1.0.2", b"TWO", blockmap=False)
    assert rs.main() == 0
    assert os.readlink(root / "latest") == "v2" and os.readlink(root / "win") == "v1"
    assert index()["win"] == "v1"
    # the blockmap arrives: the feed moves
    (root / "v2" / "nanoMuse-Desktop-1.0.2-win-x64.exe.blockmap").write_bytes(b"blocks")
    assert rs.main() == 0
    assert os.readlink(root / "win") == "v2" and index()["win"] == "v2"
    # a release whose installer is not the one latest.yml promises never becomes the feed,
    # and the journal says so; v1 is gone (older than the two kept) and the feed is still v2
    tags[:] = ["v3", "v2"]
    name = windows_set(root / "v3", "1.0.3", b"THREE")
    (root / "v3" / name).write_bytes(b"THREE?")
    capsys.readouterr()
    assert rs.main() == 0
    assert os.readlink(root / "win") == "v2" and not (root / "v1").exists()
    assert "v3/nanoMuse-Desktop-1.0.3-win-x64.exe: not the SHA-512" in capsys.readouterr().err
    # nothing kept carries a set any more: the link goes rather than dangling
    tags[:] = ["v4", "v3"]
    (root / "v4").mkdir()
    assert rs.main() == 0
    assert not (root / "win").is_symlink() and index()["win"] is None
    assert os.readlink(root / "latest") == "v4"


def release_assets(files: dict[str, bytes], generation: int = 1) -> dict:
    return {
        "tag_name": "v1.0.10",
        "assets": [
            {
                "id": generation * 1000 + index,
                "name": name,
                "size": len(data),
                "updated_at": f"2026-12-06T00:00:0{generation}Z",
                "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                "browser_download_url": "https://example.invalid/" + name,
            }
            for index, (name, data) in enumerate(files.items())
        ],
    }


def desktop_assets(content: bytes) -> dict[str, bytes]:
    version = "1.0.10"
    files = {
        f"nanoMuse-Desktop-{version}-{suffix}": content
        for suffix in (
            "win-x64.exe",
            "win-x64.exe.blockmap",
            "mac-arm64.dmg",
            "mac-arm64.zip",
            "mac-x64.dmg",
            "mac-x64.zip",
            "linux-x64.AppImage",
            "linux-x64.deb",
            "linux-x64.tar.gz",
        )
    }
    files["latest.yml"] = LATEST_YML.format(
        version=version,
        name=f"nanoMuse-Desktop-{version}-win-x64.exe",
        sha512=base64.b64encode(hashlib.sha512(content).digest()).decode(),
        size=len(content),
    ).encode()
    files["SHA256SUMS-desktop.txt"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in files.items()
    ).encode()
    return files


def mock_assets(rs: ModuleType, monkeypatch, files: dict[str, bytes]) -> list[str]:
    downloads: list[str] = []

    def fake_urlopen(req, timeout=0):
        name = urllib.parse.urlsplit(req.full_url).path.removeprefix("/")
        downloads.append(name)
        return Body(files[name])

    monkeypatch.setattr(rs.urllib.request, "urlopen", fake_urlopen)
    return downloads


@pytest.mark.skipif(sys.platform != "linux", reason="production atomic exchange is Linux-only")
@pytest.mark.parametrize("exchange_fails", [False, True])
def test_published_assets_are_readable_and_repair_does_not_chmod_live_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exchange_fails: bool
):
    rs = load("release-sync")
    files = {"app.apk": b"PACKAGE"}
    downloads = mock_assets(rs, monkeypatch, files)
    previous_umask = os.umask(0o077)
    try:
        rs.sync_release(release_assets(files), tmp_path)
        folder = tmp_path / "v1.0.10"
        asset = folder / "app.apk"
        assert folder.stat().st_mode & 0o777 == 0o755
        assert asset.stat().st_mode & 0o777 == 0o644
        # Repair an already published private directory without downloading or changing
        # the old inode while it is still live (it may also have rollback hard links).
        folder.chmod(0o700)
        asset.chmod(0o600)
        backup = tmp_path / "rollback.apk"
        os.link(asset, backup)
        downloads.clear()
        publish = rs.publish_directory

        def check_before_exchange(stage, destination):
            assert folder.stat().st_mode & 0o777 == 0o700
            assert asset.stat().st_mode & 0o777 == 0o600
            assert stage.stat().st_mode & 0o777 == 0o755
            assert (stage / "app.apk").stat().st_mode & 0o777 == 0o644
            if exchange_fails:
                raise OSError("exchange failed")
            publish(stage, destination)

        monkeypatch.setattr(rs, "publish_directory", check_before_exchange)
        rs.sync_release(release_assets(files), tmp_path)
        assert downloads == []
        assert folder.stat().st_mode & 0o777 == (0o700 if exchange_fails else 0o755)
        assert asset.stat().st_mode & 0o777 == (0o600 if exchange_fails else 0o644)
        assert asset.read_bytes() == backup.read_bytes() == b"PACKAGE"
        assert backup.stat().st_mode & 0o777 == 0o600
        assert (asset.stat().st_ino == backup.stat().st_ino) == exchange_fails
    finally:
        os.umask(previous_umask)


@pytest.mark.skipif(sys.platform != "linux", reason="production mirror runs on Linux")
def test_public_root_and_index_remain_readable_with_private_umask(tmp_path, monkeypatch):
    monkeypatch.setenv("WWW_ROOT", str(tmp_path))
    rs = load("release-sync")
    files = {"app.apk": b"PACKAGE"}
    mock_assets(rs, monkeypatch, files)
    monkeypatch.setattr(rs, "releases", lambda: [release_assets(files)])
    previous_umask = os.umask(0o077)
    try:
        assert rs.main() == 0
        assert (tmp_path / "dl").stat().st_mode & 0o777 == 0o755
        assert (tmp_path / "dl/index.json").stat().st_mode & 0o777 == 0o644
    finally:
        os.umask(previous_umask)


@pytest.mark.skipif(sys.platform != "linux", reason="production atomic exchange is Linux-only")
def test_same_size_replacements_publish_one_verified_desktop_set(tmp_path: Path, monkeypatch):
    rs = load("release-sync")
    old, new = desktop_assets(b"OLD!"), desktop_assets(b"NEW!")
    assert {n: len(d) for n, d in old.items()} == {n: len(d) for n, d in new.items()}
    downloads = mock_assets(rs, monkeypatch, old)
    rs.sync_release(release_assets(old), tmp_path)
    folder = tmp_path / "v1.0.10"
    assert rs.windows_feed_complete(folder)
    downloads.clear()
    rs.sync_release(release_assets(old), tmp_path)
    assert downloads == [], "unchanged asset identities do not download again"

    # Until the directory exchange every public file belongs to the old build.
    original_download = rs.download

    def check_old_while_downloading(*args):
        assert all((folder / name).read_bytes() == data for name, data in old.items())
        original_download(*args)

    monkeypatch.setattr(rs, "download", check_old_while_downloading)
    mock_assets(rs, monkeypatch, new)
    rs.sync_release(release_assets(new, 2), tmp_path)
    assert all((folder / name).read_bytes() == data for name, data in new.items())
    assert rs.windows_feed_complete(folder)
    assert set(rs.manifest(folder)) == set(new)
    assert not list(tmp_path.glob(".release-stage-*"))


@pytest.mark.skipif(sys.platform != "linux", reason="production atomic exchange is Linux-only")
def test_legacy_cache_is_hashed_before_adoption_and_same_size_update(tmp_path: Path, monkeypatch):
    rs = load("release-sync")
    folder = tmp_path / "v1.0.10"
    folder.mkdir()
    (folder / "app.apk").write_bytes(b"OLD!")
    files = {"app.apk": b"NEW!"}
    downloads = mock_assets(rs, monkeypatch, files)
    rs.sync_release(release_assets(files, 2), tmp_path)
    assert downloads == ["app.apk"]
    assert (folder / "app.apk").read_bytes() == b"NEW!"
    before = (folder / "app.apk").stat().st_ino
    downloads.clear()
    # A new GitHub asset ID with identical bytes records its new identity, reusing the inode.
    rs.sync_release(release_assets(files, 3), tmp_path)
    assert downloads == []
    assert (folder / "app.apk").stat().st_ino == before
    assert rs.manifest(folder)["app.apk"]["identity"]["id"] == 3000


@pytest.mark.parametrize(
    "failure",
    [
        "digest",
        "checksums",
        "checksum_coverage",
        "windows_metadata",
        "missing",
        "download",
        "exchange",
    ],
)
def test_failed_replacement_keeps_every_old_asset(tmp_path: Path, monkeypatch, failure: str):
    rs = load("release-sync")
    old, new = desktop_assets(b"OLD!"), desktop_assets(b"NEW!")
    mock_assets(rs, monkeypatch, old)
    rs.sync_release(release_assets(old), tmp_path)
    folder = tmp_path / "v1.0.10"
    before = (folder / rs.MANIFEST).read_bytes()
    if failure == "checksums":
        new["SHA256SUMS-desktop.txt"] = old["SHA256SUMS-desktop.txt"]
    elif failure == "checksum_coverage":
        new["SHA256SUMS-desktop.txt"] = new["SHA256SUMS-desktop.txt"].splitlines(keepends=True)[0]
    elif failure == "windows_metadata":
        new["latest.yml"] = old["latest.yml"]
        new["SHA256SUMS-desktop.txt"] = "".join(
            f"{hashlib.sha256(data).hexdigest()}  {name}\n"
            for name, data in new.items()
            if name != "SHA256SUMS-desktop.txt"
        ).encode()
    elif failure == "missing":
        del new["nanoMuse-Desktop-1.0.10-win-x64.exe.blockmap"]
    rel = release_assets(new, 2)
    mock_assets(rs, monkeypatch, new)
    if failure == "digest":
        rel["assets"][0]["digest"] = "sha256:" + "0" * 64
    elif failure == "download":
        monkeypatch.setattr(rs, "download", lambda *args: (_ for _ in ()).throw(OSError("offline")))
    elif failure == "exchange":
        monkeypatch.setattr(
            rs, "publish_directory", lambda *args: (_ for _ in ()).throw(OSError("unsupported"))
        )
    listing = rs.sync_release(rel, tmp_path)
    assert {a["name"] for a in listing} == set(old)
    assert all((folder / name).read_bytes() == data for name, data in old.items())
    assert (folder / rs.MANIFEST).read_bytes() == before
    assert not list(tmp_path.glob(".release-stage-*"))


def test_same_tag_windows_feed_is_revalidated(tmp_path: Path):
    rs = load("release-sync")
    name = windows_set(tmp_path / "v1.0.10", "1.0.10", b"OLD!")
    assert rs.windows_feed(tmp_path, ["v1.0.10"]) == "v1.0.10"
    (tmp_path / "v1.0.10" / name).write_bytes(b"BAD!")
    assert rs.windows_feed(tmp_path, ["v1.0.10"]) is None
    assert not (tmp_path / "win").exists()


def test_failed_new_release_does_not_replace_latest_or_remove_old_cache(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setenv("WWW_ROOT", str(tmp_path))
    rs = load("release-sync")
    root = tmp_path / "dl"
    windows_set(root / "v1.0.9", "1.0.9", b"OLD!")
    rs.point(root, "latest", "v1.0.9")
    rs.point(root, "win", "v1.0.9")
    monkeypatch.setattr(
        rs,
        "releases",
        lambda: [{"tag_name": "v1.0.10", "assets": []}, {"tag_name": "v1.0.9", "assets": []}],
    )
    assert rs.main() == 0
    assert (root / "v1.0.9").exists()
    assert not (root / "v1.0.10").exists()
    assert os.readlink(root / "latest") == "v1.0.9"
    assert json.loads((root / "index.json").read_text())["releases"][0]["tag"] == "v1.0.9"


def test_desktop_v1011_requires_linux_arm64_deb(tmp_path: Path, monkeypatch):
    rs = load("release-sync")
    version = "1.0.11"
    content = b"NEW!"
    base_suffixes = [
        "win-x64.exe",
        "win-x64.exe.blockmap",
        "mac-arm64.dmg",
        "mac-arm64.zip",
        "mac-x64.dmg",
        "mac-x64.zip",
        "linux-x64.AppImage",
        "linux-x64.deb",
        "linux-x64.tar.gz",
    ]
    incomplete = {f"nanoMuse-Desktop-{version}-{s}": content for s in base_suffixes}
    incomplete["latest.yml"] = LATEST_YML.format(
        version=version,
        name=f"nanoMuse-Desktop-{version}-win-x64.exe",
        sha512=base64.b64encode(hashlib.sha512(content).digest()).decode(),
        size=len(content),
    ).encode()
    incomplete["SHA256SUMS-desktop.txt"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in incomplete.items()
    ).encode()

    rel_missing = {
        "tag_name": f"v{version}",
        "assets": [
            {
                "id": 100 + i,
                "name": name,
                "size": len(data),
                "updated_at": "2026-12-08T00:00:00Z",
                "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                "browser_download_url": "https://example.invalid/" + name,
            }
            for i, (name, data) in enumerate(incomplete.items())
        ],
    }
    mock_assets(rs, monkeypatch, incomplete)
    assert rs.sync_release(rel_missing, tmp_path) == []

    complete = dict(incomplete)
    complete[f"nanoMuse-Desktop-{version}-linux-arm64.deb"] = content
    complete["SHA256SUMS-desktop.txt"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n"
        for name, data in complete.items()
        if name != "SHA256SUMS-desktop.txt"
    ).encode()
    rel_complete = {
        "tag_name": f"v{version}",
        "assets": [
            {
                "id": 200 + i,
                "name": name,
                "size": len(data),
                "updated_at": "2026-12-08T00:00:01Z",
                "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                "browser_download_url": "https://example.invalid/" + name,
            }
            for i, (name, data) in enumerate(complete.items())
        ],
    }
    mock_assets(rs, monkeypatch, complete)
    published = rs.sync_release(rel_complete, tmp_path)
    assert f"nanoMuse-Desktop-{version}-linux-arm64.deb" in {a["name"] for a in published}
