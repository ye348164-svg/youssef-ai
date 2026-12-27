"""The wiring: what goes out on the wire, and what the status says about it.

The grammar is only worth anything if the request actually carries it, and an
engine that ignores it must not look as if it did. These tests pin both: the
exact body the planner sends for each mechanism, and the state the status page
reports. Nothing here talks to a real engine; the probe is exercised through
httpx's mock transport, which is the same path the real probe takes.
"""

import json

import httpx
import pytest

from app import config, llm, providers
from app.agent import llm_planner as planner_module
from app.agent.grammar import GrammarError, build_plan_grammar, build_plan_schema
from app.agent.llm_planner import LLMPlanner
from app.tools.registry import build_default_registry

LIMIT = 4


def _pin_routing(monkeypatch, *, constrained: str = "auto"):
    monkeypatch.setattr(config, "AI_PROVIDER", "ollama")
    monkeypatch.setattr(config, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(config, "OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(config, "OLLAMA_MODEL", "qwen2.5:0.5b")
    monkeypatch.setattr(config, "AI_FALLBACK_CHAIN", "")
    monkeypatch.setattr(config, "CONSTRAINED_DECODING", constrained)
    providers.clear_health_cache()


def _state(mechanism: str, enforced: bool = True, reason: str = "probed") -> dict:
    return {
        "mechanism": mechanism,
        "enforced": enforced,
        "reason": reason,
        "checked_at": "2026-12-27T00:00:00Z",
        "model": "qwen2.5:0.5b",
        "base_url": "http://127.0.0.1:11434",
        "cached": False,
        "cache_age_ms": 0.0,
    }


def _capture_body(monkeypatch, reply: str = '{"steps": [{"action": "answer", "description": "تم"}]}'):
    """Replace httpx's client with one that records the body and answers with ``reply``."""
    seen = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"model": "qwen2.5:0.5b", "message": {"role": "assistant", "content": reply}}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None):
            seen["url"] = url
            seen["body"] = json
            return FakeResponse()

    monkeypatch.setattr(llm.httpx, "Client", FakeClient)
    return seen


# ------------------------------------------------------------------ the wire
def test_the_grammar_goes_out_when_the_engine_honours_it(monkeypatch):
    _pin_routing(monkeypatch)
    monkeypatch.setattr(providers, "constraint_state", lambda **kwargs: _state("grammar"))
    seen = _capture_body(monkeypatch)
    registry = build_default_registry()
    grammar = build_plan_grammar(registry, LIMIT)

    llm.complete_json("خطة", grammar=grammar, schema=build_plan_schema(registry, LIMIT))

    assert seen["body"]["grammar"] == grammar
    assert "format" not in seen["body"], "a grammar and the generic JSON mode are not sent together"
    assert llm.last_constraint()["mechanism"] == "grammar"
    assert llm.last_constraint()["enforced"] is True


def test_the_schema_goes_out_when_the_engine_takes_only_a_schema(monkeypatch):
    _pin_routing(monkeypatch)
    monkeypatch.setattr(providers, "constraint_state", lambda **kwargs: _state("json_schema"))
    seen = _capture_body(monkeypatch)
    registry = build_default_registry()
    schema = build_plan_schema(registry, LIMIT)

    llm.complete_json("خطة", grammar=build_plan_grammar(registry, LIMIT), schema=schema)

    assert seen["body"]["format"] == schema
    assert "grammar" not in seen["body"]
    assert llm.last_constraint()["mechanism"] == "json_schema"


def test_without_an_honoured_constraint_the_body_keeps_json_mode(monkeypatch):
    _pin_routing(monkeypatch)
    monkeypatch.setattr(
        providers,
        "constraint_state",
        lambda **kwargs: _state("json", False, "the engine ignored both mechanisms"),
    )
    seen = _capture_body(monkeypatch)

    llm.complete_json("خطة", grammar='root ::= "x"', schema={"type": "object"})

    assert seen["body"]["format"] == "json"
    assert "grammar" not in seen["body"]
    # The dropped constraint is stated, not hidden: this is the honest degradation.
    assert llm.last_constraint()["mechanism"] == "json"
    assert llm.last_constraint()["enforced"] is False
    assert "ignored both mechanisms" in llm.last_constraint()["reason"]


def test_a_request_without_a_grammar_is_unchanged(monkeypatch):
    """The pinned wire format from before this change stays the wire format."""
    _pin_routing(monkeypatch)
    seen = _capture_body(monkeypatch)
    llm.complete_json("خطة", system="أنت مخطط", timeout=5)
    assert seen["body"] == {
        "model": "qwen2.5:0.5b",
        "messages": [
            {"role": "system", "content": "أنت مخطط"},
            {"role": "user", "content": "خطة"},
        ],
        "stream": False,
        "format": "json",
        "options": {"temperature": 0},
    }


# ------------------------------------------------------------------- the probe
def _transport(monkeypatch, handler):
    monkeypatch.setattr(providers, "TRANSPORT", httpx.MockTransport(handler))


def _probe_reply(content: str) -> httpx.Response:
    return httpx.Response(200, json={"model": "qwen2.5:0.5b", "message": {"role": "assistant", "content": content}})


def test_the_capability_is_probed_once_and_remembered(monkeypatch):
    _pin_routing(monkeypatch)
    seen = []

    def handler(request):
        body = json.loads(request.content.decode("utf-8"))
        seen.append(body)
        if "grammar" in body:
            return _probe_reply(providers.GRAMMAR_PROBE_REPLY)
        return _probe_reply("Hello!")

    _transport(monkeypatch, handler)

    first = providers.constraint_state()
    second = providers.constraint_state()

    assert first["mechanism"] == "grammar" and first["enforced"] is True
    assert second["mechanism"] == "grammar" and second["cached"] is True
    assert len(seen) == 1, "the probe is asked once, not on every request"


def test_an_engine_that_ignores_the_grammar_is_offered_the_schema(monkeypatch):
    _pin_routing(monkeypatch)
    seen = []

    def handler(request):
        body = json.loads(request.content.decode("utf-8"))
        seen.append(body)
        if "grammar" in body:
            return _probe_reply("Hello! How can I help?")
        return _probe_reply(json.dumps({"reply": providers.SCHEMA_PROBE_REPLY}))

    _transport(monkeypatch, handler)

    state = providers.constraint_state()
    assert state["mechanism"] == "json_schema" and state["enforced"] is True
    assert len(seen) == 2, "the grammar was tried first, then the schema"
    assert "grammar" in seen[0]
    assert isinstance(seen[1].get("format"), dict)


def test_an_engine_that_ignores_both_is_reported_and_not_pretended(monkeypatch):
    _pin_routing(monkeypatch)
    _transport(monkeypatch, lambda request: _probe_reply("I will help you with that plan."))

    state = providers.constraint_state()
    assert state["mechanism"] == "json"
    assert state["enforced"] is False
    assert "ignored the grammar" in state["reason"] and "ignored the JSON schema" in state["reason"]


def test_a_probe_that_cannot_reach_the_engine_does_not_claim_support(monkeypatch):
    _pin_routing(monkeypatch)

    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    _transport(monkeypatch, handler)

    state = providers.constraint_state()
    assert state["mechanism"] == "json"
    assert state["enforced"] is False
    assert "could not be probed" in state["reason"]


def test_the_configuration_can_turn_the_constraint_off(monkeypatch):
    _pin_routing(monkeypatch, constrained="json")
    _transport(monkeypatch, lambda request: pytest.fail("nothing may be probed when the constraint is off"))

    state = providers.constraint_state()
    assert state["mechanism"] == "json" and state["enforced"] is False
    assert "turned off" in state["reason"]
    fields = providers.decoding_constraint(grammar='root ::= "x"', schema={"type": "object"})
    assert fields["fields"] == {"format": "json"}


# ------------------------------------------------------------------ the status
def test_the_status_reports_the_constraint_it_remembers(monkeypatch):
    _pin_routing(monkeypatch)
    _transport(monkeypatch, lambda request: _probe_reply(providers.GRAMMAR_PROBE_REPLY))
    providers.constraint_state()

    calls = []

    def counting(request):
        calls.append(str(request.url))
        if str(request.url).endswith("/api/tags"):
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:0.5b"}]})
        return _probe_reply("should not be asked")

    _transport(monkeypatch, counting)
    snapshot = providers.status_snapshot()

    assert snapshot["planner_constraint"]["mechanism"] == "grammar"
    ollama = next(item for item in snapshot["providers"] if item["name"] == "ollama")
    assert ollama["constraint"]["mechanism"] == "grammar"
    assert not [url for url in calls if url.endswith("/api/chat")], "the status page must not run a probe"


def test_the_status_says_unknown_before_anything_was_probed(monkeypatch):
    _pin_routing(monkeypatch)
    snapshot = providers.status_snapshot()
    assert snapshot["planner_constraint"]["mechanism"] == "unknown"
    assert snapshot["planner_constraint"]["enforced"] is None


def test_the_runtime_status_endpoint_carries_the_constraint(client):
    body = client.get("/api/runtime/status").json()
    assert "planner_constraint" in body
    assert body["planner_constraint"]["mechanism"] in {"grammar", "json_schema", "json", "unknown"}


# ----------------------------------------------------------------- the planner
def _recording_client(replies):
    calls = []

    def client(prompt, **kwargs):
        calls.append({"prompt": prompt, **kwargs})
        return replies[len(calls) - 1]

    client.calls = calls
    return client


def test_the_planner_asks_with_the_grammar_of_its_own_registry(monkeypatch):
    registry = build_default_registry()
    recorded = _recording_client(['{"steps": [{"action": "answer", "description": "تم"}]}'])
    monkeypatch.setattr(planner_module, "complete_json", recorded)

    planner = LLMPlanner(registry=registry)
    planner.plan("قول تم", max_steps=LIMIT)

    assert len(recorded.calls) == 1
    assert recorded.calls[0]["grammar"] == build_plan_grammar(registry, LIMIT)
    assert recorded.calls[0]["schema"] == build_plan_schema(registry, LIMIT)


def test_the_planner_carries_the_grammar_on_the_retry_too(monkeypatch):
    registry = build_default_registry()
    recorded = _recording_client(
        ["I will make a plan for you.", '{"steps": [{"action": "answer", "description": "تم"}]}']
    )
    monkeypatch.setattr(planner_module, "complete_json", recorded)

    LLMPlanner(registry=registry).plan("قول تم", max_steps=LIMIT)

    assert len(recorded.calls) == 2
    assert all(call["grammar"] == build_plan_grammar(registry, LIMIT) for call in recorded.calls)


def test_an_injected_client_is_called_with_the_prompt_only():
    """A test double, or another engine, keeps the contract it had before."""
    seen = []

    def client(prompt):
        seen.append(prompt)
        return '{"steps": [{"action": "answer", "description": "تم"}]}'

    planner = LLMPlanner(client=client)
    planner.plan("قول تم")
    assert len(seen) == 1
    assert planner.carries_constraint is False


def test_the_planner_still_plans_when_no_grammar_can_be_built(monkeypatch):
    """A grammar that cannot be built must not cost the user their plan."""

    def refuse(*args, **kwargs):
        raise GrammarError("this registry cannot be described")

    recorded = _recording_client(['{"steps": [{"action": "answer", "description": "تم"}]}'])
    monkeypatch.setattr(planner_module, "complete_json", recorded)
    monkeypatch.setattr(planner_module, "build_plan_grammar", refuse)

    steps = LLMPlanner().plan("قول تم", max_steps=LIMIT)

    assert steps[0].action == "answer"
    assert recorded.calls[0]["grammar"] is None and recorded.calls[0]["schema"] is None
