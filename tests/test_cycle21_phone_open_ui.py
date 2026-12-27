"""Cycle 21: «افتح التيكتوك» executes on the paired phone, not the model."""
import pytest

from app import config, main as main_module
from app.agent.planner import BasicPlanner, parse_open_app_command


@pytest.mark.parametrize("message,app", [
    ("افتح التيكتوك", "TikTok"),
    ("افتح تيكتوك", "TikTok"),
    ("افتح تيك توك", "TikTok"),
    ("شغّل الواتساب", "WhatsApp"),
    ("افتحلي اليوتيوب", "YouTube"),
    ("ممكن تفتح الانستجرام؟", "Instagram"),
    ("open TikTok", "TikTok"),
    ("launch WhatsApp please", "WhatsApp"),
    ("افتح الكاميرا", "الكاميرا"),
])
def test_open_app_spellings_resolve(message, app):
    assert parse_open_app_command(message) == app
    steps = BasicPlanner().plan(message)
    assert steps[0].tool == "phone_command"
    assert steps[0].args == {"action": "open", "app": app}


@pytest.mark.parametrize("message", [
    "ازاي افتح تيكتوك؟",
    "افتح الملف",
    "افتح الرابط ده",
    "اعمل فيديو تيك توك",
    "اهلا، انت مين؟",
])
def test_non_commands_do_not_open_apps(message):
    assert parse_open_app_command(message) is None


def _guest(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    guest = client.post("/api/users/guest", json={"name": "phone", "age": 20})
    return {"Authorization": f"Bearer {guest.json()['token']}"}


def test_chat_open_tiktok_queues_on_paired_phone_without_model(client, monkeypatch):
    headers = _guest(client, monkeypatch)
    monkeypatch.setattr(main_module, "_PHONE_OPEN_CONFIRM_SECONDS", 0)
    pairing = client.post("/api/phone/pairing", headers=headers)
    assert pairing.status_code == 200, pairing.text
    paired = client.post("/api/phone/pair", json={
        "code": pairing.json()["code"], "name": "تليفون يوسف"})
    assert paired.status_code == 200, paired.text
    device_token = paired.json()["device_token"]

    reply = client.post("/api/chat", headers=headers,
                        json={"message": "افتح التيكتوك"})
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["provider"] == "agent-tools"
    assert body["tool"] == "phone_command"
    assert "بعت أمر فتح TikTok" in body["answer"]
    assert "ما عنديش أداة" not in body["answer"]
    assert "وافق" not in body["answer"]

    polled = client.get("/api/phone/poll",
                        headers={"x-device-token": device_token})
    assert polled.status_code == 200, polled.text
    commands = polled.json()["commands"]
    assert len(commands) == 1
    assert commands[0]["type"] == "open_app"
    assert commands[0]["payload"]["app"] == "TikTok"
    assert commands[0]["payload"]["package"] == "com.zhiliaoapp.musically"
    ack = client.post("/api/phone/ack",
                      headers={"x-device-token": device_token},
                      json={"command_id": commands[0]["id"], "ok": True,
                            "detail": "اتفتح التطبيق"})
    assert ack.status_code == 200


def test_chat_open_tiktok_unpaired_fails_clearly_at_once(client, monkeypatch):
    headers = _guest(client, monkeypatch)
    reply = client.post("/api/chat", headers=headers,
                        json={"message": "افتح تيكتوك"})
    body = reply.json()
    assert body["tool"] == "phone_command"
    assert body["task_status"] == "failed"
    assert "مش مقترن" in body["answer"]
    assert "وافق" not in body["answer"]
