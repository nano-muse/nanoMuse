"""The squad task ledger: assignments on disk, the enqueue guards,
the lifecycle, and the startup reconcile.

The red lines pinned here: a terminal state is written once and can
never be overwritten; work never flows back to an ancestor; an open
brief is never handed out twice under the same parent; and a restart
never re-runs an assignment that already acted on the outside world.
"""

from __future__ import annotations

import gc
import json
import sqlite3
import threading
from pathlib import Path

import pytest

from nanomuse.config import Settings
from nanomuse.llm import MockLLM
from nanomuse.server.service import MuseService
from nanomuse.team.squad import Squad
from nanomuse.team.store import (
    RESULT_LIMIT,
    AlreadySettled,
    Assignment,
    AssignmentNotFound,
    EnqueueRefused,
    GuardReason,
    InvalidTransition,
    SquadStore,
    ledger_evidence,
    reconcile_on_startup,
)


def make_store(tmp_path: Path, **kwargs: object) -> SquadStore:
    return SquadStore(tmp_path / "squad.db", **kwargs)  # type: ignore[arg-type]


def make_root(store: SquadStore, brief: str = "root task") -> Assignment:
    return store.create_root(origin="user", brief=brief)


# ---------------------------------------------------------------------- basics


def test_a_root_and_a_child_round_trip_with_their_fields(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    root = store.create_root(
        origin="telegram", mode="work", role="steward", brief="plan the week", level="moderate"
    )
    child = store.enqueue(
        parent_id=root.id, origin="user", mode="consult", role="research", brief="find flights"
    )
    assert root.parent_id is None and root.depth == 0 and root.status == "queued"
    assert root.level == "moderate"
    assert child.parent_id == root.id and child.depth == 1
    assert child.origin == "user" and child.mode == "consult" and child.role == "research"
    # a child that names no level of its own inherits its parent's
    assert child.level == "moderate" and child.outcome == "" and child.result == ""
    assert child.created_at and child.settled_at == ""
    assert store.get(child.id) == child
    assert store.children(root.id) == [child]
    assert {a.id for a in store.open_assignments()} == {root.id, child.id}
    kinds = [e.kind for e in store.events(child.id)]
    assert kinds == ["enqueued"]


def test_the_ledger_survives_closing_and_reopening(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    root = make_root(store)
    child = store.enqueue(parent_id=root.id, origin="user", brief="check the numbers")
    store.settle(child.id, "completed", outcome="done", result="all match")
    store.close()

    reopened = make_store(tmp_path)
    kept = reopened.get(child.id)
    assert kept is not None
    assert kept.status == "completed" and kept.outcome == "done" and kept.result == "all match"
    assert kept.settled_at != ""
    assert reopened.open_assignments() == [reopened.get(root.id)]  # type: ignore[list-item]


def test_bad_origin_mode_or_brief_is_a_plain_value_error(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    root = make_root(store)
    with pytest.raises(ValueError):
        store.create_root(origin="mars", brief="x")
    with pytest.raises(ValueError):
        store.enqueue(parent_id=root.id, origin="user", mode="sideways", brief="x")
    with pytest.raises(ValueError):
        store.enqueue(parent_id=root.id, origin="user", brief="   ")


# ---------------------------------------------------------------------- lifecycle


def test_the_lifecycle_walks_its_legal_moves(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    root = make_root(store)
    assert store.transition(root.id, "running").status == "running"
    assert store.transition(root.id, "waiting").status == "waiting"
    assert store.transition(root.id, "needs_input").status == "needs_input"
    assert store.transition(root.id, "running").status == "running"
    done = store.settle(root.id, "completed", outcome="shipped", result="v1 is out")
    assert done.status == "completed" and done.settled_at != ""
    kinds = [e.kind for e in store.events(root.id)]
    assert kinds == ["enqueued", "status", "status", "status", "status", "settled"]


def test_illegal_moves_and_terminal_shortcuts_are_refused(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    root = make_root(store)
    with pytest.raises(InvalidTransition):
        store.transition(root.id, "waiting")  # queued may not wait
    with pytest.raises(InvalidTransition):
        store.transition(root.id, "completed")  # terminal goes through settle
    with pytest.raises(ValueError):
        store.transition(root.id, "exploded")
    with pytest.raises(ValueError):
        store.settle(root.id, "running")  # settle needs a terminal state
    with pytest.raises(AssignmentNotFound):
        store.transition("a_missing", "running")


def test_a_terminal_state_is_written_exactly_once(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    root = make_root(store)
    store.settle(root.id, "failed", outcome="gave up", result="no route")
    with pytest.raises(AlreadySettled):
        store.settle(root.id, "failed", outcome="gave up")
    with pytest.raises(AlreadySettled):
        store.settle(root.id, "completed", outcome="actually fine")
    kept = store.get(root.id)
    assert kept is not None
    assert kept.status == "failed" and kept.outcome == "gave up" and kept.result == "no route"
    with pytest.raises(InvalidTransition):
        store.transition(root.id, "running")


def test_a_result_is_capped_and_the_cut_is_marked(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    root = make_root(store)
    settled = store.settle(root.id, "completed", result="x" * (RESULT_LIMIT + 500))
    assert len(settled.result) == RESULT_LIMIT
    assert settled.result.endswith("[truncated]")


# ---------------------------------------------------------------------- guards


def test_enqueue_under_a_missing_parent_is_refused_by_name(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    with pytest.raises(EnqueueRefused) as caught:
        store.enqueue(parent_id="a_missing", origin="user", brief="orphan work")
    assert caught.value.reason is GuardReason.PARENT_NOT_FOUND


def test_enqueue_under_a_settled_parent_is_refused_by_name(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    root = make_root(store)
    store.settle(root.id, "cancelled")
    with pytest.raises(EnqueueRefused) as caught:
        store.enqueue(parent_id=root.id, origin="user", brief="too late")
    assert caught.value.reason is GuardReason.PARENT_SETTLED


def test_work_never_flows_back_to_an_ancestor(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    root = store.create_root(origin="user", brief="root", assignment_id="a_root")
    child = store.enqueue(parent_id=root.id, origin="user", brief="child", assignment_id="a_kid")
    with pytest.raises(EnqueueRefused) as caught:
        store.enqueue(parent_id=child.id, origin="user", brief="loop back", assignment_id="a_root")
    assert caught.value.reason is GuardReason.ANCESTOR_CYCLE
    with pytest.raises(EnqueueRefused) as caught:
        store.enqueue(parent_id=root.id, origin="user", brief="self parent", assignment_id="a_root")
    assert caught.value.reason is GuardReason.ANCESTOR_CYCLE


def test_an_open_brief_is_never_handed_out_twice_under_one_parent(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    root = make_root(store)
    other = store.create_root(origin="user", brief="another root")
    first = store.enqueue(parent_id=root.id, origin="user", brief="search the web")
    with pytest.raises(EnqueueRefused) as caught:
        store.enqueue(parent_id=root.id, origin="user", brief="search the web")
    assert caught.value.reason is GuardReason.DUPLICATE_BRIEF
    # the same brief under a different parent is a different hand-out
    store.enqueue(parent_id=other.id, origin="user", brief="search the web")
    # and once the first settles, the brief is free again
    store.settle(first.id, "completed")
    store.enqueue(parent_id=root.id, origin="user", brief="search the web")


def test_depth_is_capped_at_two_by_default(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    root = make_root(store)
    child = store.enqueue(parent_id=root.id, origin="user", brief="level one")
    grandchild = store.enqueue(parent_id=child.id, origin="user", brief="level two")
    assert grandchild.depth == 2
    with pytest.raises(EnqueueRefused) as caught:
        store.enqueue(parent_id=grandchild.id, origin="user", brief="level three")
    assert caught.value.reason is GuardReason.MAX_DEPTH


def test_a_root_tree_size_cap_counts_assignments_and_refuses_past_it(tmp_path: Path) -> None:
    store = make_store(tmp_path, max_per_root=3)
    root = make_root(store)
    store.enqueue(parent_id=root.id, origin="user", brief="one")
    store.enqueue(parent_id=root.id, origin="user", brief="two")
    assert store.tree_size(root.id) == 3
    assert store.descendant_count(root.id) == 2
    with pytest.raises(EnqueueRefused) as caught:
        store.enqueue(parent_id=root.id, origin="user", brief="three")
    assert caught.value.reason is GuardReason.ROOT_BUDGET
    # a second root has its own budget
    other = store.create_root(origin="user", brief="another root")
    store.enqueue(parent_id=other.id, origin="user", brief="one")


# ---------------------------------------------------------------------- reconcile


def test_reconcile_spares_an_unacted_assignment_exactly_once(tmp_path: Path) -> None:
    # A restart is a new store over the same ledger with the old
    # owner gone; reconciling through the store that still owns the
    # work would be reconciling live work, which never happens.
    store = make_store(tmp_path)
    root = make_root(store)
    store.close()

    restarted = make_store(tmp_path)
    first = reconcile_on_startup(restarted)
    assert first.retry_marked == [root.id] and first.interrupted == []
    kept = restarted.get(root.id)
    assert kept is not None and kept.status == "queued"  # still open, only marked
    assert restarted.retry_marks(root.id) == 1
    restarted.close()

    restarted_again = make_store(tmp_path)
    second = reconcile_on_startup(restarted_again)
    assert second.interrupted == [root.id] and second.retry_marked == []
    kept = restarted_again.get(root.id)
    assert kept is not None
    assert kept.status == "failed" and kept.outcome == "interrupted" and kept.settled_at != ""
    restarted_again.close()


def test_reconcile_interrupts_at_once_what_already_acted(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    acted = make_root(store, brief="already sent something")
    quiet = store.create_root(origin="user", brief="never started")
    store.close()

    store = make_store(tmp_path)
    report = reconcile_on_startup(store, evidence=lambda a: a.id == acted.id)
    assert report.interrupted == [acted.id]
    assert report.retry_marked == [quiet.id]
    kept = store.get(acted.id)
    assert kept is not None and kept.status == "failed" and kept.outcome == "interrupted"
    kinds = [e.kind for e in store.events(acted.id)]
    assert kinds == ["enqueued", "settled", "reconcile"]


def test_reconcile_leaves_settled_assignments_alone(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    root = make_root(store)
    store.settle(root.id, "completed", outcome="done")
    report = reconcile_on_startup(store, evidence=lambda a: True)
    assert report.interrupted == [] and report.retry_marked == []
    kept = store.get(root.id)
    assert kept is not None and kept.status == "completed"


def test_ledger_evidence_reads_the_cost_ledger_by_assignment_id(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    acted = make_root(store, brief="spent money")
    quiet = store.create_root(origin="user", brief="no calls")
    ledger = tmp_path / "cost_ledger.jsonl"
    rows = [
        {
            "task_id": acted.id,
            "device_id": "d",
            "model": "m",
            "input_tokens": 3,
            "output_tokens": 4,
            "cost_usd": 0.001,
            "month": "2026-11",
        },
        {
            "task_id": "someone-else",
            "device_id": "d",
            "model": "m",
            "input_tokens": 1,
            "output_tokens": 1,
            "cost_usd": 0.001,
            "month": "2026-11",
        },
    ]
    ledger.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\nnot json at all\n", encoding="utf-8"
    )
    evidence = ledger_evidence(ledger)
    assert evidence(acted) is True
    assert evidence(quiet) is False
    missing = ledger_evidence(tmp_path / "no_such_file.jsonl")
    assert missing(acted) is False


def test_two_connections_cannot_both_settle_one_assignment(tmp_path: Path) -> None:
    setup = make_store(tmp_path)
    root = make_root(setup, brief="settle me once")
    setup.close()

    barrier = threading.Barrier(2)

    class SyncedStore(SquadStore):
        """A store whose first read in a settle rendezvous with the other
        connection, so both connections have seen the assignment as open
        before either one writes: the interleaving the race needs."""

        def __init__(self, path: Path) -> None:
            super().__init__(path)
            self._synced = False

        def get(self, assignment_id: str):  # type: ignore[override]
            found = super().get(assignment_id)
            if not self._synced:
                self._synced = True
                barrier.wait(timeout=10)
            return found

    attempts: dict[str, tuple[str, str]] = {}

    def attempt(label: str, status: str, outcome: str) -> None:
        store = SyncedStore(tmp_path / "squad.db")
        try:
            settled = store.settle(root.id, status, outcome=outcome)
            attempts[label] = ("settled", settled.status)
        except AlreadySettled:
            attempts[label] = ("refused", "")
        finally:
            store.close()

    threads = [
        threading.Thread(target=attempt, args=("first", "completed", "won by first")),
        threading.Thread(target=attempt, args=("second", "failed", "won by second")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads)

    settled = [label for label, (kind, _) in attempts.items() if kind == "settled"]
    refused = [label for label, (kind, _) in attempts.items() if kind == "refused"]
    assert len(settled) == 1 and len(refused) == 1

    check = make_store(tmp_path)
    kept = check.get(root.id)
    assert kept is not None and kept.terminal
    assert attempts[settled[0]][1] == kept.status
    settled_events = [e for e in check.events(root.id) if e.kind == "settled"]
    assert len(settled_events) == 1
    assert settled_events[0].detail.startswith(f"{kept.status}:")
    check.close()


def test_reconcile_never_retries_work_that_started_without_a_finished_cost_record(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    root = make_root(store, brief="already ran, cost record never finished")
    store.transition(root.id, "running")
    store.close()

    # The server restarted; the assignment's owner is gone.  No
    # finished cost record exists for it: the evidence check, which
    # reads finished cost records only, can only say it found none.
    store = make_store(tmp_path)
    report = reconcile_on_startup(store, evidence=lambda a: False)
    assert report.retry_marked == []
    assert report.uncertain == [root.id]
    assert report.interrupted == []
    kept = store.get(root.id)
    assert kept is not None
    assert kept.status == "failed" and kept.outcome == "uncertain"
    assert kept.terminal and kept.settled_at != ""
    assert store.retry_marks(root.id) == 0
    settled_events = [e for e in store.events(root.id) if e.kind == "settled"]
    assert len(settled_events) == 1

    # A later startup leaves the uncertain assignment alone: it is
    # terminal, never offered for execution again.
    second = reconcile_on_startup(store, evidence=lambda a: False)
    assert second.interrupted == [] and second.retry_marked == [] and second.uncertain == []
    kept = store.get(root.id)
    assert kept is not None and kept.status == "failed" and kept.outcome == "uncertain"


def test_a_second_live_server_does_not_reconcile_the_first_servers_work(
    tmp_path: Path,
) -> None:
    # Two servers share one ledger.  The first is alive and working;
    # the second starting up must leave that work alone, and the
    # first server's eventual result must land in the ledger.
    first = make_store(tmp_path)
    root = make_root(first, brief="live work on the first server")
    first.transition(root.id, "running")
    child = first.enqueue(parent_id=root.id, origin="user", brief="queued behind it")

    second = SquadStore(tmp_path / "squad.db")
    report = reconcile_on_startup(second, evidence=lambda a: False)
    assert report.interrupted == []
    assert report.uncertain == []
    assert report.retry_marked == []
    assert report.live == [root.id, child.id]
    kept = second.get(root.id)
    assert kept is not None and kept.status == "running" and not kept.terminal
    kept_child = second.get(child.id)
    assert kept_child is not None and kept_child.status == "queued"
    assert second.retry_marks(child.id) == 0

    settled = first.settle(root.id, "completed", outcome="done", result="the real result")
    assert settled.status == "completed" and settled.result == "the real result"
    kept = second.get(root.id)
    assert kept is not None
    assert kept.status == "completed" and kept.outcome == "done"
    assert kept.result == "the real result"
    first.close()
    second.close()


def test_a_discarded_store_does_not_keep_renewing_its_lease(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    thread = store._heartbeat_thread
    assert thread is not None and thread.is_alive()
    del store
    gc.collect()
    thread.join(timeout=2)
    assert not thread.is_alive()


def test_reconcile_recovers_work_whose_owner_is_gone(tmp_path: Path) -> None:
    # The owner stopping (here a clean close; a crash looks the same
    # once its heartbeat goes stale) leaves the work abandoned, and
    # the next startup reconciles it exactly as before: started work
    # with no finished cost record is uncertain, never retried.
    first = make_store(tmp_path)
    root = make_root(first, brief="started, then its server stopped")
    first.transition(root.id, "running")
    first.close()

    second = SquadStore(tmp_path / "squad.db")
    report = reconcile_on_startup(second, evidence=lambda a: False)
    assert report.uncertain == [root.id]
    assert report.interrupted == [] and report.retry_marked == []
    kept = second.get(root.id)
    assert kept is not None and kept.status == "failed" and kept.outcome == "uncertain"
    second.close()


def test_reconcile_recovers_work_whose_owner_stopped_heartbeating(
    tmp_path: Path,
) -> None:
    # A crash leaves the owner row behind but stops its heartbeat;
    # once the silence passes the lease the work is abandoned and
    # the next startup reconciles it, uncertain as ever.
    first = make_store(tmp_path)
    root = make_root(first, brief="started, then its server crashed")
    first.transition(root.id, "running")
    first._stop_heartbeat()  # the crash: no clean close, no deregister
    with sqlite3.connect(tmp_path / "squad.db") as conn:
        conn.execute(
            "UPDATE owners SET heartbeat_at = heartbeat_at - 3600 WHERE owner_id = ?",
            (first.owner_id,),
        )

    second = SquadStore(tmp_path / "squad.db")
    report = reconcile_on_startup(second, evidence=lambda a: False)
    assert report.uncertain == [root.id]
    assert report.live == []
    kept = second.get(root.id)
    assert kept is not None and kept.status == "failed" and kept.outcome == "uncertain"
    second.close()


def test_a_ledger_written_before_owners_still_reconciles(tmp_path: Path) -> None:
    # The old schema: no owner_id column, no owners table.  Opening
    # it adds both in place, and its rows read as abandoned, exactly
    # as a restart treated them before owners existed.
    with sqlite3.connect(tmp_path / "squad.db") as conn:
        conn.executescript(
            """
            CREATE TABLE assignments (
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
                settled_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                assignment_id TEXT NOT NULL REFERENCES assignments(id),
                kind TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                at TEXT NOT NULL
            );
            INSERT INTO assignments (id, parent_id, depth, origin, mode, brief, created_at)
            VALUES ('a_legacy', NULL, 0, 'user', 'work', 'from before owners', '2026-01-01');
            """
        )

    store = make_store(tmp_path)
    report = reconcile_on_startup(store)
    assert report.retry_marked == ["a_legacy"]
    kept = store.get("a_legacy")
    assert kept is not None and kept.status == "queued" and kept.owner_id == store.owner_id
    store.close()


# ---------------------------------------------------------------------- squad wiring


def test_a_dispatch_lands_in_the_ledger_and_on_the_bus(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    squad = Squad.form(store=store)
    assert squad.dispatch("research", "search", {"q": "x"}) is True
    frames = squad.bus.drain("specialist:research")
    assert len(frames) == 1 and frames[0].action == "search"
    root_id = squad.root_assignment_id
    assert root_id is not None
    root = store.get(root_id)
    assert root is not None and root.role == "steward" and root.origin == "user"
    children = store.children(root_id)
    assert len(children) == 1
    child = children[0]
    assert child.role == "research" and child.brief == "search"
    # the default hand-out is consult since the execution step: a body
    # that names no mode asks and does not act
    assert child.mode == "consult" and child.status == "queued" and child.depth == 1


def test_a_dispatch_mode_comes_from_the_body_when_it_is_a_real_mode(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    squad = Squad.form(store=store)
    assert squad.dispatch("verify", "check", {"mode": "consult"}) is True
    assert squad.dispatch("verify", "report", {"mode": "sideways"}) is True
    children = store.children(squad.root_assignment_id or "")
    # a real mode in the body wins; anything else falls back to the
    # consult default, never to work
    assert {c.brief: c.mode for c in children} == {"check": "consult", "report": "consult"}


def test_a_duplicate_open_dispatch_is_refused_and_not_sent(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    squad = Squad.form(store=store)
    assert squad.dispatch("research", "search", {}) is True
    squad.bus.drain("specialist:research")
    assert squad.dispatch("research", "search", {}) is False
    assert squad.bus.drain("specialist:research") == []
    child = store.children(squad.root_assignment_id or "")[0]
    store.settle(child.id, "completed")
    assert squad.dispatch("research", "search", {}) is True


def test_a_squad_without_a_store_records_nothing(tmp_path: Path) -> None:
    squad = Squad.form()
    assert squad.dispatch("research", "search", {}) is True
    assert squad.root_assignment_id is None
    single = Squad.single(store=make_store(tmp_path))
    assert single.dispatch("research", "search", {}) is False
    assert single.root_assignment_id is None


# ---------------------------------------------------------------------- server wiring


async def test_the_server_reconciles_the_ledger_once_at_start(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    root = make_root(store)
    # The previous run is over: its owner is gone, so the work it
    # left queued is abandoned and this startup reconciles it.
    store.close()
    service = MuseService(Settings(data_dir=tmp_path), llm=MockLLM([]))
    assert service.squad_store is not None
    assert service.squad_store.retry_marks(root.id) == 0
    await service.start()
    try:
        assert service.squad_reconcile is not None
        assert service.squad_reconcile.retry_marked == [root.id]
        assert service.squad_store.retry_marks(root.id) == 1
        await service.start()
        assert service.squad_store.retry_marks(root.id) == 1
    finally:
        await service.stop()


async def test_a_second_live_server_leaves_the_first_servers_work_alone(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    root = make_root(store, brief="the first server is on it")
    store.close()

    first = MuseService(Settings(data_dir=tmp_path), llm=MockLLM([]))
    await first.start()
    try:
        assert first.squad_store is not None
        first.squad_store.transition(root.id, "running")

        second = MuseService(Settings(data_dir=tmp_path), llm=MockLLM([]))
        await second.start()
        try:
            assert second.squad_reconcile is not None
            assert second.squad_reconcile.live == [root.id]
            assert second.squad_reconcile.interrupted == []
            assert second.squad_reconcile.uncertain == []
            assert second.squad_reconcile.retry_marked == []
            kept = second.squad_store.get(root.id) if second.squad_store else None
            assert kept is not None and kept.status == "running"

            settled = first.squad_store.settle(
                root.id, "completed", outcome="done", result="the real result"
            )
            assert settled.result == "the real result"
            kept = second.squad_store.get(root.id) if second.squad_store else None
            assert kept is not None
            assert kept.status == "completed" and kept.result == "the real result"
        finally:
            await second.stop()
    finally:
        await first.stop()


def test_no_ledger_on_disk_wires_and_reconciles_nothing(tmp_path: Path) -> None:
    service = MuseService(Settings(data_dir=tmp_path), llm=MockLLM([]))
    assert service.squad_store is None
    assert service.squad_reconcile is None
    assert not (tmp_path / "squad.db").exists()


def test_squad_settings_default_to_a_depth_of_two_and_no_root_cap(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    assert settings.squad.max_depth == 2
    assert settings.squad.max_per_root == 0
    assert settings.squad_db == tmp_path / "squad.db"


# ------------------------------------------------------- concurrent enqueue


def _race_enqueue(stores: list[SquadStore], parent_id: str, briefs: list[str]) -> list[object]:
    """Enqueue from every store at once; collect assignments and refusals."""
    barrier = threading.Barrier(len(stores))
    outcomes: list[object] = []

    def attempt(store: SquadStore, brief: str) -> None:
        barrier.wait(timeout=10)
        try:
            outcomes.append(store.enqueue(parent_id=parent_id, origin="user", brief=brief))
        except EnqueueRefused as refused:
            outcomes.append(refused)

    threads = [
        threading.Thread(target=attempt, args=(store, brief))
        for store, brief in zip(stores, briefs, strict=True)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads)
    return outcomes


def test_two_connections_cannot_enqueue_the_same_brief_twice(tmp_path: Path) -> None:
    first = make_store(tmp_path)
    second = SquadStore(tmp_path / "squad.db")
    root = make_root(first)

    outcomes = _race_enqueue([first, second], root.id, ["same brief", "same brief"])

    landed = [o for o in outcomes if isinstance(o, Assignment)]
    refused = [o for o in outcomes if isinstance(o, EnqueueRefused)]
    assert len(landed) == 1
    assert len(refused) == 1
    assert refused[0].reason is GuardReason.DUPLICATE_BRIEF
    assert first.tree_size(root.id) == 2  # the root and exactly one child


def test_two_connections_cannot_pass_the_per_root_limit_together(tmp_path: Path) -> None:
    first = make_store(tmp_path, max_per_root=2)
    second = SquadStore(tmp_path / "squad.db", max_per_root=2)
    root = make_root(first)

    outcomes = _race_enqueue([first, second], root.id, ["brief one", "brief two"])

    landed = [o for o in outcomes if isinstance(o, Assignment)]
    refused = [o for o in outcomes if isinstance(o, EnqueueRefused)]
    assert len(landed) == 1
    assert len(refused) == 1
    assert refused[0].reason is GuardReason.ROOT_BUDGET
    assert first.tree_size(root.id) == 2
