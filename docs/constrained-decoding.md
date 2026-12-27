# Constrained decoding for the planner

The planner asks the local model for a JSON plan and then parses it strictly. A
small model gets that wrong often enough that the failure costs a second
generation, and on a phone a generation takes a minute. This change stops the
malformed answer from being possible at all: the request carries a constraint
built from the tool registry, so every token that would break the JSON, invent a
tool name, or send an argument of the wrong type is never sampled.

Nothing about the gate changes. `LLMPlanner.parse` still validates everything,
the executor is still the only way to run a tool, and the approval gate is
untouched. The constraint removes the retry, not the check.

## What is generated

`app/agent/grammar.py` reads the registry and emits, from the same declarations
the executor enforces:

* **GBNF** (`build_plan_grammar`) for engines that take a grammar;
* **a JSON schema** (`build_plan_schema`) for engines that take a schema and
  compile it to a grammar themselves (Ollama's `format`).

Both are generated, never hand-written: a hand-written grammar drifts from the
registry the first time a tool is added, and then either refuses a valid plan or
admits one the planner throws away. The grammar admits:

* a JSON object with one key, `steps`, holding between one and `max_steps` steps
  (the parser refuses an empty plan and refuses more steps than its limit);
* an `answer` step, with an optional `description` and no tool;
* a `tool` step whose `tool` is one of the registered names, whose `args` are
  that tool's own schema (required arguments present, optional arguments in a
  declared order, `additionalProperties: false`), and an optional `description`.

For the current registry, at the default ten-step limit, that is 3014 bytes of
grammar in 37 rules (2787 bytes and 32 rules at a five-step limit, which is what
the benchmark used). It is regenerated on every plan call (a millisecond) rather
than cached, so a tool registered a moment ago is already in it.

## Which mechanism is actually used

An engine that ignores an unknown field answers `200`, exactly like one that
obeys it, so support cannot be read off a version string. The provider layer
probes instead, with a reply only the constraint can produce:

1. send `grammar: root ::= "GRAMMAR-OK"` and ask for one short word. A model
   answers "Hello!"; only an honoured grammar answers `GRAMMAR-OK`.
2. if that fails, send `format` as a JSON schema whose only possible object is
   `{"reply": "SCHEMA-OK"}` and check the reply.
3. if both fail, the request keeps plain JSON mode, and `last_constraint()` and
   `/api/runtime/status` say the constraint was **not** applied, with the reason.

The result is remembered for `CONSTRAINT_PROBE_TTL_SECONDS` (an hour by default)
because support changes when the engine is upgraded, not between two requests. A
failed probe is remembered only for the health window, so an engine that was
down is asked again soon.

`CONSTRAINED_DECODING` picks the behaviour: `auto` (probe, default), `grammar`,
`schema`, or `json` (send neither, and say so).

## What the grammar does not cover

Written down rather than papered over:

* **The workspace folder's own name as a listing path.** The parser refuses
  `""`, `"."` and the folder's name as a listing path. GBNF cannot compare a
  string to a literal, so the grammar forbids only the shapes it can (empty, or
  starting with a dot or a slash). A model that writes the folder's name exactly
  is refused by the parser afterwards.
* **Key order.** The parser accepts a step's keys in any order; the grammar fixes
  one order. That is narrower than the gate, never wider, and it is what keeps
  the grammar small.
* **Optional arguments beyond four.** Every subset is enumerated up to four
  optional arguments; past that the grammar admits only the declaration order,
  and `grammar_notes()` says so.
* **Approval is not a plan field.** Whether a step needs a human is decided from
  the tool's tier when it runs, so the grammar has nothing to say about it. The
  grammar admits a `workspace_write` or `shell_run` step; the approval gate still
  stops it before anything happens.
* **Semantic content.** The grammar cannot know that a path does not exist, that
  an expression is not arithmetic, or that the wrong tool was chosen for the
  request. It constrains the shape, not the intent.
* **Length limits.** `MAX_COMMAND_LENGTH`, `MAX_WRITE_BYTES` and their siblings
  are not expressible; an over-long string is still refused when it runs.
* **Arguments typed `any`.** An unannotated argument becomes `any-value` (any
  JSON value). No tool in the registry does this today.

## The promise, and how it is held

**Every string the grammar admits is a plan `LLMPlanner.parse` accepts.** The
grammar may be narrower than the parser, never wider.

`tests/test_grammar.py` checks it with a small GBNF interpreter
(`tests/gbnf.py`), which matches text against the grammar exactly instead of
asking a model what it happened to sample. The interpreter is tested on its own
first, so a matcher that says yes to everything cannot make the rest pass.

The registry-follows tests are the ones that keep this honest over time: register
a tool and the grammar admits it; unregister one and the grammar refuses it. A
grammar that drifts from the registry fails those tests.

## The measurement

`benchmarks/constrained_decoding.py` runs the real planner prompt against a real
model through llama.cpp's server, twice per request: once unconstrained, once
with the generated grammar, both at temperature 0, both parsed by the real gate
on the first try. Results are in `benchmarks/results/`.
