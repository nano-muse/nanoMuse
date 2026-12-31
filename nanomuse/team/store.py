"""The squad task ledger: assignments on disk, with guards and a lifecycle.

Phase 4's squad kept its work in memory: frames on a bus, nothing
written down, so a restart lost every trace of what had been handed
out.  This store is the ledger the squad writes to instead, one
SQLite file under the data directory (``squad.db``), with the same
posture as the goals store: one connection, tables created on open,
an append-only event log beside the records it explains.

An *assignment* is one piece of handed-out work: a root task (depth
0) or a child under it, with who it came from (``origin``), what kind
of ask it is (``mode``: ``work`` does something, ``consult`` only
answers, ``notify`` only reports), which role it went to, and the
brief it was given.  This step keeps the book only: assignments are
recorded, guarded, settled and reconciled.  Nothing here runs them;
the specialists still exchange frames exactly as before, and a squad
formed without a store behaves exactly as it did in Phase 4.

Four guards run at enqueue time, and a refusal names its reason:

- the parent must exist and still be open (not settled);
- the new assignment may not be one of its own ancestors, and the
  parent chain may not already loop;
- an open child with the same brief under the same parent is a
  duplicate and is refused;
- depth is capped (2 by default: a root, its children, one level of
  grandchildren is already more than a single-user squad needs).

A root tree may also carry a size cap (``max_per_root``, off by
default).  That cap counts assignments, nothing else: real spend is
counted by the cost ledger and refused by the monthly budget gate,
and the two levels stay separate, the ledger here never guesses at
tokens or money.

An assignment may also carry a *level*: the highest tool risk
(:class:`~nanomuse.schema.RiskLevel`) its calls may touch while it
runs, frozen when the assignment is enqueued.  The third squad step
gave the column this meaning; before that it was an uninterpreted
tag.  A child's level is composed at enqueue: the tighter of the
parent's level and the level the caller names, so a level never
widens down a tree, and a child that names no level inherits its
parent's.  The empty string means no level was recorded (a row from
before levels, or a caller that set none), and execution applies no
ceiling to such an assignment.  Only the named level and the
parent's frozen one enter the composition: changing a preset or a
setting afterwards cannot move a level already written.  The store
never looks a role preset up: ``role`` is a label it records, not a
key it resolves, so an assignment written here directly carries no
preset ceiling from its role name.  The preset enters one layer up,
where ``Squad.dispatch`` names the effective preset's ceiling as
the enqueue level; that is the supported path for handing out
squad work, and a direct caller wanting a bound names ``level``
itself.

The lifecycle is seven states: ``queued``, ``running``, ``waiting``,
``needs_input`` and the three terminal states ``completed``,
``failed``, ``cancelled``.  A terminal state is written once, by
``settle``; a second settle is refused, so a result can never be
rewritten after the fact.  The write itself is one conditional
update that only matches a still open assignment, so two connections
settling the same assignment cannot both win: the loser's update
matches no row and it is refused instead.  ``result`` is a summary, capped at
``RESULT_LIMIT`` characters with the cut marked; the full text of a
piece of work lives wherever the work itself put it, not in this
ledger.

Every store instance is an *owner*: it registers itself in the
ledger and heartbeats while it lives, and each assignment records
the owner that handed it out (or last moved it).  That is what lets
a startup reconcile tell abandoned work from live work when two
servers share one ``squad.db``: an assignment whose owner still
heartbeats belongs to a running server and is left alone, result
and all; only work whose owner is gone (closed cleanly, or silent
past its lease after a crash) is reconciled.  Ledgers written
before owners existed carry no owner on their assignments, which
reads as abandoned, exactly as a restart always treated them.
"""

from __future__ import annotations

import builtins  # ``list`` is a method name below; the class body needs the type
import json
import sqlite3
import threading
import time
import uuid
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path

from nanomuse.schema import RiskLevel

STATUSES = (
    "queued",
    "running",
    "waiting",
    "needs_input",
    "completed",
    "failed",
    "cancelled",
)
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
ORIGINS = ("user", "companion", "telegram", "routine")
MODES = ("work", "consult", "notify")
# Where a non-terminal assignment may move next.  Terminal states are
# reached only through settle(), never through transition().
TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "cancelled"}),
    "running": frozenset({"waiting", "needs_input", "cancelled"}),
    "waiting": frozenset({"running", "needs_input", "cancelled"}),
    "needs_input": frozenset({"running", "cancelled"}),
    "completed": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
}
RESULT_LIMIT = 2000
_TRUNCATED = " [truncated]"
LEVELS = frozenset(level.value for level in RiskLevel)


def _check_level(level: str) -> str:
    """A level is a risk level's name, or empty for no level recorded."""
    if level and level not in LEVELS:
        raise ValueError(f"level must be one of {sorted(LEVELS)} or empty, not {level!r}")
    return level


def compose_level(parent_level: str, own_level: str) -> str:
    """The level a child is frozen at, composed at enqueue.

    The tighter of the parent's level and the child's own, so a
    level never widens down a tree.  A side that names no level
    defers to the side that does; both unnamed stays unnamed.
    """
    _check_level(parent_level)
    _check_level(own_level)
    if parent_level and own_level:
        parent = RiskLevel(parent_level)
        own = RiskLevel(own_level)
        return (parent if parent.rank <= own.rank else own).value
    return parent_level or own_level


# The event kind reconcile_on_startup leaves when it spares an
# assignment one restart.  A second startup that still finds the
# assignment open counts these marks and spares it no further.
RETRY_EVENT = "reconcile_retry"
# How long an owner's silence may last before its work counts as
# abandoned.  The owner heartbeats well inside the lease, so only a
# stopped owner (closed, crashed, or stalled past the whole lease)
# ever crosses it.  A restart inside the lease spares a crashed
# owner's work one startup rather than risk settling live work;
# the next startup, past the lease, reconciles it.
OWNER_LEASE_SECONDS = 10.0
_HEARTBEAT_SECONDS = 2.0


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _truncate_result(result: str) -> str:
    if len(result) <= RESULT_LIMIT:
        return result
    return result[: RESULT_LIMIT - len(_TRUNCATED)] + _TRUNCATED


class GuardReason(Enum):
    """Why an enqueue was refused; the caller can branch on this."""

    PARENT_NOT_FOUND = "parent_not_found"
    PARENT_SETTLED = "parent_settled"
    ANCESTOR_CYCLE = "ancestor_cycle"
    DUPLICATE_BRIEF = "duplicate_brief"
    MAX_DEPTH = "max_depth"
    ROOT_BUDGET = "root_budget"


class EnqueueRefused(RuntimeError):
    """A guard refused an enqueue.  ``reason`` says which guard."""

    def __init__(self, reason: GuardReason, detail: str) -> None:
        super().__init__(f"{reason.value}: {detail}")
        self.reason = reason


class InvalidTransition(RuntimeError):
    """A status move the lifecycle does not allow."""


class AlreadySettled(RuntimeError):
    """A terminal state was offered for an assignment that has one."""


class AssignmentNotFound(KeyError):
    """No assignment with that id exists in the ledger."""


@dataclass(frozen=True)
class Assignment:
    """One piece of handed-out work, as the ledger keeps it."""

    id: str
    parent_id: str | None
    depth: int
    origin: str
    mode: str
    role: str
    brief: str
    status: str
    outcome: str = ""
    result: str = ""
    level: str = ""
    created_at: str = ""
    settled_at: str = ""
    # The store instance that handed this out or last moved it;
    # empty on rows written before owners existed.
    owner_id: str = ""

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


@dataclass(frozen=True)
class AssignmentEvent:
    """One line of the append-only log: what happened, and when."""

    id: int
    assignment_id: str
    kind: str
    detail: str
    at: str


@dataclass(frozen=True)
class ReconcileReport:
    """What one startup reconciliation did, by assignment id."""

    interrupted: list[str]
    retry_marked: list[str]
    # Assignments that had already started when the previous run
    # stopped, with no finished cost record to show what they did:
    # settled ``failed`` with the outcome ``uncertain``, never retried.
    uncertain: list[str] = field(default_factory=list)
    # Assignments left exactly as they were because their owner is
    # still heartbeating: another live server is working on them,
    # and its eventual result must be the one that lands.
    live: list[str] = field(default_factory=list)


# An evidence check: did this assignment already act on the outside
# world (sent a message, wrote somewhere, spent money)?  Reconcile
# trusts records, never a task's own account of itself, so the check
# is injected and reads a ledger or an audit file.
EvidenceFn = Callable[[Assignment], bool]


def _no_evidence(assignment: Assignment) -> bool:
    return False


class SquadStore:
    """The squad's task ledger: assignments and their events, on disk."""

    def __init__(
        self,
        path: Path | str,
        *,
        max_depth: int = 2,
        max_per_root: int = 0,
        lease_seconds: float = OWNER_LEASE_SECONDS,
    ) -> None:
        if max_depth < 0:
            raise ValueError("max_depth must be 0 or more")
        if max_per_root < 0:
            raise ValueError("max_per_root must be 0 or more (0 means no cap)")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be more than 0")
        self.path = str(path)
        self.max_depth = max_depth
        self.max_per_root = max_per_root
        self.lease_seconds = lease_seconds
        # This instance's identity as an owner.  Fresh on every open:
        # a restarted server is a new owner, and the old owner's
        # silence is what marks its work abandoned.
        self.owner_id = "o_" + uuid.uuid4().hex[:16]
        self._closed = False
        self._heartbeat_stop = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=5.0)
        self._conn.row_factory = sqlite3.Row
        # A second connection settling the same assignment waits for
        # the first writer instead of failing on the lock, so the
        # conditional update in settle() is what decides the race.
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS assignments (
                id TEXT PRIMARY KEY,
                parent_id TEXT REFERENCES assignments(id),
                depth INTEGER NOT NULL,
                origin TEXT NOT NULL,
                mode TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT '',
                brief TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                outcome TEXT NOT NULL DEFAULT '',
                result TEXT NOT NULL DEFAULT '',
                level TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                settled_at TEXT NOT NULL DEFAULT '',
                owner_id TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                assignment_id TEXT NOT NULL REFERENCES assignments(id),
                kind TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS events_by_assignment
                ON events (assignment_id, id);
            CREATE TABLE IF NOT EXISTS owners (
                owner_id TEXT PRIMARY KEY,
                heartbeat_at REAL NOT NULL
            );
            """
        )
        # A ledger written before owners existed has no owner_id
        # column; add it in place.  Existing rows read as ownerless,
        # which reconcile treats as abandoned, as it always did.
        # Serialize the check and migration if two servers open the same old ledger.
        self._conn.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(assignments)")}
        if "owner_id" not in columns:
            self._conn.execute(
                "ALTER TABLE assignments ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''"
            )
        # Owners silent far past any lease are gone for good (a crash
        # leaves its row behind); prune them so the table stays the
        # size of the servers that recently lived.  Their assignments
        # keep the dead owner id, which reads as abandoned either way.
        self._conn.execute(
            "DELETE FROM owners WHERE heartbeat_at < ?",
            (time.time() - max(self.lease_seconds, 3600.0),),
        )
        self._conn.execute(
            "INSERT INTO owners (owner_id, heartbeat_at) VALUES (?, ?)",
            (self.owner_id, time.time()),
        )
        self._conn.commit()
        if self.path != ":memory:":
            # A forgotten store must not keep its own lease alive indefinitely.
            weakref.finalize(self, self._heartbeat_stop.set)
            self._heartbeat_thread = threading.Thread(
                target=self._heartbeat_loop,
                args=(self.path, self.owner_id, self.lease_seconds, self._heartbeat_stop),
                name=f"squad-heartbeat-{self.owner_id}",
                daemon=True,
            )
            self._heartbeat_thread.start()

    # ------------------------------------------------------------------ owner
    @staticmethod
    def _heartbeat_loop(
        path: str, owner_id: str, lease_seconds: float, stop: threading.Event
    ) -> None:
        """Keep this owner's lease fresh while the store is open.

        Its own connection, so heartbeating never joins a transaction
        the store's connection is in the middle of.  A lock timeout
        just skips a beat; the lease has room for several.
        """
        interval = min(_HEARTBEAT_SECONDS, lease_seconds / 5)
        conn = None
        try:
            while not stop.wait(interval):
                if conn is None:
                    conn = sqlite3.connect(path, timeout=5.0)
                try:
                    conn.execute(
                        "UPDATE owners SET heartbeat_at = ? WHERE owner_id = ?",
                        (time.time(), owner_id),
                    )
                    conn.commit()
                except sqlite3.OperationalError:
                    conn.rollback()
        except sqlite3.Error:
            # The ledger went away under this store (its directory was
            # removed, say).  Stop heartbeating: this owner's work
            # then reads as abandoned, which is the honest verdict
            # for a store that can no longer write.
            return
        finally:
            if conn is not None:
                conn.close()

    def _stop_heartbeat(self) -> None:
        self._heartbeat_stop.set()
        thread = self._heartbeat_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=_HEARTBEAT_SECONDS + 5)
        self._heartbeat_thread = None

    def _touch_owner(self) -> None:
        """Refresh this owner's heartbeat on the store's connection,
        so a reconcile never mistakes its own live work for a dead
        owner's (an in-memory store has no heartbeat thread)."""
        self._conn.execute(
            "INSERT INTO owners (owner_id, heartbeat_at) VALUES (?, ?)"
            " ON CONFLICT(owner_id) DO UPDATE SET heartbeat_at = excluded.heartbeat_at",
            (self.owner_id, time.time()),
        )
        self._conn.commit()

    def _owner_is_live(self, owner_id: str) -> bool:
        """Whether ``owner_id`` is still heartbeating inside its lease."""
        if not owner_id:
            return False
        row = self._conn.execute(
            "SELECT heartbeat_at FROM owners WHERE owner_id = ?", (owner_id,)
        ).fetchone()
        if row is None:
            return False
        return time.time() - float(row["heartbeat_at"]) <= self.lease_seconds

    def _claim_if_abandoned(self, assignment_id: str) -> bool:
        """Take ownership of an assignment whose owner is gone.

        The liveness re-read and the claim run in one immediate
        transaction, so an owner's heartbeat cannot land between the
        check and the claim: either the heartbeat was already fresh
        when the lock was taken (the work is live, claim refused) or
        the owner had been silent past its lease (the work is
        abandoned, and this store adopts it before writing any
        verdict).  A settled assignment is never claimed.
        """
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT status, owner_id FROM assignments WHERE id = ?",
                (assignment_id,),
            ).fetchone()
            if row is None or row["status"] in TERMINAL_STATUSES:
                self._conn.rollback()
                return False
            if self._owner_is_live(row["owner_id"]):
                self._conn.rollback()
                return False
            self._conn.execute(
                "UPDATE assignments SET owner_id = ? WHERE id = ?",
                (self.owner_id, assignment_id),
            )
        except BaseException:
            self._conn.rollback()
            raise
        self._conn.commit()
        return True

    def close(self) -> None:
        """Stop heartbeating and deregister: this owner's open work
        is abandoned from here, for the next startup to reconcile."""
        if self._closed:
            return
        self._closed = True
        self._stop_heartbeat()
        try:
            self._conn.execute("DELETE FROM owners WHERE owner_id = ?", (self.owner_id,))
            self._conn.commit()
        finally:
            self._conn.close()

    # ------------------------------------------------------------------ rows
    @staticmethod
    def _row_to_assignment(row: sqlite3.Row) -> Assignment:
        return Assignment(
            id=row["id"],
            parent_id=row["parent_id"],
            depth=int(row["depth"]),
            origin=row["origin"],
            mode=row["mode"],
            role=row["role"],
            brief=row["brief"],
            status=row["status"],
            outcome=row["outcome"],
            result=row["result"],
            level=row["level"],
            created_at=row["created_at"],
            settled_at=row["settled_at"],
            owner_id=row["owner_id"],
        )

    def get(self, assignment_id: str) -> Assignment | None:
        row = self._conn.execute(
            "SELECT * FROM assignments WHERE id = ?", (assignment_id,)
        ).fetchone()
        return self._row_to_assignment(row) if row else None

    def _require(self, assignment_id: str) -> Assignment:
        found = self.get(assignment_id)
        if found is None:
            raise AssignmentNotFound(assignment_id)
        return found

    def list(self, *, status: str | None = None) -> list[Assignment]:
        if status is not None and status not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}")
        sql = "SELECT * FROM assignments"
        params: tuple[str, ...] = ()
        if status is not None:
            sql += " WHERE status = ?"
            params = (status,)
        rows = self._conn.execute(sql + " ORDER BY created_at, rowid", params).fetchall()
        return [self._row_to_assignment(row) for row in rows]

    def open_assignments(self) -> builtins.list[Assignment]:
        """Every assignment with no terminal state yet, oldest first."""
        marks = ", ".join("?" for _ in TERMINAL_STATUSES)
        rows = self._conn.execute(
            f"SELECT * FROM assignments WHERE status NOT IN ({marks}) ORDER BY created_at, rowid",
            tuple(sorted(TERMINAL_STATUSES)),
        ).fetchall()
        return [self._row_to_assignment(row) for row in rows]

    def children(self, parent_id: str) -> builtins.list[Assignment]:
        rows = self._conn.execute(
            "SELECT * FROM assignments WHERE parent_id = ? ORDER BY created_at, rowid",
            (parent_id,),
        ).fetchall()
        return [self._row_to_assignment(row) for row in rows]

    def events(self, assignment_id: str) -> builtins.list[AssignmentEvent]:
        rows = self._conn.execute(
            "SELECT * FROM events WHERE assignment_id = ? ORDER BY id",
            (assignment_id,),
        ).fetchall()
        return [
            AssignmentEvent(
                id=int(row["id"]),
                assignment_id=row["assignment_id"],
                kind=row["kind"],
                detail=row["detail"],
                at=row["at"],
            )
            for row in rows
        ]

    def _append_event(self, assignment_id: str, kind: str, detail: str = "") -> None:
        self._conn.execute(
            "INSERT INTO events (assignment_id, kind, detail, at) VALUES (?, ?, ?, ?)",
            (assignment_id, kind, detail, _now()),
        )

    def append_event(self, assignment_id: str, kind: str, detail: str = "") -> None:
        """Add one line to an assignment's log, from outside the store
        (the startup reconcile writes its verdicts this way)."""
        self._require(assignment_id)
        self._append_event(assignment_id, kind, detail)
        self._conn.commit()

    # ------------------------------------------------------------------ tree
    def _ancestor_ids(self, assignment: Assignment) -> builtins.list[str]:
        """The ids above ``assignment``, parent first, root last.

        A chain that revisits an id is corrupt; the caller decides
        what to refuse, this only reports the loop by raising.
        """
        seen = {assignment.id}
        chain: builtins.list[str] = []
        current = assignment
        while current.parent_id is not None:
            if current.parent_id in seen:
                raise EnqueueRefused(
                    GuardReason.ANCESTOR_CYCLE,
                    f"the parent chain of {assignment.id} loops at {current.parent_id}",
                )
            seen.add(current.parent_id)
            chain.append(current.parent_id)
            parent = self.get(current.parent_id)
            if parent is None:  # a dangling parent: the chain just ends
                break
            current = parent
        return chain

    def root_of(self, assignment: Assignment) -> Assignment:
        chain = self._ancestor_ids(assignment)
        if not chain:
            return assignment
        root = self.get(chain[-1])
        return root if root is not None else assignment

    def tree_size(self, root_id: str) -> int:
        """How many assignments the tree under (and including) a root holds."""
        row = self._conn.execute(
            """
            WITH RECURSIVE tree(id) AS (
                SELECT id FROM assignments WHERE id = ?
                UNION ALL
                SELECT a.id FROM assignments a JOIN tree t ON a.parent_id = t.id
            )
            SELECT COUNT(*) AS n FROM tree
            """,
            (root_id,),
        ).fetchone()
        return int(row["n"])

    def descendant_count(self, root_id: str) -> int:
        return max(0, self.tree_size(root_id) - 1)

    # ------------------------------------------------------------------ enqueue
    @staticmethod
    def _check_fields(origin: str, mode: str, brief: str) -> str:
        if origin not in ORIGINS:
            raise ValueError(f"origin must be one of {ORIGINS}")
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        brief = brief.strip()
        if not brief:
            raise ValueError("an assignment needs a brief")
        return brief

    def _insert(
        self,
        *,
        assignment_id: str,
        parent_id: str | None,
        depth: int,
        origin: str,
        mode: str,
        role: str,
        brief: str,
        level: str,
    ) -> Assignment:
        self._conn.execute(
            "INSERT INTO assignments (id, parent_id, depth, origin, mode, role,"
            " brief, status, outcome, result, level, created_at, settled_at, owner_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', '', '', ?, ?, '', ?)",
            (
                assignment_id,
                parent_id,
                depth,
                origin,
                mode,
                role,
                brief,
                level,
                _now(),
                self.owner_id,
            ),
        )
        detail = f"depth {depth}, mode {mode}"
        if level:
            detail += f", ceiling {level}"
        self._append_event(assignment_id, "enqueued", detail)
        return self._require(assignment_id)

    def create_root(
        self,
        *,
        origin: str,
        brief: str,
        mode: str = "work",
        role: str = "",
        level: str = "",
        assignment_id: str | None = None,
    ) -> Assignment:
        """Open a new task tree.  Roots have no parent, so the parent
        guards do not apply; the fields are still validated.  The
        root's level is the caller's to name (the squad names the
        ceiling it was formed with); unnamed means no ceiling."""
        brief = self._check_fields(origin, mode, brief)
        level = _check_level(level)
        assignment = self._insert(
            assignment_id=assignment_id or "a_" + uuid.uuid4().hex[:12],
            parent_id=None,
            depth=0,
            origin=origin,
            mode=mode,
            role=role,
            brief=brief,
            level=level,
        )
        self._conn.commit()
        return assignment

    def enqueue(
        self,
        *,
        parent_id: str,
        origin: str,
        brief: str,
        mode: str = "work",
        role: str = "",
        level: str = "",
        assignment_id: str | None = None,
    ) -> Assignment:
        """Hand work out under an open parent, past the four guards.

        ``role`` is recorded as a label only: no role preset is
        looked up here, so the frozen level is the tighter of the
        parent's and the ``level`` named by the caller, and naming
        none inherits the parent's (or stays unnamed, with no
        ceiling at run time, when the parent froze none).  Squad
        work that should carry its preset's ceiling goes through
        ``Squad.dispatch``, which names that ceiling here.

        The duplicate check, the per-root limit and the insert run in
        one immediate transaction: a second connection enqueueing at
        the same moment waits, then re-reads state that includes the
        winner's row, so two identical briefs (or two assignments
        past the root cap) cannot both slip through the gap between
        check and insert.
        """
        brief = self._check_fields(origin, mode, brief)
        level = _check_level(level)
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            assignment = self._enqueue_locked(
                parent_id=parent_id,
                origin=origin,
                brief=brief,
                mode=mode,
                role=role,
                level=level,
                assignment_id=assignment_id,
            )
        except BaseException:
            self._conn.rollback()
            raise
        self._conn.commit()
        return assignment

    def _enqueue_locked(
        self,
        *,
        parent_id: str,
        origin: str,
        brief: str,
        mode: str,
        role: str,
        level: str,
        assignment_id: str | None,
    ) -> Assignment:
        parent = self.get(parent_id)
        if parent is None:
            raise EnqueueRefused(
                GuardReason.PARENT_NOT_FOUND, f"no assignment {parent_id!r} in the ledger"
            )
        if parent.terminal:
            raise EnqueueRefused(
                GuardReason.PARENT_SETTLED,
                f"parent {parent_id} already settled as {parent.status}",
            )
        new_id = assignment_id or "a_" + uuid.uuid4().hex[:12]
        ancestors = self._ancestor_ids(parent)
        if new_id == parent_id or new_id in ancestors:
            raise EnqueueRefused(
                GuardReason.ANCESTOR_CYCLE,
                f"{new_id} is an ancestor of {parent_id}; work never flows back up",
            )
        if self.get(new_id) is not None:
            raise ValueError(f"assignment {new_id!r} already exists")
        depth = parent.depth + 1
        if depth > self.max_depth:
            raise EnqueueRefused(
                GuardReason.MAX_DEPTH,
                f"depth {depth} passes the cap of {self.max_depth}",
            )
        marks = ", ".join("?" for _ in TERMINAL_STATUSES)
        duplicate = self._conn.execute(
            f"SELECT 1 FROM assignments WHERE parent_id = ? AND brief = ?"
            f" AND status NOT IN ({marks})",
            (parent_id, brief, *sorted(TERMINAL_STATUSES)),
        ).fetchone()
        if duplicate is not None:
            raise EnqueueRefused(
                GuardReason.DUPLICATE_BRIEF,
                f"an open assignment under {parent_id} already carries this brief",
            )
        if self.max_per_root > 0:
            root = self.root_of(parent)
            if self.tree_size(root.id) + 1 > self.max_per_root:
                raise EnqueueRefused(
                    GuardReason.ROOT_BUDGET,
                    f"root {root.id} already holds {self.tree_size(root.id)} assignments"
                    f" of at most {self.max_per_root}",
                )
        return self._insert(
            assignment_id=new_id,
            parent_id=parent_id,
            depth=depth,
            origin=origin,
            mode=mode,
            role=role,
            brief=brief,
            level=compose_level(parent.level, level),
        )

    # ------------------------------------------------------------------ lifecycle
    def transition(self, assignment_id: str, new_status: str) -> Assignment:
        """Move an open assignment along the lifecycle graph.

        Terminal states are not reachable here: settle() writes them,
        once, with their outcome.
        """
        current = self._require(assignment_id)
        if new_status in TERMINAL_STATUSES:
            raise InvalidTransition(f"{new_status} is terminal; settle the assignment instead")
        if new_status not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}")
        if new_status not in TRANSITIONS[current.status]:
            raise InvalidTransition(f"{current.status} may not become {new_status}")
        # One conditional update on the status just read: if another
        # connection moved (or settled) the assignment in between, the
        # update matches no row and this move is refused rather than
        # overwriting the state that won.
        # Moving an assignment adopts it: the mover is the owner a
        # later reconcile must see heartbeating to leave it alone.
        cursor = self._conn.execute(
            "UPDATE assignments SET status = ?, owner_id = ? WHERE id = ? AND status = ?",
            (new_status, self.owner_id, assignment_id, current.status),
        )
        if cursor.rowcount == 0:
            self._conn.rollback()
            fresh = self.get(assignment_id)
            if fresh is None:
                raise AssignmentNotFound(assignment_id)
            raise InvalidTransition(f"{fresh.status} may not become {new_status}")
        self._append_event(assignment_id, "status", f"{current.status} to {new_status}")
        self._conn.commit()
        return self._require(assignment_id)

    def settle(
        self,
        assignment_id: str,
        status: str,
        *,
        outcome: str = "",
        result: str = "",
    ) -> Assignment:
        """Write the terminal state, exactly once.

        A second settle raises :class:`AlreadySettled` rather than
        overwriting: what a piece of work ended as is a fact of the
        ledger, not a field callers may revise.
        """
        if status not in TERMINAL_STATUSES:
            raise ValueError(f"settle needs a terminal status, one of {sorted(TERMINAL_STATUSES)}")
        # The terminal write is a single conditional update: it only
        # matches while the assignment is still open, and the settled
        # event is appended in the same transaction, so the state and
        # its event land together or not at all.  Two connections can
        # both attempt the settle, but only the first update matches a
        # row; the second matches none, however the reads interleaved,
        # and is refused below instead of writing a conflicting
        # terminal state and a second settled event.
        marks = ", ".join("?" for _ in TERMINAL_STATUSES)
        cursor = self._conn.execute(
            "UPDATE assignments SET status = ?, outcome = ?, result = ?, settled_at = ?,"
            f" owner_id = ? WHERE id = ? AND status NOT IN ({marks})",
            (
                status,
                outcome,
                _truncate_result(result),
                _now(),
                self.owner_id,
                assignment_id,
                *sorted(TERMINAL_STATUSES),
            ),
        )
        if cursor.rowcount == 0:
            self._conn.rollback()
            current = self.get(assignment_id)
            if current is None:
                raise AssignmentNotFound(assignment_id)
            raise AlreadySettled(
                f"{assignment_id} already settled as {current.status};"
                " a terminal state is written once"
            )
        self._append_event(assignment_id, "settled", f"{status}: {outcome}" if outcome else status)
        self._conn.commit()
        return self._require(assignment_id)

    def retry_marks(self, assignment_id: str) -> int:
        """How many startups have already spared this assignment once."""
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM events WHERE assignment_id = ? AND kind = ?",
            (assignment_id, RETRY_EVENT),
        ).fetchone()
        return int(row["n"])

    def _has_started(self, assignment: Assignment) -> bool:
        """Whether the assignment ever entered ``running``.

        The lifecycle never returns to ``queued``, so a queued
        assignment with no move to ``running`` in its events has
        provably not started.  Anything else (a status past queued,
        or a recorded move into ``running``) may already have acted.
        """
        if assignment.status != "queued":
            return True
        row = self._conn.execute(
            "SELECT 1 FROM events WHERE assignment_id = ? AND kind = 'status'"
            " AND detail LIKE '% to running' LIMIT 1",
            (assignment.id,),
        ).fetchone()
        return row is not None


def reconcile_on_startup(store: SquadStore, evidence: EvidenceFn | None = None) -> ReconcileReport:
    """Settle the ledger's abandoned assignments after a restart, on
    the record.  Only abandoned work is reconciled: an assignment
    whose owner still heartbeats belongs to a live server (a second
    server sharing this ledger, or this store itself) and is left
    exactly as it is, listed under ``live`` in the report, so the
    result its owner eventually settles is the one that lands.
    Abandoned means the owner is gone: it closed cleanly, its
    heartbeat is silent past the lease after a crash, or the row
    predates owners and never had one.  Each abandoned assignment is
    claimed by this store before any verdict is written, so a
    spared assignment is adopted by the server that spared it and a
    later startup reconciles it only once that server is gone too.

    An abandoned assignment that already acted on the outside world (the
    injected evidence check says so, from a ledger or an audit file,
    never from the task's own account) is settled ``failed`` with the
    outcome ``interrupted`` and is never run again: repeating it could
    repeat the action.

    An assignment that had already started (it left ``queued``) but
    has no finished cost record is uncertain, not safe: cost records
    are written for finished tasks, so a missing record cannot show
    that a started assignment did nothing.  It is settled ``failed``
    with the outcome ``uncertain`` and listed under ``uncertain`` in
    the report, so a person can look at it; it is never marked for
    retry and never run again automatically.

    Only an assignment that provably never started (still ``queued``,
    never moved to ``running``) with no evidence against it is spared
    exactly once, by a retry mark in its events; a later startup that
    still finds it open settles it as interrupted.  Reconcile only
    writes verdicts in the ledger: it resumes nothing itself.

    With no evidence check supplied, every assignment counts as
    having no evidence.  That is the honest default until a caller
    wires a real one (see :func:`ledger_evidence`): it changes
    nothing for started work, which stays uncertain either way.
    """
    check = evidence if evidence is not None else _no_evidence
    interrupted: list[str] = []
    retry_marked: list[str] = []
    uncertain: list[str] = []
    live: list[str] = []
    store._touch_owner()
    for assignment in store.open_assignments():
        try:
            if not store._claim_if_abandoned(assignment.id):
                # Not claimed: either its owner is still heartbeating
                # (live work, left alone) or it settled under us
                # (nothing to write).  Re-read to tell the two apart.
                fresh = store.get(assignment.id)
                if fresh is not None and not fresh.terminal:
                    live.append(assignment.id)
                continue
            if check(assignment):
                store.settle(assignment.id, "failed", outcome="interrupted")
                store.append_event(
                    assignment.id,
                    "reconcile",
                    "interrupted: external action on record, never re-run",
                )
                interrupted.append(assignment.id)
            elif store._has_started(assignment):
                store.settle(assignment.id, "failed", outcome="uncertain")
                store.append_event(
                    assignment.id,
                    "reconcile",
                    "uncertain: started, no finished cost record;"
                    " may have acted, never re-run automatically",
                )
                uncertain.append(assignment.id)
            elif store.retry_marks(assignment.id) >= 1:
                store.settle(assignment.id, "failed", outcome="interrupted")
                store.append_event(
                    assignment.id,
                    "reconcile",
                    "interrupted: already spared one restart, still open",
                )
                interrupted.append(assignment.id)
            else:
                store.append_event(
                    assignment.id,
                    RETRY_EVENT,
                    "never started, no external action on record; may be run once more",
                )
                retry_marked.append(assignment.id)
        except AlreadySettled:
            # Another connection settled this assignment first (its
            # own settle, or a reconcile racing this one).  The
            # terminal state that won stands; this reconcile writes
            # no verdict of its own for it.
            continue
    return ReconcileReport(
        interrupted=interrupted, retry_marked=retry_marked, uncertain=uncertain, live=live
    )


def ledger_evidence(path: Path | str) -> EvidenceFn:
    """Evidence from the cost ledger: an assignment acted if a call
    was recorded under its own id.

    The persisted ledger (``cost_ledger.jsonl`` in the data
    directory) names the task each model call belonged to.  Paid
    model calls are the one outside action this step can check
    honestly; a message sent or a file written leaves no line there.
    Callers recording squad work must record it under the assignment
    id for this check to see it.  A missing file means no evidence,
    and a line that does not parse is skipped, the posture the cost
    store itself takes.  No evidence is not proof that nothing
    happened: records are written for finished tasks, so reconcile
    treats started work with no record as uncertain on its own,
    without asking this check to clear it.
    """
    ledger_path = Path(path)
    acted: set[str] | None = None

    def check(assignment: Assignment) -> bool:
        nonlocal acted
        if acted is None:
            acted = set()
            try:
                ledger = ledger_path.open("rb")
            except FileNotFoundError:
                return False
            with ledger:
                for line in ledger:
                    try:
                        row = json.loads(line)
                        acted.add(str(row["task_id"]))
                    except (ValueError, KeyError, TypeError):
                        continue
        return assignment.id in acted

    return check


__all__ = [
    "LEVELS",
    "MODES",
    "ORIGINS",
    "OWNER_LEASE_SECONDS",
    "RESULT_LIMIT",
    "STATUSES",
    "TERMINAL_STATUSES",
    "AlreadySettled",
    "Assignment",
    "AssignmentEvent",
    "AssignmentNotFound",
    "EnqueueRefused",
    "EvidenceFn",
    "GuardReason",
    "InvalidTransition",
    "ReconcileReport",
    "SquadStore",
    "compose_level",
    "ledger_evidence",
    "reconcile_on_startup",
]
