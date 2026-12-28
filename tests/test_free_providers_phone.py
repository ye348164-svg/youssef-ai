"""Cycle 5: free providers (Groq -> OpenRouter fallback) and phone control."""

import asyncio
import json

import httpx
import pytest

from app import keys, phone_control, provider_settings, providers


@pytest.fixture()
def free_keys(monkeypatch):
    # External providers are off by default; this suite explicitly
    # activates them (docs/external-activations.md).
    from app import config
    monkeypatch.setattr(config, "EXTERNAL_PROVIDERS_ENABLED", True)
    keys.set_key("groq", "gsk-test-key-123456")
    keys.set_key("openrouter", "sk-or-test-key-123456")
    provider_settings.update(choice_name="auto")
    providers.clear_health_cache()
    yield
    keys.clear_key("groq")
    keys.clear_key("openrouter")
    # Restore "no stored choice": other suites rely on AI_PROVIDER alone.
    import os
    from app import config
    if config.PROVIDER_SETTINGS_PATH and os.path.exists(config.PROVIDER_SETTINGS_PATH):
        os.remove(config.PROVIDER_SETTINGS_PATH)
    provider_settings._state = None
    providers.TRANSPORT = None
    providers.clear_health_cache()


def test_groq_and_openrouter_are_configured_from_env_keys(free_keys):
    assert providers.is_configured("groq")
    assert providers.is_configured("openrouter")
    assert providers.base_url("groq") == "https://api.groq.com/openai/v1"
    assert providers.model_for("openrouter") == "openrouter/free"
    chain = providers.chain()
    # Default order: Cloudflare (unconfigured here), Ollama, then the
    # explicitly activated external providers.
    assert chain == ["ollama", "groq", "openrouter"]


def test_groq_rate_limit_falls_back_to_openrouter(free_keys):
    def handler(request):
        if "groq.com" in str(request.url):
            return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})
        return httpx.Response(200, json={
            "model": "openrouter/free",
            "choices": [{"message": {"content": "أهلًا بيك"}}],
        })

    providers.TRANSPORT = httpx.MockTransport(handler)
    answer = asyncio.run(providers.chat([{"role": "user", "content": "سلام"}]))
    assert answer.text == "أهلًا بيك"
    assert answer.provider == "openrouter"
    assert answer.fell_back


def test_no_free_key_means_not_configured_and_never_called(monkeypatch):
    keys.clear_key("groq")
    keys.clear_key("openrouter")
    assert not providers.is_configured("groq")
    assert "groq" not in providers.chain()
    state = providers.health("groq", use_cache=False)
    assert state["reason"] == "not configured"


def test_browser_voice_is_in_the_page(client):
    html = client.get("/").text
    assert "speechSynthesis" in html
    assert "SpeechRecognition" in html
    assert "ar-EG" in html
    assert "voice-upload" in html


# ------------------------------------------------------------- phone control
def _paired(user="owner-1"):
    pairing = phone_control.create_pairing(user)
    return phone_control.pair_device(pairing["code"], "تليفون يوسف")


def test_pairing_code_is_single_use():
    pairing = phone_control.create_pairing("owner-2")
    device = phone_control.pair_device(pairing["code"], "phone")
    assert device["device_token"]
    with pytest.raises(phone_control.PhoneControlError):
        phone_control.pair_device(pairing["code"], "phone again")


def test_open_app_known_package_and_poll_signature():
    device = _paired("owner-3")
    queued = phone_control.enqueue("owner-3", device["device_id"], "open_app", {"app": "TikTok"})
    assert queued["status"] == "pending"
    polled = phone_control.poll(device["device_token"])
    assert len(polled["commands"]) == 1
    command = polled["commands"][0]
    assert command["payload"]["package"] == "com.zhiliaoapp.musically"
    assert phone_control.verify_signature(
        command["id"], command["payload"], command["expires_at"],
        command["signature"], device_token=device["device_token"])
    phone_control.ack(device["device_token"], command["id"], True, "opened")


def test_send_message_waits_for_confirmation():
    device = _paired("owner-4")
    queued = phone_control.enqueue(
        "owner-4", device["device_id"], "send_message",
        {"app": "WhatsApp", "contact": "فلان", "text": "انت اجمد واحد"})
    assert queued["needs_confirmation"]
    assert phone_control.poll(device["device_token"])["commands"] == []
    phone_control.confirm("owner-4", queued["command_id"], True)
    commands = phone_control.poll(device["device_token"])["commands"]
    assert commands[0]["payload"]["package"] == "com.whatsapp"
    assert commands[0]["payload"]["text"] == "انت اجمد واحد"


def test_killswitch_cancels_and_blocks():
    device = _paired("owner-5")
    phone_control.enqueue("owner-5", device["device_id"], "open_app", {"app": "eFootball"})
    phone_control.set_killswitch("owner-5", True)
    assert phone_control.poll(device["device_token"])["commands"] == []
    with pytest.raises(phone_control.PhoneControlError):
        phone_control.enqueue("owner-5", device["device_id"], "home", {})
    phone_control.set_killswitch("owner-5", False)


def test_revoked_device_cannot_poll():
    device = _paired("owner-6")
    phone_control.revoke_device("owner-6", device["device_id"])
    with pytest.raises(phone_control.PhoneControlError):
        phone_control.poll(device["device_token"])
    events = [e["event"] for e in phone_control.audit_list("owner-6")]
    assert "device_revoked" in events


def test_android_game_template_and_apk_workflow_exist():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    assert (root / "templates/android-game/app/src/main/java/com/youssefai/game/MainActivity.java").is_file()
    workflow = (root / ".github/workflows/build-apk.yml").read_text(encoding="utf-8")
    assert "assembleDebug" in workflow and "upload-artifact" in workflow


def test_android_game_scaffold_files():
    from app.tools.dev_media import _scaffold_files
    slug, files = _scaffold_files("my-game", "android-game")
    assert slug == "my-game"
    assert "app/build.gradle" in files
    assert any(name.endswith("MainActivity.java") for name in files)
