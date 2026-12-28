"""The Ollama wire format, pinned.

Nothing in this file touches a real engine. What it pins is the exact bytes the
client sends and the exact shape it accepts back, so a future edit cannot change
the wire format without a test failing and a person deciding.

The shape is taken from Ollama's published HTTP API:

* ``POST /api/chat`` with ``model``, ``messages`` and ``stream``;
* a non-streaming answer ``{"model": ..., "message": {"role": "assistant",
  "content": ...}, "done": true}``;
* a streaming answer as newline-delimited JSON objects, each carrying a
  ``message.content`` piece, ending with an object whose ``done`` is true.
"""

import json

import httpx
import pytest

from app import config, llm, providers


def _pin_routing(monkeypatch, model="qwen2.5:0.5b"):
    monkeypatch.setattr(config, "AI_PROVIDER", "ollama")
    monkeypatch.setattr(config, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(config, "OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(config, "OLLAMA_MODEL", model)
    monkeypatch.setattr(config, "AI_FALLBACK_CHAIN", "")
    monkeypatch.setattr(config, "PROVIDER_MAX_ATTEMPTS", 1)
    providers.clear_health_cache()


def _capture(monkeypatch, response):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return response

    monkeypatch.setattr(providers, "TRANSPORT", httpx.MockTransport(handler))
    return seen


# ------------------------------------------------------------- what we send
def test_the_ollama_chat_request_is_exactly_this(monkeypatch):
    _pin_routing(monkeypatch)
    seen = _capture(
        monkeypatch,
        httpx.Response(
            200,
            json={
                "model": "qwen2.5:0.5b",
                "created_at": "2026-12-27T01:00:00Z",
                "message": {"role": "assistant", "content": "القاهرة."},
                "done": True,
                "done_reason": "stop",
                "total_duration": 1,
                "eval_count": 3,
            },
        ),
    )

    import asyncio

    answer = asyncio.run(providers.chat([{"role": "user", "content": "عاصمة مصر؟"}]))

    assert seen["url"] == "http://127.0.0.1:11434/api/chat"
    assert seen["body"] == {
        "model": "qwen2.5:0.5b",
        "messages": [
            {"role": "system", "content": providers.SYSTEM_PROMPT},
            {"role": "user", "content": "عاصمة مصر؟"},
        ],
        "stream": False,
        "options": {"temperature": 0.5, "num_predict": 384},
    }, "the Ollama request body is the wire format: changing it must be deliberate"
    # And the documented answer shape is what gets parsed.
    assert answer.text == "القاهرة."
    assert answer.provider == "ollama"
    assert answer.model == "qwen2.5:0.5b"


def test_the_ollama_stream_request_is_exactly_this(monkeypatch):
    _pin_routing(monkeypatch)
    seen = _capture(
        monkeypatch,
        httpx.Response(
            200,
            text=(
                '{"model":"qwen2.5:0.5b","created_at":"2026-12-27T01:00:00Z",'
                '"message":{"role":"assistant","content":"القا"},"done":false}\n'
                '{"model":"qwen2.5:0.5b","created_at":"2026-12-27T01:00:00Z",'
                '"message":{"role":"assistant","content":"هرة."},"done":false}\n'
                '{"model":"qwen2.5:0.5b","created_at":"2026-12-27T01:00:00Z",'
                '"message":{"role":"assistant","content":""},"done":true,'
                '"done_reason":"stop","eval_count":4}\n'
            ),
        ),
    )

    import asyncio

    async def collect():
        pieces = []
        async for piece in providers.chat_stream([{"role": "user", "content": "عاصمة مصر؟"}]):
            pieces.append(piece)
        return pieces

    pieces = asyncio.run(collect())

    assert seen["url"] == "http://127.0.0.1:11434/api/chat"
    assert seen["body"] == {
        "model": "qwen2.5:0.5b",
        "messages": [
            {"role": "system", "content": providers.SYSTEM_PROMPT},
            {"role": "user", "content": "عاصمة مصر؟"},
        ],
        "stream": True,
        "options": {"temperature": 0.5, "num_predict": 384},
    }, "a streamed Ollama call is the same body with stream=true"
    assert "".join(pieces) == "القاهرة.", "each NDJSON line's message.content is the piece"


def test_the_planner_request_to_ollama_is_exactly_this(monkeypatch):
    """The planner asks the local model for JSON: same endpoint, stricter body."""
    _pin_routing(monkeypatch)
    seen = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"model": "qwen2.5:0.5b", "message": {"role": "assistant", "content": '{"steps": []}'}}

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

    out = llm.complete_json("خطة لمهمة", system="أنت مخطط", timeout=5)

    assert out == '{"steps": []}'
    assert seen["url"] == "http://127.0.0.1:11434/api/chat"
    assert seen["body"] == {
        "model": "qwen2.5:0.5b",
        "messages": [
            {"role": "system", "content": "أنت مخطط"},
            {"role": "user", "content": "خطة لمهمة"},
        ],
        "stream": False,
        "format": "json",
        "options": {"temperature": 0},
    }, "the planner's body is a contract too: a plan must come back as JSON"


def test_a_bad_ollama_answer_is_a_permanent_failure(monkeypatch):
    """A 200 whose body is not a chat answer is not retried and is not invented."""
    _pin_routing(monkeypatch)
    _capture(monkeypatch, httpx.Response(200, json={"unexpected": "shape"}))

    import asyncio

    with pytest.raises(providers.ProviderUnavailable) as excinfo:
        asyncio.run(providers.chat([{"role": "user", "content": "x"}]))
    assert excinfo.value.attempts[0]["transient"] is False
