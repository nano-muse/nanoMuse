"""Host-owned goal contract helpers and read-only workspace evidence collectors."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import urlparse
from urllib.request import url2pathname

from nanomuse.goals.evaluation import (
    Contract,
    Criterion,
    Evidence,
    Run,
    contract_from_dict,
    fingerprint,
    observation,
)
from nanomuse.goals.shadow import _serialize_contract
from nanomuse.goals.store import Goal

MAX_EVIDENCE_FILE_BYTES = 16 * 1024 * 1024


def _read_sha256(fh: Any, st: os.stat_result, max_bytes: int) -> str | None:
    hasher = hashlib.sha256()
    total = 0
    while True:
        chunk = fh.read(min(65536, max_bytes + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            return None
        hasher.update(chunk)
    if total != st.st_size:
        return None
    return hasher.hexdigest()


def _read_bytes_size(_fh: Any, st: os.stat_result, _max_bytes: int) -> int:
    return st.st_size


_COLLECTORS: dict[str, tuple[str, str, Callable[[Any, os.stat_result, int], Any]]] = {
    "file.sha256.v1": ("sha256", "digest", _read_sha256),
    "file.bytes.v1": ("size_bytes", "bytes", _read_bytes_size),
}


def serialize_contract(contract: Contract) -> str:
    """Validate and serialize a host-owned goal contract as canonical JSON."""
    _, _, raw_json = _serialize_contract(contract)
    return raw_json


def deserialize_contract(raw: str) -> Contract:
    """Parse canonical contract JSON via the strict evaluation schema boundary."""
    return contract_from_dict(json.loads(raw))


def _extract_workspace_rel_parts(subject: str, workspace_root: Path) -> tuple[str, ...] | None:
    """Parse ``workspace://`` or ``file://`` into validated workspace-relative segments."""
    if "\x00" in subject:
        return None
    try:
        parsed = urlparse(subject)
    except ValueError:
        return None
    if parsed.params or parsed.query or parsed.fragment:
        return None

    if parsed.scheme == "workspace":
        parts = [p for p in (parsed.netloc, parsed.path.lstrip("/")) if p]
        rel = "/".join(parts)
        if (
            not rel
            or "\\" in rel
            or rel.startswith("/")
            or PurePosixPath(rel).is_absolute()
            or PureWindowsPath(rel).drive
            or PureWindowsPath(rel).root
        ):
            return None
        rel_parts = PurePosixPath(rel).parts
        if not rel_parts or any(part in ("", ".", "..") for part in rel_parts):
            return None
        return rel_parts

    if parsed.scheme == "file":
        if parsed.netloc not in ("", "localhost"):
            return None
        try:
            raw_path = url2pathname(parsed.path)
        except (OSError, ValueError):
            # Python 3.15 parses the path again and raises for an authority hiding
            # in the path, ``file:////host/share/file`` and similar malformed URLs.
            return None
        if (
            not raw_path
            or "\x00" in raw_path
            or raw_path.startswith(("\\\\", "//"))
            or not os.path.isabs(raw_path)
        ):
            return None
        candidate = Path(raw_path)
        if any(part in ("", ".", "..") for part in candidate.parts[1:]):
            return None
        try:
            ws_resolved = workspace_root.resolve()
            matched_base = next(
                (
                    parent
                    for parent in reversed(candidate.parents)
                    if parent == workspace_root or parent.resolve() == ws_resolved
                ),
                None,
            )
        except (OSError, RuntimeError, ValueError):
            return None
        if matched_base is None:
            return None
        rel_parts = candidate.relative_to(matched_base).parts
        if not rel_parts or any(part in ("", ".", "..") for part in rel_parts):
            return None
        return rel_parts

    return None


def _open_stepwise_posix(workspace_root: Path, rel_parts: tuple[str, ...]) -> int:
    """Open ``rel_parts`` component-by-component under a pinned workspace ``dir_fd``."""
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    cur_fd = os.open(workspace_root, dir_flags | getattr(os, "O_NOFOLLOW", 0))
    try:
        for segment in rel_parts[:-1]:
            next_fd = os.open(
                segment,
                dir_flags | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=cur_fd,
            )
            os.close(cur_fd)
            cur_fd = next_fd
        file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        return os.open(rel_parts[-1], file_flags, dir_fd=cur_fd)
    finally:
        os.close(cur_fd)


def _open_stepwise_fallback(workspace_root: Path, rel_parts: tuple[str, ...]) -> int:
    """Open ``rel_parts`` with best-effort checks on platforms without ``dir_fd``."""
    cur = workspace_root
    target_lstat: os.stat_result | None = None
    for segment in rel_parts:
        cur = cur / segment
        target_lstat = cur.lstat()
        if stat.S_ISLNK(target_lstat.st_mode):
            raise OSError("symlinks are not allowed in goal evidence paths")
    if target_lstat is None or not stat.S_ISREG(target_lstat.st_mode):
        raise OSError("goal evidence target is not a regular file")
    if not cur.resolve(strict=True).is_relative_to(workspace_root):
        raise OSError("resolved artifact escapes workspace")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    fd = os.open(cur, flags)
    try:
        fd_stat = os.fstat(fd)
        if not stat.S_ISREG(fd_stat.st_mode):
            raise OSError("opened artifact is not a regular file")
        if (
            target_lstat.st_ino
            and fd_stat.st_ino
            and (fd_stat.st_dev != target_lstat.st_dev or fd_stat.st_ino != target_lstat.st_ino)
        ):
            raise OSError("artifact changed while opening")
        recheck = workspace_root
        for segment in rel_parts:
            recheck = recheck / segment
            if stat.S_ISLNK(recheck.lstat().st_mode):
                raise OSError("symlink detected during post-open check")
        if not cur.resolve(strict=True).is_relative_to(workspace_root):
            raise OSError("resolved artifact escapes workspace")
    except OSError:
        os.close(fd)
        raise
    return fd


def _read_verified_artifact(
    workspace_root: Path,
    rel_parts: tuple[str, ...],
    reader: Callable[[Any, os.stat_result, int], bool | int | str | None],
    *,
    max_bytes: int = MAX_EVIDENCE_FILE_BYTES,
) -> bool | int | str | None:
    """Open a workspace artifact safely without following symlinks and enforce bounds."""
    fd = -1
    fh: Any = None
    try:
        root = workspace_root.resolve(strict=True)
        opener = (
            _open_stepwise_posix
            if os.open in getattr(os, "supports_dir_fd", ())
            else _open_stepwise_fallback
        )
        fd = opener(root, rel_parts)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > max_bytes:
            return None
        fh = os.fdopen(fd, "rb")
        fd = -1
        result = reader(fh, st, max_bytes)
        if result is None:
            return None
        after = os.fstat(fh.fileno())
        if not _same_artifact(st, after):
            return None
        # A pinned descriptor still reads the old file if its parent is moved and
        # replaced. The contract names the current workspace path, so validate a
        # fresh traversal before publishing evidence for that path.
        check_fd = opener(root, rel_parts)
        try:
            if not _same_artifact(st, os.fstat(check_fd)):
                return None
        finally:
            os.close(check_fd)
        return result
    except (OSError, RuntimeError, ValueError):
        return None
    finally:
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
        elif fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _same_artifact(before: os.stat_result, after: os.stat_result) -> bool:
    return (
        stat.S_ISREG(after.st_mode)
        and after.st_nlink == 1
        and after.st_dev == before.st_dev
        and after.st_ino == before.st_ino
        and after.st_size == before.st_size
        and after.st_mtime_ns == before.st_mtime_ns
        and after.st_ctime_ns == before.st_ctime_ns
    )


def _select_collector(
    criterion: Criterion,
) -> tuple[str, str, str, Callable[[Any, os.stat_result, int], Any]] | None:
    """Pick the built-in collector matching the criterion's declared metric and unit."""
    for collector_id in criterion.collectors:
        spec = _COLLECTORS.get(collector_id)
        if spec is None:
            continue
        metric, unit, reader = spec
        if criterion.metric == metric and criterion.unit == unit:
            return collector_id, metric, unit, reader
    return None


def collect_workspace_evidence(
    goal: Goal,
    contract: Contract | None,
    run_id: str,
    attempt: int,
    *,
    workspace: Path,
    now: int | None = None,
    max_file_bytes: int = MAX_EVIDENCE_FILE_BYTES,
) -> list[Evidence]:
    """Collect read-only workspace artifact evidence for a contract's matching criteria."""
    if contract is None or contract.goal_id != goal.id:
        return []
    if now is not None and (type(now) is not int or now < 0):
        raise ValueError("clock must be nonnegative integer seconds")
    if max_file_bytes < 0:
        raise ValueError("max_file_bytes must be nonnegative")

    run = Run(id=run_id, attempt=attempt)
    ts = int(time.time()) if now is None else now
    evidence: list[Evidence] = []

    for criterion in contract.criteria:
        picked = _select_collector(criterion)
        if picked is None:
            continue
        collector_id, metric, unit, reader = picked
        rel_parts = _extract_workspace_rel_parts(criterion.subject, workspace)
        if rel_parts is None:
            continue
        value = _read_verified_artifact(workspace, rel_parts, reader, max_bytes=max_file_bytes)
        if value is None:
            continue
        event_id = fingerprint(
            [
                contract.goal_id,
                contract.revision,
                run.id,
                run.attempt,
                criterion.id,
                collector_id,
                criterion.subject,
                ts,
                value,
            ]
        )
        evidence.append(
            observation(
                id=event_id,
                goal_id=contract.goal_id,
                revision=contract.revision,
                run_id=run.id,
                attempt=run.attempt,
                call_id=f"host:{event_id}",
                criterion_id=criterion.id,
                collector=collector_id,
                observed_at=ts,
                collected_at=ts,
                subject=criterion.subject,
                metric=metric,
                value=value,
                unit=unit,
            )
        )
    return evidence


__all__ = [
    "MAX_EVIDENCE_FILE_BYTES",
    "collect_workspace_evidence",
    "deserialize_contract",
    "serialize_contract",
]
