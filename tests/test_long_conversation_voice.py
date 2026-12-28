"""Long conversation without invention, measured latency, and voice paths.

Voice is exercised with a test provider only (monkeypatched HTTP); that
proves the wiring, not a real provider. Without configuration the
endpoints must say voice is off instead of faking it.
"""

import time

from app import config, voice
from app.conversation_summary import refresh_summary
from app.db import connect
from app.prompt_assembly import assemble


def _seed_conversation(facts_first=True):
    with connect() as c:
        cur = c.execute("INSERT INTO conversations(title) VALUES ('long')")
        cid = cur.lastrowid
        rows = []
        if facts_first:
            rows.append(("user", "اسمي يوسف وبحب الشاي بالنعناع"))
            rows.append(("user", "قررت أعمل تطبيق ألعاب وعندي 3 مشروعات"))
        for i in range(40):
            rows.append(("user", f"رسالة عادية رقم {i} عن أي كلام"))
            rows.append(("assistant", f"رد عادي {i}"))
        c.executemany(
            "INSERT INTO messages(conversation_id, role, content) VALUES (?, ?, ?)",
            [(cid, role, text) for role, text in rows],
        )
    return cid


def test_summary_keeps_early_facts_with_sources(client):
    cid = _seed_conversation()
    summary = refresh_summary(cid)
    assert "اسمي يوسف" in summary
    assert "قررت أعمل تطبيق ألعاب" in summary
    assert "[msg " in summary  # every fact carries its source message
    built = assemble("أنا اسمي إيه وبحب إيه؟", [], summary=summary)
    assert "اسمي يوسف" in built["system"]
    assert [x for x in built["report"]["sections"] if x["name"] == "summary"][0]["chars"] > 0


def test_chat_measures_latency(client):
    started = time.monotonic()
    response = client.post("/api/chat", json={"message": "سلام"})
    assert response.status_code in (200, 503)  # provider may be absent here
    if response.status_code == 200:
        assert isinstance(response.json()["latency_ms"], int)
        assert response.json()["latency_ms"] >= 0
    assert time.monotonic() - started < 30


def test_voice_unconfigured_is_honest(client, monkeypatch):
    # No VOICE_API_KEY: Egyptian TTS still works server-side via
    # edge-tts (mocked here), while STT honestly refuses without a
    # Groq/configured key. No Google on either path.
    monkeypatch.setattr(config, "VOICE_PROVIDER", "")
    monkeypatch.setattr(config, "VOICE_BASE_URL", "")
    monkeypatch.setattr(config, "VOICE_API_KEY", "")
    monkeypatch.setattr(voice, "_groq_key", lambda: "")
    monkeypatch.setattr(voice, "_edge_enabled", lambda: True)
    monkeypatch.setattr(
        voice, "_edge_synthesize",
        lambda text, name, rate, pitch, volume="+0%": b"\xff\xf3egyptian-mp3")
    status = client.get("/api/voice/status").json()
    assert status["tts"]["available"] is True
    assert status["tts"]["requires_key"] is False
    assert status["stt"]["available"] is False and status["reason"]
    assert status["google_used"] is False
    speak = client.post("/api/voice/speak", json={"text": "سلام"})
    assert speak.status_code == 200
    assert speak.headers["x-voice-provider"] == "edge-tts"
    transcribe = client.post(
        "/api/voice/transcribe",
        files={"file": ("voice.webm", b"fake-audio", "audio/webm")},
    )
    assert transcribe.status_code == 503


def test_voice_with_test_provider(client, monkeypatch):
    monkeypatch.setattr(config, "VOICE_PROVIDER", "test")
    monkeypatch.setattr(config, "VOICE_BASE_URL", "http://voice.test/v1")
    monkeypatch.setattr(config, "VOICE_API_KEY", "test-key")

    class FakeResponse:
        def __init__(self, json_data=None, content=b""):
            self.status_code = 200
            self._json = json_data or {}
            self.content = content

        def json(self):
            return self._json

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_bytes(self):
            yield self.content

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, **kwargs):
            assert kwargs["headers"]["Authorization"] == "Bearer test-key"
            if url.endswith("/audio/transcriptions"):
                return FakeResponse({"text": "سلام يا يوسف"})
            return FakeResponse(content=b"ID3-fake-mp3")

        def stream(self, method, url, **kwargs):
            return self.post(url, **kwargs)

    monkeypatch.setattr(voice.httpx, "Client", FakeClient)
    # The configured provider is the fallback: it answers when the free
    # Egyptian edge-tts path is down.
    monkeypatch.setattr(voice, "_edge_enabled", lambda: True)

    def dead_edge(text, name, rate, pitch, volume="+0%"):
        raise RuntimeError("edge down")

    monkeypatch.setattr(voice, "_edge_synthesize", dead_edge)
    assert client.get("/api/voice/status").json()["configured"] is True
    heard = client.post(
        "/api/voice/transcribe",
        files={"file": ("voice.webm", b"audio-bytes", "audio/webm")},
    )
    assert heard.status_code == 200 and heard.json()["text"] == "سلام يا يوسف"
    spoken = client.post("/api/voice/speak", json={"text": "أهلًا بيك"})
    assert spoken.status_code == 200 and spoken.content == b"ID3-fake-mp3"
    assert spoken.headers["content-type"].startswith("audio/mpeg")
