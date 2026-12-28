"""Persistence for the cost ledger: one JSON object per entry, appended.

The ledger itself (``nanomuse/cost/ledger.py``) is in-memory.  A monthly
budget only means something across restarts, so the real wiring keeps
every entry in a JSONL file under the data directory: append on record,
replay on open.  A line that does not parse is skipped and counted, the
same posture the audit log takes with lines written before signing: a
damaged tail never makes the whole ledger unreadable.

A CLI and a server can be alive at the same time against the same
file, so an open ledger does not freeze at what it replayed: before
recording and before any total is read it picks up complete lines
other writers appended since it last looked, under a lock file beside
the ledger so appends never interleave.  Two live writers therefore
share one monthly budget instead of each spending against its own
stale copy.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

from nanomuse.cost.ledger import CostLedger, LedgerEntry, PriceEntry, field_row

LOCK_WAIT_S = 10.0


class PersistentCostLedger(CostLedger):
    """A cost ledger whose entries survive a restart.

    Opens the JSONL file at ``path`` (created on first record), replays
    every stored row into memory, and appends each new entry as it is
    recorded.  Budget alerts are recomputed during replay, so a month
    that crossed its budget before the restart still shows its alert.
    Entries another live writer appends to the same file are folded in
    on the next record or total read.
    """

    def __init__(
        self,
        path: Path,
        prices: dict[str, PriceEntry] | None = None,
        monthly_budget_usd: float | None = None,
    ) -> None:
        super().__init__(prices=prices, monthly_budget_usd=monthly_budget_usd)
        self.path = Path(path)
        self.skipped_lines = 0
        self._offset = 0
        self._lock_depth = 0
        with self._locked():
            self._sync()

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """An exclusive lock on a lock file beside the ledger, cross-process."""
        if self._lock_depth:
            # Already holding it: budget checks during a sync or a
            # record read totals, and flock would deadlock on itself.
            self._lock_depth += 1
            try:
                yield
            finally:
                self._lock_depth -= 1
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path.with_suffix(self.path.suffix + ".lock"), "a+", encoding="utf-8")
        try:
            self._flock(handle)
            self._lock_depth = 1
            yield
        finally:
            self._lock_depth = 0
            self._unlock(handle)

    @staticmethod
    def _flock(handle: IO[str]) -> None:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            deadline = time.monotonic() + LOCK_WAIT_S
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
                    return
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"another process held the cost ledger lock for {LOCK_WAIT_S:.0f}s"
                        ) from exc
                    time.sleep(0.05)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)

    @staticmethod
    def _unlock(handle: IO[str]) -> None:
        try:
            if sys.platform == "win32":
                import msvcrt

                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
                except OSError:
                    pass
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    def _sync(self) -> None:
        """Fold in complete lines appended since the last look.  Caller holds the lock.

        Only bytes up to the last newline are consumed, so a writer
        caught mid-append leaves a partial tail for the next sync
        instead of a skipped line.  If the file shrank (rotated or
        replaced), start over from the beginning.
        """
        try:
            size = self.path.stat().st_size
        except OSError:
            return
        if size < self._offset:
            self._offset = 0
            self.entries = []
            self.alerts = []
            self._alerted_months = set()
        if size == self._offset:
            return
        with self.path.open("rb") as handle:
            handle.seek(self._offset)
            chunk = handle.read()
        complete, sep, _tail = chunk.rpartition(b"\n")
        if not sep:
            return
        self._offset += len(complete) + 1
        for raw in complete.splitlines():
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                row: dict[str, Any] = json.loads(line)
                entry = LedgerEntry(
                    task_id=str(row["task_id"]),
                    device_id=str(row["device_id"]),
                    model=str(row["model"]),
                    input_tokens=int(row["input_tokens"]),
                    output_tokens=int(row["output_tokens"]),
                    cost_usd=float(row["cost_usd"]),
                    month=str(row["month"]),
                )
            except (ValueError, KeyError, TypeError):
                self.skipped_lines += 1
                continue
            self.entries.append(entry)
            # Recompute the alert state for this month without alerting twice.
            self._check_budget(entry.month)

    def month_total(self, month: str) -> float:
        with self._locked():
            self._sync()
            return super().month_total(month)

    def record(
        self,
        *,
        task_id: str,
        device_id: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        month: str,
    ) -> LedgerEntry:
        with self._locked():
            self._sync()
            entry = super().record(
                task_id=task_id,
                device_id=device_id,
                model=model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                month=month,
            )
            line = json.dumps(field_row(entry), ensure_ascii=False) + "\n"
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line)
            self._offset += len(line.encode("utf-8"))
            return entry
