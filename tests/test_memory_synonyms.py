"""Synonym-aware retrieval: the same concept in Egyptian, MSA, or English."""

import uuid

from app import memory
from app.relevance import expand_tokens, matched, synonyms_of


def test_synonym_groups_fold_to_one_concept():
    assert "عربيه" in synonyms_of("car")
    assert "car" in synonyms_of("سياره")
    assert matched(["car"], "العربية بتاعتي حمرا") == 1
    assert matched(["phone"], "رقم الموبايل بتاعي محفوظ") == 1
    assert matched(["car"], "المدرسة قريبة من البيت") == 0
    expanded = expand_tokens(["car"])
    assert expanded[0] == "car" and "عربيه" in expanded


def test_search_finds_a_memory_by_its_synonym(client):
    marker = uuid.uuid4().hex[:8]
    saved = memory.add_memory(f"العربية {marker} لونها أحمر", kind="note", tags="ممتلكات,عائلة")
    assert saved["saved"]
    found = memory.search_memories(f"car {marker}")
    assert any(marker in r["content"] for r in found["results"])
    # kind/tag filters narrow the same search
    assert memory.search_memories(marker, tag="ممتلكات")["count"] >= 1
    assert memory.search_memories(marker, tag="شغل")["count"] == 0
    assert memory.search_memories(marker, kind="task")["count"] == 0
    via_api = client.get("/api/memories/search", params={"q": marker, "tag": "عائلة"}).json()
    assert via_api["count"] >= 1


def test_relevance_gate_uses_concepts_not_spellings(client):
    marker = uuid.uuid4().hex[:8]
    memory.add_memory(f"اجتماع {marker} يوم الأحد الساعة عشرة")
    report = memory.find_relevant(f"meeting {marker}")
    assert any(marker in r["content"] for r in report["results"])
    unrelated = memory.find_relevant("عاصمة اليابان ايه")
    assert all(marker not in r["content"] for r in unrelated["results"])
