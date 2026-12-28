"""Model routing, and the two endpoints that used to run the plan in a request.

What is proven here:

* a provider that cannot be reached is replaced by the next configured one, and
  the answer says which provider produced it;
* a provider the user never configured is never called, never probed, and never
  used as a fallback;
* a transient failure (a busy or broken provider) is retried, a permanent one
  (a malformed request or a refused key) is not;
* the health probe is cached, so a status page cannot hammer a dead engine;
* /api/runtime/status reports every provider as it really is;
* retry and approve answer at once and finish in the worker, with the same
  approval consumed exactly once and a second approval refused.
"""

import asyncio
import time

import httpx
import pytest

from app import config, providers
from app.agent.planner import BasicPlanner
from app.db import connect
from app.main import ORCHESTRATOR

OLLAMA_HOST = "127.0.0.1"
CLOUD_HOST = "cloud.test"


# --------------------------------------------------------------------- helpers
def _routing(monkeypatch, **overrides):
    """A routing configuration for one test, with a clean health cache."""
    base = {
        "AI_PROVIDER": "ollama",
        "OLLAMA_ENABLED": True,
        "AI_FALLBACK_CHAIN": "",
        "PROVIDER_MAX_ATTEMPTS": 2,
        "PROVIDER_RETRY_BACKOFF_MS": 0,
        "PROVIDER_HEALTH_TTL_SECONDS": 30,
        "CLOUD_BASE_URL": "",
        "CLOUD_API_KEY": "",
        "CLOUD_MODEL": "",
        # This suite exercises an external provider: activate it
        # explicitly, as production must (docs/external-activations.md).
        "EXTERNAL_PROVIDERS_ENABLED": True,
    }
    base.update(overrides)
    for key, value in base.items():
        monkeypatch.setattr(config, key, value)
    providers.clear_health_cache()
    monkeypatch.setattr(providers, "TRANSPORT", None)
    return base


def _transport(monkeypatch, handler):
    monkeypatch.setattr(providers, "TRANSPORT", httpx.MockTransport(handler))


def _ollama_ok(text="رد من الموديل المحلي"):
    return httpx.Response(
        200,
        json={"model": config.OLLAMA_MODEL, "message": {"role": "assistant", "content": text}},
    )


def _cloud_ok(text="رد من المزود السحابي"):
    return httpx.Response(
        200,
        json={"model": "fake-1", "choices": [{"message": {"role": "assistant", "content": text}}]},
    )


def _refused(request):
    raise httpx.ConnectError("connection refused", request=request)


def _ask(text="مرحبا"):
    return asyncio.run(providers.chat([{"role": "user", "content": text}]))


# --------------------------------------------------------------------- routing
def test_an_unreachable_provider_falls_back_to_the_next_configured_one(monkeypatch):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if request.url.host == OLLAMA_HOST:
            return _refused(request)
        return _cloud_ok()

    _routing(monkeypatch, CLOUD_BASE_URL=f"http://{CLOUD_HOST}/v1", CLOUD_API_KEY="test-key", CLOUD_MODEL="fake-1")
    _transport(monkeypatch, handler)

    answer = _ask()

    assert answer.provider == "openai_compatible"
    assert answer.text == "رد من المزود السحابي"
    assert answer.fell_back is True, "the caller must be able to see that it fell back"
    assert [item["provider"] for item in answer.attempts][0] == "ollama"
    assert sum(1 for url in calls if OLLAMA_HOST in url) == 2, "one retry, then move on"
    assert providers.last_answer()["provider"] == "openai_compatible"


def test_an_unconfigured_provider_is_never_called(monkeypatch):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return _refused(request)

    # Ollama is configured and dead; the cloud provider was never set up.
    _routing(monkeypatch, CLOUD_BASE_URL="", CLOUD_API_KEY="", CLOUD_MODEL="")
    _transport(monkeypatch, handler)

    assert providers.chain() == ["ollama"], "an unconfigured provider is not in the chain"
    with pytest.raises(providers.ProviderUnavailable) as excinfo:
        _ask("رسالة سرية")
    assert calls, "the configured provider was tried"
    assert not any(CLOUD_HOST in url for url in calls), "nothing was sent to a provider nobody configured"
    assert "رسالة سرية" not in str(excinfo.value), "the failure must not repeat the request"

    # And the status reports it without contacting it.
    calls.clear()
    snapshot = providers.status_snapshot()
    cloud = next(item for item in snapshot["providers"] if item["name"] == "openai_compatible")
    assert cloud["configured"] is False
    assert cloud["reachable"] is False
    assert cloud["reason"] == "not configured"
    assert not any(CLOUD_HOST in url for url in calls)


def test_a_transient_error_is_retried(monkeypatch):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if len(seen) == 1:
            return httpx.Response(503, json={"error": "busy"})
        return _ollama_ok()

    _routing(monkeypatch, PROVIDER_MAX_ATTEMPTS=2)
    _transport(monkeypatch, handler)

    answer = _ask()

    assert answer.text == "رد من الموديل المحلي"
    assert answer.provider == "ollama"
    assert len(seen) == 2, "a 503 is transient, so the same provider is tried again"


def test_a_permanent_error_is_not_retried(monkeypatch):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(400, json={"error": "bad request"})

    _routing(monkeypatch, PROVIDER_MAX_ATTEMPTS=3)
    _transport(monkeypatch, handler)

    with pytest.raises(providers.ProviderUnavailable) as excinfo:
        _ask()

    assert len(seen) == 1, "a malformed request must not be retried"
    assert excinfo.value.attempts[0]["transient"] is False


def test_the_health_probe_is_cached(monkeypatch):
    hits = []

    def handler(request):
        hits.append(str(request.url))
        return httpx.Response(200, json={"models": [{"name": "qwen2.5:3b"}]})

    _routing(monkeypatch, PROVIDER_HEALTH_TTL_SECONDS=30)
    _transport(monkeypatch, handler)

    first = providers.health("ollama")
    second = providers.health("ollama")

    assert len(hits) == 1, "a second look inside the window must not probe again"
    assert first["cached"] is False and second["cached"] is True
    assert second["models"] == ["qwen2.5:3b"]

    # An expired window is probed again, so a recovered engine is noticed.
    monkeypatch.setattr(config, "PROVIDER_HEALTH_TTL_SECONDS", 0)
    providers.health("ollama")
    assert len(hits) == 2


def test_the_status_reports_each_provider_truthfully(monkeypatch):
    hits = []

    def handler(request):
        hits.append(str(request.url))
        if request.url.host == OLLAMA_HOST:
            return _refused(request)
        return httpx.Response(200, json={"data": [{"id": "fake-1"}]})

    _routing(monkeypatch, CLOUD_BASE_URL=f"http://{CLOUD_HOST}/v1", CLOUD_API_KEY="test-key", CLOUD_MODEL="fake-1")
    _transport(monkeypatch, handler)

    snapshot = providers.status_snapshot()
    by_name = {item["name"]: item for item in snapshot["providers"]}

    assert by_name["ollama"]["configured"] is True
    assert by_name["ollama"]["reachable"] is False
    assert "reached" in by_name["ollama"]["reason"]
    assert by_name["openai_compatible"]["configured"] is True
    assert by_name["openai_compatible"]["reachable"] is True
    assert by_name["openai_compatible"]["models"] == ["fake-1"]
    assert by_name["openai_compatible"]["latency_ms"] is not None
    assert by_name["mock"]["configured"] is True and by_name["mock"]["reachable"] is True
    assert by_name["mock"]["capabilities"]["planning"] is False
    assert snapshot["chain"] == ["ollama", "openai_compatible"]
    assert snapshot["ok"] is False, "the chosen provider is down, and the status says so"
    assert snapshot["engine"] == "ollama"
    assert snapshot["serving"] == {"provider": "openai_compatible", "model": "fake-1"}
    assert snapshot["fallback_active"] is True, "the page must be able to say who answers instead"


def test_the_chat_endpoint_names_the_provider_that_answered(client, monkeypatch):
    def handler(request):
        if request.url.host == OLLAMA_HOST:
            return _refused(request)
        return _cloud_ok("أهلاً، أنا المزود البديل")

    _routing(monkeypatch, CLOUD_BASE_URL=f"http://{CLOUD_HOST}/v1", CLOUD_API_KEY="test-key", CLOUD_MODEL="fake-1")
    _transport(monkeypatch, handler)

    response = client.post("/api/chat", json={"message": "مرحبا"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["answer"] == "أهلاً، أنا المزود البديل"
    assert body["provider"] == "openai_compatible"
    assert body["fell_back"] is True

    status = client.get("/api/runtime/status").json()
    assert status["last_answer"]["provider"] == "openai_compatible"


def test_the_page_shows_which_provider_answered(client):
    page = client.get("/").text
    assert "ev.data.provider" in page, "a streamed reply must name its provider"
    assert "d.provider" in page, "the plain reply must name its provider"
    assert "providerLine" in page, "the status panel must list every provider"
    assert "fallback_active" in page, "the panel must say when a fallback is the one answering"


# ------------------------------------------------------- the endpoints, async
class _SlowPlanner:
    """A planner that takes its time, to prove the request does not wait for it."""

    def __init__(self, delay: float):
        self.delay = delay
        self.inner = BasicPlanner()

    def plan(self, goal, max_steps=None):
        time.sleep(self.delay)
        return self.inner.plan(goal, max_steps=max_steps)


class _SlowExecutor:
    """An executor that takes its time, to prove the request does not wait for it."""

    def __init__(self, delay: float):
        self.delay = delay
        self.inner = ORCHESTRATOR.executor

    def execute(self, request):
        time.sleep(self.delay)
        return self.inner.execute(request)


def _awaiting(client, settle, name: str) -> dict:
    task = settle(client.post("/api/agent/run", json={"goal": f'اكتب ملف {name} فيه "مرحبا"'}))
    assert task["status"] == "awaiting_approval", task
    return task


def test_retry_answers_at_once_and_finishes_in_the_worker(client, settle, monkeypatch):
    task = _awaiting(client, settle, "routing-retry.txt")
    client.post(f"/api/agent/tasks/{task['id']}/cancel", json={})

    # Planning takes over a second. If the request planned it, this would block.
    monkeypatch.setattr(ORCHESTRATOR, "planner", _SlowPlanner(1.2))

    started = time.monotonic()
    response = client.post(f"/api/agent/tasks/{task['id']}/retry")
    elapsed = time.monotonic() - started

    assert response.status_code == 200, response.text
    fresh = response.json()
    assert fresh["status"] == "queued", "the retry is queued, not planned in the request"
    assert elapsed < 0.6, f"the request waited {elapsed:.2f}s for work it does not own"

    done = settle(response)
    assert done["status"] == "awaiting_approval", "the worker planned it and parked it at the gate"
    assert done["retry_of"] == task["id"]


def test_approve_answers_at_once_and_finishes_in_the_worker(client, settle, monkeypatch):
    task = _awaiting(client, settle, "routing-approve.txt")
    approval = task["approvals"][0]

    # The post-approval step takes a second. The request must not carry it.
    monkeypatch.setattr(ORCHESTRATOR, "executor", _SlowExecutor(1.0))

    started = time.monotonic()
    response = client.post(f"/api/approvals/{approval['id']}/approve", json={})
    elapsed = time.monotonic() - started

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["approval"]["status"] == "approved"
    assert body["task"]["status"] == "queued", "the task is handed to the worker, not run here"
    assert elapsed < 0.6, f"the request waited {elapsed:.2f}s for the step it approved"

    done = settle(body["task"])
    assert done["status"] == "completed"


def test_an_approval_approved_twice_runs_once(client, settle):
    task = _awaiting(client, settle, "routing-once.txt")
    approval = task["approvals"][0]

    first = client.post(f"/api/approvals/{approval['id']}/approve", json={})
    assert first.status_code == 200, first.text
    second = client.post(f"/api/approvals/{approval['id']}/approve", json={})
    assert second.status_code == 409, "an approval that is already decided cannot be approved again"

    done = settle(first.json()["task"])
    assert done["status"] == "completed"

    with connect() as c:
        runs = c.execute(
            "SELECT count(*) AS n FROM audit_log WHERE approval_id=? AND action='tool.execute' AND outcome='ok'",
            (approval["id"],),
        ).fetchone()["n"]
    assert runs == 1, f"the approved step ran {runs} times"


# ------------------------------------------------------------------- streaming
class _DropsAfterOnePiece(httpx.AsyncByteStream):
    """A provider that sends one piece and then the connection dies."""

    async def __aiter__(self):
        yield '{"message":{"content":"أ"}}\n'.encode("utf-8")
        raise httpx.ReadError("connection dropped")


def test_a_stream_falls_back_before_the_first_token(monkeypatch):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if request.url.host == OLLAMA_HOST:
            return _refused(request)
        return httpx.Response(
            200,
            text='data: {"choices":[{"delta":{"content":"مرحبا"}}]}\n\ndata: [DONE]\n\n',
        )

    _routing(monkeypatch, CLOUD_BASE_URL=f"http://{CLOUD_HOST}/v1", CLOUD_API_KEY="test-key", CLOUD_MODEL="fake-1")
    _transport(monkeypatch, handler)

    answered = []

    async def collect():
        pieces = []
        async for piece in providers.chat_stream([{"role": "user", "content": "x"}], on_answer=answered.append):
            pieces.append(piece)
        return pieces

    pieces = asyncio.run(collect())

    assert "".join(pieces) == "مرحبا"
    assert answered == ["openai_compatible"], "the reply must name the provider that produced it"
    assert any(OLLAMA_HOST in url for url in seen)


def test_a_stream_that_already_started_is_not_restarted_on_another_provider(monkeypatch):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if request.url.host == OLLAMA_HOST:
            return httpx.Response(200, stream=_DropsAfterOnePiece())
        return httpx.Response(200, text="data: not reached\n\n")

    _routing(monkeypatch, CLOUD_BASE_URL=f"http://{CLOUD_HOST}/v1", CLOUD_API_KEY="test-key", CLOUD_MODEL="fake-1")
    _transport(monkeypatch, handler)

    pieces = []

    async def collect():
        async for piece in providers.chat_stream([{"role": "user", "content": "x"}]):
            pieces.append(piece)

    with pytest.raises(providers.ProviderUnavailable):
        asyncio.run(collect())

    assert pieces == ["أ"], "the client keeps what it already received"
    assert not any(CLOUD_HOST in url for url in seen), "switching now would hand the user two beginnings"
