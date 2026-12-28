"""Memory: what the agent remembers, and how it is found again.

Phase 1 could add, list and delete, and "search" was a keyword count over the
newest hundred rows: an older memory could not be found, and the same sentence
could be saved a dozen times. This module keeps those rows readable and adds:

* an edit, so a wrong memory can be corrected instead of deleted and retyped;
* a near-duplicate refusal, so the same fact is stored once;
* real search, using SQLite FTS5 (an index inside the same database file).

The index is a migration that is safe to re-run: the virtual table and its
triggers are created only when missing, and rows written before the index
existed are backfilled once. When the SQLite build has no FTS5 the search falls
back to a substring scan, which is slower but answers the same question, and
the caller is told which engine answered.

The indexed text is the folded form, not the original: SQLite's tokenizer does
not strip Arabic harakat, so indexing the raw text would make "مِلَفّات" and
"ملفات" two different words. The original is always what a caller reads back;
only the index holds the folded copy.
"""

import difflib
import sqlite3

from . import config
from .db import connect
# The text folding, the stopwords, the coverage measure and the gate itself live
# in app/relevance.py, because lessons need exactly the same ones: two copies of
# this is how the memory gate got fixed and the lessons gate did not.
from .relevance import (
    CANDIDATE_POOL,
    floor_of as relevance_floor,
    MIN_CONTENT_CHARS,
    PREFIX_FROM,
    STOPWORDS,
    SUBSTRING_WINDOW,
    content_tokens,
    coverage,
    expand_tokens,
    match_expression,
    normalize,
    select,
    token_expression,
)

# How close two memories must be to count as the same one. 0.92 catches a
# repeated sentence with a different ending or an added word, and leaves two
# genuinely different facts alone.
DUPLICATE_THRESHOLD = 0.92
# How many recent memories a new one is compared against. Memory is a small
# table by design, and this keeps the comparison bounded as it grows.
DUPLICATE_WINDOW = 2000

_FTS_STATE = {"available": None}

FTS_TABLE = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5("
    "search_text, content='memories', content_rowid='id', "
    "tokenize=\"unicode61 remove_diacritics 2\")"
)

FTS_TRIGGERS = (
    "CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN "
    "INSERT INTO memories_fts(rowid, search_text) VALUES (new.id, new.search_text); END",
    "CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN "
    "INSERT INTO memories_fts(memories_fts, rowid, search_text) "
    "VALUES ('delete', old.id, old.search_text); END",
    "CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN "
    "INSERT INTO memories_fts(memories_fts, rowid, search_text) "
    "VALUES ('delete', old.id, old.search_text); "
    "INSERT INTO memories_fts(rowid, search_text) VALUES (new.id, new.search_text); END",
)


# -------------------------------------------------------------------- index
def fts_available() -> bool:
    """Whether this database has a usable FTS5 index right now."""
    if _FTS_STATE["available"] is None:
        try:
            with connect() as c:
                c.execute("SELECT count(*) FROM memories_fts").fetchone()
            _FTS_STATE["available"] = True
        except sqlite3.Error:
            _FTS_STATE["available"] = False
    return bool(_FTS_STATE["available"])


def _index_has_the_right_shape(c) -> bool:
    names = [row["name"] for row in c.execute("PRAGMA table_info(memories_fts)").fetchall()]
    return "search_text" in names


def migrate() -> dict:
    """Create the index and fill it. Safe to run on every start, any number of times."""
    stats = {"fts": False, "keys": 0, "documents": 0, "rebuilt": False, "error": ""}
    with connect() as c:
        rows = c.execute(
            "SELECT id, content FROM memories WHERE content_key IS NULL OR content_key='' "
            "OR search_text IS NULL OR search_text=''"
        ).fetchall()
        for row in rows:
            folded = normalize(row["content"])
            c.execute(
                "UPDATE memories SET content_key=?, search_text=? WHERE id=?",
                (folded, folded, row["id"]),
            )
        stats["keys"] = len(rows)
    try:
        with connect() as c:
            if not _index_has_the_right_shape(c):
                # An older index (or none) is replaced. This happens once: after
                # the upgrade the shape matches and nothing is dropped again.
                c.execute("DROP TABLE IF EXISTS memories_fts")
                for name in ("memories_ai", "memories_ad", "memories_au"):
                    c.execute(f"DROP TRIGGER IF EXISTS {name}")
            c.execute(FTS_TABLE)
            for trigger in FTS_TRIGGERS:
                c.execute(trigger)
            # The index is rebuilt from the rows, not topped up: whatever it held
            # before, after this call it matches the table exactly. Memory is a
            # small table, so a rebuild costs little, and it is what makes the
            # migration safe to re-run and impossible to duplicate.
            c.execute("INSERT INTO memories_fts(memories_fts) VALUES('rebuild')")
            stats["documents"] = int(
                c.execute("SELECT count(*) AS n FROM memories WHERE search_text<>''").fetchone()["n"]
            )
        stats["fts"] = True
        stats["rebuilt"] = True
        _FTS_STATE["available"] = True
    except sqlite3.OperationalError as exc:  # a build without FTS5 is not a crash
        stats["error"] = str(exc)
        _FTS_STATE["available"] = False
    return stats


def _owner_id():
    from .users import current_user_id

    return current_user_id()


def status() -> dict:
    with connect() as c:
        total = c.execute("SELECT count(*) AS n FROM memories WHERE user_id IS ?", (_owner_id(),)).fetchone()["n"]
    return {"count": int(total), "fts": fts_available(), "engine": "fts5" if fts_available() else "substring"}


# ------------------------------------------------------------------- writes
def find_duplicate(content: str, exclude_id: int | None = None) -> dict | None:
    """The stored memory that already says this, or None.

    Exact matches are found on the folded key; near matches are compared with a
    ratio, after a length check that skips pairs too different to reach it.
    """
    key = normalize(content)
    if not key:
        return None
    with connect() as c:
        rows = c.execute(
            "SELECT id, content, content_key FROM memories WHERE user_id IS ? ORDER BY id DESC LIMIT ?", (_owner_id(), DUPLICATE_WINDOW),
        ).fetchall()
    best = None
    for row in rows:
        if exclude_id is not None and row["id"] == exclude_id:
            continue
        other = row["content_key"] or normalize(row["content"])
        if other == key:
            return {"id": row["id"], "content": row["content"], "similarity": 1.0}
        longest = max(len(key), len(other))
        if abs(len(key) - len(other)) > max(8, int(longest * 0.25)):
            continue
        ratio = difflib.SequenceMatcher(None, key, other).ratio()
        if ratio >= DUPLICATE_THRESHOLD and (best is None or ratio > best["similarity"]):
            best = {"id": row["id"], "content": row["content"], "similarity": round(ratio, 3)}
    return best


def add_memory(content: str, kind: str = "note", tags: str = "") -> dict:
    """Save a memory once.

    Returns {"saved": bool, "id": ..., "duplicate_of": ...}. A near-duplicate is
    not stored: the caller gets the id of the memory that already holds it.
    """
    clean = (content or "").strip()
    if not clean:
        return {"saved": False, "id": None, "duplicate_of": None, "reason": "empty"}
    duplicate = find_duplicate(clean)
    if duplicate is not None:
        return {
            "saved": False,
            "id": duplicate["id"],
            "duplicate_of": duplicate["id"],
            "similarity": duplicate["similarity"],
            "reason": "near-duplicate",
        }
    folded = normalize(clean)
    with connect() as c:
        cur = c.execute(
            "INSERT INTO memories(content, kind, tags, content_key, search_text, user_id) VALUES (?, ?, ?, ?, ?, ?)",
            (clean, (kind or "note").strip() or "note", (tags or "").strip(), folded, folded, _owner_id()),
        )
        new_id = cur.lastrowid
    return {"saved": True, "id": new_id, "duplicate_of": None}


def edit_memory(memory_id: int, content: str | None = None, kind: str | None = None, tags: str | None = None):
    """Change a memory in place. Returns the result, or None when it is gone.

    An edit that would make this memory a copy of another one is refused, the
    same way a new duplicate is.
    """
    with connect() as c:
        row = c.execute("SELECT * FROM memories WHERE id=? AND user_id IS ?", (memory_id, _owner_id())).fetchone()
    if row is None:
        return None
    fields = {}
    if content is not None:
        clean = content.strip()
        if not clean:
            raise ValueError("content is empty")
        duplicate = find_duplicate(clean, exclude_id=memory_id)
        if duplicate is not None:
            return {
                "updated": False,
                "duplicate_of": duplicate["id"],
                "similarity": duplicate["similarity"],
                "memory": dict(row),
            }
        fields["content"] = clean
        fields["content_key"] = normalize(clean)
        fields["search_text"] = fields["content_key"]
    if kind is not None:
        fields["kind"] = (kind or "note").strip() or "note"
    if tags is not None:
        fields["tags"] = (tags or "").strip()
    if not fields:
        return {"updated": False, "memory": dict(row), "reason": "nothing to change"}
    assignments = ", ".join(f"{name}=?" for name in fields)
    with connect() as c:
        c.execute(
            f"UPDATE memories SET {assignments}, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (*fields.values(), memory_id),
        )
        updated = c.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
    return {"updated": True, "memory": dict(updated)}


def delete_memory(memory_id: int) -> bool:
    with connect() as c:
        cur = c.execute("DELETE FROM memories WHERE id=? AND user_id IS ?", (memory_id, _owner_id()))
    return cur.rowcount > 0


# ------------------------------------------------------------------- reads
def _row_to_result(row) -> dict:
    item = {"id": row["id"], "content": row["content"], "created_at": row["created_at"]}
    for optional in ("kind", "tags", "updated_at"):
        try:
            item[optional] = row[optional]
        except (IndexError, KeyError):
            item[optional] = None
    return item


def search_memories(query: str, limit: int = 20, kind: str | None = None,
                    tag: str | None = None) -> dict:
    """Ranked search. Says which engine answered, so a caller is never misled."""
    text = (query or "").strip()
    cap = max(1, min(int(limit or 20), 200))
    if not text:
        return {"engine": "none", "results": [], "count": 0}
    if fts_available():
        expression = match_expression(text)
        if expression:
            try:
                with connect() as c:
                    rows = c.execute(
                        "SELECT m.id, m.content, m.kind, m.tags, m.created_at, m.updated_at,"
                        " bm25(memories_fts) AS score"
                        " FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid"
                        " WHERE memories_fts MATCH ?"
                        " AND (? IS NULL OR m.kind = ?)"
                        " AND m.user_id IS ?"
                        " AND (? IS NULL OR instr(',' || replace(m.tags, ' ', '') || ',', ',' || ? || ',') > 0)"
                        " ORDER BY score LIMIT ?",
                        (expression, kind, kind, _owner_id(), tag, tag, cap),
                    ).fetchall()
                results = [_row_to_result(row) for row in rows]
                for row, item in zip(rows, results):
                    item["score"] = round(float(row["score"]), 4)
                return {"engine": "fts5", "results": results, "count": len(results)}
            except sqlite3.Error:
                pass  # a broken index must not break the search
    # Fallback: the substring scan, newest first. Same rows, no ranking.
    from .relevance import synonyms_of

    concepts = [synonyms_of(word) for word in normalize(text).split() if word]
    with connect() as c:
        rows = c.execute(
            "SELECT id, content, kind, tags, created_at, updated_at FROM memories WHERE user_id IS ? ORDER BY id DESC LIMIT 2000", (_owner_id(),)
        ).fetchall()
    found = []
    for row in rows:
        if kind and row["kind"] != kind:
            continue
        if tag and tag not in [t.strip() for t in (row["tags"] or "").split(",")]:
            continue
        haystack = normalize(row["content"])
        if all(any(word in haystack for word in concept) for concept in concepts):
            found.append(_row_to_result(row))
        if len(found) >= cap:
            break
    return {"engine": "substring", "results": found, "count": len(found)}


def _candidates(tokens: list[str]) -> tuple[list[dict], str]:
    """Rows that share at least one content word with the query, and the engine that found them."""
    if fts_available():
        expression = token_expression(expand_tokens(tokens))
        if expression:
            try:
                with connect() as c:
                    rows = c.execute(
                        "SELECT m.id, m.content, m.kind, m.tags, m.created_at, m.updated_at,"
                        " bm25(memories_fts) AS score"
                        " FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid"
                        " WHERE memories_fts MATCH ? AND m.user_id IS ? ORDER BY score LIMIT ?",
                        (expression, _owner_id(), CANDIDATE_POOL),
                    ).fetchall()
                found = []
                for row in rows:
                    item = _row_to_result(row)
                    item["score"] = float(row["score"])
                    found.append(item)
                return found, "fts5"
            except sqlite3.Error:
                pass  # a broken index must not break the answer
    # No index: the same question answered by a scan. Slower, not different.
    with connect() as c:
        rows = c.execute(
            "SELECT id, content, kind, tags, created_at, updated_at FROM memories WHERE user_id IS ? ORDER BY id DESC LIMIT ?",
            (_owner_id(), SUBSTRING_WINDOW),
        ).fetchall()
    found = []
    for row in rows:
        item = _row_to_result(row)
        item["score"] = 0.0
        found.append(item)
    return found, "substring"


def find_relevant(query: str, limit: int | None = None, min_coverage: float | None = None) -> dict:
    """The memories that genuinely bear on this query, or none at all.

    The decision itself is relevance.select, which lessons use too: a memory is
    kept only when it contains at least one of the query's content words *and*
    covers the floor of them (config.MEMORY_MIN_COVERAGE, half by default).
    Nothing relevant means an empty list: an unrelated memory is not neutral, it
    changes the answer, so an empty section is the correct output and a
    misleading one is the bug.

    Returns the kept rows plus the numbers a prompt report needs: how many
    candidates were considered, how many were kept, and the floor used.
    """
    cap = config.MEMORY_RETRIEVAL_LIMIT if limit is None else max(1, min(int(limit), 20))
    tokens = content_tokens(query)
    report = {
        "results": [],
        "engine": "none",
        "tokens": tokens,
        "considered": 0,
        "kept": 0,
        "min_coverage": relevance_floor(min_coverage),
        "reason": "",
    }
    if not tokens:
        # Nothing in the question names a topic: every memory would be a guess.
        report.update({"engine": "no-content-words", "reason": "no-content-words"})
        return report
    candidates, engine = _candidates(tokens)
    report = select(
        query,
        candidates,
        cap=cap,
        floor=min_coverage,
        tokens=tokens,
        text_of=lambda item: item["content"],
    )
    report["engine"] = engine
    return report


def retrieve_memories(query: str, limit: int | None = None):
    """The memories worth putting in front of the model for this message.

    Empty when nothing is relevant. Taking the top five whatever they were, and
    the newest four when the search found nothing, is what put a garage door
    code in front of a question about the capital of Japan.
    """
    return [item["content"] for item in find_relevant(query, limit=limit)["results"]]


def recent_memories(limit: int = 20, kind: str | None = None):
    """List recent memories, optionally filtered by kind (note / task / ...)."""
    with connect() as c:
        if kind:
            rows = c.execute(
                "SELECT id, content, kind, tags, created_at, updated_at FROM memories WHERE kind=? AND user_id IS ?"
                " ORDER BY id DESC LIMIT ?",
                (kind, _owner_id(), limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT id, content, kind, tags, created_at, updated_at FROM memories WHERE user_id IS ? ORDER BY id DESC LIMIT ?",
                (_owner_id(), limit),
            ).fetchall()
    return [dict(row) for row in rows]


# ------------------------------------------------------- auto profile facts
# Facts the user stated in chat («ساكن في حدايق حلوان وبحب الأخضر») are
# saved the moment they are said, tagged ``auto:<topic>``, so a brand-new
# conversation still knows them. One row per topic: a correction replaces
# the older row instead of contradicting it in the prompt.
def upsert_auto_fact(content: str, kind: str, topic: str | None) -> dict:
    clean = (content or "").strip()
    if not clean:
        return {"saved": False, "id": None}
    tag = f"auto:{topic}" if topic else "auto:explicit"
    folded = normalize(clean)
    with connect() as c:
        if topic:
            c.execute(
                "DELETE FROM memories WHERE user_id IS ? AND tags=?",
                (_owner_id(), tag),
            )
        else:
            row = c.execute(
                "SELECT id FROM memories WHERE user_id IS ? AND tags=? "
                "AND content_key=?",
                (_owner_id(), tag, folded),
            ).fetchone()
            if row is not None:
                return {"saved": False, "id": row["id"], "duplicate_of": row["id"]}
        cur = c.execute(
            "INSERT INTO memories(content, kind, tags, content_key, search_text, user_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (clean, (kind or "fact").strip() or "fact", tag, folded, folded,
             _owner_id()),
        )
        return {"saved": True, "id": cur.lastrowid, "tag": tag}


def auto_facts(limit: int = 50) -> list[dict]:
    """Auto-saved profile facts for the current user, newest first."""
    with connect() as c:
        rows = c.execute(
            "SELECT id, content, kind, tags, created_at, updated_at FROM memories "
            "WHERE user_id IS ? AND tags LIKE 'auto:%' ORDER BY id DESC LIMIT ?",
            (_owner_id(), max(1, min(int(limit or 50), 200))),
        ).fetchall()
    return [dict(row) for row in rows]
