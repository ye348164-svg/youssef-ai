"""Memory relevance: a memory reaches the prompt only when it is about the message.

The bug this pins (acceptance row R24): retrieval took the top five whatever they
were, and the newest four when the search matched nothing. The FTS query ORed
every word longer than one character, so "is", "the" and "في" matched almost any
stored memory, and a question about the capital of Japan arrived at the model
with a garage door code attached to it.

What is proven here:
* the exact failing question carries no memory at all, and says so in the report;
* a question that really is about a stored fact still gets that fact;
* an Arabic question that shares only stopwords gets nothing;
* the count cap and the character cap hold;
* one shared rare word does not drag in the memories that share nothing;
* the coverage floor is a setting, not a constant buried in the code;
* the no-index fallback is gated the same way, so a broken index is not a way
  back to the old behaviour.
"""

import uuid

import pytest

from app import config, memory, prompt_assembly, user_context


@pytest.fixture(autouse=True)
def _database(client):
    """Every test here needs the schema; the client fixture is what creates it."""
    return client


def _token(prefix: str = "زرقش") -> str:
    """One word that appears in exactly one memory, so a search can be exact."""
    return prefix + uuid.uuid4().hex[:8]


def _context_lines(system: str) -> list[str]:
    """The memory lines the prompt actually carries, as the model would read them."""
    if prompt_assembly.USER_HEADER not in system:
        return []
    block = system.split(prompt_assembly.USER_HEADER, 1)[1]
    block = block.split("[[SECTION:lessons", 1)[0]
    return [line for line in block.splitlines() if line.startswith("- [")]


def _section(report: dict, name: str) -> dict:
    return next(section for section in report["sections"] if section["name"] == name)


# ------------------------------------------------------- the exact failure
def test_the_japan_question_carries_no_memory():
    """Acceptance R24, pinned: nothing stored here is about Japan."""
    memory.add_memory("My school starts at eight in the morning.")
    memory.add_memory("The garage door code is 4417 and the plumber is called Adel.")
    memory.add_memory("مهمة الوكيل: اكتب في acceptance_r08.txt: القاهرة هي العاصمة.")
    # The newest memory of all, which the old fallback would have injected.
    memory.add_memory("أنا بحب القهوة السادة في الصبح.")

    question = "What is the capital of Japan? Answer in one word."
    built = prompt_assembly.assemble(question)
    system = built["system"]

    assert "4417" not in system, "the garage code reached a question about Japan"
    assert "Adel" not in system, "the plumber's name reached a question about Japan"
    assert "school starts" not in system, "an unrelated English fact reached the prompt"
    assert "acceptance_r08" not in system, "an unrelated task memory reached the prompt"
    assert "القهوة" not in system, "the newest memory was injected because it was newest"
    assert _context_lines(system) == []
    assert prompt_assembly.USER_HEADER not in system, "an empty section must not be printed"

    section = _section(built["report"], "user_context")
    assert section["kept"] == 0
    assert section["items"] == 0
    assert section["chars"] == 0

    assert memory.retrieve_memories(question) == []
    assert memory.find_relevant(question)["results"] == []


def test_the_prompt_report_says_what_was_considered_and_kept():
    question = "What is the capital of Japan? Answer in one word."
    section = _section(prompt_assembly.assemble(question)["report"], "user_context")
    assert "considered" in section and "kept" in section
    assert section["kept"] == 0
    assert section["min_coverage"] == config.MEMORY_MIN_COVERAGE

    marker = _token("تقرير")
    memory.add_memory(f"رقم الملف هو {marker}")
    asked = prompt_assembly.assemble(f"ايه رقم الملف {marker}؟")
    section = _section(asked["report"], "user_context")
    assert section["considered"] >= 1
    assert section["kept"] == 1
    assert marker in asked["system"]


# --------------------------------------------------- relevance still works
def test_a_question_that_matches_a_memory_still_gets_it():
    memory.add_memory("My school starts at eight in the morning.")
    built = prompt_assembly.assemble("When does my school start?")
    lines = _context_lines(built["system"])
    assert any("school starts at eight" in line for line in lines), lines
    assert _section(built["report"], "user_context")["kept"] == 1


def test_a_plural_or_verb_ending_does_not_hide_a_memory():
    marker = _token("مدرسه")
    text = f"My school {marker} starts at eight in the morning."
    memory.add_memory(text)
    found = memory.retrieve_memories(f"when does the {marker} start")
    assert text in found, found
    kept = [item for item in memory.find_relevant(f"when does the {marker} start")["results"]
            if item["content"] == text]
    assert kept and kept[0]["coverage"] == 1.0, "the prefix match counts as a full word"


def test_an_arabic_question_that_matches_a_memory_still_gets_it():
    marker = _token("مفتاح")
    text = f"كود الجراج هو {marker} والسباك اسمه عادل"
    memory.add_memory(text)
    assert any(marker in item for item in memory.retrieve_memories(f"ايه كود الجراج {marker}؟"))


# ------------------------------------------------- only stopwords in common
def test_an_arabic_question_sharing_only_stopwords_retrieves_nothing():
    memory.add_memory("بحب القهوة السادة جدا في الصبح")
    memory.add_memory("مهمة الوكيل: اكتب في acceptance_r08.txt")
    question = "هو ده ايه في الموضوع؟"
    assert memory.retrieve_memories(question) == []
    built = prompt_assembly.assemble(question)
    assert _context_lines(built["system"]) == []
    assert _section(built["report"], "user_context")["kept"] == 0


def test_a_question_made_only_of_stopwords_says_so():
    found = memory.find_relevant("من في على اللي هو")
    assert found["engine"] == "no-content-words"
    assert found["results"] == []
    assert found["tokens"] == []
    assert memory.retrieve_memories("من في على اللي هو") == []


# ------------------------------------------------------------- the caps
def test_the_number_of_memories_is_capped():
    marker = _token("سقف")
    for _ in range(6):
        # Each one is a different sentence (a near-duplicate would be refused on
        # purpose) that shares the one rare word with the question.
        memory.add_memory(f"ملاحظة عن {marker} بخصوص {_token('عنصر')}")
    found = memory.find_relevant(marker)
    assert found["considered"] == 6
    assert found["kept"] == config.MEMORY_RETRIEVAL_LIMIT
    assert len(memory.retrieve_memories(marker)) == config.MEMORY_RETRIEVAL_LIMIT

    built = prompt_assembly.assemble(marker)
    lines = _context_lines(built["system"])
    assert len(lines) == config.MEMORY_RETRIEVAL_LIMIT


def test_the_characters_of_memories_are_capped(monkeypatch):
    monkeypatch.setattr(config, "MEMORY_MAX_CHARS", 60)
    marker = _token("حروف")
    memory.add_memory(f"سطر طويل {marker} " + ("ط" * 400))
    block = user_context.render(marker, char_cap=800)
    assert block["chars"] <= 60
    assert block["cap"] == 60, "the smaller of the section cap and the memory cap wins"
    assert block["dropped"] >= 1
    assert marker not in block["text"]


# -------------------------------------- one rare word does not drag in four
def test_one_shared_rare_word_does_not_drag_in_unrelated_memories():
    for _ in range(4):
        memory.add_memory(f"The answer is not written down anywhere, about {_token('topic')}.")
    marker = _token("عادل")
    memory.add_memory(f"The plumber is called {marker} and he has the code.")

    found = memory.find_relevant(f"What is {marker}?")
    assert found["kept"] == 1, found["results"]
    assert found["results"][0]["content"].endswith("he has the code.")
    assert found["results"][0]["coverage"] == 1.0
    assert len(memory.retrieve_memories(f"What is {marker}?")) == 1


# ------------------------------------------------------- the floor is a knob
def test_the_coverage_floor_is_a_setting(monkeypatch):
    marker = _token("نسبه")
    memory.add_memory(f"My school {marker} starts at eight in the morning.")
    question = f"school {marker} Japan"

    # Half of the content words: kept at the default floor, refused at a strict one.
    monkeypatch.setattr(config, "MEMORY_MIN_COVERAGE", 0.5)
    assert len(memory.retrieve_memories(question)) == 1
    monkeypatch.setattr(config, "MEMORY_MIN_COVERAGE", 1.0)
    assert memory.retrieve_memories(question) == []

    # And a floor of zero still refuses a memory that shares no content word at all.
    monkeypatch.setattr(config, "MEMORY_MIN_COVERAGE", 0.0)
    assert memory.retrieve_memories("What is the capital of Japan?") == []


# -------------------------------------------------------- the fallback scan
def test_the_fallback_scan_is_gated_the_same_way(monkeypatch):
    marker = _token("بديل")
    memory.add_memory(f"My school {marker} starts at eight in the morning.")
    monkeypatch.setitem(memory._FTS_STATE, "available", False)

    assert memory.retrieve_memories("What is the capital of Japan?") == []
    assert memory.find_relevant("What is the capital of Japan?")["engine"] == "substring"
    found = memory.retrieve_memories(f"when does {marker}")
    assert len(found) == 1 and marker in found[0]


def test_the_query_is_still_data_and_not_syntax():
    marker = _token("رمز")
    memory.add_memory(f"سطر {marker} محفوظ")
    found = memory.retrieve_memories(f'{marker}" OR NEAR(* ^ -')
    assert any(marker in item for item in found)
