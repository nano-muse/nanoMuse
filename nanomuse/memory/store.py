"""Long-term memory: small facts about the user that persist across sessions.

Stored in SQLite. Retrieval is a lightweight keyword/bigram overlap score weighted
by how rare each word is in the store (words in any alphabetic script, Latin, Cyrillic,
Greek, Arabic and the rest, plus character bigrams for CJK, without external
embeddings); when an embedding endpoint is available (``embeddings.py``) a second
ranking by meaning is fused in. Memories can always be listed and *forgotten* by the
user. Every change is logged with the text it replaced, so it can be undone: the
tidy-up's merges, rewrites and drops (see ``consolidate.py``), and a forget from the
chat, the app or the command line alike. Each line also carries its provenance: which
model wrote it and how sure the writer was (``MemoryItem.model`` / ``confidence``),
so a conflict between two lines can be resolved by a stated rule
(:func:`resolve_conflict`) instead of a silent merge.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import uuid
from array import array
from dataclasses import asdict, dataclass, field
from dataclasses import replace as copy_item
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nanomuse.memory.embeddings import MemoryIndex

# A word is a run of letters or digits in any script (Cyrillic, Greek, Arabic, accented
# Latin, ...); CJK is left out of the class and handled by character below. The old
# ``[A-Za-z0-9_]+`` made every non-Latin line an empty set, and the tidy-up's guard then
# had nothing to compare and approved anything (#270).
_WORD_RE = re.compile(r"[^\W_\u3400-\u9fff]+")
_CJK_RE = re.compile(r"[\u3400-\u9fff]")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class MemoryItem:
    id: str
    content: str
    category: str
    created_at: str
    source: str = "agent"  # also the default for old change logs without a source
    updated_at: str = ""
    #: which model wrote this line (a plain model id, never a key or an address);
    #: empty for lines a person wrote and for lines written before provenance existed
    model: str = ""
    #: how sure the writer was that this is a durable fact about the user, 0.0 to 1.0;
    #: None means unknown (old lines, lines a person wrote by hand, which count as 1.0
    #: when a conflict is resolved)
    confidence: float | None = None

    def render(self) -> str:
        return f"[{self.id}] ({self.category}) {self.content}"


#: words that mark a line as an explicit correction of an older fact, in either language
_NEGATION_MARKERS: tuple[str, ...] = (
    "no longer",
    "not anymore",
    "never again",
    "moved from",
    "changed from",
    "no more",
    "不再",
    "不是",
    "已经搬",
    "改叫",
    "不再是",
    "以前是",
)


def _negates(content: str) -> bool:
    lowered = content.lower()
    return any(marker in lowered for marker in _NEGATION_MARKERS)


def _effective_time(item: MemoryItem) -> str:
    return item.updated_at or item.created_at


def resolve_conflict(a: MemoryItem, b: MemoryItem) -> tuple[MemoryItem, str]:
    """Which of two conflicting lines wins, and why. Pure function, no storage.

    Order: a line the person wrote beats one a model wrote; an explicit correction
    beats a plain statement; a newer fact beats an older inference; a higher
    confidence beats a lower one. When nothing separates them, both are kept and
    the caller must not merge them silently.
    """
    if (a.source == "user") != (b.source == "user"):
        return (a, "user-overrides") if a.source == "user" else (b, "user-overrides")
    if _negates(a.content) != _negates(b.content):
        return (a, "negation") if _negates(a.content) else (b, "negation")
    if _effective_time(a) != _effective_time(b):
        return (a, "newer") if _effective_time(a) > _effective_time(b) else (b, "newer")
    a_conf = 1.0 if a.source == "user" else a.confidence
    b_conf = 1.0 if b.source == "user" else b.confidence
    if a_conf is not None and b_conf is not None and a_conf != b_conf:
        return (a, "higher-confidence") if a_conf > b_conf else (b, "higher-confidence")
    return (a, "keep-both")


def _check_confidence(confidence: float | None) -> None:
    if confidence is not None and not 0.0 <= confidence <= 1.0:
        raise ValueError("memory confidence must be between 0.0 and 1.0")


@dataclass
class MemoryChange:
    """One entry of the tidy-up log: what was there before, what is there now."""

    id: str
    at: str
    action: str  # merge | rewrite | drop
    before: list[MemoryItem] = field(default_factory=list)
    after: MemoryItem | None = None
    reason: str = ""
    restored: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "at": self.at,
            "action": self.action,
            "before": [asdict(m) for m in self.before],
            "after": asdict(self.after) if self.after else None,
            "reason": self.reason,
            "restored": self.restored,
        }


def tokenize(text: str) -> set[str]:
    """Words for alphabetic scripts (case folded) + character bigrams for CJK."""
    tokens = {w.casefold() for w in _WORD_RE.findall(text) if len(w) > 1}
    cjk = "".join(_CJK_RE.findall(text))
    tokens.update(cjk[i : i + 2] for i in range(len(cjk) - 1))
    if len(cjk) == 1:
        tokens.add(cjk)
    return tokens


def similarity(a: str, b: str) -> float:
    """Jaccard overlap of the two texts' tokens: 1.0 is the same words, 0.0 none shared."""
    ta, tb = tokenize(a), tokenize(b)
    if not ta or not tb:
        return 1.0 if a.strip().lower() == b.strip().lower() else 0.0
    return len(ta & tb) / len(ta | tb)


def content_hash(text: str) -> str:
    return hashlib.sha1(text.strip().encode("utf-8")).hexdigest()[:16]


class MemoryStore:
    def __init__(self, path: Path | str):
        self.path = str(path)
        # recall by meaning, when an embedding endpoint is set up (see embeddings.py)
        self.index: MemoryIndex | None = None
        self._search_stamp: tuple[int, int] | None = None
        self._search_items: dict[str, MemoryItem] = {}
        self._search_tokens: dict[str, set[str]] = {}
        self._postings: dict[str, set[str]] = {}
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memories (
                id TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'general',
                created_at TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'agent'
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS memories_page ON memories(created_at DESC, id DESC)"
        )
        columns = {r["name"] for r in self._conn.execute("PRAGMA table_info(memories)")}
        if "source" not in columns:
            self._conn.execute(
                "ALTER TABLE memories ADD COLUMN source TEXT NOT NULL DEFAULT 'agent'"
            )
        if "updated_at" not in columns:
            self._conn.execute(
                "ALTER TABLE memories ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''"
            )
        if "model" not in columns:
            self._conn.execute("ALTER TABLE memories ADD COLUMN model TEXT NOT NULL DEFAULT ''")
        if "confidence" not in columns:
            self._conn.execute("ALTER TABLE memories ADD COLUMN confidence REAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_log (
                id TEXT PRIMARY KEY,
                at TEXT NOT NULL,
                action TEXT NOT NULL,
                before TEXT NOT NULL,
                after TEXT,
                reason TEXT NOT NULL DEFAULT '',
                restored INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS memory_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        # one vector per memory and embedding model; the hash says which text it is of
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS memory_vectors (
                memory_id TEXT NOT NULL,
                model TEXT NOT NULL,
                hash TEXT NOT NULL,
                vector BLOB NOT NULL,
                PRIMARY KEY (memory_id, model)
            )
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------------ CRUD
    def _duplicate(self, content: str, category: str, source: str) -> MemoryItem | None:
        # An approval note belongs to its scope, even if its text matches a fact
        # or a note about another permission.
        if category == "approval_feedback":
            return self.approval_feedback(source)
        row = self._conn.execute(
            "SELECT * FROM memories WHERE content = ? AND category <> 'approval_feedback' "
            "ORDER BY source = 'user' DESC LIMIT 1",
            (content,),
        ).fetchone()
        return self._row(row) if row else None

    def add(
        self,
        content: str,
        category: str = "general",
        source: str = "agent",
        model: str = "",
        confidence: float | None = None,
    ) -> MemoryItem:
        content = content.strip()
        if not content:
            raise ValueError("memory content is empty")
        _check_confidence(confidence)
        existing = self._duplicate(content, category, source)
        if source == "user":
            model, confidence = "", None
            if existing is not None and existing.source != "user":
                # Confirm only the exact wording. Keep the id, category, dates and
                # embedding; the previous model's estimate is not the user's.
                self._conn.execute(
                    "UPDATE memories SET source = 'user', model = '', confidence = NULL "
                    "WHERE id = ? AND content = ? AND category <> 'approval_feedback'",
                    (existing.id, content),
                )
                existing = self._duplicate(content, category, source)
                self._conn.commit()
        if existing is not None:
            return existing
        item = MemoryItem(
            id="m_" + uuid.uuid4().hex[:8],
            content=content,
            category=category or "general",
            created_at=_now(),
            source=source,
            model=model,
            confidence=confidence,
        )
        self._insert(item)
        self._conn.commit()
        return item

    def update(
        self,
        memory_id: str,
        content: str,
        category: str | None = None,
        model: str | None = None,
        confidence: float | None = None,
    ) -> MemoryItem | None:
        """Change what a memory says (the fact moved on); keeps its id and age.

        ``model`` and ``confidence`` are only rewritten when given: passing nothing
        keeps the provenance the line already had."""
        content = content.strip()
        if not content:
            raise ValueError("memory content is empty")
        _check_confidence(confidence)
        item = self.get(memory_id)
        if item is None:
            return None
        was_feedback = item.category == "approval_feedback"
        item.content = content
        item.category = category or item.category
        if model is not None:
            item.model = model
        if confidence is not None:
            item.confidence = confidence
        item.updated_at = _now()
        with self._conn:
            self._conn.execute(
                "UPDATE memories SET content = ?, category = ?, updated_at = ?, model = ?, "
                "confidence = ? WHERE id = ?",
                (
                    item.content,
                    item.category,
                    item.updated_at,
                    item.model,
                    item.confidence,
                    item.id,
                ),
            )
            # Keep vectors for a label-only edit, never for an approval note or old text.
            self._conn.execute(
                "DELETE FROM memory_vectors WHERE memory_id = ? AND (? OR hash <> ?)",
                (
                    item.id,
                    was_feedback or item.category == "approval_feedback",
                    content_hash(content),
                ),
            )
        return item

    def get(self, memory_id: str) -> MemoryItem | None:
        row = self._conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return self._row(row) if row else None

    def all(
        self, limit: int | None = 1000, *, include_approval_feedback: bool = False
    ) -> list[MemoryItem]:
        """A bounded listing. Approval notes are recalled by the gate, not the general index."""
        # Preserve insertion order for ties in the legacy list and keyword search.
        # Otherwise the page index can break ties by a randomly assigned ID.
        rows = self._conn.execute(
            "SELECT * FROM memories WHERE (? OR category <> 'approval_feedback') "
            "ORDER BY created_at DESC, rowid ASC LIMIT ?",
            (include_approval_feedback, -1 if limit is None else limit),
        ).fetchall()
        return [self._row(r) for r in rows]

    def page(
        self,
        limit: int = 100,
        *,
        before: tuple[str, str] | None = None,
        include_approval_feedback: bool = False,
    ) -> list[MemoryItem]:
        """A stable page ordered by (created_at DESC, id DESC).

        ``before`` is the (created_at, id) of the previous page's final row. The
        ID tie-breaker keeps rows added or removed between page requests
        from moving an already-seen id onto the next page.
        """
        if limit <= 0:
            return []
        where = "(? OR category <> 'approval_feedback')"
        args: list[Any] = [include_approval_feedback]
        if before is not None:
            where += " AND (created_at, id) < (?, ?)"
            args.extend(before)
        rows = self._conn.execute(
            f"SELECT * FROM memories WHERE {where} ORDER BY created_at DESC, id DESC LIMIT ?",
            (*args, limit),
        ).fetchall()
        return [self._row(row) for row in rows]

    def approval_feedback(self, scope: str) -> MemoryItem | None:
        row = self._conn.execute(
            "SELECT * FROM memories WHERE category='approval_feedback' AND source=? LIMIT 1",
            (scope,),
        ).fetchone()
        return self._row(row) if row else None

    def remember_approval_feedback(self, scope: str, content: str) -> None:
        existing = self.approval_feedback(scope)
        if existing is not None:
            self.update(existing.id, content)
            return
        self._insert(
            MemoryItem("m_" + uuid.uuid4().hex[:8], content, "approval_feedback", _now(), scope)
        )
        self._conn.commit()

    def _recent(self, limit: int = 1000) -> list[MemoryItem]:
        rows = self._conn.execute(
            "SELECT * FROM memories WHERE category <> 'approval_feedback' "
            "ORDER BY COALESCE(NULLIF(updated_at, ''), created_at) DESC, rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._row(r) for r in rows]

    def forget(self, memory_id: str) -> bool:
        """Forget one memory by id, logged like every other change.

        The deletion goes into the same log the tidy-up writes, so what was
        forgotten shows in the memory changes and ``restore`` brings it back.
        """
        item = self.get(memory_id)
        if item is None:
            return False
        self._conn.execute("DELETE FROM memories WHERE id = ?", (item.id,))
        self._forget_vectors([item.id])
        self._log("forget", [item], None, "")
        self._conn.commit()
        return True

    def matching(self, query: str) -> list[MemoryItem]:
        """Memories whose text contains ``query`` (literally, case-insensitive).

        What ``forget_matching`` would forget, listed first so a caller can show
        the lines before they go. An empty query matches nothing. Matching uses
        Unicode case folding: SQLite's LIKE folds ASCII only, so a query for
        ``МОСКВЕ`` missed a memory saying ``Москве``.
        """
        query = query.strip()
        if not query:
            return []
        needle = query.casefold()
        rows = self._conn.execute("SELECT * FROM memories WHERE category <> 'approval_feedback'")
        return [self._row(row) for row in rows if needle in row["content"].casefold()]

    def forget_matching(self, query: str) -> int:
        """Forget every memory whose text contains ``query`` (literally, case-insensitive).

        An empty query forgets nothing: ``clear`` is the explicit way to drop everything.
        The deletion is logged as one change, so ``restore`` brings the memories back.
        """
        items = self.matching(query)
        if not items:
            return 0
        self._conn.executemany("DELETE FROM memories WHERE id = ?", [(m.id,) for m in items])
        self._forget_vectors([m.id for m in items])
        self._log("forget", items, None, f"matched {query!r}")
        self._conn.commit()
        return len(items)

    def clear(self) -> int:
        cur = self._conn.execute("DELETE FROM memories")
        self._conn.execute("DELETE FROM memory_vectors")
        self._conn.commit()
        return cur.rowcount

    def count(self, *, include_approval_feedback: bool = True) -> int:
        sql = "SELECT COUNT(*) FROM memories"
        if not include_approval_feedback:
            sql += " WHERE category <> 'approval_feedback'"
        return int(self._conn.execute(sql).fetchone()[0])

    # ------------------------------------------------------------------ retrieval
    def search(self, query: str, limit: int = 10) -> list[MemoryItem]:
        """Memories that share words with ``query``, rarest shared words counting most.

        A word that is in half the memories ("likes", "the", "我") says little about
        which one is meant; a word in one memory says everything. Scores are the sum of
        ``log(N / df)`` over the shared tokens, plus a bonus when the whole query appears
        verbatim.
        """
        if limit <= 0:
            return []
        q_tokens = tokenize(query)
        self._prepare_search()
        items = self._search_items
        if not q_tokens:
            return [copy_item(item) for item in list(items.values())[:limit]]
        n = max(1, len(items))
        needle = query.strip().lower()
        scores: dict[str, float] = {}
        for tok in q_tokens:
            hits = self._postings.get(tok, set())
            for mid in hits:
                scores[mid] = scores.get(mid, 0.0) + math.log((n + 1) / len(hits))
        scored: list[tuple[float, MemoryItem]] = []
        for item in items.values():
            score = scores.get(item.id, 0.0)
            if needle and needle in item.content.lower():
                score += math.log(n + 1) + 1.0
            if score > 0:
                scored.append((score, item))
        scored.sort(key=lambda p: (-p[0], p[1].created_at))
        return [copy_item(item) for _, item in scored[:limit]]

    def change_stamp(self) -> tuple[int, int]:
        # total_changes covers this connection, data_version covers other connections.
        return self._conn.total_changes, self._conn.execute("PRAGMA data_version").fetchone()[0]

    def _prepare_search(self) -> None:
        stamp = self.change_stamp()
        if stamp == self._search_stamp:
            return
        items = self.all(limit=None)
        tokens = {item.id: tokenize(item.content) for item in items}
        postings: dict[str, set[str]] = {}
        for mid, toks in tokens.items():
            for token in toks:
                postings.setdefault(token, set()).add(mid)
        self._search_items = {item.id: item for item in items}
        self._search_tokens = tokens
        self._postings = postings
        self._search_stamp = stamp

    def relevant(self, context: str, limit: int = 20) -> list[MemoryItem]:
        """Memories to inject into the system prompt: matches first, then most recent."""
        if limit <= 0:
            return []
        items = self._recent(limit + 1)
        if len(items) <= limit:
            return items
        return self._fill(self.search(context, limit=limit), items, limit)

    @staticmethod
    def _fill(matched: list[MemoryItem], items: list[MemoryItem], limit: int) -> list[MemoryItem]:
        seen = {m.id for m in matched}
        for item in items:
            if len(matched) >= limit:
                break
            if item.id not in seen:
                matched.append(item)
                seen.add(item.id)
        if len(matched) >= limit and limit >= 2 and items and items[0].id not in seen:
            matched = [*matched[: limit - 1], items[0]]
        return matched

    async def search_async(self, query: str, limit: int = 10) -> list[MemoryItem]:
        """``search`` with the meaning-based ranking fused in when an index is set up."""
        if self.index is not None:
            return await self.index.search(query, limit=limit)
        return self.search(query, limit=limit)

    async def relevant_async(self, context: str, limit: int = 20) -> list[MemoryItem]:
        """``relevant`` with the meaning-based ranking fused in when an index is set up."""
        if limit <= 0:
            return []
        items = self._recent(limit + 1)
        if len(items) <= limit:
            return items
        if self.index is not None:
            matched = await self.index.search(context, limit=limit)
            # A recent memory may have been forgotten while the endpoint was responding.
            return self._fill(matched, self._recent(limit), limit)
        return self._fill(self.search(context, limit=limit), items, limit)

    def similar(
        self, content: str, threshold: float = 0.5, limit: int = 3
    ) -> list[tuple[float, MemoryItem]]:
        """Memories that say roughly the same thing as ``content``, most alike first.

        The same Jaccard overlap as ``similarity``, over the token sets the search index
        already holds, so a ``remember`` on a large store does not tokenize every row again.
        """
        if limit <= 0:
            return []
        self._prepare_search()
        mine = tokenize(content)
        plain = content.strip().lower()
        pairs: list[tuple[float, MemoryItem]] = []
        for mid, item in self._search_items.items():
            theirs = self._search_tokens.get(mid, set())
            if not mine or not theirs:
                score = 1.0 if plain == item.content.strip().lower() else 0.0
            else:
                score = len(mine & theirs) / len(mine | theirs)
            if score >= threshold:
                pairs.append((score, copy_item(item)))
        pairs.sort(key=lambda p: -p[0])
        return pairs[:limit]

    # ------------------------------------------------------------------ tidy-up log
    def replace(
        self,
        ids: list[str],
        content: str,
        category: str = "",
        action: str = "merge",
        reason: str = "",
        model: str | None = None,
        confidence: float | None = None,
    ) -> MemoryChange | None:
        """Put one memory in the place of ``ids`` and log the change.

        A rewrite by ``remember`` gets the agent's own provenance, even when it
        corrects a handwritten line or the model name is unknown. The old source
        stays in the log for undo. A tidy-up merge keeps the oldest age and the
        protection of any handwritten input. Otherwise it inherits the first
        input's provenance unless the caller supplies it.
        """
        before = [m for m in (self.get(i) for i in ids) if m is not None]
        content = content.strip()
        if not before or not content:
            return None
        if category == "approval_feedback" or any(
            m.category == "approval_feedback" for m in before
        ):
            return None
        _check_confidence(confidence)
        if len(before) == 1 and before[0].content == content:
            # Changing a category does not change who wrote the text.
            old = before[0]
            source, new_model, new_confidence = old.source, old.model, old.confidence
        elif action == "rewrite":
            source = "agent"
            new_model = model or ""
            new_confidence = confidence
        elif any(m.source == "user" for m in before):
            source = "user"
            new_model = ""
            new_confidence = None
        else:
            source = "agent"
            new_model = model if model is not None else before[0].model
            new_confidence = confidence if confidence is not None else before[0].confidence
        after = MemoryItem(
            id="m_" + uuid.uuid4().hex[:8],
            content=content,
            category=category or before[0].category,
            created_at=min(m.created_at for m in before),
            source=source,
            updated_at=_now(),
            model=new_model,
            confidence=new_confidence,
        )
        for m in before:
            self._conn.execute("DELETE FROM memories WHERE id = ?", (m.id,))
        self._forget_vectors([m.id for m in before])
        self._insert(after)
        change = self._log(action, before, after, reason)
        self._conn.commit()
        return change

    def drop(self, memory_id: str, reason: str = "") -> MemoryChange | None:
        """Apply a tidy-up drop. A person may have confirmed the line since planning."""
        item = self.get(memory_id)
        if item is None:
            return None
        with self._conn:
            removed = self._conn.execute(
                "DELETE FROM memories WHERE id = ? AND source <> 'user' "
                "AND category <> 'approval_feedback'",
                (item.id,),
            )
            if not removed.rowcount:
                return None
            self._forget_vectors([item.id])
            return self._log("drop", [item], None, reason)

    def history(self, limit: int = 50) -> list[MemoryChange]:
        rows = self._conn.execute(
            "SELECT * FROM memory_log ORDER BY at DESC, rowid DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self._change(r) for r in rows]

    def restore(self, change_id: str) -> MemoryChange | None:
        """Undo one logged change: the old memories come back, the new one goes."""
        row = self._conn.execute("SELECT * FROM memory_log WHERE id = ?", (change_id,)).fetchone()
        if row is None:
            return None
        change = self._change(row)
        if change.restored:
            return change
        if change.after is not None:
            # An exact manual confirmation keeps the same id but now belongs to
            # the user independently of the earlier rewrite or merge.
            removed = self._conn.execute(
                "DELETE FROM memories WHERE id = ? AND source = ?",
                (change.after.id, change.after.source),
            )
            if removed.rowcount:
                self._forget_vectors([change.after.id])
        for m in change.before:
            if self.get(m.id) is not None:
                continue
            duplicate = self._duplicate(m.content, m.category, m.source)
            if duplicate is not None:
                # A model may have saved the old wording again since the change.
                # Undo restores the handwritten original, never the reverse.
                if m.source != "user" or duplicate.source != "agent":
                    continue
                self._conn.execute("DELETE FROM memories WHERE id = ?", (duplicate.id,))
                self._forget_vectors([duplicate.id])
            self._insert(m)
        self._conn.execute("UPDATE memory_log SET restored = 1 WHERE id = ?", (change.id,))
        self._conn.commit()
        change.restored = True
        return change

    # ------------------------------------------------------------------ meta
    def get_meta(self, key: str, default: str = "") -> str:
        row = self._conn.execute("SELECT value FROM memory_meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO memory_meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._conn.commit()

    # ------------------------------------------------------------------ vectors
    def indexed_count(self, model: str) -> int:
        """Count stored vectors for live, recallable memories without decoding them."""
        row = self._conn.execute(
            "SELECT COUNT(*) FROM memory_vectors v JOIN memories m ON m.id = v.memory_id "
            "WHERE v.model = ? AND m.category <> 'approval_feedback'",
            (model,),
        ).fetchone()
        return int(row[0])

    def vectors(self, model: str) -> dict[str, tuple[str, list[float]]]:
        """Stored vectors for ``model``: memory id → (hash of the text, vector)."""
        out: dict[str, tuple[str, list[float]]] = {}
        for row in self._conn.execute(
            "SELECT memory_id, hash, vector FROM memory_vectors WHERE model = ?", (model,)
        ):
            vec = array("f")
            vec.frombytes(row["vector"])
            out[row["memory_id"]] = (row["hash"], vec.tolist())
        return out

    def put_vectors(
        self,
        model: str,
        entries: dict[str, tuple[str, list[float]]],
        *,
        contents: dict[str, str] | None = None,
    ) -> None:
        # Compare and write in one statement. Another connection may have removed or
        # edited the memory while its embedding request was in flight.
        expected = (
            contents
            if contents is not None
            else {mid: item.content for mid in entries if (item := self.get(mid)) is not None}
        )
        with self._conn:
            self._conn.executemany(
                "INSERT INTO memory_vectors (memory_id, model, hash, vector) "
                "SELECT id, ?, ?, ? FROM memories WHERE id = ? AND category <> 'approval_feedback' "
                "AND content = ? "
                "ON CONFLICT(memory_id, model) DO UPDATE SET hash = excluded.hash, vector = excluded.vector",
                (
                    (model, h, array("f", vec).tobytes(), mid, expected[mid])
                    for mid, (h, vec) in entries.items()
                    if mid in expected and content_hash(expected[mid]) == h
                ),
            )

    def prune_vectors(self, model: str) -> None:
        """Remove orphan vectors left by older versions, never a live row outside a listing."""
        self._conn.execute(
            "DELETE FROM memory_vectors WHERE model = ? AND NOT EXISTS "
            "(SELECT 1 FROM memories WHERE id = memory_vectors.memory_id AND category <> 'approval_feedback')",
            (model,),
        )
        self._conn.commit()

    def drop_vectors(self, ids: list[str], model: str | None = None) -> None:
        if not ids:
            return
        if model is None:
            self._forget_vectors(ids)
        else:
            self._conn.executemany(
                "DELETE FROM memory_vectors WHERE memory_id = ? AND model = ?",
                [(i, model) for i in ids],
            )
        self._conn.commit()

    # ------------------------------------------------------------------ helpers
    def _forget_vectors(self, ids: list[str]) -> None:
        """Drop the stored vectors of memories this change removes, in the same transaction."""
        if ids:
            self._conn.executemany(
                "DELETE FROM memory_vectors WHERE memory_id = ?", [(i,) for i in ids]
            )

    def _insert(self, item: MemoryItem) -> None:
        self._conn.execute(
            "INSERT INTO memories (id, content, category, created_at, source, updated_at, model, "
            "confidence) VALUES (?,?,?,?,?,?,?,?)",
            (
                item.id,
                item.content,
                item.category,
                item.created_at,
                item.source,
                item.updated_at,
                item.model,
                item.confidence,
            ),
        )

    def _log(
        self, action: str, before: list[MemoryItem], after: MemoryItem | None, reason: str
    ) -> MemoryChange:
        change = MemoryChange(
            id="c_" + uuid.uuid4().hex[:8],
            at=_now(),
            action=action,
            before=before,
            after=after,
            reason=reason,
        )
        self._conn.execute(
            "INSERT INTO memory_log (id, at, action, before, after, reason, restored) VALUES (?,?,?,?,?,?,0)",
            (
                change.id,
                change.at,
                action,
                json.dumps([asdict(m) for m in before], ensure_ascii=False),
                json.dumps(asdict(after), ensure_ascii=False) if after else None,
                reason,
            ),
        )
        return change

    @staticmethod
    def _row(row: sqlite3.Row) -> MemoryItem:
        fields = set(row.keys())
        return MemoryItem(
            id=row["id"],
            content=row["content"],
            category=row["category"],
            created_at=row["created_at"],
            source=row["source"],
            updated_at=row["updated_at"] or "",
            model=row["model"] if "model" in fields else "",
            confidence=row["confidence"] if "confidence" in fields else None,
        )

    @staticmethod
    def _change(row: sqlite3.Row) -> MemoryChange:
        return MemoryChange(
            id=row["id"],
            at=row["at"],
            action=row["action"],
            before=[MemoryItem(**m) for m in json.loads(row["before"])],
            after=MemoryItem(**json.loads(row["after"])) if row["after"] else None,
            reason=row["reason"],
            restored=bool(row["restored"]),
        )


__all__ = [
    "MemoryChange",
    "MemoryItem",
    "MemoryStore",
    "content_hash",
    "resolve_conflict",
    "similarity",
    "tokenize",
]
