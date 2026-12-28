"""Cycle 16: speed, Egyptian Arabic cleanup, key card, voice, video style."""
from pathlib import Path

from app import config, keys, providers, voice
from app.tools.dev_media import preview_video

ROOT = Path(__file__).resolve().parents[1]
FAKE = "fake-key-cycle16-123456"


def _guest(client, name):
    r = client.post("/api/users/guest", json={"name": name, "age": 20})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_keyless_timeout_is_short():
    assert config.KEYLESS_TIMEOUT_SECONDS <= 20


def test_clean_reply_removes_foreign_leaks_keeps_code_and_names():
    text = ("أهلًا بيك في المدينة المستقبلية scenery و attached و cidade "
            "و比如 والولد ماشي مع YOUSSEF AI في الشارع الكبير النهارده "
            "```print('scenery')```")
    out = providers.clean_reply(text)
    assert "scenery" not in out.split("```")[0]
    assert "attached" not in out and "cidade" not in out
    assert "比如" not in out
    assert "YOUSSEF AI" in out
    assert "print('scenery')" in out
    assert providers.clean_reply("Hello scenery attached") == "Hello scenery attached"


def test_keys_card_all_fields_encrypted_and_isolated(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    ah = _guest(client, "card-a")
    bh = _guest(client, "card-b")
    assert client.get("/api/settings/keys-card").status_code == 401
    fields = client.get("/api/settings/keys-card", headers=ah).json()["fields"]
    names = [f["provider"] for f in fields]
    assert names == ["groq", "openrouter", "gemini", "agnes", "magic_hour",
                     "supabase_url", "supabase_publishable", "supabase_secret"]
    for name in names:
        value = "https://example.supabase.co" if name == "supabase_url" else FAKE
        r = client.post("/api/settings/keys-card", headers=ah,
                        json={"provider": name, "key": value})
        assert r.status_code == 200, r.text
        assert FAKE not in r.text
    mine = client.get("/api/settings/keys-card", headers=ah).json()["fields"]
    assert all(f["saved"] for f in mine)
    assert FAKE not in str(mine)
    theirs = client.get("/api/settings/keys-card", headers=bh).json()["fields"]
    assert not any(f["saved"] and f["source"] == "user" for f in theirs)
    stored = Path(config.PROVIDER_KEYS_PATH).read_text(encoding="utf-8")
    assert FAKE not in stored and "enc:v1:" in stored
    bad = client.post("/api/settings/keys-card", headers=ah,
                      json={"provider": "supabase_url", "key": "http://x.example"})
    assert bad.status_code == 400


def test_voice_status_honest_fallback_and_groq_path(client):
    status = voice.status()
    assert status["fallback"] == "android_speech_recognizer"
    assert status["google_used"] is False
    # TTS is free Egyptian edge-tts; STT still needs a Groq/configured key.
    if status["tts"]["available"]:
        assert status["tts"]["requires_key"] is False
        assert "ar-EG-SalmaNeural" in status["tts"]["voices"]
    if not status["stt"]["available"]:
        assert "Groq" in status["reason"]
        assert "أندرويد" in status["reason"]


def test_video_preview_styles(workspace_dir):
    workspace_dir.mkdir(parents=True, exist_ok=True)
    (workspace_dir / "a.png").write_bytes(b"\x89PNG")
    for style in ("cinematic", "anime", "social"):
        out = preview_video("a.png", "v.mp4", 2, "", style)
        assert out["style"] == style
        assert "zoompan" in out["motion"]


def test_android_and_web_have_password_key_card():
    java = (ROOT / "android-app/app/src/main/java/com/youssefai/app/"
            "MainActivity.java").read_text(encoding="utf-8")
    assert "/api/settings/keys-card" in java
    assert "TYPE_TEXT_VARIATION_PASSWORD" in java
    for name in ("groq", "openrouter", "gemini", "agnes", "magic_hour"):
        assert name in java
    # Database credentials are server-environment only since 7.1; the
    # phone must not collect a database secret.
    assert "supabase" not in java.lower()
    assert "استنى شوية" in java
    html = (ROOT / "static/index.html").read_text(encoding="utf-8")
    assert "keys-card" in html and 'type="password" id="card-' in html


def test_owner_key_global_normal_user_cannot_replace(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    def reg(username):
        r = client.post("/api/users/register",
                        json={"username": username, "password": "password-123"})
        assert r.status_code == 200, r.text
        d = r.json()
        return d, {"Authorization": f"Bearer {d['token']}"}
    owner, oh = reg("owner-cycle16")
    monkeypatch.setenv("OWNER_USER_IDS", str(owner["id"]))
    normal, nh = reg("normal-cycle16")
    other, xh = reg("other-cycle16")
    owner_key = "owner-global-key-123456"
    r = client.post("/api/settings/keys-card", headers=oh,
                    json={"provider": "groq", "key": owner_key})
    assert r.json()["scope"] == "global"
    # Every user sees it saved (global) and spends it.
    for headers in (nh, xh):
        fields = client.get("/api/settings/keys-card", headers=headers).json()
        groq = [f for f in fields["fields"] if f["provider"] == "groq"][0]
        assert groq["saved"] is True and groq["scope"] == "global"
        assert fields["you_are_owner"] is False
    from app.users import set_current_user
    set_current_user(normal["id"])
    try:
        assert keys.get_key("groq") == owner_key
    finally:
        set_current_user(None)
    # Normal user's key is private and does not replace the global one.
    r = client.post("/api/settings/keys-card", headers=nh,
                    json={"provider": "groq", "key": "normal-private-123456"})
    assert r.json()["scope"] == "private"
    set_current_user(other["id"])
    try:
        assert keys.get_key("groq") == owner_key
    finally:
        set_current_user(None)
    set_current_user(normal["id"])
    try:
        assert keys.get_key("groq") == "normal-private-123456"
    finally:
        set_current_user(None)
