"""Split relay upgrades, backup consistency and recovery from a pair of snapshots."""

import gzip
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from contextlib import closing
from pathlib import Path

import pytest

from nanomuse_cloud import snapshot
from nanomuse_cloud.db import Database

DEPLOY = Path(__file__).parents[1] / "deploy" / "nanomuse-hk"


def _add_turn(db: Database) -> None:
    db.add_turn(
        {"account_id": "a", "id": "turn", "request": "ref", "response": "[]"},
        [],
        msg_chunks=[("ref", b"chunk")],
    )


def _check_turn(db: Database) -> None:
    assert db.turn("turn")["request"] == "ref"
    assert db.get_msg_chunks("a", ["ref"]) == {"ref": b"chunk"}


def test_single_database_upgrade_does_not_silently_split(tmp_path: Path) -> None:
    core, records = str(tmp_path / "cloud.db"), tmp_path / "records.db"
    with closing(Database(core)) as db:
        _add_turn(db)
        # An old, unsplit relay without the 0.35 chunks table.
        db._conn.execute("DROP TABLE msg_chunks")
    with pytest.raises(ValueError, match="CLOUD_RECORDS_DB"):
        Database(core, str(records))
    assert not records.exists()
    with closing(Database(core)) as db:
        assert db.turn("turn")["request"] == "ref"
        _add_turn(db)
        _check_turn(db)
    with pytest.raises(ValueError, match="different files"):
        Database(core, core)
    with closing(sqlite3.connect(records)) as conn:
        conn.execute("CREATE TABLE msg_chunks(account_id TEXT)")
        conn.execute("INSERT INTO msg_chunks VALUES ('preserve')")
        conn.commit()
    with pytest.raises(ValueError, match="reconcile"):
        Database(core, str(records))
    with closing(sqlite3.connect(records)) as conn:
        assert conn.execute("SELECT * FROM msg_chunks").fetchall() == [("preserve",)]
    with closing(Database(core)) as db:
        _check_turn(db)


def test_clean_existing_pair_is_bound_once_and_cannot_be_replaced(tmp_path: Path) -> None:
    core, records = str(tmp_path / "core.db"), str(tmp_path / "records.db")
    with closing(Database(core, records)) as db:
        _add_turn(db)
        db._conn.execute("DROP TABLE main.relay_split")
        db._conn.execute("DROP TABLE rec.relay_split")
    with pytest.raises(ValueError, match="Missing CLOUD_RECORDS_DB"):
        Database(core)
    with closing(Database(core, records)) as db:
        _check_turn(db)
        pair = db._conn.execute("SELECT pair_id FROM main.relay_split").fetchone()[0]
    other = str(tmp_path / "other.db")
    Database(str(tmp_path / "second.db"), other).close()
    with pytest.raises(ValueError, match="Mismatched"):
        Database(core, other)
    with pytest.raises(ValueError, match="Missing CLOUD_RECORDS_DB"):
        Database(core)
    missing = tmp_path / "missing.db"
    with pytest.raises(ValueError, match="missing records"):
        Database(core, str(missing))
    with pytest.raises(ValueError, match="Missing CLOUD_DB"):
        Database(str(missing), records)
    assert not missing.exists()
    with closing(Database(core, records)) as db:
        assert db._conn.execute("SELECT pair_id FROM rec.relay_split").fetchone()[0] == pair
        _check_turn(db)


def test_snapshot_pins_both_files_before_concurrent_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    core, records = tmp_path / "main.db", tmp_path / "rec.db"
    stage = tmp_path / "stage"
    stage.mkdir()
    copy = snapshot._copy
    with closing(Database(str(core), str(records))) as db:
        _add_turn(db)

        def copy_and_change(source: sqlite3.Connection, schema: str, target: Path) -> None:
            copy(source, schema, target)
            if schema == "main":
                with db.tx() as c:
                    c.execute("DELETE FROM msg_chunks")
                    c.execute("DELETE FROM turns")
                    c.execute("INSERT INTO accounts(id,id_hash,channel,hint,created_at) VALUES ('new','h','test','hint',1)")

        monkeypatch.setattr(snapshot, "_copy", copy_and_change)
        snapshot.snapshot(core, records, stage)
        monkeypatch.setattr(snapshot, "_copy", copy)
        later = tmp_path / "later"
        later.mkdir()
        snapshot.snapshot(core, records, later)
        with pytest.raises(ValueError, match="Mismatched"):
            Database(str(stage / "cloud.db"), str(later / "records.db"))
        assert db.turn("turn") is None
        assert db.account("new") is not None
    with closing(Database(str(stage / "cloud.db"), str(stage / "records.db"))) as restored:
        _check_turn(restored)
        assert restored.account("new") is None


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("flock"), reason="Linux deployment script")
@pytest.mark.parametrize("split", [True, False])
def test_timer_archive_round_trip(tmp_path: Path, split: bool) -> None:
    relay, out = tmp_path / "relay", tmp_path / "backups"
    data = relay / "data"
    data.mkdir(parents=True)
    core = str(data / ("core.db" if split else "cloud.db"))
    records = str(data / "heavy.db") if split else ""
    with closing(Database(core, records)) as db:
        _add_turn(db)
    commands = tmp_path / "bin"
    commands.mkdir()
    # A local stand-in for docker exec. Exercise the exact Python sent over stdin,
    # substituting the bind mount path and deterministic free-space metadata.
    docker = """#!/bin/sh
set -eu
shift 5
exec python3 - "$1" "$2" "$RELAY_DIR/data/${3##*/}"
"""
    python = """#!/bin/sh
exec "$TEST_PYTHON" -c '
import os, runpy, sys
from types import SimpleNamespace
os.statvfs = lambda _: SimpleNamespace(f_frsize=1, f_bavail=10**12)
sys.argv = sys.argv[1:]
if sys.argv[0] == "-":
    exec(sys.stdin.read())
else:
    runpy.run_path(sys.argv[0],run_name="__main__")
' "$@"
"""
    for name, script in {
        "docker": docker,
        "chown": "#!/bin/sh\nexit 0\n",
        "df": "#!/bin/sh\necho 0 0 0 1000000000000\n",
        "python3": python,
    }.items():
        (commands / name).write_text(script)
        (commands / name).chmod(0o700)
    env = {
        "PATH": str(commands) + os.pathsep + os.environ["PATH"],
        "PYTHONPATH": str(DEPLOY.parents[1]),
        "TEST_PYTHON": sys.executable,
        "CLOUD_DB": core,
        "CLOUD_RECORDS_DB": records,
        "RELAY_DIR": str(relay),
        "BACKUP_DIR": str(out),
    }
    script = ["sh", str(DEPLOY / "backup.sh")]
    subprocess.run(script, env=env, check=True, timeout=20)
    [archive] = list(out.iterdir())
    restored = tmp_path / "restored"
    restored.mkdir()
    if split:
        assert archive.name.endswith(".tar.gz")
        with tarfile.open(archive) as tar:
            assert tar.getnames() == ["cloud.db", "records.db"]
            for name in tar.getnames():
                (restored / name).write_bytes(tar.extractfile(name).read())
    else:
        assert archive.name.endswith(".db.gz")
        (restored / "cloud.db").write_bytes(gzip.decompress(archive.read_bytes()))
    with closing(Database(str(restored / "cloud.db"), str(restored / "records.db") if split else "")) as db:
        _check_turn(db)
    if split:
        # Losing the recording volume must leave the previous archive intact.
        (data / "heavy.db").rename(data / "missing.db")
        env["KEEP_DAYS"] = "-1"
        before = archive.read_bytes()
        assert subprocess.run(script, env=env, timeout=20).returncode != 0
        assert list(out.iterdir()) == [archive] and archive.read_bytes() == before
        assert not list(data.glob(".backup-*"))
