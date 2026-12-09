"""Authoritative, default-off shadow ledger for GoalRun evaluation (For #979).

Persists host-assigned run/attempt identities, frozen contracts, evidence
references, evaluation snapshots and conflict audits in ``goal-shadow.db``
without mutating :class:`nanomuse.goals.store.GoalStore` or affecting main
conversation/delivery execution.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from nanomuse.goals.evaluation import (
    Contract,
    Evidence,
    Run,
    _contract_dict,
    canonical,
    contract_from_dict,
    decide,
    evaluate,
    fingerprint,
)
from nanomuse.logger import logger

RunOutcome = Literal["completed", "failed", "interrupted"]
RunRecordState = Literal["started", "completed", "failed", "interrupted"]


def _now_epoch() -> int:
    return int(time.time())


def _default_host_id() -> str:
    return f"pid:{os.getpid()}"


_LIVE_HOSTS: set[str] = set()


def register_live_host(host_id: str) -> None:
    if host_id:
        _LIVE_HOSTS.add(host_id)


def unregister_live_host(host_id: str) -> None:
    _LIVE_HOSTS.discard(host_id)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        win_dll = getattr(ctypes, "WinDLL", None)
        if win_dll is None:
            return True  # Unable to establish that the owner has exited.
        k32 = win_dll("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        process_query_limited = 0x1000
        still_active = 259
        set_last_error = getattr(ctypes, "set_last_error", None)
        if callable(set_last_error):
            set_last_error(0)
        handle = k32.OpenProcess(process_query_limited, False, pid)
        if not handle:
            # ERROR_INVALID_PARAMETER (87) identifies an absent PID. Access denial
            # and other query failures do not prove the owner is dead.
            get_last_error = getattr(ctypes, "get_last_error", None)
            return not (callable(get_last_error) and get_last_error() == 87)
        try:
            code = wintypes.DWORD()
            if k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == still_active
            return True
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def is_host_alive(host_id: str, _record: ShadowRunRecord | None = None) -> bool:
    """Return True if ``host_id`` is registered in-process or belongs to another live PID."""
    if not host_id:
        return False
    if host_id in _LIVE_HOSTS:
        return True
    parts = host_id.split(":")
    if len(parts) >= 2 and parts[1].isdigit():
        pid = int(parts[1])
        if pid != os.getpid():
            return _pid_alive(pid)
    return False


def _serialize_contract(contract: Contract) -> tuple[int, str, str]:
    contract.validate()
    legacy_dict = _contract_dict(contract)
    contract_hash = fingerprint(legacy_dict)
    raw_criteria: list[dict[str, Any]] = [
        {
            "id": c.id,
            "subject": c.subject,
            "metric": c.metric,
            "op": c.op,
            "target": c.target,
            "unit": c.unit,
            "collectors": list(c.collectors),
            "max_age": c.max_age,
            "invariant": c.invariant,
            "tier": c.tier,
        }
        for c in contract.criteria
    ]
    raw_json = canonical(
        {
            "goal_id": contract.goal_id,
            "revision": contract.revision,
            "criteria": raw_criteria,
        }
    )
    return contract.revision, contract_hash, raw_json


@dataclass(frozen=True)
class ShadowRunRecord:
    run_id: str
    attempt: int
    host_id: str
    source: str
    source_key: str
    goal_id: str
    contract_revision: int
    contract_hash: str
    goal_store_status: str
    state: RunRecordState
    stop_reason: str
    started_at: int
    finished_at: int | None
    verdict: str
    decision: str
    decision_reason: str
    stalled_streak: int
    unknown_streak: int
    tier1_failed: tuple[str, ...]
    key_calls: tuple[dict[str, Any], ...]
    evidence_ids: tuple[str, ...]
    snapshot: dict[str, Any] | None
    created: bool = False
    conflict: bool = False


class GoalShadowLedger:
    """SQLite-backed shadow run ledger using explicit ``BEGIN IMMEDIATE`` transactions."""

    def __init__(self, path: Path | str, *, busy_timeout_ms: int = 250) -> None:
        self.path = Path(path)
        self.busy_timeout_ms = max(1, int(busy_timeout_ms))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self.path),
            timeout=self.busy_timeout_ms / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _connect_pragmas(self) -> None:
        self._conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
        try:
            self._conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError:
            pass

    def _rollback_quietly(self) -> None:
        if getattr(self._conn, "in_transaction", False):
            try:
                self._conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass

    def _init_db(self) -> None:
        self._connect_pragmas()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shadow_runs (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    attempt INTEGER NOT NULL,
                    host_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    source_key TEXT NOT NULL DEFAULT '',
                    goal_id TEXT NOT NULL,
                    contract_revision INTEGER NOT NULL DEFAULT 0,
                    contract_hash TEXT NOT NULL DEFAULT '',
                    contract_json TEXT NOT NULL DEFAULT '',
                    goal_store_status TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL,
                    stop_reason TEXT NOT NULL DEFAULT '',
                    started_at INTEGER NOT NULL,
                    finished_at INTEGER,
                    finish_seq INTEGER NOT NULL DEFAULT 0,
                    verdict TEXT NOT NULL DEFAULT '',
                    decision TEXT NOT NULL DEFAULT '',
                    decision_reason TEXT NOT NULL DEFAULT '',
                    stalled_streak INTEGER NOT NULL DEFAULT 0,
                    unknown_streak INTEGER NOT NULL DEFAULT 0,
                    tier1_failed_json TEXT NOT NULL DEFAULT '[]',
                    key_calls_json TEXT NOT NULL DEFAULT '[]',
                    evidence_json TEXT NOT NULL DEFAULT '[]',
                    finish_digest TEXT NOT NULL DEFAULT '',
                    snapshot_json TEXT NOT NULL DEFAULT '',
                    updated_at INTEGER NOT NULL,
                    UNIQUE (run_id, attempt)
                )
                """
            )
            cols = {
                r["name"] for r in self._conn.execute("PRAGMA table_info(shadow_runs)").fetchall()
            }
            if "finish_seq" not in cols:
                self._conn.execute(
                    "ALTER TABLE shadow_runs ADD COLUMN finish_seq INTEGER NOT NULL DEFAULT 0"
                )
            self._conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_shadow_source_key_attempt
                ON shadow_runs (source, source_key, attempt)
                WHERE source_key != ''
                """
            )
            self._conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_shadow_goal_contract_finished
                ON shadow_runs (goal_id, contract_hash, finish_seq, seq)
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shadow_conflicts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    attempt INTEGER NOT NULL,
                    phase TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shadow_diagnostics (
                    key TEXT PRIMARY KEY,
                    value INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._rollback_quietly()
            raise

    def _begin_tx(self) -> None:
        self._conn.execute("BEGIN IMMEDIATE")

    def _row_to_record(
        self, row: sqlite3.Row, *, created: bool = False, conflict: bool = False
    ) -> ShadowRunRecord:
        snapshot = json.loads(row["snapshot_json"]) if row["snapshot_json"] else None
        evidence_list = json.loads(row["evidence_json"]) if row["evidence_json"] else []
        return ShadowRunRecord(
            run_id=row["run_id"],
            attempt=row["attempt"],
            host_id=row["host_id"],
            source=row["source"],
            source_key=row["source_key"],
            goal_id=row["goal_id"],
            contract_revision=row["contract_revision"],
            contract_hash=row["contract_hash"],
            goal_store_status=row["goal_store_status"],
            state=row["state"],
            stop_reason=row["stop_reason"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            verdict=row["verdict"],
            decision=row["decision"],
            decision_reason=row["decision_reason"],
            stalled_streak=row["stalled_streak"],
            unknown_streak=row["unknown_streak"],
            tier1_failed=tuple(json.loads(row["tier1_failed_json"])),
            key_calls=tuple(json.loads(row["key_calls_json"])),
            evidence_ids=tuple(item["id"] for item in evidence_list),
            snapshot=snapshot,
            created=created,
            conflict=conflict,
        )

    def _record_conflict(
        self,
        *,
        run_id: str,
        attempt: int,
        phase: str,
        reason: str,
        payload: dict[str, Any],
        now: int,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO shadow_conflicts (run_id, attempt, phase, reason, payload_json, created_at)
            VALUES (?,?,?,?,?,?)
            """,
            (run_id, attempt, phase, reason, canonical(payload), now),
        )

    def next_attempt(self, run_id: str) -> int:
        row = self._conn.execute(
            "SELECT COALESCE(MAX(attempt), 0) AS max_attempt FROM shadow_runs WHERE run_id=?",
            (run_id,),
        ).fetchone()
        return int(row["max_attempt"]) + 1 if row else 1

    def begin_run(
        self,
        run_id: str,
        *,
        goal_id: str,
        source: str,
        source_key: str = "",
        attempt: int | None = None,
        allocate_attempt: bool = False,
        host_id: str = "",
        contract: Contract | None = None,
        goal_store_status: str = "",
        now: int | None = None,
    ) -> ShadowRunRecord:
        if not run_id.strip() or not goal_id.strip() or not source.strip():
            raise ValueError("run_id, goal_id and source must be non-empty")
        ts = _now_epoch() if now is None else now
        resolved_host = host_id or _default_host_id()
        rev, chash, cjson = _serialize_contract(contract) if contract is not None else (0, "", "")
        if chash and contract is not None and contract.goal_id != goal_id:
            raise ValueError("contract goal_id mismatch")

        self._begin_tx()
        try:
            if allocate_attempt:
                target_attempt = self.next_attempt(run_id)
            else:
                if source_key and attempt is None:
                    existing_source = self._conn.execute(
                        """
                        SELECT * FROM shadow_runs
                        WHERE source=? AND source_key=?
                        ORDER BY attempt DESC LIMIT 1
                        """,
                        (source, source_key),
                    ).fetchone()
                    if existing_source is not None:
                        mismatch = (
                            existing_source["run_id"] != run_id
                            or existing_source["goal_id"] != goal_id
                            or existing_source["contract_hash"] != chash
                        )
                        if mismatch:
                            self._record_conflict(
                                run_id=existing_source["run_id"],
                                attempt=existing_source["attempt"],
                                phase="begin",
                                reason="duplicate_source_key_mismatch",
                                payload={
                                    "incoming_run_id": run_id,
                                    "goal_id": goal_id,
                                    "contract_hash": chash,
                                },
                                now=ts,
                            )
                        self._conn.execute("COMMIT")
                        return self._row_to_record(
                            existing_source, created=False, conflict=mismatch
                        )

                target_attempt = 1 if attempt is None else int(attempt)
                if target_attempt < 1:
                    raise ValueError("attempt must be >= 1")

            if source_key:
                existing_key_attempt = self._conn.execute(
                    "SELECT * FROM shadow_runs WHERE source=? AND source_key=? AND attempt=?",
                    (source, source_key, target_attempt),
                ).fetchone()
                if existing_key_attempt is not None:
                    mismatch = (
                        existing_key_attempt["run_id"] != run_id
                        or existing_key_attempt["goal_id"] != goal_id
                        or existing_key_attempt["contract_hash"] != chash
                    )
                    if mismatch:
                        self._record_conflict(
                            run_id=existing_key_attempt["run_id"],
                            attempt=existing_key_attempt["attempt"],
                            phase="begin",
                            reason="duplicate_source_key_mismatch",
                            payload={
                                "incoming_run_id": run_id,
                                "goal_id": goal_id,
                                "contract_hash": chash,
                            },
                            now=ts,
                        )
                    self._conn.execute("COMMIT")
                    return self._row_to_record(
                        existing_key_attempt, created=False, conflict=mismatch
                    )

            existing = self._conn.execute(
                "SELECT * FROM shadow_runs WHERE run_id=? AND attempt=?",
                (run_id, target_attempt),
            ).fetchone()
            if existing is not None:
                mismatch = (
                    existing["goal_id"] != goal_id
                    or existing["source"] != source
                    or existing["source_key"] != source_key
                    or existing["contract_hash"] != chash
                )
                if mismatch:
                    self._record_conflict(
                        run_id=run_id,
                        attempt=target_attempt,
                        phase="begin",
                        reason="duplicate_run_attempt_mismatch",
                        payload={
                            "goal_id": goal_id,
                            "source": source,
                            "source_key": source_key,
                            "contract_hash": chash,
                        },
                        now=ts,
                    )
                self._conn.execute("COMMIT")
                return self._row_to_record(existing, created=False, conflict=mismatch)

            self._conn.execute(
                """
                INSERT INTO shadow_runs (
                    run_id, attempt, host_id, source, source_key, goal_id,
                    contract_revision, contract_hash, contract_json, goal_store_status,
                    state, started_at, updated_at
                )
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    run_id,
                    target_attempt,
                    resolved_host,
                    source,
                    source_key,
                    goal_id,
                    rev,
                    chash,
                    cjson,
                    goal_store_status,
                    "started",
                    ts,
                    ts,
                ),
            )
            inserted = self._conn.execute(
                "SELECT * FROM shadow_runs WHERE run_id=? AND attempt=?",
                (run_id, target_attempt),
            ).fetchone()
            self._conn.execute("COMMIT")
            assert inserted is not None
            return self._row_to_record(inserted, created=True, conflict=False)
        except Exception:
            self._rollback_quietly()
            raise

    def finish_run(
        self,
        run_id: str,
        attempt: int,
        *,
        state: RunOutcome,
        stop_reason: str = "",
        evidence: Sequence[Evidence] = (),
        now: int | None = None,
        key_calls: Sequence[dict[str, Any]] = (),
        goal_store_status: str | None = None,
        only_if_started: bool = False,
    ) -> ShadowRunRecord:
        if state not in ("completed", "failed", "interrupted"):
            raise ValueError(f"invalid terminal run state: {state}")
        ts = _now_epoch() if now is None else now
        evidence_dicts = [asdict(e) for e in evidence]
        key_calls_list = [dict(c) for c in key_calls]

        self._begin_tx()
        try:
            row = self._conn.execute(
                "SELECT * FROM shadow_runs WHERE run_id=? AND attempt=?",
                (run_id, attempt),
            ).fetchone()
            if row is None:
                raise KeyError(f"unknown shadow run ({run_id}, {attempt})")

            store_status = (
                goal_store_status if goal_store_status is not None else row["goal_store_status"]
            )
            finish_digest = fingerprint(
                {
                    "state": state,
                    "stop_reason": stop_reason,
                    "goal_store_status": store_status,
                    "evidence": evidence_dicts,
                    "key_calls": key_calls_list,
                }
            )

            if row["state"] != "started":
                if only_if_started:
                    self._conn.execute("COMMIT")
                    return self._row_to_record(row, created=False, conflict=False)
                conflict = row["finish_digest"] != finish_digest
                if conflict:
                    self._record_conflict(
                        run_id=run_id,
                        attempt=attempt,
                        phase="finish",
                        reason="duplicate_finish_mismatch",
                        payload={
                            "state": state,
                            "stop_reason": stop_reason,
                            "goal_store_status": store_status,
                            "finish_digest": finish_digest,
                        },
                        now=ts,
                    )
                self._conn.execute("COMMIT")
                return self._row_to_record(row, created=False, conflict=conflict)

            prev_row = self._conn.execute(
                """
                SELECT snapshot_json, stalled_streak, unknown_streak, finished_at
                FROM shadow_runs
                WHERE goal_id=? AND contract_hash=?
                  AND snapshot_json != ''
                  AND finished_at IS NOT NULL
                  AND NOT (run_id=? AND attempt=?)
                ORDER BY finish_seq DESC, seq DESC LIMIT 1
                """,
                (row["goal_id"], row["contract_hash"], run_id, attempt),
            ).fetchone()
            prev_finished_at = (
                int(prev_row["finished_at"])
                if prev_row and prev_row["finished_at"] is not None
                else 0
            )
            final_ts = max(ts, int(row["started_at"]), prev_finished_at)
            verdict = "unknown"
            decision = "continue"
            decision_reason = "contract_missing"
            stalled_streak = 0
            unknown_streak = 0
            tier1_failed: list[str] = []
            snapshot_json = ""

            if row["contract_json"]:
                contract = contract_from_dict(json.loads(row["contract_json"]))
                previous = json.loads(prev_row["snapshot_json"]) if prev_row else None
                prev_stalled = int(prev_row["stalled_streak"]) if prev_row else 0
                prev_unknown = int(prev_row["unknown_streak"]) if prev_row else 0

                snapshot = evaluate(
                    contract,
                    Run(id=run_id, attempt=attempt, state=state),
                    list(evidence),
                    now=final_ts,
                    previous=previous,
                )
                stalled_streak = prev_stalled + 1 if snapshot["progress"] == "stalled" else 0
                unknown_streak = (
                    prev_unknown + 1 if "unknown" in snapshot["criteria"].values() else 0
                )
                decision, decision_reason = decide(
                    snapshot,
                    stalled_runs=stalled_streak,
                    unknown_runs=unknown_streak,
                )
                verdict = snapshot["status"]
                tier1_failed = list(snapshot.get("tier1_failed", []))
                snapshot_json = canonical(snapshot)

            seq_row = self._conn.execute(
                "SELECT COALESCE(MAX(finish_seq), 0) AS max_finish_seq FROM shadow_runs"
            ).fetchone()
            next_finish_seq = int(seq_row["max_finish_seq"]) + 1 if seq_row else 1

            self._conn.execute(
                """
                UPDATE shadow_runs
                SET state=?, stop_reason=?, goal_store_status=?, finished_at=?, finish_seq=?,
                    verdict=?, decision=?, decision_reason=?,
                    stalled_streak=?, unknown_streak=?,
                    tier1_failed_json=?, key_calls_json=?, evidence_json=?,
                    finish_digest=?, snapshot_json=?, updated_at=?
                WHERE run_id=? AND attempt=? AND state='started'
                """,
                (
                    state,
                    stop_reason,
                    store_status,
                    final_ts,
                    next_finish_seq,
                    verdict,
                    decision,
                    decision_reason,
                    stalled_streak,
                    unknown_streak,
                    canonical(tier1_failed),
                    canonical(key_calls_list),
                    canonical(evidence_dicts),
                    finish_digest,
                    snapshot_json,
                    final_ts,
                    run_id,
                    attempt,
                ),
            )
            updated = self._conn.execute(
                "SELECT * FROM shadow_runs WHERE run_id=? AND attempt=?",
                (run_id, attempt),
            ).fetchone()
            self._conn.execute("COMMIT")
            assert updated is not None
            return self._row_to_record(updated, created=False, conflict=False)
        except Exception:
            self._rollback_quietly()
            raise

    def recover_stale_runs(
        self,
        *,
        is_host_alive: Callable[[str, ShadowRunRecord], bool],
        now: int | None = None,
    ) -> list[ShadowRunRecord]:
        """Mark only provably dead ``started`` runs as ``interrupted/stale_host``."""
        ts = _now_epoch() if now is None else now
        candidates = [
            self._row_to_record(r)
            for r in self._conn.execute(
                "SELECT * FROM shadow_runs WHERE state='started' ORDER BY seq ASC"
            ).fetchall()
        ]
        recovered: list[ShadowRunRecord] = []
        for candidate in candidates:
            if is_host_alive(candidate.host_id, candidate):
                continue
            record = self.finish_run(
                candidate.run_id,
                candidate.attempt,
                state="interrupted",
                stop_reason="stale_host",
                evidence=(),
                now=max(ts, candidate.started_at),
                only_if_started=True,
            )
            if record.state == "interrupted" and record.stop_reason == "stale_host":
                recovered.append(record)
        return recovered

    def get_run(self, run_id: str, attempt: int) -> ShadowRunRecord | None:
        row = self._conn.execute(
            "SELECT * FROM shadow_runs WHERE run_id=? AND attempt=?",
            (run_id, attempt),
        ).fetchone()
        return self._row_to_record(row) if row else None

    def list_runs(self, goal_id: str | None = None) -> list[ShadowRunRecord]:
        if goal_id is None:
            rows = self._conn.execute("SELECT * FROM shadow_runs ORDER BY seq ASC").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM shadow_runs WHERE goal_id=? ORDER BY seq ASC",
                (goal_id,),
            ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def list_conflicts(self, run_id: str | None = None) -> list[dict[str, Any]]:
        if run_id is None:
            rows = self._conn.execute("SELECT * FROM shadow_conflicts ORDER BY id ASC").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM shadow_conflicts WHERE run_id=? ORDER BY id ASC",
                (run_id,),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "run_id": r["run_id"],
                "attempt": r["attempt"],
                "phase": r["phase"],
                "reason": r["reason"],
                "payload": json.loads(r["payload_json"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def record_observation_loss(self, count: int = 1) -> int:
        if count <= 0:
            return 0
        self._begin_tx()
        try:
            self._conn.execute(
                """
                INSERT INTO shadow_diagnostics (key, value) VALUES ('observation_loss', ?)
                ON CONFLICT(key) DO UPDATE SET value = value + excluded.value
                """,
                (count,),
            )
            row = self._conn.execute(
                "SELECT value FROM shadow_diagnostics WHERE key='observation_loss'"
            ).fetchone()
            self._conn.execute("COMMIT")
            return int(row["value"]) if row else count
        except Exception:
            self._rollback_quietly()
            raise

    def export_run_table(self) -> list[dict[str, Any]]:
        """Rebuild the per-run comparison table directly from committed SQLite rows."""
        rows: list[dict[str, Any]] = []
        for rec in self.list_runs():
            snap = rec.snapshot or {}
            rejected = snap.get("rejected", {})
            rows.append(
                {
                    "source": rec.source,
                    "source_key": rec.source_key,
                    "run_id": rec.run_id,
                    "attempt": rec.attempt,
                    "goal_id": rec.goal_id,
                    "contract_revision": rec.contract_revision,
                    "goal_store_status": rec.goal_store_status,
                    "run_state": rec.state,
                    "stop_reason": rec.stop_reason,
                    "verdict": rec.verdict,
                    "decision": rec.decision,
                    "decision_reason": rec.decision_reason,
                    "tier1_failed": list(rec.tier1_failed),
                    "evidence_ids": list(rec.evidence_ids),
                    "rejected_reasons": rejected,
                    "stalled_streak": rec.stalled_streak,
                    "unknown_streak": rec.unknown_streak,
                }
            )
        return rows

    def close(self) -> None:
        self._conn.close()


_EVIDENCE_KINDS = ("file.sha256.v1", "file.bytes.v1")


def _empty_shadow_summary(*, exists: bool) -> dict[str, Any]:
    return {
        "exists": exists,
        "total_runs": 0,
        "by_verdict": {},
        "false_completions": 0,
        "unknown_runs": 0,
        "evidence_kinds": {kind: 0 for kind in _EVIDENCE_KINDS},
        "conflicts": 0,
        "observation_loss": 0,
        "skipped_records": 0,
        "recent_discrepancies": [],
    }


def open_readonly(path: Path | str) -> sqlite3.Connection:
    """Open an existing ledger strictly read-only without creating files or directories.

    ``GoalShadowLedger.__init__`` creates the parent directory, switches to WAL and runs a
    write transaction. Diagnostics must not do any of that, so they use this helper and
    close the connection themselves.
    """
    resolved = Path(path).resolve()
    wal = resolved.with_name(f"{resolved.name}-wal")
    shm = resolved.with_name(f"{resolved.name}-shm")
    wal_exists = wal.is_file()
    shm_exists = shm.is_file()
    if wal_exists and not shm_exists:
        raise sqlite3.OperationalError(
            "shadow ledger has an uncheckpointed -wal file without -shm; "
            "refusing immutable read that would omit committed WAL rows"
        )
    uri = f"{resolved.as_uri()}?mode=ro"
    # Intentional trade-off: immutable=1 avoids creating -wal/-shm sidecars on an idle DB,
    # accepting the narrow window where a writer starts a checkpoint right after the check.
    if not wal_exists and not shm_exists:
        uri += "&immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=1.5)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def _parse_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def summarize_shadow_runs(
    db_path: Path | str,
    *,
    goal_id: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Return read-only counts and recent discrepancies from ``goal-shadow.db``.

    A missing database returns a zeroed summary and creates nothing. Existing databases
    are opened with ``mode=ro`` and ``query_only``; missing tables and corrupted snapshot
    detail degrade to zero or a skipped record instead of failing the report.
    """
    path = Path(db_path)
    if not path.is_file():
        return _empty_shadow_summary(exists=False)

    limit = max(1, int(limit))
    conn = open_readonly(path)
    try:
        conn.execute("BEGIN")
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "shadow_runs" not in tables:
            conn.execute("COMMIT")
            return _empty_shadow_summary(exists=True)

        query = """
            SELECT run_id, attempt, goal_id, goal_store_status, state, verdict, decision,
                   decision_reason, started_at, finished_at, evidence_json, snapshot_json
            FROM shadow_runs
        """
        params: tuple[Any, ...] = ()
        if goal_id is not None:
            query += " WHERE goal_id=?"
            params = (goal_id,)
        query += " ORDER BY finish_seq DESC, seq DESC"
        rows = conn.execute(query, params).fetchall()

        by_verdict: dict[str, int] = {}
        false_completions = 0
        unknown_runs = 0
        evidence_kinds = {kind: 0 for kind in _EVIDENCE_KINDS}
        skipped_records = 0
        recent_discrepancies: list[dict[str, Any]] = []

        for row in rows:
            verdict = row["verdict"] or ""
            decision = row["decision"] or ""
            store_status = row["goal_store_status"] or ""
            if verdict:
                by_verdict[verdict] = by_verdict.get(verdict, 0) + 1
            if verdict == "unknown":
                unknown_runs += 1
            if store_status == "done" and decision == "replan" and verdict != "unknown":
                false_completions += 1

            try:
                evidence_list = json.loads(row["evidence_json"] or "[]")
            except (TypeError, ValueError):
                evidence_list = []
            if isinstance(evidence_list, list):
                for item in evidence_list:
                    if isinstance(item, dict):
                        kind = item.get("collector")
                        if isinstance(kind, str) and kind in evidence_kinds:
                            evidence_kinds[kind] += 1

            row_corrupted = False
            snapshot_raw = row["snapshot_json"] or ""
            if snapshot_raw:
                try:
                    snapshot = json.loads(snapshot_raw)
                except (TypeError, ValueError):
                    row_corrupted = True
                else:
                    if not isinstance(snapshot, dict):
                        row_corrupted = True

            if (
                store_status == "done"
                and verdict != "verified"
                and len(recent_discrepancies) < limit
            ):
                attempt_val = _parse_int(row["attempt"])
                started_val = _parse_int(row["started_at"])
                finished_raw = row["finished_at"]
                finished_val = _parse_int(finished_raw) if finished_raw is not None else None
                if (
                    attempt_val is None
                    or started_val is None
                    or (finished_raw is not None and finished_val is None)
                ):
                    row_corrupted = True
                else:
                    recent_discrepancies.append(
                        {
                            "run_id": row["run_id"],
                            "attempt": attempt_val,
                            "goal_id": row["goal_id"],
                            "goal_store_status": store_status,
                            "state": row["state"],
                            "verdict": verdict,
                            "decision": decision,
                            "decision_reason": row["decision_reason"],
                            "started_at": started_val,
                            "finished_at": finished_val,
                        }
                    )

            if row_corrupted:
                skipped_records += 1

        conflicts = 0
        if "shadow_conflicts" in tables:
            if goal_id is None:
                conflict_row = conn.execute("SELECT COUNT(*) AS n FROM shadow_conflicts").fetchone()
                conflicts = int(conflict_row["n"]) if conflict_row else 0
            else:
                conflict_row = conn.execute(
                    """
                    SELECT COUNT(*) AS n FROM shadow_conflicts
                    WHERE run_id IN (SELECT run_id FROM shadow_runs WHERE goal_id=?)
                    """,
                    (goal_id,),
                ).fetchone()
                conflicts = int(conflict_row["n"]) if conflict_row else 0

        observation_loss = 0
        if "shadow_diagnostics" in tables:
            loss_row = conn.execute(
                "SELECT value FROM shadow_diagnostics WHERE key='observation_loss'"
            ).fetchone()
            if loss_row is not None:
                parsed_loss = _parse_int(loss_row["value"])
                if parsed_loss is None:
                    skipped_records += 1
                else:
                    observation_loss = parsed_loss

        conn.execute("COMMIT")
        return {
            "exists": True,
            "total_runs": len(rows),
            "by_verdict": by_verdict,
            "false_completions": false_completions,
            "unknown_runs": unknown_runs,
            "evidence_kinds": evidence_kinds,
            "conflicts": conflicts,
            "observation_loss": observation_loss,
            "skipped_records": skipped_records,
            "recent_discrepancies": recent_discrepancies,
        }
    finally:
        conn.close()


class ShadowGoalObserver:
    """Default-off, fail-isolated facade over :class:`GoalShadowLedger`."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        enabled: bool = False,
        busy_timeout_ms: int = 250,
    ) -> None:
        self.db_path = Path(db_path)
        self.enabled = enabled
        self.busy_timeout_ms = busy_timeout_ms
        self._ledger: GoalShadowLedger | None = None
        self.loss_count = 0
        self.last_loss_error = ""
        self._pending_loss_flush = 0

    def _get_ledger(self) -> GoalShadowLedger:
        if self._ledger is None:
            self._ledger = GoalShadowLedger(self.db_path, busy_timeout_ms=self.busy_timeout_ms)
        if self._pending_loss_flush > 0:
            flushed = self._pending_loss_flush
            self._ledger.record_observation_loss(flushed)
            self._pending_loss_flush = 0
        return self._ledger

    def _note_loss(self, exc: Exception) -> None:
        self.loss_count += 1
        self._pending_loss_flush += 1
        self.last_loss_error = f"{type(exc).__name__}: {exc}"
        logger.warning("goal shadow observer dropped record: {}", self.last_loss_error)
        self.close()

    def note_external_loss(self, exc: Exception) -> None:
        if not self.enabled:
            return
        self._note_loss(exc)

    def begin_run(self, run_id: str, **kwargs: Any) -> ShadowRunRecord | None:
        if not self.enabled:
            return None
        try:
            return self._get_ledger().begin_run(run_id, **kwargs)
        except Exception as exc:  # noqa: BLE001 - storage or setup failure must stay isolated
            self._note_loss(exc)
            return None

    def finish_run(self, run_id: str, attempt: int, **kwargs: Any) -> ShadowRunRecord | None:
        if not self.enabled:
            return None
        try:
            return self._get_ledger().finish_run(run_id, attempt, **kwargs)
        except Exception as exc:  # noqa: BLE001 - storage or evaluation failure must stay isolated
            self._note_loss(exc)
            return None

    def recover_stale_runs(
        self,
        *,
        is_host_alive: Callable[[str, ShadowRunRecord], bool],
        now: int | None = None,
    ) -> list[ShadowRunRecord]:
        if not self.enabled:
            return []
        try:
            return self._get_ledger().recover_stale_runs(is_host_alive=is_host_alive, now=now)
        except Exception as exc:  # noqa: BLE001
            self._note_loss(exc)
            return []

    def next_attempt(self, run_id: str) -> int | None:
        if not self.enabled:
            return None
        try:
            return self._get_ledger().next_attempt(run_id)
        except Exception as exc:  # noqa: BLE001
            self._note_loss(exc)
            return None

    def close(self) -> None:
        if self._ledger is not None:
            try:
                self._ledger.close()
            except sqlite3.Error:
                pass
            self._ledger = None


__all__ = [
    "GoalShadowLedger",
    "RunOutcome",
    "RunRecordState",
    "ShadowGoalObserver",
    "ShadowRunRecord",
    "is_host_alive",
    "open_readonly",
    "register_live_host",
    "summarize_shadow_runs",
    "unregister_live_host",
]
