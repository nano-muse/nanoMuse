"""Take SQLite snapshots from the running relay, without creating missing databases."""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

from .db import verify_record_layout


def _open(core: Path, records: Path | None, mode: str) -> sqlite3.Connection:
    conn = sqlite3.connect(core.resolve().as_uri() + f"?mode={mode}", uri=True, isolation_level=None)
    try:
        if records is not None:
            conn.execute("ATTACH DATABASE ? AS rec", (records.resolve().as_uri() + f"?mode={mode}",))
    except Exception:
        conn.close()
        raise
    return conn


def _copy(source: sqlite3.Connection, schema: str, target: Path) -> None:
    with closing(sqlite3.connect(target)) as dest:
        source.backup(dest, name=schema, pages=2048)
        # Leave a standalone file even if the original was running under WAL.
        dest.execute("PRAGMA journal_mode=DELETE")


def snapshot(core: Path, records: Path | None, directory: Path) -> None:
    """The caller owns a private, empty staging directory and only publishes a complete set."""
    if any(directory.iterdir()):
        raise ValueError("Snapshot directory must be empty")
    targets = {"main": directory / "cloud.db"}
    with closing(_open(core, records, "ro")) as src:
        if records is None:
            verify_record_layout(src, False)
        else:
            targets["rec"] = directory / "records.db"
            # Pin both WAL snapshots under one brief writer lock. The relay can resume
            # writes before the first page is copied. Two separate backup calls without
            # this transaction can put an account and its records on different timelines.
            with closing(_open(core, records, "rw")) as gate:
                gate.execute("BEGIN IMMEDIATE")
                src.execute("BEGIN")
                verify_record_layout(src, True)
                gate.rollback()
        for schema, target in targets.items():
            _copy(src, schema, target)
    if records is not None:
        # Each restore point has its own pairing. Mixing two dates from the
        # same installation must be rejected just like swapping deployments.
        with closing(_open(targets["main"], targets["rec"], "rw")) as pair:
            pair.execute("BEGIN IMMEDIATE")
            pair_id = uuid.uuid4().hex
            pair.execute("UPDATE main.relay_split SET pair_id=?", (pair_id,))
            pair.execute("UPDATE rec.relay_split SET pair_id=?", (pair_id,))
            pair.commit()
    for target in targets.values():
        with closing(_open(target, None, "ro")) as db:
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError(f"Snapshot failed quick_check: {target.name}")
