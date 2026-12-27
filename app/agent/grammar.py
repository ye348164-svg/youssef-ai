"""The plan grammar, generated from the tool registry.

A grammar makes the wrong answer impossible instead of expensive: with it in the
request, every token that would break the JSON, invent a tool name, or send an
argument of the wrong type is never sampled. That matters most on a phone, where
one generation can take a minute and a malformed answer costs a second one.

Two things are generated here, from the same declarations the executor enforces
(``Tool.json_schema()``, the required arguments, the tool tiers):

* ``build_plan_grammar`` - GBNF, for engines that take a grammar (llama.cpp,
  and anything that passes the field through).
* ``build_plan_schema`` - a JSON schema, for engines that only take a schema
  (Ollama's ``format``) and compile it to a grammar themselves.

Neither is written by hand, because a hand-written grammar drifts from the
registry the first time a tool is added: it then either refuses a valid plan or
admits one the planner will throw away.

The promise is one-directional on purpose: **every string the grammar admits is
a plan ``LLMPlanner.parse`` accepts**. The grammar is allowed to be narrower than
the parser (it fixes the order of the keys, and it drops optional arguments it
cannot enumerate), never wider. ``tests/test_grammar.py`` holds both halves of
that promise with a GBNF interpreter, so neither side can move without a test
failing.
"""

import json
from itertools import combinations

from ..tools.base import TIER_DESTRUCTIVE, ToolError

# Arguments a tool will accept a default for, but that a real request always
# supplies. Leaving them out produces an empty file, which is worse than a
# refusal. The planner's prompt and the grammar read this same set, so the two
# cannot disagree about what a required argument is.
SEMANTICALLY_REQUIRED = frozenset({"path", "content", "expression", "url", "query", "name", "data", "title"})

# Above this many optional arguments the grammar carries one canonical order
# instead of every subset: 2**n alternatives stop being worth their size, and a
# plan that names an optional argument out of order is rare next to that cost.
MAX_OPTIONAL_SUBSETS = 4

# The step ceiling the planner enforces. The grammar takes the real limit as an
# argument; this is only the default.
DEFAULT_MAX_STEPS = 10


class GrammarError(Exception):
    """The registry cannot be expressed as a grammar, and saying so is better than guessing."""


def workspace_root_name() -> str:
    """The workspace folder's own name, which is never a valid listing path."""
    from pathlib import Path

    from .. import config

    return Path(str(config.WORKSPACE_DIR)).name or "workspace"


# --------------------------------------------------------------------- GBNF text
def _literal(text: str) -> str:
    """One GBNF literal that matches exactly ``text``."""
    out = ['"']
    for character in text:
        if character == '"':
            out.append('\\"')
        elif character == "\\":
            out.append("\\\\")
        elif character == "\n":
            out.append("\\n")
        elif character == "\r":
            out.append("\\r")
        elif character == "\t":
            out.append("\\t")
        elif ord(character) < 0x20:
            out.append("\\x%02x" % ord(character))
        else:
            out.append(character)
    out.append('"')
    return "".join(out)


def _json_string(text: str) -> str:
    """A GBNF literal for the JSON string ``text`` (quotes included)."""
    return _literal(json.dumps(text, ensure_ascii=False))


def _rule_name(*parts: str) -> str:
    """A GBNF rule name: letters, digits and hyphens only."""
    cleaned = "-".join(part for part in parts if part)
    return "".join(character if (character.isalnum() or character == "-") else "-" for character in cleaned)


# The rules every plan shares. They are emitted before the generated ones so a
# reader sees the JSON skeleton first and the tool-specific parts after it.
_BASE_RULES: list[tuple[str, str]] = [
    ("ws", r"[ \t\n\r]*"),
    ("string", r'"\"" string-char* "\""'),
    ("string-char", r'[^"\\\x00-\x1f] | "\\" string-escape'),
    ("string-escape", r'["\\/bfnrt] | "u" hex hex hex hex'),
    ("hex", "[0-9a-fA-F]"),
    ("integer", r'"-"? integer-body'),
    ("integer-body", r'"0" | [1-9] [0-9]*'),
    ("number", r'integer ( "." [0-9]+ )? ( [eE] [-+]? [0-9]+ )?'),
    ("boolean", '"true" | "false"'),
    ("null", '"null"'),
    ("any-value", "object | array | string | number | boolean | null"),
    ("array", r'"[" ws ( any-value ( ws "," ws any-value )* )? ws "]"'),
    ("object", r'"{" ws ( member ( ws "," ws member )* )? ws "}"'),
    ("member", 'string ws ":" ws any-value'),
]


class _Rules:
    """The rules of one grammar, in the order they were added."""

    def __init__(self) -> None:
        self._rules: dict[str, str] = {}
        self.notes: list[str] = []

    def add(self, name: str, body: str) -> str:
        if name in self._rules and self._rules[name] != body:
            raise GrammarError(f"rule {name} was defined twice with different bodies")
        self._rules[name] = body
        return name

    def get(self, name: str) -> str:
        return self._rules[name]

    def text(self, root: str = "root") -> str:
        lines = [f"{name} ::= {body}" for name, body in self._rules.items()]
        return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ value rules
_JSON_TYPE_RULES = {
    "string": "string",
    "integer": "integer",
    "number": "number",
    "boolean": "boolean",
    "array": "array",
    "object": "object",
    "null": "null",
}


def _value_reference(rules: _Rules, spec: dict, owner: str) -> str:
    """The rule that matches one property value, emitted if it needs its own rule.

    An ``enum`` wins over the type: it is the only keyword that narrows a value
    to the exact set the tool will accept. Everything else is by JSON type; a
    type this code does not know becomes ``any-value``, which is wider than the
    tool's signature but still valid JSON, and the planner's own argument check
    is what refuses it afterwards.
    """
    if not isinstance(spec, dict):
        return "any-value"

    enum = spec.get("enum")
    if isinstance(enum, list) and enum:
        return rules.add(_rule_name(owner, "enum"), " | ".join(_enum_literal(value) for value in enum))

    if "const" in spec:
        return rules.add(_rule_name(owner, "const"), _enum_literal(spec["const"]))

    declared = spec.get("type")
    if isinstance(declared, list):
        references = []
        for item in declared:
            reference = _JSON_TYPE_RULES.get(item)
            references.append(reference or "any-value")
        unique = sorted(set(references))
        if len(unique) == 1:
            return unique[0]
        return rules.add(_rule_name(owner, "either"), " | ".join(unique))
    reference = _JSON_TYPE_RULES.get(declared)
    return reference or "any-value"


def _enum_literal(value) -> str:
    if isinstance(value, bool):
        return '"true"' if value else '"false"'
    if isinstance(value, (int, float)):
        return _literal(json.dumps(value))
    if value is None:
        return '"null"'
    return _json_string(str(value))


# --------------------------------------------------------------- argument rules
def _member(property_name: str, reference: str) -> str:
    return f'{_json_string(property_name)} ws ":" ws {reference}'


def _optional_subsets(optional: list[str]) -> list[set[str]]:
    """Every set of optional arguments, or one canonical order when there are many."""
    if len(optional) <= MAX_OPTIONAL_SUBSETS:
        subsets: list[set[str]] = []
        for size in range(len(optional) + 1):
            for combination in combinations(optional, size):
                subsets.append(set(combination))
        return subsets
    # Prefixes only: the first optional argument, then the first two, and so on.
    return [set(optional[:size]) for size in range(len(optional) + 1)]


def _args_rule(rules: _Rules, tool, required: set[str]) -> str:
    """The object rule for one tool's arguments, exactly as its signature accepts them."""
    schema = tool.json_schema()
    properties = schema.get("properties") or {}
    owner = _rule_name("args", tool.name)
    ordered: list[tuple[str, str]] = []
    for property_name, spec in properties.items():
        reference = _argument_reference(rules, tool.name, property_name, spec, _rule_name(owner, property_name))
        ordered.append((property_name, reference))

    optional = [name for name, _ in ordered if name not in required]
    if len(optional) > MAX_OPTIONAL_SUBSETS:
        rules.notes.append(
            f"{tool.name} declares {len(optional)} optional arguments, so the grammar only "
            "admits them in declaration order"
        )

    alternatives: list[str] = []
    for subset in _optional_subsets(optional):
        present = [
            (name, reference)
            for name, reference in ordered
            if name in required or name in subset
        ]
        if not present:
            alternatives.append('"{" ws "}"')
            continue
        body = '"{" ws ' + (' ws "," ws '.join(_member(name, reference) for name, reference in present)) + ' ws "}"'
        alternatives.append(body)
    return rules.add(owner, " | ".join(alternatives))


def _argument_reference(rules: _Rules, tool_name: str, property_name: str, spec: dict, owner: str) -> str:
    """One argument's rule: narrowed where the planner is stricter than the signature."""
    narrow = _NARROWED_ARGUMENTS.get((tool_name, property_name))
    if narrow is not None:
        return narrow(rules, owner)
    return _value_reference(rules, spec, owner)


def _listing_path_reference(rules: _Rules, owner: str) -> str:
    """A path that cannot be the workspace root, which the planner refuses.

    The parser refuses ``""``, ``"."`` and the workspace folder's own name as a
    listing path, because each means "a subfolder called workspace" and fails
    when it runs. GBNF cannot compare a string to a literal, so the grammar
    forbids the two shapes it can: an empty value and one that starts with a dot
    or a slash. A model that writes the folder's name itself still gets through
    and is refused by the parser afterwards; that residual is written down in
    docs/constrained-decoding.md rather than papered over.
    """
    rules.add(
        _rule_name(owner, "head"),
        r'[^"\\\x00-\x1f ./\\]',
    )
    rules.add(_rule_name(owner, "tail"), r'[^"\\\x00-\x1f]')
    return rules.add(
        _rule_name(owner, "path"),
        f'"\\"" {_rule_name(owner, "head")} {_rule_name(owner, "tail")}* "\\""',
    )


# Arguments the planner refuses a value for beyond what the signature says. The
# grammar narrows these too, so a value the parser would reject is not sampled.
_NARROWED_ARGUMENTS = {
    ("workspace_list", "path"): _listing_path_reference,
}

# Arguments a step may leave out on purpose, because the omission has a meaning
# the planner accepts: a listing with no path lists the workspace root.
_OMISSIBLE = {("workspace_list", "path")}


def required_arguments(tool) -> set[str]:
    """The arguments a plan step for this tool must carry.

    The signature says which arguments have no default; ``SEMANTICALLY_REQUIRED``
    adds the ones whose default is worse than a refusal (an empty file, an empty
    expression); ``_OMISSIBLE`` removes the ones the planner deliberately accepts
    without (a listing with no path means the workspace root). One function, used
    by the grammar and by the planner's prompt, so the two cannot drift.
    """
    schema = tool.json_schema()
    properties = set(schema.get("properties") or ())
    required = set(schema.get("required") or ())
    required |= {key for key in (tool.params or {}) if key in SEMANTICALLY_REQUIRED}
    required &= properties
    required -= {name for (tool_name, name) in _OMISSIBLE if tool_name == tool.name}
    return required


# ---------------------------------------------------------------- plan grammar
def _step_rules(rules: _Rules, registry, limit: int) -> str:
    """The rule for one step, and the bounded list that repeats it up to ``limit``."""
    answer_body = (
        _json_string("action")
        + ' ws ":" ws '
        + _json_string("answer")
        + " ( ws \",\" ws "
        + _json_string("description")
        + ' ws ":" ws string )?'
    )
    alternatives = [rules.add("answer-step", answer_body)]

    for name in registry.names():
        try:
            tool = registry.get(name)
        except ToolError as exc:
            # A registry that names a tool it cannot hand back cannot be described.
            raise GrammarError(f"the registry named a tool it does not hold: {exc}") from None
        args_reference = _args_rule(rules, tool, required_arguments(tool))

        body = (
            _json_string("action")
            + ' ws ":" ws '
            + _json_string("tool")
            + ' ws "," ws '
            + _json_string("tool")
            + ' ws ":" ws '
            + _json_string(name)
            + ' ws "," ws '
            + _json_string("args")
            + ' ws ":" ws '
            + args_reference
            + " ( ws \",\" ws "
            + _json_string("description")
            + ' ws ":" ws string )?'
        )
        alternatives.append(body)

    rules.add("step-body", " | ".join(alternatives))
    rules.add("step", '"{" ws step-body ws "}"')

    rules.add("steps-1", "step")
    for count in range(2, limit + 1):
        rules.add(f"steps-{count}", f'steps-{count - 1} ws "," ws step')
    return " | ".join(f"steps-{count}" for count in range(limit, 0, -1))


def build_plan_grammar(registry, max_steps: int = DEFAULT_MAX_STEPS) -> str:
    """The GBNF grammar for one plan, generated from ``registry``.

    The grammar admits a JSON object with one key, ``steps``, holding between one
    and ``max_steps`` steps. A step is either an answer (no tool, no arguments)
    or one tool call: the tool name is one of the registered names, and its
    arguments are that tool's own schema. Nothing else is reachable, so a step
    with an unknown tool, an extra field, or an argument of the wrong type
    cannot be sampled.
    """
    limit = max(1, min(int(max_steps), DEFAULT_MAX_STEPS))
    rules = _Rules()
    for name, body in _BASE_RULES:
        rules.add(name, body)

    steps = _step_rules(rules, registry, limit)
    rules.add(
        "plan",
        '"{" ws '
        + _json_string("steps")
        + ' ws ":" ws "[" ws ( '
        + steps
        + ' ) ws "]" ws "}"',
    )
    rules.add("root", "plan")
    return rules.text()


def grammar_notes(registry, max_steps: int = DEFAULT_MAX_STEPS) -> list[str]:
    """Everything the generated grammar knowingly does not cover."""
    limit = max(1, min(int(max_steps), DEFAULT_MAX_STEPS))
    rules = _Rules()
    for name, body in _BASE_RULES:
        rules.add(name, body)
    _step_rules(rules, registry, limit)
    notes = list(rules.notes)
    if registry.has("workspace_list"):
        notes.append(
            "a listing path equal to the workspace folder's own name is not expressible in GBNF; "
            "the parser refuses it after generation"
        )
    return notes


# ----------------------------------------------------------------- plan schema
def build_plan_schema(registry, max_steps: int = DEFAULT_MAX_STEPS) -> dict:
    """The same shape as a JSON schema, for an engine that takes a schema, not a grammar.

    Ollama has no grammar field; it takes a JSON schema in ``format`` and builds
    the grammar itself. The schema is derived from the same registry walk as the
    GBNF, so the two cannot describe different plans.
    """
    limit = max(1, min(int(max_steps), DEFAULT_MAX_STEPS))
    variants: list[dict] = [
        {
            "type": "object",
            "properties": {
                "action": {"enum": ["answer"]},
                "description": {"type": "string"},
            },
            "required": ["action"],
            "additionalProperties": False,
        }
    ]
    for name in registry.names():
        tool = registry.get(name)
        properties = tool.json_schema().get("properties") or {}
        required = required_arguments(tool)
        args_schema = {
            "type": "object",
            "properties": {
                key: _schema_for_value(spec) for key, spec in properties.items()
            },
            "required": [key for key in properties if key in required],
            "additionalProperties": False,
        }
        variant = {
            "type": "object",
            "properties": {
                "action": {"enum": ["tool"]},
                "tool": {"enum": [name]},
                "args": args_schema,
                "description": {"type": "string"},
            },
            "required": ["action", "tool", "args"],
            "additionalProperties": False,
        }
        variants.append(variant)
    return {
        "type": "object",
        "properties": {
            "steps": {
                "type": "array",
                "minItems": 1,
                "maxItems": limit,
                "items": {"oneOf": variants},
            }
        },
        "required": ["steps"],
        "additionalProperties": False,
    }


def _schema_for_value(spec) -> dict:
    """One property of a tool schema, kept as the tool declared it."""
    if not isinstance(spec, dict):
        return {}
    allowed = {"type", "enum", "const", "description", "items", "minimum", "maximum"}
    kept = {key: value for key, value in spec.items() if key in allowed}
    return kept or {}


def destructive_tools(registry) -> list[str]:
    """The tools whose steps the grammar admits and the approval gate stops.

    A plan carries no approval flag: whether a step needs a human is decided from
    the tool's tier at execution time, which is why the grammar has nothing to
    say about it. This function exists so the fact is stated where the grammar is
    generated rather than discovered later.
    """
    return [name for name in registry.names() if registry.get(name).tier == TIER_DESTRUCTIVE]
