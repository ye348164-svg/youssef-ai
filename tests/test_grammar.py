"""The plan grammar: what it admits, what it refuses, and that it follows the registry.

These tests need to know what a grammar *admits*, not what a model happened to
sample, so they match text against the grammar with the small interpreter in
``tests/gbnf.py``. Two directions are checked for every sample:

* the grammar admits it, and
* the planner's own ``parse`` accepts it,

because the promise the change makes is that the grammar is never wider than the
gate. Where the grammar refuses something the parser would accept, that is
allowed on purpose (a narrower grammar still cannot produce a malformed plan),
and the reason is written down in docs/constrained-decoding.md.
"""

import json

import pytest

from app.agent.grammar import (
    GrammarError,
    build_plan_grammar,
    build_plan_schema,
    grammar_notes,
    required_arguments,
)
from app.agent.llm_planner import LLMPlanner
from app.tools.base import TIER_READ_ONLY, Tool
from app.tools.registry import ToolRegistry, build_default_registry
from app.tools.workspace import WORKSPACE_TOOLS
from gbnf import accepts

LIMIT = 5


def _plan(*steps) -> str:
    return json.dumps({"steps": list(steps)}, ensure_ascii=False)


def _grammar(registry=None, limit: int = LIMIT) -> str:
    return build_plan_grammar(registry if registry is not None else build_default_registry(), limit)


def _echo_tool() -> Tool:
    def echo(text: str):
        return {"text": text}

    return Tool(
        name="echo_text",
        description="ارجع النص زي ما هو.",
        params={"text": "النص المطلوب رجوعه"},
        func=echo,
        tier=TIER_READ_ONLY,
    )


# ------------------------------------------------------------ the interpreter
def test_the_interpreter_admits_and_refuses_a_tiny_grammar():
    """The checks below mean nothing if the matcher says yes to everything."""
    grammar = 'root ::= "a" ( "b" | "c" )* "d"?'
    assert accepts(grammar, "a")
    assert accepts(grammar, "abcbd")
    assert not accepts(grammar, "abce")
    assert not accepts(grammar, "x")


def test_the_interpreter_reads_character_classes_and_repetition():
    grammar = 'root ::= [a-z]+ ":" [^0-9]?'
    assert accepts(grammar, "abc:")
    assert accepts(grammar, "abc:x")
    assert not accepts(grammar, "abc:1")
    assert not accepts(grammar, "ABC:")


# ----------------------------------------------------------------- generation
def test_every_registered_tool_is_in_the_language():
    registry = build_default_registry()
    grammar = _grammar(registry)
    for name in registry.names():
        assert f'\\"{name}\\""' in grammar, f"{name} is registered but the grammar cannot emit it"
    for name in registry.names():
        plan = _plan({"action": "tool", "tool": name, "args": _minimal_args(registry, name)})
        assert accepts(grammar, plan), f"the grammar refuses a step that names {name}"


def _minimal_args(registry, name: str) -> dict:
    """The smallest argument object the planner would accept for this tool."""
    tool = registry.get(name)
    properties = tool.json_schema().get("properties") or {}
    required = required_arguments(tool)
    values = {}
    # In the order the tool declares them: the grammar fixes the order of the keys,
    # which is narrower than the parser and is the price of a small grammar.
    for key, spec in properties.items():
        if key not in required:
            continue
        declared = spec.get("type")
        values[key] = {"string": "x", "integer": 1, "number": 1.5, "boolean": True}.get(declared, "x")
    return values


def test_the_grammar_is_stable_for_the_same_registry():
    """A grammar that changed between two calls would make a cached one a lie."""
    assert _grammar() == _grammar()


def test_the_grammar_stays_small():
    """Prefill cost is the reason to keep it small: a 0.5B model has little context.

    The ceiling is deliberately loose (it is a tripwire for an explosion, not a
    target). The current registry generates about 15.5KB with the practical + creation tool set at the
    default step limit.
    """
    grammar = build_plan_grammar(build_default_registry(), 10)
    assert len(grammar) < 16500, f"the grammar grew to {len(grammar)} bytes"
    assert grammar.count("::=") < 80, f"the grammar grew to {grammar.count('::=')} rules"


# -------------------------------------------------- what it admits, and parsing
SAMPLES = [
    # arithmetic, and an answer that shows the last result
    _plan(
        {"action": "tool", "tool": "calculator", "args": {"expression": "12*8"}, "description": "احسب"},
        {"action": "answer", "description": "النتيجة: {{prev}}"},
    ),
    # a listing of the workspace root: args is {} on purpose
    _plan({"action": "tool", "tool": "workspace_list", "args": {}, "description": "اعرض"}),
    # a listing of a subfolder
    _plan({"action": "tool", "tool": "workspace_list", "args": {"path": "notes"}, "description": "اعرض"}),
    # a read
    _plan({"action": "tool", "tool": "workspace_read", "args": {"path": "notes.txt"}, "description": "اقرا"}),
    # a write, which needs approval: the grammar admits it, the gate stops it
    _plan(
        {"action": "tool", "tool": "workspace_write", "args": {"path": "note.txt", "content": "مرحبا"}, "description": "اكتب"}
    ),
    # a write that also names the optional argument
    _plan(
        {
            "action": "tool",
            "tool": "workspace_write",
            "args": {"path": "a.txt", "content": "x", "overwrite": False},
            "description": "اكتب",
        }
    ),
    # an answer with no tool at all
    _plan({"action": "answer", "description": "مفيش أداة مناسبة"}),
    # an answer with no description
    _plan({"action": "answer"}),
    # the shell tool, with its optional timeout
    _plan({"action": "tool", "tool": "shell_run", "args": {"command": "ls", "timeout_seconds": 3}}),
    # whitespace between tokens is not a mistake
    '{ "steps" : [ { "action" : "answer" , "description" : "تم" } ] }',
]


@pytest.mark.parametrize("plan", SAMPLES)
def test_an_admitted_plan_is_one_the_planner_accepts(plan):
    """The promise: nothing the grammar admits can be refused by the gate."""
    grammar = _grammar()
    assert accepts(grammar, plan), "the grammar should admit this plan"
    steps = LLMPlanner(registry=build_default_registry()).parse(plan, LIMIT)
    assert steps, "the planner should turn this plan into steps"


REFUSED = {
    "an unknown tool": _plan({"action": "tool", "tool": "shell", "args": {"cmd": "rm -rf /"}}),
    "a field the step does not have": _plan({"action": "answer", "description": "تم", "command": "whoami"}),
    "an argument of the wrong type": _plan(
        {"action": "tool", "tool": "workspace_write", "args": {"path": "a.txt", "content": 5}}
    ),
    "a missing required argument": _plan({"action": "tool", "tool": "workspace_read", "args": {}}),
    "an answer that carries a tool": _plan({"action": "answer", "tool": "calculator", "args": {}}),
    "an action that is neither tool nor answer": _plan({"action": "run", "description": "تم"}),
    "an empty plan": _plan(),
    "a listing path that means the root": _plan(
        {"action": "tool", "tool": "workspace_list", "args": {"path": "."}, "description": "اعرض"}
    ),
    "a fenced reply": "```json\n" + _plan({"action": "answer", "description": "تم"}) + "\n```",
    "prose around the JSON": "Here is the plan: " + _plan({"action": "answer", "description": "تم"}),
    "an extra top-level field": json.dumps({"steps": [{"action": "answer"}], "note": "x"}),
    "a step that is not an object": json.dumps({"steps": ["answer"]}),
}


@pytest.mark.parametrize("case", sorted(REFUSED))
def test_a_malformed_plan_is_not_in_the_language(case):
    assert not accepts(_grammar(), REFUSED[case]), f"the grammar admits {case}"


def test_more_steps_than_the_limit_is_not_in_the_language():
    """The parser caps the step count, so the grammar caps it too."""
    grammar = _grammar(limit=2)
    two = _plan({"action": "answer", "description": "أ"}, {"action": "answer", "description": "ب"})
    three = _plan(
        {"action": "answer", "description": "أ"},
        {"action": "answer", "description": "ب"},
        {"action": "answer", "description": "ج"},
    )
    assert accepts(grammar, two)
    assert not accepts(grammar, three)


def test_the_optional_argument_may_be_left_out():
    grammar = _grammar()
    without = _plan({"action": "tool", "tool": "shell_run", "args": {"command": "ls"}})
    with_it = _plan({"action": "tool", "tool": "shell_run", "args": {"command": "ls", "timeout_seconds": 2}})
    assert accepts(grammar, without) and accepts(grammar, with_it)


# --------------------------------------------------- the grammar follows the registry
def test_a_new_tool_enters_the_grammar_without_editing_it():
    """Register a tool and the grammar admits it, with no change to the grammar code."""
    registry = build_default_registry()
    before = _grammar(registry)
    new_tool = _echo_tool()
    registry.register(new_tool)
    after = _grammar(registry)

    plan = _plan({"action": "tool", "tool": "echo_text", "args": {"text": "مرحبا"}, "description": "ردد"})
    assert not accepts(before, plan), "the old grammar must not admit a tool that did not exist"
    assert accepts(after, plan), "registering a tool must put it in the language"
    assert LLMPlanner(registry=registry).parse(plan, LIMIT)[0].tool == "echo_text"


def test_a_removed_tool_leaves_the_grammar():
    """Unregister a tool and the grammar refuses it, so the two cannot drift."""
    registry = ToolRegistry()
    for tool in WORKSPACE_TOOLS:
        registry.register(tool)
    grammar = _grammar(registry)

    calculator = _plan({"action": "tool", "tool": "calculator", "args": {"expression": "2+2"}})
    listing = _plan({"action": "tool", "tool": "workspace_list", "args": {}})
    assert not accepts(grammar, calculator), "the grammar still admits a tool the registry no longer holds"
    assert accepts(grammar, listing)


def test_the_grammar_refuses_every_tool_the_registry_does_not_hold():
    registry = build_default_registry()
    grammar = _grammar(registry)
    for name in ("shell", "bash", "python", "write_file", "delete_file"):
        if registry.has(name):
            continue
        plan = _plan({"action": "tool", "tool": name, "args": {}})
        assert not accepts(grammar, plan), f"the grammar admits {name}, which is not registered"


def test_an_argument_the_tool_does_not_declare_is_refused():
    grammar = _grammar()
    plan = _plan({"action": "tool", "tool": "calculator", "args": {"expression": "2+2", "code": "x"}})
    assert not accepts(grammar, plan)


# --------------------------------------------------------------- the JSON schema
def test_the_schema_and_the_grammar_describe_the_same_tools():
    registry = build_default_registry()
    schema = build_plan_schema(registry, LIMIT)
    variants = schema["properties"]["steps"]["items"]["oneOf"]
    tool_variants = [variant for variant in variants if variant["properties"]["action"]["enum"] == ["tool"]]
    named = sorted(variant["properties"]["tool"]["enum"][0] for variant in tool_variants)
    assert named == registry.names()
    assert schema["required"] == ["steps"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["steps"]["maxItems"] == LIMIT
    for variant in tool_variants:
        name = variant["properties"]["tool"]["enum"][0]
        tool = registry.get(name)
        expected = sorted(required_arguments(tool))
        assert sorted(variant["properties"]["args"]["required"]) == expected
        assert variant["properties"]["args"]["additionalProperties"] is False


def test_the_schema_states_the_answer_variant_without_a_tool():
    schema = build_plan_schema(build_default_registry(), LIMIT)
    variants = schema["properties"]["steps"]["items"]["oneOf"]
    answer = next(variant for variant in variants if variant["properties"]["action"]["enum"] == ["answer"])
    assert "tool" not in answer["properties"] and "args" not in answer["properties"]


# ------------------------------------------------------------------- the notes
def test_the_notes_name_what_the_grammar_cannot_express():
    notes = grammar_notes(build_default_registry(), LIMIT)
    assert any("workspace folder's own name" in note for note in notes)


def test_a_registry_that_cannot_be_expressed_raises_instead_of_guessing():
    class Broken(ToolRegistry):
        def names(self):
            return ["not a tool name"]

    with pytest.raises(GrammarError):
        build_plan_grammar(Broken(), LIMIT)
