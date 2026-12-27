"""The provider and the model are part of the saved reply.

What is proven here:

* a reply stores the provider and the model that produced it, so a conversation
  reloaded later still says who answered;
* a streamed reply saves the same thing, not only the live frame;
* an existing database gains those columns without losing a row.
"""

import json
import sqlite3

import httpx

from app import config, db, providers

OLLAMA_HOST = "127.0.0.1"
CLOUD_HOST = "cloud.test"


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


# ------------------------------------------------------- the provider, reloaded
def test_a_reloaded_conversation_names_the_provider(client, monkeypatch):
    _cloud_only(monkeypatch)

    response = client.post("/api/chat", json={"message": "مرحبا"})
    assert response.status_code == 200, response.text
    conversation_id = response.json()["conversation_id"]

    rows = client.get(f"/api/conversations/{conversation_id}").json()
    answer = [row for row in rows if row["role"] == "assistant"][-1]
    assert answer["content"] == "أهلاً، أنا المزود السحابي"
    assert answer["provider"] == "openai_compatible", "the saved reply must name its provider"
    assert answer["model"] == "fake-1", "and the model that produced it"


def test_a_streamed_reply_saves_its_provider(client, monkeypatch):
    def handler(request):
        return httpx.Response(
            200,
            text='data: {"choices":[{"delta":{"content":"مرحبا"}}]}\n\ndata: [DONE]\n\n',
        )

    _routing(
        monkeypatch,
        AI_PROVIDER="openai_compatible",
        OLLAMA_ENABLED=False,
        CLOUD_BASE_URL=f"http://{CLOUD_HOST}/v1",
        CLOUD_API_KEY="test-key",
        CLOUD_MODEL="fake-1",
    )
    _transport(monkeypatch, handler)

    with client.stream("POST", "/api/chat/stream", json={"message": "مرحبا"}) as response:
        assert response.status_code == 200
        frames = "".join(response.iter_text())
    assert '"provider": "openai_compatible"' in frames, frames[-400:]

    # The same name is in the saved history, not only in the stream that ended.
    conversation_id = None
    for line in frames.splitlines():
        if line.startswith("data:"):
            payload = json.loads(line[len("data:"):].strip())
            if payload.get("conversation_id"):
                conversation_id = payload["conversation_id"]
    assert conversation_id is not None
    rows = client.get(f"/api/conversations/{conversation_id}").json()
    answer = [row for row in rows if row["role"] == "assistant"][-1]
    assert answer["content"] == "مرحبا"
    assert answer["provider"] == "openai_compatible"
    assert answer["model"] == "fake-1"


def test_an_old_database_gains_the_provider_columns_without_losing_rows(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL DEFAULT 'محادثة جديدة',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO conversations(title) VALUES ('قديمة');
        INSERT INTO messages(conversation_id, role, content) VALUES (1, 'user', 'سؤال');
        INSERT INTO messages(conversation_id, role, content) VALUES (1, 'assistant', 'رد');
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(db, "DATABASE_PATH", str(path))
    db.init_db()

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(messages)")}
    rows = conn.execute("SELECT role, content, provider, model FROM messages ORDER BY id").fetchall()
    conn.close()

    assert {"provider", "model"} <= columns, "the migration adds both columns"
    assert [row["content"] for row in rows] == ["سؤال", "رد"], "no row was lost"
    assert rows[1]["provider"] is None, "an old reply says 'not recorded', not a made-up name"


