"""Memory that is useful: edit, no near-duplicates, and real search.

What is proven here:
* a new memory is saved once and a near copy is refused, with the id of the
  memory that already holds it;
* an edit changes what is stored and what search finds, and cannot turn a
  memory into a copy of another one;
* search uses FTS5 and finds rows that were written before the index existed,
  which is what keeps old memories readable;
* the migration is safe to re-run: a second run indexes nothing and search
  still returns each memory once;
* when FTS5 is missing the search still answers, from a substring scan, and it
  says so.
"""

import sqlite3
import uuid

import pytest

from app import db as db_module
from app import memory
from app.db import connect


def _token(prefix: str = "زرقش") -> str:
    """One word that appears in exactly one memory, so a search can be exact."""
    return prefix + uuid.uuid4().hex[:8]


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


# ------------------------------------------------------------------ writing
def test_a_new_memory_is_saved_once(client):
    text = f"بحب القهوة السادة {_unique('قهوة')}"
    created = client.post("/api/memories", json={"content": text})
    assert created.status_code == 200
    assert created.json() == {"saved": True}

    listed = client.get("/api/memories").json()
    assert any(item["content"] == text for item in listed)


def test_an_exact_duplicate_is_refused_and_points_at_the_first(client):
    text = f"الاسم المفضل للفريق هو {_token()}"
    first = memory.add_memory(text)
    assert first["saved"] is True

    second = client.post("/api/memories", json={"content": text})
    assert second.status_code == 200
    body = second.json()
    assert body["saved"] is False
    assert body["duplicate_of"] == first["id"]
    assert body["reason"] == "near-duplicate"

    with connect() as c:
        count = c.execute("SELECT count(*) AS n FROM memories WHERE content=?", (text,)).fetchone()["n"]
    assert count == 1, "the same memory must not pile up"


def test_a_near_duplicate_is_refused(client):
    """Same sentence, different marks, punctuation and ta marbuta."""
    base = f"بحب القهوة السادة جدا {_token()}"
    first = memory.add_memory(base)
    assert first["saved"] is True

    variant = base.replace("ة", "ه") + "."
    result = memory.add_memory(variant)
    assert result["saved"] is False
    assert result["duplicate_of"] == first["id"]


def test_two_different_memories_are_both_kept():
    a = memory.add_memory(f"بحب الشاي {_unique('ش')}")
    b = memory.add_memory(f"بحب القهوة باللبن {_unique('ل')}")
    assert a["saved"] and b["saved"]
    assert a["id"] != b["id"]


def test_an_empty_memory_is_not_saved():
    assert memory.add_memory("   ")["saved"] is False


# ----------------------------------------------------------------- editing
def test_editing_a_memory_changes_what_search_finds(client):
    old_word = _token()
    new_word = _token()
    created = memory.add_memory(f"اسم المشروع {old_word}")
    assert created["saved"]

    response = client.patch(f"/api/memories/{created['id']}", json={"content": f"اسم المشروع {new_word}"})
    assert response.status_code == 200, response.text
    assert response.json()["memory"]["content"].endswith(new_word)

    after = client.get("/api/memories/search", params={"q": old_word}).json()
    assert after["count"] == 0, "the old text must be gone from the index too"
    found = client.get("/api/memories/search", params={"q": new_word}).json()
    assert [item["id"] for item in found["results"]] == [created["id"]]


def test_editing_to_an_empty_memory_is_refused(client):
    created = memory.add_memory(f"ملاحظة {_token()}")
    response = client.patch(f"/api/memories/{created['id']}", json={"content": "   "})
    assert response.status_code == 400


def test_editing_into_a_duplicate_is_refused(client):
    first = memory.add_memory(f"اللون المفضل أزرق {_token()}")
    second = memory.add_memory(f"اللون المفضل أخضر {_token()}")
    assert first["saved"] and second["saved"]

    with connect() as c:
        first_text = c.execute("SELECT content FROM memories WHERE id=?", (first["id"],)).fetchone()["content"]

    response = client.patch(f"/api/memories/{second['id']}", json={"content": first_text})
    assert response.status_code == 409
    assert "قريبة" in response.json()["detail"]


def test_editing_an_unknown_memory_is_not_found(client):
    assert client.patch("/api/memories/987654", json={"content": "x"}).status_code == 404


def test_editing_keeps_the_memory_in_place(client):
    created = memory.add_memory(f"معلومة {_token()}")
    client.patch(f"/api/memories/{created['id']}", json={"kind": "task"})
    listed = {item["id"]: item for item in client.get("/api/memories").json()}
    assert listed[created["id"]]["kind"] == "task"


# ------------------------------------------------------------------ search
def test_the_migration_indexes_a_database_from_before_the_index(tmp_path, monkeypatch):
    """A Phase 1 database has no index, no folded keys and no search text.

    This is the real upgrade: an old file, opened by the new code, keeps its rows
    and they become searchable.
    """
    old_db = tmp_path / "phase1.db"
    connection = sqlite3.connect(old_db)
    connection.executescript(
        "CREATE TABLE memories ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " content TEXT NOT NULL,"
        " created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);"
    )
    marker = _token("قديم")
    connection.execute("INSERT INTO memories(content) VALUES (?)", (f"ملاحظة {marker} من قبل الفهرس",))
    connection.commit()
    connection.close()

    from app import config as config_module

    # db.connect() reads the path from this module, so both places are pointed
    # at the old file; the anchor moves with it so the session's chain is not
    # disturbed.
    monkeypatch.setattr(db_module, "DATABASE_PATH", str(old_db))
    monkeypatch.setattr(config_module, "AUDIT_ANCHOR_PATH", str(tmp_path / "anchor.jsonl"))

    db_module.init_db()
    with db_module.connect() as c:
        row = c.execute("SELECT id, content_key, search_text FROM memories").fetchone()
    assert row["content_key"] and row["search_text"], "the migration fills the folded copies"
    assert memory.migrate()["documents"] == 1, "the migration indexes the row it found"

    found = memory.search_memories(marker)
    assert found["engine"] == "fts5"
    assert [item["id"] for item in found["results"]] == [row["id"]]


def test_the_migration_is_safe_to_run_twice():
    marker = _token("مرتين")
    memory.add_memory(f"سطر {marker} محفوظ")
    first = memory.migrate()
    second = memory.migrate()
    assert first["fts"] is True and second["fts"] is True
    assert second["keys"] == 0, "nothing is left to fold on a second run"
    assert second["documents"] == first["documents"], "the index describes the same rows"

    found = memory.search_memories(marker)
    ids = [item["id"] for item in found["results"]]
    assert len(ids) == len(set(ids)), "a memory must appear once, not once per migration"


def test_search_ranks_the_memory_with_more_of_the_query_first():
    first_word = _token("بلقش")
    second_word = _token("مفتح")
    both = memory.add_memory(f"{first_word} {second_word}")
    only_one = memory.add_memory(f"{first_word} بس")
    found = memory.search_memories(f"{first_word} {second_word}")
    order = [item["id"] for item in found["results"]]
    assert both["id"] in order and only_one["id"] in order
    assert order.index(both["id"]) < order.index(only_one["id"])


def test_arabic_marks_do_not_hide_a_memory():
    """Harakat are stripped by the tokenizer, so a marked word still matches."""
    memory.add_memory("المِلَفَّات محفوظة على الجهاز")
    found = memory.search_memories("الملفات")
    assert found["count"] >= 1


def test_a_deleted_memory_is_gone_from_search(client):
    marker = _token("محذف")
    created = memory.add_memory(f"سطر {marker}")
    assert client.get("/api/memories/search", params={"q": marker}).json()["count"] == 1
    assert client.delete(f"/api/memories/{created['id']}").json() == {"deleted": True}
    assert client.get("/api/memories/search", params={"q": marker}).json()["count"] == 0


def test_the_fallback_answers_when_fts_is_missing(monkeypatch):
    marker = _token("بديل")
    memory.add_memory(f"سطر {marker} للبحث")
    monkeypatch.setitem(memory._FTS_STATE, "available", False)
    found = memory.search_memories(marker)
    assert found["engine"] == "substring"
    assert found["count"] == 1


def test_the_status_endpoint_says_which_engine_is_in_use(client):
    body = client.get("/api/memories/status").json()
    assert body["engine"] in {"fts5", "substring"}
    assert body["count"] >= 0
    assert body["fts"] is True, "this build has FTS5, so the index must be live"


def test_search_does_not_treat_the_query_as_syntax(monkeypatch):
    """A query full of FTS operators is data, not a query language."""
    marker = _token("رمز")
    memory.add_memory(f"سطر {marker}")
    found = memory.search_memories(f'{marker}" OR NEAR(* ^ -')
    assert found["engine"] == "fts5"
    assert found["count"] >= 1


# ------------------------------------------------------------------- recall
def test_chat_still_gets_relevant_memories():
    marker = _token("تذكير")
    memory.add_memory(f"المستخدم قال {marker} مرة")
    assert any(marker in item for item in memory.retrieve_memories(f"ايه حكاية {marker}"))


def test_recall_falls_back_to_the_old_scan_when_the_index_is_empty(monkeypatch):
    """Old behaviour is kept for recall: a keyword hit still reaches the model."""
    marker = _token("احتياطي")
    memory.add_memory(f"كلام {marker}")
    monkeypatch.setitem(memory._FTS_STATE, "available", False)
    # The fallback scan keeps the newest 100 rows and scores them by keyword.
    assert any(marker in item for item in memory.retrieve_memories(marker))
