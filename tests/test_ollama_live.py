"""Against a real Ollama, when one is actually running.

These tests are not mocks. They talk to a real ``ollama serve`` over HTTP, load a
real model and ask it a question. They skip when nothing answers on the
configured address, so a machine without an engine still runs the suite; the
skip is the honest statement that this proof did not run there.

Set OLLAMA_MODEL to the model you pulled. The default below is the smallest one
that answers a sentence, which is what fits a CPU-only box.
"""

import json
import os
import socket
import urllib.parse

import pytest

from app import config, llm, providers

LIVE_MODEL = os.getenv("OLLAMA_LIVE_MODEL", "qwen2.5:0.5b")
# Named explicitly rather than read from config: another test in the same session
# may point config at a dead port to prove a failure path, and that must not
# decide whether this real proof runs.
LIVE_BASE_URL = os.getenv("OLLAMA_LIVE_BASE_URL", "http://127.0.0.1:11434")


def _engine_is_up() -> bool:
    base = urllib.parse.urlparse(LIVE_BASE_URL)
    host = base.hostname or "127.0.0.1"
    port = base.port or 11434
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(
    not _engine_is_up(),
    reason="no real Ollama is listening on the configured address",
)


@pytest.fixture()
def live(monkeypatch):
    if not _engine_is_up():
        pytest.skip(f"no real Ollama is listening on {LIVE_BASE_URL}")
    monkeypatch.setattr(config, "OLLAMA_BASE_URL", LIVE_BASE_URL)
    monkeypatch.setattr(config, "AI_PROVIDER", "ollama")
    monkeypatch.setattr(config, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(config, "OLLAMA_MODEL", LIVE_MODEL)
    monkeypatch.setattr(config, "AI_FALLBACK_CHAIN", "")
    monkeypatch.setattr(config, "PROVIDER_MAX_ATTEMPTS", 1)
    monkeypatch.setattr(config, "PROVIDER_READ_TIMEOUT_SECONDS", 120)
    providers.clear_health_cache()
    monkeypatch.setattr(providers, "TRANSPORT", None)
    return LIVE_MODEL


def test_a_real_engine_reports_a_real_latency(live):
    snapshot = providers.status_snapshot()

    ollama = next(item for item in snapshot["providers"] if item["name"] == "ollama")
    assert ollama["configured"] is True
    assert ollama["reachable"] is True, ollama["reason"]
    assert ollama["latency_ms"] is not None and ollama["latency_ms"] >= 0
    assert live in ollama["models"], f"the pulled model is not listed: {ollama['models']}"
    assert snapshot["serving"]["provider"] == "ollama"


def test_a_real_model_answers_a_sentence(live):
    import asyncio

    answer = asyncio.run(
        providers.chat(
            [{"role": "user", "content": "Answer in one short sentence: what is the capital of Egypt?"}]
        )
    )

    assert answer.provider == "ollama"
    assert answer.model == live
    assert answer.text.strip(), "a real model returned no text"
    assert "cairo" in answer.text.lower() or "قاهرة" in answer.text, answer.text
    assert providers.last_answer()["provider"] == "ollama"


def test_a_real_model_streams(live):
    import asyncio

    async def collect():
        pieces = []
        async for piece in providers.chat_stream(
            [{"role": "user", "content": "Count from 1 to 5, digits only."}]
        ):
            pieces.append(piece)
        return pieces

    pieces = asyncio.run(collect())

    assert len(pieces) > 1, "a real stream arrives in more than one piece"
    assert "".join(pieces).strip(), "the streamed reply is empty"


def test_the_planner_wire_against_a_real_model(live):
    raw = llm.complete_json(
        'Return JSON only: {"ok": true}',
        system="You return JSON.",
        timeout=120,
    )
    parsed = json.loads(raw)
    assert isinstance(parsed, dict), raw
