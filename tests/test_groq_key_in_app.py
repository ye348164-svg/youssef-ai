"""Cycle 14: Groq key entered inside the app, encrypted and per-user."""

import os
import uuid
from pathlib import Path

from app import config, keys
from app.users import set_current_user

FAKE = "gsk-test-cycle14-not-a-real-key-123456"


def _register(client, prefix):
    username = f"{prefix}-{uuid.uuid4().hex[:8]}"
    r = client.post("/api/users/register",
                    json={"username": username, "password": "password-123"})
    assert r.status_code == 200, r.text
    data = r.json()
    return data, {"Authorization": f"Bearer {data['token']}"}


def test_groq_key_saved_encrypted_per_user(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    alice, ah = _register(client, "groq-alice")
    bob, bh = _register(client, "groq-bob")

    # Anonymous cannot save or read status in public mode.
    assert client.post("/api/settings/groq-key", json={"key": FAKE}).status_code == 401
    assert client.get("/api/settings/groq-key").status_code == 401

    r = client.post("/api/settings/groq-key", json={"key": FAKE}, headers=ah)
    assert r.status_code == 200, r.text
    assert r.json() == {"saved": True, "provider": "groq", "source": "user", "scope": "private"}
    assert FAKE not in r.text

    status = client.get("/api/settings/groq-key", headers=ah)
    assert status.json()["saved"] is True
    assert FAKE not in status.text
    # Bob does not inherit Alice's key.
    assert client.get("/api/settings/groq-key", headers=bh).json()["source"] != "user"
    set_current_user(bob["id"])
    try:
        assert keys.get_key("groq") != FAKE
    finally:
        set_current_user(None)
    set_current_user(alice["id"])
    try:
        assert keys.get_key("groq") == FAKE
    finally:
        set_current_user(None)

    # At rest: encrypted, owner-only permissions, no plaintext anywhere.
    path = Path(os.environ["PROVIDER_KEYS_PATH"])
    raw = path.read_text(encoding="utf-8")
    assert FAKE not in raw
    assert "enc:v1:" in raw
    assert (path.stat().st_mode & 0o777) == 0o600


def test_android_settings_has_groq_key_field():
    root = Path(__file__).resolve().parents[1]
    java = (root / "android-app/app/src/main/java/com/youssefai/app/MainActivity.java").read_text(
        encoding="utf-8")
    assert "مفتاح Groq (اختياري)" in java
    assert "/api/settings/groq-key" in java
    assert "TYPE_TEXT_VARIATION_PASSWORD" in java
    assert "الحالة: محفوظ" in java
