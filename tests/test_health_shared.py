"""Provider health is shared through the database, not held in one process.

What is proven here:

* a probe one process made is read by another process instead of probed again,
  so two workers report the same truth about the same engine;
* an expired row is probed again, so a recovered engine is noticed;
* a row with a timestamp in the future is not trusted;
* the last answer is shared the same way.
"""

import json

import httpx
import pytest

from app import config, db, providers

OLLAMA_HOST = "127.0.0.1"
CLOUD_HOST = "cloud.test"


@pytest.fixture(autouse=True)
def _database():
    """These tests are about the database, so they need it created.

    They do not use the HTTP client, and the shared cache is a table: without
    this the file would depend on another test having initialised the database
    first, which is an order dependency, not a proof.
    """
    from app.db import init_db

    init_db()


# --------------------------------------------------------------------- helpers
def _routing(monkeypatch, **overrides):
    base = {
        "AI_PROVIDER": "ollama",
        "OLLAMA_ENABLED": True,
        "AI_FALLBACK_CHAIN": "",
        "PROVIDER_MAX_ATTEMPTS": 1,
        "PROVIDER_RETRY_BACKOFF_MS": 0,
        "PROVIDER_HEALTH_TTL_SECONDS": 30,
        "CLOUD_BASE_URL": "",
        "CLOUD_API_KEY": "",
        "CLOUD_MODEL": "",
    }
    base.update(overrides)
    for key, value in base.items():
        monkeypatch.setattr(config, key, value)
    providers.clear_health_cache()
    monkeypatch.setattr(providers, "TRANSPORT", None)
    return base


def _transport(monkeypatch, handler):
    monkeypatch.setattr(providers, "TRANSPORT", httpx.MockTransport(handler))


def _cloud_ok(text="أهلاً، أنا المزود السحابي"):
    return httpx.Response(
        200,
        json={"model": "fake-1", "choices": [{"message": {"role": "assistant", "content": text}}]},
    )


def _cloud_only(monkeypatch, text="أهلاً، أنا المزود السحابي"):
    """The cloud provider is the only configured one, and it answers."""

    def handler(request):
        return _cloud_ok(text)

    _routing(
        monkeypatch,
        AI_PROVIDER="openai_compatible",
        OLLAMA_ENABLED=False,
        CLOUD_BASE_URL=f"http://{CLOUD_HOST}/v1",
        CLOUD_API_KEY="test-key",
        CLOUD_MODEL="fake-1",
    )
    _transport(monkeypatch, handler)


# -------------------------------------------------------- health, across processes
def test_the_health_cache_is_shared_through_the_database(monkeypatch):
    hits = []

    def handler(request):
        hits.append(str(request.url))
        return httpx.Response(200, json={"models": [{"name": "qwen2.5:0.5b"}]})

    _routing(monkeypatch, PROVIDER_HEALTH_TTL_SECONDS=30)
    _transport(monkeypatch, handler)

    first = providers.health("ollama")
    assert first["cached"] is False and len(hits) == 1

    # A second process has an empty in-memory cache. It must still see the probe
    # the first one made, because the cache is the database row, not the memory.
    providers._health_cache.clear()
    second = providers.health("ollama")

    assert len(hits) == 1, "another process must not probe again inside the window"
    assert second["cached"] is True
    assert second["models"] == ["qwen2.5:0.5b"]

    with db.connect() as c:
        row = c.execute("SELECT value, checked_at FROM provider_health WHERE name='ollama'").fetchone()
    assert row is not None, "the shared cache is a row, not a dict in one process"
    assert json.loads(row["value"])["reachable"] is True


def test_an_expired_health_row_is_probed_again(monkeypatch):
    hits = []

    def handler(request):
        hits.append(str(request.url))
        return httpx.Response(200, json={"models": []})

    _routing(monkeypatch, PROVIDER_HEALTH_TTL_SECONDS=30)
    _transport(monkeypatch, handler)

    providers.health("ollama")
    providers._health_cache.clear()
    monkeypatch.setattr(config, "PROVIDER_HEALTH_TTL_SECONDS", 0)
    providers.health("ollama")

    assert len(hits) == 2, "an expired window is probed again, so a recovered engine is noticed"


def test_a_health_row_with_a_future_timestamp_is_not_trusted(monkeypatch):
    hits = []

    def handler(request):
        hits.append(str(request.url))
        return httpx.Response(200, json={"models": []})

    _routing(monkeypatch, PROVIDER_HEALTH_TTL_SECONDS=30)
    _transport(monkeypatch, handler)

    providers.health("ollama")
    with db.connect() as c:
        # A clock that moved backwards must not freeze the cache forever.
        c.execute("UPDATE provider_health SET checked_at=checked_at+3600 WHERE name='ollama'")
    providers._health_cache.clear()
    providers.health("ollama")

    assert len(hits) == 2


def test_the_last_answer_is_shared_through_the_database(monkeypatch):
    _routing(monkeypatch)
    providers._remember("ollama", "qwen2.5:0.5b", streamed=False)

    # A second process holds no memory of the reply. The answer is still known,
    # because it was written down where both processes can read it.
    monkeypatch.setattr(providers, "_last", None)
    shared = providers.last_answer()

    assert shared is not None
    assert shared["provider"] == "ollama"
    assert shared["model"] == "qwen2.5:0.5b"
