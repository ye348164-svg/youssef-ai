"""Lesson relevance: a lesson reaches the prompt only when it is about the message.

The bug this pins is the memory bug one table over. ``app/memory.py`` was given
a real relevance gate (content words, a coverage floor, a cap, an empty result
instead of padding). ``app/lessons.py`` still ORed every word of the message in
its match expression with no floor at all, so a question about the capital of
Japan arrived at the model with two lessons about a failed ``workspace_read``
from an earlier run.

What is proven here:
* the exact failing case, with the lesson captured through the executor's own
  path: the Japan question carries no lesson and no memory section at all;
* a lesson that really is about the message still reaches the prompt;
* a message that shares only stopwords with a lesson carries none;
* one generic word ("file", "task") does not drag a lesson in;
* the lessons section cap and the whole-prompt budget still hold;
* the report says how many lessons were considered and how many were kept;
* a promoted rule still outranks a hint inside the gate;
* the no-index fallback is gated the same way;
* memories and lessons go through one implementation, not two.
"""

import inspect
import uuid

import pytest

from app import lessons, memory, prompt_assembly, relevance
from app.tools.executor import ExecutionRequest, ToolExecutor
from app.tools.registry import build_default_registry

JAPAN = "What is the capital of Japan? Answer in one word."


@pytest.fixture(autouse=True)
def _database(client):
    """Every test here needs the schema; the client fixture is what creates it."""
    return client


def _token(prefix: str = "زرقش") -> str:
    """One word that appears in exactly one lesson, so a search can be exact."""
    return prefix + uuid.uuid4().hex[:8]


def _lesson_section(report: dict) -> dict:
    return next(section for section in report["sections"] if section["name"] == "lessons")


def _lesson_lines(system: str) -> list[str]:
    """The lesson lines the prompt actually carries, as the model would read them."""
    if prompt_assembly.LESSONS_HEADER not in system:
        return []
    block = system.split(prompt_assembly.LESSONS_HEADER, 1)[1]
    return [line for line in block.splitlines() if line.startswith("- (")]


# ------------------------------------------------------- the exact failure
def test_the_japan_question_carries_no_lesson_after_a_workspace_read_failure():
    """The case from the memory-relevance run, with the lesson captured for real.

    The lesson is written by the executor's own failure path, not by hand: a
    ``workspace_read`` of a file that does not exist. That is the row that used
    to follow a question about Japan into the prompt.
    """
    result = ToolExecutor(build_default_registry()).execute(
        ExecutionRequest(tool="workspace_read", args={"path": "missing-japan.txt"}, actor="test")
    )
    assert result.ok is False
    # the lesson is identified by its source reference, not by the words of the
    # sentence: the sentence is Arabic now, the reference is the stable fact
    captured = [item for item in lessons.list_lessons(limit=200)
                if str(item["source_ref"]).startswith("tool:workspace_read:")]
    assert captured, "the failed read did not write a lesson at all"
    lesson_id = captured[0]["id"]

    built = prompt_assembly.assemble(JAPAN)
    system = built["system"]

    assert prompt_assembly.LESSONS_HEADER not in system, "a lesson section reached a question about Japan"
    assert captured[0]["trigger"] not in system
    assert _lesson_lines(system) == []
    assert prompt_assembly.USER_HEADER not in system, "a memory section reached it as well"

    section = _lesson_section(built["report"])
    assert section["kept"] == 0
    assert section["items"] == 0
    assert section["chars"] == 0
    assert section["min_coverage"] == lessons.select(JAPAN, [], cap=3)["min_coverage"]

    assert lessons.retrieve(JAPAN)["items"] == []
    assert lessons.render(JAPAN)["text"] == ""
    # The lesson is still stored and still readable: this is a gate, not a delete.
    assert lessons.get(lesson_id) is not None


def test_the_prompt_report_says_how_many_lessons_were_considered_and_kept():
    marker = _token("تقرير")
    good = f"{marker} alpha beta gamma delta"
    lessons.capture(
        f"{good} the folder was read-only",
        f"{good} check the folder permissions first",
        source_kind="tool_failure",
    )
    # A lesson the search will find (it shares one word) but the gate will refuse.
    partial = f"{marker} something else entirely"
    lessons.capture(
        partial,
        f"{partial} do the other thing",
        source_kind="tool_failure",
    )

    report = lessons.render(f"{marker} alpha beta gamma delta")
    assert report["considered"] >= 2, "both lessons share the rare word, so both were candidates"
    assert report["kept"] == 1, "only the lesson that covers the message is kept"
    assert report["min_coverage"] == lessons.select("x", [], cap=3)["min_coverage"]
    assert marker in report["text"]

    section = _lesson_section(prompt_assembly.assemble(f"{marker} alpha beta gamma delta")["report"])
    assert section["considered"] >= 2
    assert section["kept"] == 1
    assert section["min_coverage"] == report["min_coverage"]


# --------------------------------------------------- relevance still works
def test_a_lesson_that_genuinely_matches_is_still_injected():
    marker = _token("درس")
    lessons.capture(
        f"workspace_write failed on {marker}: the folder is read-only",
        f"check the permissions of {marker} before writing again",
        wrong=f"path=readonly-{marker}.txt",
        source_kind="tool_failure",
    )
    message = f"the folder {marker} is read-only again, what do I do?"
    built = prompt_assembly.assemble(message)
    lines = _lesson_lines(built["system"])
    assert any(marker in line for line in lines), lines
    assert _lesson_section(built["report"])["kept"] >= 1


def test_an_arabic_question_that_matches_a_lesson_still_gets_it():
    marker = _token("مفتاح")
    lessons.capture(
        f"فشل قراءة الملف {marker}: الملف مش موجود",
        f"اتأكد من مسار الملف {marker} قبل القراءة",
        source_kind="tool_failure",
    )
    assert any(marker in item["trigger"] for item in lessons.retrieve(f"ايه مشكلة الملف {marker}؟")["items"])


# ------------------------------------------------- only stopwords in common
def test_a_message_sharing_only_stopwords_with_a_lesson_carries_none():
    lessons.capture(
        "the agent answered in English",
        "answer in the language the user wrote in",
        source_kind="user_correction",
    )
    # Every content word of these questions ("الموضوع", "موضوع") is absent from
    # the lesson; what they share with it is only "the", "in", "هو", "ده".
    for question in ("هو ده ايه في الموضوع؟", "what is this about?", "من في على اللي هو"):
        assert lessons.retrieve(question)["items"] == [], question
        assert prompt_assembly.LESSONS_HEADER not in prompt_assembly.assemble(question)["system"], question


def test_a_question_made_only_of_stopwords_says_so():
    found = lessons.retrieve("من في على اللي هو")
    assert found["engine"] == "no-content-words"
    assert found["items"] == []
    assert found["tokens"] == []
    assert found["considered"] == 0


# --------------------------------------- one generic word is not a topic
def test_a_generic_word_alone_does_not_inject_a_lesson():
    """A lesson about a locked file is not about every message that says "file"."""
    lessons.capture(
        "workspace_write failed: the file is locked",
        "check the file permissions before writing",
        wrong="task=7",
        source_kind="tool_failure",
    )
    message = "open the file and start the task for the new project"
    found = lessons.retrieve(message)
    assert found["considered"] >= 1, "the lesson is a candidate: it does share a word"
    assert found["kept"] == 0, found["items"]
    assert prompt_assembly.LESSONS_HEADER not in prompt_assembly.assemble(message)["system"]


# ------------------------------------------------------------- the caps
def test_the_lessons_section_cap_holds_with_the_gate_on():
    marker = _token("سقف")
    for index in range(6):
        lessons.capture(
            f"{marker} lesson {index} about the same subject",
            f"{marker} do this instead {index} " + ("و" * 120),
            source_kind="tool_failure",
        )
    block = lessons.render(f"{marker} lesson about the same subject", char_cap=260)
    assert block["chars"] <= 260
    assert block["cap"] == 260
    assert len(block["used_ids"]) <= lessons.RETRIEVE_LIMIT
    assert block["dropped"] >= 1
    assert block["considered"] >= 6
    assert block["kept"] == len(block["used_ids"])


def test_the_whole_prompt_budget_holds_with_the_gate_on():
    marker = _token("ميزانيه")
    for index in range(10):
        lessons.capture(
            f"{marker} lesson {index}",
            f"{marker} do the other thing {index} " + ("ط" * 300),
            source_kind="tool_failure",
        )
    built = prompt_assembly.assemble(f"{marker} lesson", history=[
        {"role": "user", "content": "س" * 3000},
        {"role": "assistant", "content": "ج" * 3000},
    ])
    report = built["report"]
    assert report["system_chars"] == len(built["system"])
    assert report["system_chars"] <= report["system_cap"] == prompt_assembly.TOTAL_SYSTEM_CAP
    for section in report["sections"]:
        if section["name"] in ("base", "user_context", "lessons"):
            assert section["chars"] <= section["cap"]


# ------------------------------------------------------- rules before hints
def test_a_promoted_rule_still_outranks_a_hint_inside_the_gate():
    marker = _token("اولويه")
    rule = lessons.capture(
        f"{marker} alpha beta the agent guessed the path",
        f"{marker} alpha beta ask for the path instead",
        source_kind="user_correction",
        confirmed=True,
    )
    hint = lessons.capture(
        f"{marker} alpha beta gamma delta the agent was too long",
        f"{marker} alpha beta gamma delta keep it short",
        source_kind="tool_failure",
    )
    assert rule["status"] == lessons.RULE and hint["status"] == lessons.HINT

    items = lessons.retrieve(f"{marker} alpha beta gamma delta")["items"]
    ids = [item["id"] for item in items]
    assert rule["id"] in ids and hint["id"] in ids, ids
    # The rule covers less of the message and still comes first: that is the
    # priority rule, applied to what survived the gate.
    assert ids[0] == rule["id"], items


# -------------------------------------------------------- the fallback scan
def test_the_fallback_scan_is_gated_the_same_way(monkeypatch):
    marker = _token("بديل")
    lessons.capture(
        f"workspace_read failed on {marker}",
        f"check the path {marker} first",
        source_kind="tool_failure",
    )
    monkeypatch.setitem(lessons._FTS_STATE, "available", False)

    found = lessons.retrieve(JAPAN)
    assert found["engine"] == "substring"
    assert found["items"] == []
    assert prompt_assembly.LESSONS_HEADER not in prompt_assembly.assemble(JAPAN)["system"]

    matched = lessons.retrieve(f"workspace read failed on {marker}")
    assert matched["engine"] == "substring"
    assert any(marker in item["trigger"] for item in matched["items"]), matched["items"]


# ------------------------------------------------------- one implementation
def test_memories_and_lessons_go_through_one_gate():
    """A second copy of the gate is how this bug happened the first time."""
    import app.lessons as lessons_module
    import app.memory as memory_module

    assert memory_module.select is relevance.select
    assert lessons_module.select is relevance.select
    for module in (memory_module, lessons_module):
        source = inspect.getsource(module)
        assert "def coverage" not in source, f"{module.__name__} has its own coverage measure"
        assert "STOPWORDS = frozenset" not in source, f"{module.__name__} has its own stopwords"

    # And both really apply it: the same rule, the same verdict on the same text.
    stored, asked, unrelated, other = (_token("مشترك") for _ in range(4))
    text = f"{stored} the folder was read-only"
    lessons.capture(text, f"{stored} check the permissions", source_kind="tool_failure")
    memory.add_memory(text)
    # Two content words, one of them stored: half the message, so it is kept.
    assert lessons.retrieve(f"{stored} {asked}")["kept"] == 1
    assert memory.find_relevant(f"{stored} {asked}")["kept"] == 1
    # Two content words, neither of them stored: nothing is kept, in both.
    assert lessons.retrieve(f"{unrelated} {other}")["kept"] == 0
    assert memory.find_relevant(f"{unrelated} {other}")["kept"] == 0
