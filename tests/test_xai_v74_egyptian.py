"""X AI v7.4 Egyptian understanding: dataset, prompt and fast paths.

The dataset in ``docs/egyptian-understanding-dataset.json`` is the contract:
62 documented cases (slang, Franco, spelling, technical, long context) are
run through the deterministic layer, the assembled prompt and the fast
paths, and must recover the stated meaning with protected spans intact.
"""

import json
import time
from collections import Counter
from pathlib import Path

import pytest

from app import egyptian, fast_path, prompt_assembly, providers

DATASET = json.loads(
    (Path(__file__).parents[1] / "docs"
     / "egyptian-understanding-dataset.json").read_text(encoding="utf-8"))
CASES = DATASET["cases"]


def test_dataset_is_documented_and_covers_every_category():
    assert len(CASES) >= 50
    counts = Counter(case["category"] for case in CASES)
    assert set(counts) == {"slang", "franco", "spelling", "technical", "long"}
    assert all(count >= 10 for count in counts.values()), counts
    ids = [case["id"] for case in CASES]
    assert len(ids) == len(set(ids))
    for case in CASES:
        assert case["input"].strip()
        assert case["expect"]["canonical_contains"]
        assert case["expect"]["signals"]


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_dataset_case_is_understood(case):
    analysis = egyptian.analyze(case["input"], case.get("history"))
    expect = case["expect"]
    for fragment in expect["canonical_contains"]:
        assert fragment in analysis.canonical, (case["id"], analysis.canonical)
    for signal in expect["signals"]:
        assert signal in analysis.signals, (case["id"], analysis.signals)
    for span in expect.get("protected", []):
        # Byte-for-byte: in the canonical form and in the protected list.
        assert span in analysis.canonical, (case["id"], analysis.canonical)
        assert span in analysis.protected, (case["id"], analysis.protected)
    if "intent" in expect:
        assert analysis.intent == expect["intent"], case["id"]
    for constraint in expect.get("constraints_contains", []):
        assert constraint in analysis.constraints, (case["id"],
                                                    analysis.constraints)
    for reference in expect.get("references_contains", []):
        assert reference in analysis.references, (case["id"],
                                                  analysis.references)
    if "needs_clarification" in expect:
        assert analysis.needs_clarification is expect["needs_clarification"]
    # The prompt hint exists, fits its cap, and states the original wins.
    note = egyptian.prompt_note(case["input"], case.get("history"))
    assert note and len(note) <= 700, case["id"]
    assert "كلام المستخدم الأصلي هو المرجع" in note
    assert "[[SECTION:egyptian-understanding|advisory-only]]" in note


@pytest.mark.parametrize(
    "case", [case for case in CASES if "fast_tool" in case["expect"]],
    ids=[case["id"] for case in CASES if "fast_tool" in case["expect"]])
def test_dataset_case_fast_path(case):
    result = fast_path.fast_answer(case["input"])
    assert result is not None, case["id"]
    assert result["tool"] == case["expect"]["fast_tool"], case["id"]
    assert case["expect"]["fast_contains"] in result["answer"], case["id"]


# --------------------------------------------------------------- protection
def test_code_urls_names_and_identifiers_are_never_rewritten():
    message = ("e3mel el app w matghayarsh `3ayez_user` wala el link "
               "https://example.com/3ayez?a=delwa2ty wala el esm "
               "«Delwa2ty Quest» wala file app/main.py")
    analysis = egyptian.analyze(message)
    for span in ("`3ayez_user`", "https://example.com/3ayez?a=delwa2ty",
                 "«Delwa2ty Quest»", "app/main.py"):
        assert span in analysis.canonical
        assert span in analysis.protected
    assert "اعمل التطبيق ومتغيرش" in analysis.canonical


def test_plain_english_and_names_are_unchanged():
    for message in ("What is the capital of Japan?",
                    "open the file please",
                    "my friend Ana is here today",
                    "Please explain the backend API in detail"):
        assert egyptian.routing_text(message) == message
        assert egyptian.prompt_note(message) == ""


def test_identity_fast_path_still_excludes_picture_questions():
    assert fast_path.fast_answer("انت مين في الصورة دي؟") is None
    assert fast_path.fast_answer("enta meen fe el sora di?") is None
    # A creation request with arithmetic-looking names is not hijacked.
    assert fast_path.fast_answer("اعمل لعبة stars4-abc: اجمع النجوم") is None


# ------------------------------------------------------------------- prompt
def test_prompt_carries_hint_and_original_turn_verbatim():
    message = "e3mel el app bel API w matghayarsh `user_name`"
    built = prompt_assembly.assemble(
        message, [{"role": "user", "content": "اعمل تطبيق"}],
        with_context=False, with_lessons=False)
    assert "[[SECTION:egyptian-understanding|advisory-only]]" in built["system"]
    assert "اعمل التطبيق بالـ API ومتغيرش `user_name`" in built["system"]
    assert "محمي حرفيًا" in built["system"]
    # The model receives the user's exact words, not the interpretation.
    assert built["messages"][-1] == {"role": "user", "content": message}
    report = built["report"]
    assert [s["name"] for s in report["sections"]] == list(prompt_assembly.ORDER)
    section = next(s for s in report["sections"]
                   if s["name"] == "egyptian_understanding")
    assert 0 < section["chars"] <= section["cap"] == 700
    assert "franco_arabic" in section["signals"]
    assert section["protected"] == 1
    assert report["system_chars"] == len(built["system"])
    assert report["system_chars"] <= report["system_cap"]


def test_prompt_budget_holds_and_hint_yields_first():
    summary = "- [msg 1] " + "حقيقة موثقة عن المستخدم. " * 30
    built = prompt_assembly.assemble(
        "tab kamel da benafs el taree2a w matghayarsh el esm",
        [{"role": "user", "content": "اعمل لعبة نجوم"}],
        with_context=False, with_lessons=False, summary=summary)
    assert built["report"]["system_chars"] <= built["report"]["system_cap"]
    assert "حقيقة موثقة" in built["system"]  # summary was not sacrificed
    # Disabling the hint by cap is reported, not silent.
    disabled = prompt_assembly.assemble(
        "3ayez a3mel game", with_context=False, with_lessons=False,
        caps={"egyptian_understanding": 0})
    section = next(s for s in disabled["report"]["sections"]
                   if s["name"] == "egyptian_understanding")
    assert section["chars"] == 0 and section["dropped"] == 1
    assert "egyptian-understanding" not in disabled["system"]


def test_long_context_hint_names_the_nearest_antecedent():
    history = [{"role": "user", "content": "اعمل لعبة نجوم فيها 3 مراحل"},
               {"role": "assistant", "content": "تمام، عملت لعبة النجوم"}]
    note = egyptian.prompt_note("طب كمل ده بنفس الطريقة", history)
    assert "أقرب سياق" in note and "لعبة نجوم" in note
    assert "الجديد يلغي القديم" in note


def test_ambiguous_destructive_reference_asks_before_acting():
    note = egyptian.prompt_note("امسحه دلوقتي")
    assert "اسأل سؤال واحد قصير قبل التنفيذ" in note
    history = [{"role": "assistant", "content": "عملت ملف notes.txt"}]
    note = egyptian.prompt_note("امسحه بس متغيرش الباقي", history)
    assert "اسأل سؤال واحد" not in note


def test_franco_question_retrieves_arabic_memory(client):
    from app import user_context

    marker = "مدينة الشروق"
    user_context.remember(f"ساكن في {marker} ولوني المفضل بنفسجي",
                          kind="fact")
    built = prompt_assembly.assemble(
        "ana saken feen w ba7eb lon eh?", with_lessons=False)
    assert marker in built["system"]


# --------------------------------------------------------------- fast paths
def test_franco_fact_capture_and_recall(monkeypatch):
    saved = {}

    def fake_upsert(text, kind, topic):
        saved[topic] = text
        return {"id": len(saved)}

    monkeypatch.setattr(fast_path.memory, "upsert_auto_fact", fake_upsert)
    facts = fast_path.capture_facts(
        "ana saken fe Hadayek Helwan w ba7eb el lon el akhdar")
    assert {fact["topic"] for fact in facts} == {"home", "fav:color"}
    assert saved["home"] == "ساكن في حدايق حلوان"
    assert saved["fav:color"] == "لوني المفضل الأخضر"

    rows = [{"id": 1, "content": saved["home"], "tags": "auto:home",
             "kind": "fact"},
            {"id": 2, "content": saved["fav:color"], "tags": "auto:fav:color",
             "kind": "preference"}]
    monkeypatch.setattr(fast_path.memory, "auto_facts",
                        lambda limit=50: list(reversed(rows)))
    monkeypatch.setattr(fast_path.memory, "recent_memories",
                        lambda limit=100: [])
    answer = fast_path.recall_answer("ana saken feen w ba7eb lon eh?")
    assert answer and "حدايق حلوان" in answer and "الأخضر" in answer


def test_chat_endpoint_answers_franco_without_a_model(client):
    response = client.post("/api/chat", json={
        "message": "enta meen w meen elly 3amalak?"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "deterministic" and body["tool"] == "identity"
    assert "أنا X AI" in body["answer"] and "يوسف" in body["answer"]

    response = client.post("/api/chat", json={"message": "e7seb 12 fe 3"})
    assert response.status_code == 200, response.text
    assert "36" in response.json()["answer"]


def test_provider_prompt_and_reply_budget_understand_franco():
    assert "3ayez" in providers.SYSTEM_PROMPT
    assert "delwa2ty" in providers.SYSTEM_PROMPT
    assert "تتساب حرفيًا" in providers.SYSTEM_PROMPT
    short = [{"role": "user", "content": "ezayak?"}]
    detail = [{"role": "user", "content": "eshra7ly el mawdoo3 beltafsil"}]
    assert providers.reply_budget(detail) > providers.reply_budget(short)
    # Cleanup still leaves technical terms and identifiers alone.
    out = providers.clean_reply(
        "تمام، الـ API شغال واسم الدالة `get_user_name` زي ما هو النهارده")
    assert "API" in out and "`get_user_name`" in out


def test_layer_is_fast_enough_for_every_turn():
    started = time.monotonic()
    for case in CASES:
        egyptian.prompt_note(case["input"], case.get("history"))
    assert time.monotonic() - started < 2.0
