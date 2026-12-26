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
import re
import sqlite3

from . import config
from .db import connect

# Arabic letters that people write differently but read the same. Folding them
# is what makes "مِلَفّات" and "ملفات" one memory instead of two.
_FOLD = str.maketrans(
    {
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ٱ": "ا",
        "ى": "ي",
        "ئ": "ي",
        "ؤ": "و",
        "ة": "ه",
    }
)
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
# Harakat, Quranic marks and tatweel carry no meaning for matching.
_MARKS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_PUNCT = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACES = re.compile(r"\s+")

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


# --------------------------------------------------------------------- text
def normalize(text: str) -> str:
    """The comparison form of a memory: case, marks and punctuation folded away."""
    value = (text or "").strip().lower()
    value = value.translate(_ARABIC_DIGITS).translate(_FOLD)
    value = _MARKS.sub("", value)
    value = _PUNCT.sub(" ", value)
    return _SPACES.sub(" ", value).strip()


def _fts_tokens(text: str) -> list[str]:
    """Words for a MATCH expression, quoted so no FTS operator can be injected."""
    words = re.findall(r"\w+", normalize(text), re.UNICODE)
    return [word for word in words if len(word) > 1][:16]


def _match_expression(text: str) -> str:
    tokens = _fts_tokens(text)
    # Quoting each token turns the user's words into data: a stray AND, NEAR or
    # * cannot change the query into something else.
    return " OR ".join('"' + token.replace('"', '""') + '"' for token in tokens)


# --------------------------------------------------------------- relevance
# Words that say how to answer, not what the question is about. They are
# stripped before a retrieval query is built, because that query ORs its words:
# one "is" or one "في" is enough to match almost every memory ever written, and
# a memory that has nothing to do with the question is worse than no memory at
# all -- the model reads it as context and answers about it. The lists are plain
# text on purpose: extending them is a one-line edit, no code change.
ENGLISH_STOPWORDS = """
a about above after again against all also am an and any are as at be because
been before being below between both but by can could did do does doing down
during each few for from further had has have having he her here hers him his
how i if in into is it its itself just me more most my no nor not now of off on
once only or other our out over own same she should so some such than that the
their them then there these they this those through to too under until up very
was we were what when where which while who whom why will with would you your
yours
"""

# The same idea in Arabic, the way people actually type it in Egypt and in MSA.
# They are folded by normalize(), so "إلى" and "الى" end up as one word.
ARABIC_STOPWORDS = """
في من على عن الى إلى ان أن إن انا أنا انت أنت انتي انتم نحن احنا هو هي هم هما
كان كانت كانوا يكون تكون اكون هذا هذه ده دي دة دول ذلك تلك هؤلاء الذي التي
الذين اللي ما ماذا لماذا ليه ليش متى اين أين كيف هل نعم ممكن يا و او أو ثم قد
لقد لا لم لن ليس كل بعض غير بين عند عندما مع بعد قبل حتى حتي زي برضو كمان بس
مش مفيش فيه فيها عشان علشان يعني خلاص طب كده كذا ايه إيه ايش ازيك إزيك ازاي
عامل حكاية حكايه بتاع بتاعة
"""

# Words that tell the assistant what to do with the answer. They appear in most
# messages and say nothing about the topic, so they measure nothing.
INSTRUCTION_WORDS = """
please answer answers question questions tell say said explain give list write
wrote word words sentence اكتب جملة جمله كلمة كلمه
"""

STOPWORDS = frozenset(
    normalize(word)
    for word in (ENGLISH_STOPWORDS + ARABIC_STOPWORDS + INSTRUCTION_WORDS).split()
    if normalize(word)
)

# A one-letter word is not a topic. Two letters can be ("UK", "3D").
MIN_CONTENT_CHARS = 2
# A content word of this length or more also matches a longer word that starts
# with it, so "start" finds "starts" and "school" finds "schools". The search
# tokenizer does not stem, and this is the smallest honest substitute for it.
PREFIX_FROM = 3
# How many rows a search may look at before the relevance gate decides.
CANDIDATE_POOL = 40
# How many recent rows the no-index fallback scans.
SUBSTRING_WINDOW = 500


def content_tokens(text: str) -> list[str]:
    """The words of a query that say what it is about, in order, once each.

    Stopwords and single letters are dropped. What is left is the topic the
    memories have to share before any of them is worth showing.
    """
    words = re.findall(r"\w+", normalize(text), re.UNICODE)
    seen: set[str] = set()
    tokens: list[str] = []
    for word in words:
        if len(word) < MIN_CONTENT_CHARS or word in STOPWORDS or word in seen:
            continue
        seen.add(word)
        tokens.append(word)
    return tokens[:16]


def _contains(token: str, words: set[str]) -> bool:
    """Whether a memory contains this word, allowing a plural or a verb ending."""
    if token in words:
        return True
    if len(token) < PREFIX_FROM:
        return False
    return any(word.startswith(token) for word in words)


def coverage(tokens: list[str], content: str) -> float:
    """The fraction of the query's content words that this memory contains."""
    if not tokens:
        return 0.0
    words = set(re.findall(r"\w+", normalize(content), re.UNICODE))
    return sum(1 for token in tokens if _contains(token, words)) / len(tokens)


def _token_expression(tokens: list[str]) -> str:
    """A MATCH expression over already-chosen content words, prefix-aware."""
    return " OR ".join('"' + token.replace('"', '""') + '"*' for token in tokens[:16])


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


def status() -> dict:
    with connect() as c:
        total = c.execute("SELECT count(*) AS n FROM memories").fetchone()["n"]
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
            "SELECT id, content, content_key FROM memories ORDER BY id DESC LIMIT ?", (DUPLICATE_WINDOW,)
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
            "INSERT INTO memories(content, kind, tags, content_key, search_text) VALUES (?, ?, ?, ?, ?)",
            (clean, (kind or "note").strip() or "note", (tags or "").strip(), folded, folded),
        )
        new_id = cur.lastrowid
    return {"saved": True, "id": new_id, "duplicate_of": None}


def edit_memory(memory_id: int, content: str | None = None, kind: str | None = None, tags: str | None = None):
    """Change a memory in place. Returns the result, or None when it is gone.

    An edit that would make this memory a copy of another one is refused, the
    same way a new duplicate is.
    """
    with connect() as c:
        row = c.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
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
        cur = c.execute("DELETE FROM memories WHERE id=?", (memory_id,))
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


def search_memories(query: str, limit: int = 20) -> dict:
    """Ranked search. Says which engine answered, so a caller is never misled."""
    text = (query or "").strip()
    cap = max(1, min(int(limit or 20), 200))
    if not text:
        return {"engine": "none", "results": [], "count": 0}
    if fts_available():
        expression = _match_expression(text)
        if expression:
            try:
                with connect() as c:
                    rows = c.execute(
                        "SELECT m.id, m.content, m.kind, m.tags, m.created_at, m.updated_at,"
                        " bm25(memories_fts) AS score"
                        " FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid"
                        " WHERE memories_fts MATCH ? ORDER BY score LIMIT ?",
                        (expression, cap),
                    ).fetchall()
                results = [_row_to_result(row) for row in rows]
                for row, item in zip(rows, results):
                    item["score"] = round(float(row["score"]), 4)
                return {"engine": "fts5", "results": results, "count": len(results)}
            except sqlite3.Error:
                pass  # a broken index must not break the search
    # Fallback: the substring scan, newest first. Same rows, no ranking.
    words = [word for word in normalize(text).split() if word]
    with connect() as c:
        rows = c.execute(
            "SELECT id, content, kind, tags, created_at, updated_at FROM memories ORDER BY id DESC LIMIT 2000"
        ).fetchall()
    found = []
    for row in rows:
        haystack = normalize(row["content"])
        if all(word in haystack for word in words):
            found.append(_row_to_result(row))
        if len(found) >= cap:
            break
    return {"engine": "substring", "results": found, "count": len(found)}


def _candidates(tokens: list[str]) -> tuple[list[dict], str]:
    """Rows that share at least one content word with the query, and the engine that found them."""
    if fts_available():
        expression = _token_expression(tokens)
        if expression:
            try:
                with connect() as c:
                    rows = c.execute(
                        "SELECT m.id, m.content, m.kind, m.tags, m.created_at, m.updated_at,"
                        " bm25(memories_fts) AS score"
                        " FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid"
                        " WHERE memories_fts MATCH ? ORDER BY score LIMIT ?",
                        (expression, CANDIDATE_POOL),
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
            "SELECT id, content, kind, tags, created_at, updated_at FROM memories ORDER BY id DESC LIMIT ?",
            (SUBSTRING_WINDOW,),
        ).fetchall()
    found = []
    for row in rows:
        item = _row_to_result(row)
        item["score"] = 0.0
        found.append(item)
    return found, "substring"


def find_relevant(query: str, limit: int | None = None, min_coverage: float | None = None) -> dict:
    """The memories that genuinely bear on this query, or none at all.

    A memory is kept only when it contains at least one of the query's content
    words *and* covers ``min_coverage`` of them (config.MEMORY_MIN_COVERAGE,
    half by default). Nothing relevant means an empty list: an unrelated memory
    is not neutral, it changes the answer, so an empty section is the correct
    output and a misleading one is the bug.

    Returns the kept rows plus the numbers a prompt report needs: how many
    candidates were considered, how many were kept, and the floor used.
    """
    cap = config.MEMORY_RETRIEVAL_LIMIT if limit is None else max(1, min(int(limit), 20))
    if min_coverage is None:
        floor = config.MEMORY_MIN_COVERAGE
    else:
        floor = max(0.0, min(float(min_coverage), 1.0))
    tokens = content_tokens(query)
    report = {
        "results": [],
        "engine": "none",
        "tokens": tokens,
        "considered": 0,
        "kept": 0,
        "min_coverage": floor,
    }
    if not tokens:
        # Nothing in the question names a topic: every memory would be a guess.
        report["engine"] = "no-content-words"
        return report
    candidates, engine = _candidates(tokens)
    scored = []
    for item in candidates:
        score = coverage(tokens, item["content"])
        # At least one content word has to match, whatever the floor says; the
        # floor then decides how much of the question that word has to cover.
        if score <= 0.0 or score + 1e-9 < floor:
            continue
        scored.append((score, item))
    # The best coverage first, then the search rank (bm25 is negative: lower is
    # better), then the newest. No padding to fill the cap: a memory that is
    # not relevant is not added to make the list look complete.
    scored.sort(key=lambda pair: (-pair[0], float(pair[1].get("score") or 0.0), -int(pair[1]["id"])))
    kept = []
    for score, item in scored[:cap]:
        item["coverage"] = round(score, 3)
        kept.append(item)
    report.update({"results": kept, "engine": engine, "considered": len(candidates), "kept": len(kept)})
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
                "SELECT id, content, kind, tags, created_at, updated_at FROM memories WHERE kind=?"
                " ORDER BY id DESC LIMIT ?",
                (kind, limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT id, content, kind, tags, created_at, updated_at FROM memories ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [dict(row) for row in rows]
