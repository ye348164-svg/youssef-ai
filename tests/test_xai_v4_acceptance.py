"""X AI 4.0 acceptance: speech, creation, control, speed from chat."""
import time
import uuid

import pytest

from app import config


def guest(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    r = client.post("/api/users/guest", json={"name": "accept", "age": 20})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def chat(client, headers, message, cid=None):
    body = {"message": message}
    if cid:
        body["conversation_id"] = cid
    started = time.perf_counter()
    r = client.post("/api/chat", headers=headers, json=body)
    assert r.status_code == 200, r.text
    return r.json(), (time.perf_counter() - started) * 1000


def test_fast_speech_memory_and_calculation(client, monkeypatch):
    h = guest(client, monkeypatch)
    body, ms = chat(client, h, "انت مين ومين اللي عملك؟")
    assert "X AI" in body["answer"] and "يوسف" in body["answer"]
    assert body["latency_ms"] < 500 and ms < 5000
    body, _ = chat(client, h, "انا ساكن في المعادي وبحب اللون الأزرق وهدفي أتعلم برمجة")
    assert "هدفك تتعلم برمجة" in body["answer"]
    body, _ = chat(client, h, "أنا ساكن فين وبحب لون إيه وهدفي إيه؟")
    assert "المعادي" in body["answer"] and "الأزرق" in body["answer"]
    assert "برمجة" in body["answer"]
    body, _ = chat(client, h, "احسب ١٥٪ من ٢٤٠٠")
    assert "360" in body["answer"]


def test_creation_game_app_and_control_from_chat(client, monkeypatch):
    h = guest(client, monkeypatch)
    suffix = uuid.uuid4().hex[:6]
    for prompt in (f"اعمل لعبة stars4-{suffix}: اجمع النجوم",
                   f"اعمل تطبيق app4-{suffix}"):
        body, _ = chat(client, h, prompt)
        assert body["task_status"] == "completed", body
        assert "وافق" not in body["answer"] and "{" not in body["answer"]
        assert ".zip" in body["answer"] and "تنزيل" in body["answer"]
    body, _ = chat(client, h, "افتح تيك توك")
    assert body["tool"] == "phone_command"
    assert body["task_status"] == "failed" and "مش مقترن" in body["answer"]


@pytest.mark.skipif(__import__("shutil").which("ffmpeg") is None,
                    reason="ffmpeg unavailable")
def test_video_from_chat_immediately(client, monkeypatch):
    h = guest(client, monkeypatch)
    monkeypatch.setattr("app.video_provider.provider_status",
                        lambda: {"configured": False})
    body, _ = chat(client, h, "اعمل فيديو أنمي قصير عن مدينة مستقبلية")
    # No adult key: explicit refusal, never motion graphics as anime.
    assert ".mp4" not in body["answer"], body
    assert "Agnes" in body["answer"] and "الإعدادات" in body["answer"]


def test_voice_options_and_owner_key_isolation(client, monkeypatch):
    h = guest(client, monkeypatch)
    options = client.get("/api/voice/options", headers=h)
    assert options.status_code == 200, options.text
    assert options.json().get("google_used") is False
    assert len(options.json().get("voices") or []) >= 20
    admin = client.get("/api/admin/users", headers=h)
    assert admin.status_code == 403
