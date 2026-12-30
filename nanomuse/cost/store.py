"""Persistence for the cost ledger: one JSON object per entry, appended.

The ledger itself (``nanomuse/cost/ledger.py``) is in-memory.  A monthly
budget only means something across restarts, so the real wiring keeps
every entry in a JSONL file under the data directory: append on record,
replay on open.  A line that does not parse is skipped and counted, the
same posture the audit log takes with lines written before signing: a
damaged tail never makes the whole ledger unreadable.

A CLI and a server can be alive at the same time against the same
file, so an open ledger does not freeze at what it replayed: on each
write and before any view is read it picks up complete lines
other writers appended since it last looked, under a lock file beside
the ledger so appends never interleave.  Two live writers therefore
share one monthly budget instead of each spending against its own
stale copy.
"""

from __future__ import annotations

import json
import math
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

from nanomuse.cost.ledger import BudgetAlert, CostLedger, LedgerEntry, PriceEntry, field_row

LOCK_WAIT_S = 10.0


class PersistentCostLedger(CostLedger):
    """A cost ledger whose entries survive a restart.

    Opens the JSONL file at ``path`` (created on first record), replays
    every stored row into memory, and appends each new entry as it is
    recorded.  Budget alerts are recomputed during replay, so a month
    that crossed its budget before the restart still shows its alert.
    Entries another live writer appends to the same file are folded in
    on the next record or read.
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
        self._file_id: tuple[int, int] | None = None
        with self._locked():
            self._sync()

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """An exclusive lock on a lock file beside the ledger, cross-process."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path.with_suffix(self.path.suffix + ".lock"), "a+", encoding="utf-8")
        try:
            self._flock(handle)
            yield
        finally:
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

        Count a complete final JSON object even without a newline. Leave
        an unfinished object for the next read until a newline seals it.
        """
        try:
            stat = self.path.stat()
            file_id = stat.st_dev, stat.st_ino
            size = stat.st_size
        except FileNotFoundError:
            file_id = None
            size = 0
        if file_id != self._file_id or size < self._offset:
            self._file_id = file_id
            self._offset = 0
            self.skipped_lines = 0
            self._reset()
        if size == self._offset:
            return
        with self.path.open("rb") as handle:
            handle.seek(self._offset)
            for raw in handle:
                if raw.strip():
                    try:
                        entry = self._parse(raw)
                    except (ValueError, KeyError, TypeError, OverflowError):
                        if not raw.endswith(b"\n"):
                            break
                        self.skipped_lines += 1
                    else:
                        super()._append(entry)
                self._offset += len(raw)

    @staticmethod
    def _parse(raw: bytes) -> LedgerEntry:
        row: dict[str, Any] = json.loads(raw.decode("utf-8"))
        entry = LedgerEntry(
            task_id=str(row["task_id"]),
            device_id=str(row["device_id"]),
            model=str(row["model"]),
            input_tokens=int(row["input_tokens"]),
            output_tokens=int(row["output_tokens"]),
            cost_usd=float(row["cost_usd"]),
            month=str(row["month"]),
        )
        if not math.isfinite(entry.cost_usd) or entry.cost_usd < 0:
            raise ValueError("invalid ledger cost")
        return entry

    @property
    def entries(self) -> list[LedgerEntry]:
        with self._locked():
            self._sync()
            return super().entries

    @property
    def alerts(self) -> list[BudgetAlert]:
        with self._locked():
            self._sync()
            return super().alerts

    def month_total(self, month: str) -> float:
        with self._locked():
            self._sync()
            return super().month_total(month)

    def _append(self, entry: LedgerEntry) -> None:
        line = json.dumps(field_row(entry), ensure_ascii=False, allow_nan=False).encode("utf-8")
        with self._locked():
            self._sync()
            with self.path.open("a+b") as handle:
                # A crash can leave half a line. Seal it before the next charge,
                # so replay can skip it without discarding the new row as well.
                if handle.tell():
                    handle.seek(-1, 2)
                    if handle.read(1) != b"\n":
                        handle.write(b"\n")
                handle.write(line + b"\n")
            # The writer sees only what it successfully persisted, just like
            # any other reader. Binary I/O keeps byte offsets exact on Windows.
            self._sync()
