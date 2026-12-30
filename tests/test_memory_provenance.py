"""Memory provenance (phase 1): which model wrote a line, and how sure it was.

An old database without the new columns upgrades in place; a line's provenance
survives merges, drops and restores; and ``resolve_conflict`` picks a winner by
the documented rules instead of silently merging two lines that disagree.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from nanomuse.memory.store import MemoryItem, MemoryStore, resolve_conflict


def _item(**overrides: object) -> MemoryItem:
    base: dict[str, object] = {
        "id": "m_1",
        "content": "lives in Berlin",
        "category": "fact",
        "created_at": "2026-01-01T00:00:00+00:00",
        "source": "agent",
    }
    base.update(overrides)
    return MemoryItem(**base)  # type: ignore[arg-type]


def test_an_old_database_upgrades_in_place(tmp_path: Path) -> None:
    path = tmp_path / "mem.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE memories (id TEXT PRIMARY KEY, content TEXT NOT NULL, "
        "category TEXT NOT NULL DEFAULT 'general', created_at TEXT NOT NULL, "
        "source TEXT NOT NULL DEFAULT 'agent', updated_at TEXT NOT NULL DEFAULT '')"
    )
    conn.execute(
        "INSERT INTO memories VALUES ('m_old', 'lives in Berlin', 'fact', "
        "'2026-01-01T00:00:00+00:00', 'agent', '')"
    )
    conn.commit()
    conn.close()
    store = MemoryStore(path)
    item = store.get("m_old")
    assert item is not None
    assert item.content == "lives in Berlin"
    assert item.model == "" and item.confidence is None
    columns = {r[1] for r in store._conn.execute("PRAGMA table_info(memories)")}
    assert {"model", "confidence"} <= columns
    store.close()


def test_provenance_round_trips(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.db")
    item = store.add("lives in Berlin", model="qwen3.6-27b", confidence=0.8)
    assert item.model == "qwen3.6-27b" and item.confidence == 0.8
    again = store.get(item.id)
    assert again is not None and again.model == "qwen3.6-27b" and again.confidence == 0.8
    store.close()
    reopened = MemoryStore(tmp_path / "mem.db")
    found = reopened.get(item.id)
    assert found is not None and found.model == "qwen3.6-27b" and found.confidence == 0.8
    reopened.close()


def test_confidence_out_of_range_is_refused(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.db")
    with pytest.raises(ValueError, match="between 0.0 and 1.0"):
        store.add("lives in Berlin", confidence=1.5)
    item = store.add("lives in Berlin")
    with pytest.raises(ValueError, match="between 0.0 and 1.0"):
        store.update(item.id, "lives in Berlin", confidence=-0.1)
    store.close()


def test_update_keeps_provenance_unless_told_otherwise(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.db")
    item = store.add("lives in Berlin", model="qwen3.6-27b", confidence=0.8)
    updated = store.update(item.id, "lives in Munich")
    assert updated is not None
    assert updated.model == "qwen3.6-27b" and updated.confidence == 0.8
    rewritten = store.update(item.id, "lives in Hamburg", model="gpt-6", confidence=0.9)
    assert rewritten is not None
    assert rewritten.model == "gpt-6" and rewritten.confidence == 0.9
    store.close()


def test_a_rewrite_without_confidence_does_not_inherit_the_old_score(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.db")
    old = store.add("lives in Berlin", model="qwen3.6-27b", confidence=0.9)
    change = store.replace([old.id], "lives in Hamburg", action="rewrite", model="gpt-6")
    assert change is not None and change.after is not None
    # a rewrite is a new statement by its own writer: no confidence was given,
    # so the new line's confidence is unknown, not the replaced line's 0.9
    assert change.after.model == "gpt-6" and change.after.confidence is None
    again = store.replace([change.after.id], "lives in Munich", action="rewrite")
    assert again is not None and again.after is not None
    # and no writer was named either: the old writer's name is not inherited
    assert again.after.model == "" and again.after.confidence is None
    store.close()


def test_unknown_confidence_neither_wins_nor_loses() -> None:
    known = _item(confidence=0.4)
    unknown = _item(id="m_2", confidence=None)
    winner, reason = resolve_conflict(known, unknown)
    assert reason == "keep-both" and winner is known
    winner, reason = resolve_conflict(unknown, known)
    assert reason == "keep-both" and winner is unknown


def test_a_merge_inherits_provenance(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.db")
    first = store.add("likes window seats", model="qwen3.6-27b", confidence=0.7)
    second = store.add("prefers a window seat on flights", model="gpt-6", confidence=0.6)
    change = store.replace(
        [first.id, second.id], "likes window seats, especially on flights", reason="merge"
    )
    assert change is not None and change.after is not None
    assert change.after.model == "qwen3.6-27b" and change.after.confidence == 0.7
    store.close()


def test_mixed_merge_keeps_the_handwritten_source_and_its_protection(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.db")
    agent = store.add("likes window seats", model="trial-model", confidence=0.5)
    manual = store.add("prefers a window seat on flights", source="user")
    change = store.replace([agent.id, manual.id], "likes window seats on flights")
    assert change is not None and change.after is not None
    merged = change.after
    assert (merged.source, merged.model, merged.confidence) == ("user", "", None)
    assert resolve_conflict(agent, merged) == (merged, "user-overrides")
    store.restore(change.id)
    assert store.get(agent.id) == agent and store.get(manual.id) == manual


def test_undo_prefers_manual_source_when_the_old_text_has_been_added_again(
    tmp_path: Path,
) -> None:
    from nanomuse.memory.store import content_hash

    store = MemoryStore(tmp_path / "mem.db")
    old = store.add("likes window seats", category="preference", source="user")
    change = store.replace([old.id], "likes aisle seats", action="rewrite", model="trial-model")
    assert change is not None
    duplicate = store.add(old.content, model="later-model", confidence=0.9)
    store.put_vectors("embed", {duplicate.id: (content_hash(duplicate.content), [0.1])})
    store.restore(change.id)
    assert store.all() == [old]
    assert store.vectors("embed") == {}
    (logged,) = store.history()
    assert logged.restored and logged.before == [old] and logged.after == change.after


def test_undo_never_replaces_a_manual_copy_with_an_old_agent_line(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.db")
    old = store.add("likes window seats", model="trial-model")
    change = store.replace([old.id], "likes aisle seats", action="rewrite")
    assert change is not None
    manual = store.add(old.content, source="user")
    store.restore(change.id)
    assert store.all() == [manual]


def test_a_restore_keeps_provenance(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.db")
    item = store.add("lives in Berlin", model="qwen3.6-27b", confidence=0.8)
    change = store.drop(item.id, reason="stale")
    assert change is not None and store.get(item.id) is None
    restored = store.restore(change.id)
    assert restored is not None
    back = store.get(item.id)
    assert back is not None
    assert back.model == "qwen3.6-27b" and back.confidence == 0.8
    again = store.restore(change.id)
    assert again is not None and again.restored
    assert store.count() == 1
    store.close()


def test_a_forget_can_be_undone_with_provenance(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.db")
    item = store.add("lives in Berlin", model="qwen3.6-27b", confidence=0.8)
    assert store.forget(item.id)
    change = store.history()[0]
    store.restore(change.id)
    back = store.get(item.id)
    assert back is not None and back.model == "qwen3.6-27b" and back.confidence == 0.8
    store.close()


@pytest.mark.parametrize("has_source", [False, True])
def test_an_old_log_entry_without_provenance_restores(tmp_path: Path, has_source: bool) -> None:
    store = MemoryStore(tmp_path / "mem.db")
    before = {
        "id": "m_old",
        "content": "lives in Berlin",
        "category": "fact",
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "",
    }
    if has_source:
        before["source"] = "user"
    store._conn.execute(
        "INSERT INTO memory_log (id, at, action, before, after, reason, restored) "
        "VALUES ('c_1', '2026-01-02T00:00:00+00:00', 'drop', ?, NULL, '', 0)",
        (json.dumps([before]),),
    )
    store._conn.commit()
    restored = store.restore("c_1")
    assert restored is not None
    back = store.get("m_old")
    assert back is not None and back.model == "" and back.confidence is None
    assert back.source == ("user" if has_source else "agent")
    store.close()


def test_confirmed_rewrite_keeps_its_priority_across_undo() -> None:
    store = MemoryStore(":memory:")
    original = store.add("Prefers window seats", model="first-model")
    first = store.replace(
        [original.id], "Prefers aisle seats", action="rewrite", model="second-model", confidence=0.8
    )
    assert first is not None and first.after is not None
    confirmed = store.add(first.after.content, source="user")
    assert store.history() == [first]
    assert confirmed.id == first.after.id and confirmed.updated_at == first.after.updated_at
    assert (confirmed.source, confirmed.model, confirmed.confidence) == ("user", "", None)

    later = store.replace([confirmed.id], "No seat preference", action="rewrite", model="third")
    assert later is not None and later.before == [confirmed]
    store.restore(later.id)
    assert store.all() == [confirmed]
    # Undoing the earlier rewrite must not delete the user's later confirmation.
    store.restore(first.id)
    assert store.get(original.id) == original and store.get(confirmed.id) == confirmed
    assert store.history()[-1].after == first.after


def test_confirmation_and_undo_do_not_claim_or_remove_matching_approval_notes() -> None:
    store = MemoryStore(":memory:")
    text = "Ask before sharing a report"
    store.remember_approval_feedback("scope-one", text)
    first = store.approval_feedback("scope-one")
    assert first is not None
    agent = store.add(text, model="trial-model", confidence=0.7)
    assert agent.id != first.id
    manual = store.add(text, source="user")
    assert manual.id == agent.id and manual.source == "user"
    assert store.approval_feedback("scope-one") == first
    assert store.forget_matching(text) == 1
    assert store.approval_feedback("scope-one") == first
    store.restore(store.history()[0].id)
    assert store.all() == [manual]

    assert store.forget(first.id)
    store.remember_approval_feedback("scope-two", text)
    store.restore(store.history()[0].id)
    assert store.approval_feedback("scope-one") == first
    assert store.approval_feedback("scope-two") is not None
    assert store.all() == [manual]


def test_a_line_the_person_wrote_wins() -> None:
    agent = _item(source="agent", updated_at="2026-06-01T00:00:00+00:00", confidence=0.95)
    person = _item(id="m_2", source="user", updated_at="2026-01-01T00:00:00+00:00")
    winner, reason = resolve_conflict(agent, person)
    assert winner is person and reason == "user-overrides"


def test_an_explicit_correction_wins() -> None:
    old = _item(content="lives in Berlin", updated_at="2026-06-01T00:00:00+00:00")
    new = _item(
        id="m_2",
        content="no longer lives in Berlin",
        updated_at="2026-01-01T00:00:00+00:00",
    )
    winner, reason = resolve_conflict(old, new)
    assert winner is new and reason == "negation"


def test_a_newer_fact_wins_over_an_older_one() -> None:
    old = _item(updated_at="2026-01-01T00:00:00+00:00", confidence=0.9)
    new = _item(id="m_2", updated_at="2026-06-01T00:00:00+00:00", confidence=0.5)
    winner, reason = resolve_conflict(old, new)
    assert winner is new and reason == "newer"


def test_a_higher_confidence_wins_when_nothing_else_separates_them() -> None:
    low = _item(confidence=0.4)
    high = _item(id="m_2", confidence=0.9)
    winner, reason = resolve_conflict(low, high)
    assert winner is high and reason == "higher-confidence"


def test_nothing_separating_them_keeps_both() -> None:
    first = _item(confidence=0.7)
    second = _item(id="m_2", confidence=0.7)
    winner, reason = resolve_conflict(first, second)
    assert winner is first and reason == "keep-both"


# ------------------------------------- approval feedback and stale embeddings


def test_approval_feedback_stays_out_of_recall(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "mem.db")
    store.add("the user lives in Berlin", model="gpt-6", confidence=0.9)
    store.remember_approval_feedback("scope-1", "sender:example.com: not to that host")
    # The feedback note is readable through its own door only.
    assert store.approval_feedback("scope-1") is not None
    assert [m.content for m in store.all()] == ["the user lives in Berlin"]
    assert store.search("example.com host") == []
    assert all(m.category != "approval_feedback" for m in store.relevant("example.com"))
    assert store.count(include_approval_feedback=False) == 1


def test_rewrite_and_restore_discard_stale_embeddings(tmp_path: Path) -> None:
    from nanomuse.memory.store import content_hash

    store = MemoryStore(tmp_path / "mem.db")
    old = store.add("lives in Berlin", model="gpt-6", confidence=0.9)
    store.put_vectors("embed-1", {old.id: (content_hash(old.content), [0.1, 0.2])})
    assert store.indexed_count("embed-1") == 1

    change = store.replace(
        [old.id], "lives in Hamburg", action="rewrite", model="gpt-7", confidence=0.8
    )
    assert change is not None and change.after is not None
    # The rewritten line carries its own writer, and the old text's vector
    # does not follow it (nor linger under the removed id).
    assert change.after.model == "gpt-7" and change.after.confidence == 0.8
    assert store.vectors("embed-1") == {}

    store.put_vectors(
        "embed-1", {change.after.id: (content_hash(change.after.content), [0.3, 0.4])}
    )
    assert store.indexed_count("embed-1") == 1
    restored = store.restore(change.id)
    assert restored is not None
    back = store.get(old.id)
    assert back is not None
    assert back.model == "gpt-6" and back.confidence == 0.9, "restore keeps provenance"
    assert store.vectors("embed-1") == {}, "the rewritten line's vector is discarded too"


def test_an_edit_discards_the_old_texts_embedding(tmp_path: Path) -> None:
    from nanomuse.memory.store import content_hash

    store = MemoryStore(tmp_path / "mem.db")
    item = store.add("likes tea", model="gpt-6", confidence=0.7)
    store.put_vectors("embed-1", {item.id: (content_hash(item.content), [0.1])})
    store.update(item.id, "likes coffee")
    assert store.vectors("embed-1") == {}
    # A label-only edit keeps the vector: the text it embeds is unchanged.
    edited = store.get(item.id)
    assert edited is not None
    store.put_vectors("embed-1", {item.id: (content_hash(edited.content), [0.2])})
    store.update(item.id, edited.content, category="preference")
    assert store.indexed_count("embed-1") == 1
