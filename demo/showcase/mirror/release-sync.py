#!/usr/bin/env python3
"""Mirrors the newest nanoMuse releases so a download in China does not have to reach GitHub.

Asks the GitHub API for the repository's releases, takes the newest KEEP that are neither
drafts nor pre-releases, and fetches every asset of each into WWW_ROOT/dl/<tag>/<name> —
Caddy serves that directory at https://nanomuse.cn/dl/ (mirror/nanomuse.cn.caddy). A file
is downloaded to a dot-file next to it (`.<name>.part`, which the site block's `hide .*`
keeps out of the listing) and renamed once whole, so a visitor never gets, or sees, half a
package. Asset IDs, modification times and SHA-256 digests identify replacements, including
same-size replacements under an existing tag. A hidden staging directory reuses unchanged
files with hard links. The complete set is verified before the tag directory is exchanged
atomically on Linux; a failed download or unsupported exchange leaves the old set intact.
Each download is checked
against the SHA-256 GitHub records for the asset (the `digest` field), or against the
`<name>.sha256` file the release ships, or — when there is neither — recorded as unverified
in the log. `dl/latest` is a symlink to the newest tag; `dl/index.json` lists what is here.
Tags no longer among the KEEP newest are removed.

`dl/win` is the Windows desktop's update feed (electron-updater's generic provider, the URL
in harness/desktop/electron-builder.yml): a symlink to the newest kept tag whose folder holds
the whole set the updater reads, `latest.yml`, the installer it names and that installer's
`.blockmap`, with the installer's SHA-512 the one `latest.yml` promises. A tag whose Windows
build is still running, or whose installer did not arrive whole, does not move the link: the
feed keeps serving the previous release until the new set is complete.

The systemd timer runs it every fifteen minutes (four unauthenticated API calls an hour, of
the sixty allowed); a run with nothing new makes one request and prints nothing. Idempotent.

    WWW_ROOT       where sites live (the showcase's www/ by default; /srv/www in the container)
    MIRROR_RELEASES_REPO   owner/name to mirror (nano-muse/nanoMuse)
    MIRROR_RELEASES_KEEP   how many releases to keep (2)
    GITHUB_TOKEN   optional; lifts the API limit, never needed at this cadence
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import IO

REPO = os.environ.get("MIRROR_RELEASES_REPO", "nano-muse/nanoMuse")
KEEP = max(1, int(os.environ.get("MIRROR_RELEASES_KEEP", "2")))
API = f"https://api.github.com/repos/{REPO}/releases?per_page=10"
UA = "nanomuse-release-mirror (+https://nanomuse.cn)"
CHUNK = 1 << 20
MANIFEST = ".mirror-assets.json"


def www_root() -> Path:
    env = os.environ.get("WWW_ROOT")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent / "www"


def get(url: str, accept: str = "application/octet-stream") -> urllib.request.Request:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    token = os.environ.get("GITHUB_TOKEN")
    if token and "api.github.com" in url:
        req.add_header("Authorization", f"Bearer {token}")
    return req


def releases() -> list[dict]:
    with urllib.request.urlopen(get(API, "application/vnd.github+json"), timeout=30) as r:
        data = json.load(r)
    if not isinstance(data, list):
        raise ValueError(f"the releases API answered with {type(data).__name__}, not a list")
    good = [
        x
        for x in data
        if isinstance(x, dict)
        and not x.get("draft")
        and not x.get("prerelease")
        and x.get("tag_name")
    ]
    good.sort(key=lambda x: x.get("published_at") or "", reverse=True)
    return good[:KEEP]


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def sha512_base64_of(path: Path) -> str:
    """The SHA-512 of a file the way electron-builder writes it into latest.yml: base64."""
    h = hashlib.sha512()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return base64.b64encode(h.digest()).decode("ascii")


def update_metadata(text: str) -> tuple[str, str] | None:
    """The installer's name and its SHA-512 from a latest.yml of electron-builder's, or None
    when the file is not in that shape. Read with a pattern rather than a YAML library so the
    script stays on the standard library: the metadata is a few fixed keys, the first entry
    of ``files`` (``url``, a name relative to the feed, and ``sha512``), echoed by ``path``
    and ``sha512`` at the top level for older updaters."""
    entry = re.search(r"^files:\s*\n  - url:\s*(\S+)\s*\n    sha512:\s*(\S+)", text, re.M)
    if entry:
        return urllib.parse.unquote(entry.group(1).strip("'\"")), entry.group(2).strip("'\"")
    path = re.search(r"^path:\s*(\S+)\s*$", text, re.M)
    sha = re.search(r"^sha512:\s*(\S+)\s*$", text, re.M)
    if path and sha:
        return urllib.parse.unquote(path.group(1).strip("'\"")), sha.group(1).strip("'\"")
    return None


def windows_feed_complete(folder: Path, verify: bool = True) -> bool:
    """Whether a tag's folder holds everything the Windows updater will ask the feed for:
    latest.yml, the installer it names and the installer's .blockmap, the installer's bytes
    being the ones the metadata promises. A name that leaves the folder is not one."""
    yml = folder / "latest.yml"
    if not yml.is_file():
        return False
    meta = update_metadata(yml.read_text(errors="replace"))
    if meta is None:
        return False
    name, sha512 = meta
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return False
    installer = folder / name
    if not installer.is_file() or not (folder / f"{name}.blockmap").is_file():
        return False
    if not verify:
        return True
    if sha512_base64_of(installer) != sha512:
        print(f"{folder.name}/{name}: not the SHA-512 latest.yml promises", file=sys.stderr)
        return False
    return True


def point(root: Path, name: str, target: str) -> bool:
    """``root/name`` as a symlink to the sibling ``target``, replaced in one rename so a
    visitor never finds the link missing; True when it moved."""
    link = root / name
    if link.is_symlink() and os.readlink(link) == target:
        return False
    tmp = root / f".{name}.tmp"
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    tmp.symlink_to(target)
    tmp.replace(link)
    return True


def part_of(dst: Path) -> Path:
    """Where ``dst`` is written while it downloads: a dot-file beside it, so the listing and
    the file server (``hide .*``) never show a package that is not whole yet."""
    return dst.with_name(f".{dst.name}.part")


def download(url: str, dst: Path, size: int) -> None:
    part = part_of(dst)
    try:
        with urllib.request.urlopen(get(url), timeout=60) as r, part.open("wb") as f:
            shutil.copyfileobj(r, f, CHUNK)
        got = part.stat().st_size
        if size and got != size:
            raise OSError(f"{dst.name}: got {got} bytes, expected {size}")
        part.chmod(0o644)
    except BaseException:
        # a broken download (the network, a size that does not match, a stop) leaves no
        # half file behind; the next run fetches the asset again from the start
        part.unlink(missing_ok=True)
        raise
    part.replace(dst)


def expected_sha(asset: dict, assets_by_name: dict[str, dict], folder: Path) -> str | None:
    """The SHA-256 the release promises for an asset: GitHub's own digest, else its .sha256 file."""
    digest = str(asset.get("digest") or "")
    if re.fullmatch(r"sha256:[a-fA-F0-9]{64}", digest):
        return digest[7:].lower()
    side = assets_by_name.get(asset["name"] + ".sha256")
    if side:
        local = folder / side["name"]
        if not local.exists():
            download(side["browser_download_url"], local, int(side.get("size") or 0))
        text = local.read_text(errors="replace").strip()
        if text:
            return text.split()[0].lower()
    return None


def safe_name(name: str) -> bool:
    return bool(name) and not name.startswith(".") and not any(c in name for c in "/\\\0:")


def manifest(folder: Path) -> dict:
    try:
        data = json.loads((folder / MANIFEST).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def present_assets(folder: Path) -> list[dict]:
    if not folder.is_dir():
        return []
    return [
        {"name": item.name, "size": item.stat().st_size}
        for item in sorted(folder.iterdir())
        if safe_name(item.name)
        and not item.name.endswith(".part")
        and item.is_file()
        and not item.is_symlink()
    ]


def asset_identity(asset: dict) -> dict:
    return {key: asset.get(key) for key in ("id", "updated_at", "size", "digest")}


def verify_checksums(folder: Path, names: set[str]) -> None:
    """A checksum file from the old build must never describe a partly replaced build."""
    for name in names:
        if not (
            name.endswith(".sha256") or (name.startswith("SHA256SUMS") and name.endswith(".txt"))
        ):
            continue
        path = folder / name
        if path.stat().st_size > 64 * 1024:
            raise OSError(f"{name}: checksum file too large")
        rows = path.read_text().splitlines()
        if not rows:
            raise OSError(f"{name}: empty checksum file")
        targets: set[str] = set()
        for line in rows:
            if not line.strip():
                continue
            parts = line.split(maxsplit=1)
            target = parts[1].lstrip(" *") if len(parts) == 2 else name.removesuffix(".sha256")
            if (
                not re.fullmatch(r"[a-fA-F0-9]{64}", parts[0])
                or not safe_name(target)
                or target not in names
                or target in targets
            ):
                raise OSError(f"{name}: invalid or missing checksum target")
            if sha256_of(folder / target) != parts[0].lower():
                raise OSError(f"{name}: {target} does not match its checksum")
            targets.add(target)
        if not targets or (name.endswith(".sha256") and targets != {name.removesuffix(".sha256")}):
            raise OSError(f"{name}: incomplete checksum file")
        if name == "SHA256SUMS-desktop.txt" and targets != {
            n for n in names if n.startswith("nanoMuse-Desktop-") or n == "latest.yml"
        }:
            raise OSError(f"{name}: does not cover the complete desktop set")


def publish_directory(stage: Path, folder: Path) -> None:
    """Linux renameat2 exchanges two nonempty directories in one operation.

    The production mirror runs under systemd on Linux. Do not emulate this with two
    renames: that would expose a missing or mixed update set. Other systems can stage a
    first release, but retain an existing release if atomic exchange is unavailable.
    After an exchange, stage holds the old directory and the caller removes it.
    """
    if not folder.exists():
        stage.replace(folder)
        return
    if folder.is_symlink() or not folder.is_dir():
        raise OSError("release path is not a directory")
    if sys.platform != "linux":
        raise OSError("atomic release replacement requires Linux renameat2")
    library = ctypes.CDLL(None, use_errno=True)
    exchange = getattr(library, "renameat2", None)
    if exchange is None:
        raise OSError("atomic release replacement requires renameat2")
    exchange.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    exchange.restype = ctypes.c_int
    if exchange(-100, os.fsencode(stage), -100, os.fsencode(folder), 2) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def sync_release(rel: dict, root: Path) -> list[dict]:
    tag = rel["tag_name"]
    if not isinstance(tag, str) or not safe_name(tag):
        raise ValueError("invalid release tag")
    folder = root / tag
    assets = [a for a in rel.get("assets", []) if a.get("name") and a.get("browser_download_url")]
    by_name = {a["name"]: a for a in assets}
    if len(by_name) != len(assets) or any(not safe_name(name) for name in by_name):
        raise ValueError("invalid or duplicate asset name")
    before = present_assets(folder)
    if not assets:
        return before
    # gh release upload --clobber briefly removes an asset. Keep the complete old snapshot
    # until all existing names are present again, rather than mirroring that transient gap.
    if {item["name"] for item in before} - by_name.keys():
        print(f"{tag}: release assets are incomplete; keeping the previous set", file=sys.stderr)
        return before
    previous = manifest(folder)
    stage = Path(tempfile.mkdtemp(prefix=".release-stage-", dir=root))
    records: dict = {}
    changed = set(previous) != set(by_name) or (
        folder.is_dir() and folder.stat().st_mode & 0o777 != 0o755
    )
    try:
        # Checksum sidecars first, so fallback SHA-256 lookup never reads the old build.
        ordered = sorted(assets, key=lambda a: not a["name"].endswith(".sha256"))
        for a in ordered:
            name = a["name"]
            src, dst = folder / name, stage / name
            size = int(a.get("size") or 0)
            old = previous.get(name, {})
            if not isinstance(old, dict):
                old = {}
            identity = asset_identity(a)
            reused = False
            have = ""
            if src.is_file() and not src.is_symlink() and (not size or src.stat().st_size == size):
                stat = src.stat()
                if (
                    old.get("identity") == identity
                    and old.get("mtime_ns") == stat.st_mtime_ns
                    and old.get("sha256")
                ):
                    have = old["sha256"]
                    reused = True
                else:
                    want = expected_sha(a, by_name, stage)
                    if want and sha256_of(src) == want:
                        have = want
                        reused = True
                if reused:
                    if src.stat().st_mode & 0o777 == 0o644:
                        os.link(src, dst)
                    else:
                        # chmod on a hard link would change the still-live old set.
                        shutil.copyfile(src, dst)
                        dst.chmod(0o644)
                        changed = True
            if not reused:
                download(a["browser_download_url"], dst, size)
                have = sha256_of(dst)
                changed = True
            want = expected_sha(a, by_name, stage)
            if want:
                if have != want:
                    raise OSError(f"{name}: SHA-256 mismatch")
            elif not reused:
                print(f"{tag}/{name}: unverified (no digest in the release)")
            record = {"identity": identity, "sha256": have, "mtime_ns": dst.stat().st_mtime_ns}
            changed = changed or old != record
            records[name] = record
        if not changed:
            return before
        verify_checksums(stage, set(by_name))
        if any(name.startswith("nanoMuse-Desktop-") for name in by_name):
            version = tag.removeprefix("v")
            suffixes = [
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
            ver_parts = tuple(int(p) for p in re.findall(r"\d+", version)[:3])
            if ver_parts >= (1, 0, 11) or any("-linux-arm64." in name for name in by_name):
                suffixes.append("linux-arm64.deb")
            required = {f"nanoMuse-Desktop-{version}-{suffix}" for suffix in suffixes} | {
                "latest.yml",
                "SHA256SUMS-desktop.txt",
            }
            if not required <= by_name.keys() or not windows_feed_complete(stage):
                raise OSError("desktop assets are incomplete or inconsistent")
            metadata = (stage / "latest.yml").read_text()
            if not re.search(rf"^version:\s*{re.escape(version)}\s*$", metadata, re.M):
                raise OSError("Windows metadata version does not match the release")
            size_row = re.search(r"^    size:\s*(\d+)\s*$", metadata, re.M)
            if (
                not size_row
                or int(size_row.group(1))
                != (stage / f"nanoMuse-Desktop-{version}-win-x64.exe").stat().st_size
            ):
                raise OSError("Windows metadata size does not match the installer")
        elif "latest.yml" in by_name and not windows_feed_complete(stage):
            raise OSError("Windows update assets are incomplete or inconsistent")
        if changed:
            (stage / MANIFEST).write_text(json.dumps(records, sort_keys=True))
            # mkdtemp starts private; the web server needs to traverse the published set.
            stage.chmod(0o755)
            publish_directory(stage, folder)
            print(f"{tag}: published a verified set of {len(assets)} assets")
        return present_assets(folder)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"{tag}: {exc}; keeping the previous set", file=sys.stderr)
        return before
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def _lock_single_instance(lock: IO[str]) -> None:
    """Take the single-instance lock the one way this platform has; the OSError a caller
    catches means another run still holds it."""
    if sys.platform == "win32":
        import msvcrt

        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
    else:
        import fcntl

        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def main() -> int:
    root = www_root() / "dl"
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o755)
    lock = (root / ".lock").open("w")
    try:
        _lock_single_instance(lock)
    except OSError:
        return 0  # another run is on it
    # A killed previous pass may have left a candidate (or the retired directory after
    # exchange). Neither is the live tag directory. The process lock excludes active work.
    for stale in root.glob(".release-stage-*"):
        if stale.is_dir() and not stale.is_symlink():
            shutil.rmtree(stale)
    try:
        wanted = releases()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"releases: {exc}", file=sys.stderr)
        return 1
    if not wanted:
        return 0
    index = []
    for rel in wanted:
        listing = sync_release(rel, root)
        if not (root / rel["tag_name"]).is_dir():
            continue
        index.append(
            {
                "tag": rel["tag_name"],
                "name": rel.get("name") or rel["tag_name"],
                "published_at": rel.get("published_at"),
                "assets": listing,
            }
        )
    if not index:
        return 1
    keep = {r["tag_name"] for r in wanted}
    for child in root.iterdir():
        if (
            child.is_dir()
            and not child.is_symlink()
            and child.name not in keep
            and child.name.startswith("v")
            and len(index) == len(wanted)
        ):
            shutil.rmtree(child, ignore_errors=True)
            print(f"{child.name}: removed (older than the {KEEP} kept)")
    newest = index[0]["tag"]
    if point(root, "latest", newest):
        print(f"latest -> {newest}")
    win = windows_feed(root, [r["tag_name"] for r in wanted])
    # written as a dot-file and renamed into place, so the listing never shows the half-written one
    body = {"repo": REPO, "releases": index, "win": win}
    (root / ".index.json.tmp").write_text(json.dumps(body, indent=1))
    (root / ".index.json.tmp").chmod(0o644)
    (root / ".index.json.tmp").replace(root / "index.json")
    return 0


def windows_feed(root: Path, tags: list[str]) -> str | None:
    """``dl/win`` after this run: the newest kept tag with a complete update set, else the tag
    it pointed at before while that one is still here, else nothing (the link is removed and
    the updater's check fails until a release carries the set). Returns the tag it serves."""
    link = root / "win"
    before = os.readlink(link) if link.is_symlink() else None
    target = None
    for tag in tags:
        # Same-tag replacements also change this set; never trust the existing link alone.
        if windows_feed_complete(root / tag):
            target = tag
            break
    if target is None and before is not None and windows_feed_complete(root / before):
        target = before  # the newer tags' sets are not whole yet: the feed stays where it was
    if target is None:
        if before is not None:
            link.unlink()
            print(f"win: no release carries a complete Windows update set, {before} is gone")
        return None
    if point(root, "win", target):
        print(f"win -> {target}")
    return target


if __name__ == "__main__":
    sys.exit(main())
