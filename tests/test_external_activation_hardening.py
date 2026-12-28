"""Explicit-activation defaults + Owner/Agent/voice/files/control hardening.

Default routing is Cloudflare Workers AI then local Ollama. Every other
external/keyless service (third-party chat providers, Kilo/Pollinations,
edge-tts, web search/fetch, Agnes/Magic Hour, Supabase) is off until the
operator explicitly activates it (docs/external-activations.md). A saved
key alone activates nothing.
"""

import httpx
import pytest

from app import config, keys, phone_control, provider_settings, providers


@pytest.fixture()
def routing(monkeypatch):
    values = {
        "OLLAMA_ENABLED": True,
        "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
        "OLLAMA_MODEL": "llama3.2",
        "AI_FALLBACK_CHAIN": "",
        "EXTERNAL_PROVIDERS_ENABLED": False,
        "EXTERNAL_PROVIDERS": frozenset(),
        "KEYLESS_FALLBACK_ENABLED": False,
        "KEYLESS_FALLBACK_EXPLICIT": False,
        "CLOUDFLARE_BASE_URL": "https://worker.test/v1",
        "CLOUDFLARE_MODEL": "@cf/meta/llama-3.1-8b-instruct",
        "GROQ_BASE_URL": "https://api.groq.test/v1",
        "GROQ_MODEL": "groq-test",
        "OPENAI_BASE_URL": "https://api.openai.test/v1",
        "OPENAI_MODEL": "gpt-test",
        "CLOUD_BASE_URL": "",
        "PROVIDER_HEALTH_TTL_SECONDS": 0,
    }
    for name, value in values.items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(provider_settings, "_state",
                        {"choice": "auto", "models": {}})
    for name in providers.KEYED:
        keys.clear_key(name)
    providers.clear_health_cache()
    yield monkeypatch
    for name in providers.KEYED:
        keys.clear_key(name)
    providers.clear_health_cache()


def test_default_chain_is_cloudflare_then_ollama_only(routing):
    keys.set_key("cloudflare", "worker-token-test")
    keys.set_key("groq", "gsk-test-key-123456")  # key alone: no activation
    keys.set_key("openai", "sk-test-key-123456")
    assert providers.chain() == ["cloudflare", "ollama"]
    assert not providers.is_configured("groq")
    assert not providers.external_enabled("groq")
    state = providers.health("groq", use_cache=False)
    assert state["reachable"] is False
    assert "مش مفعّل" in state["reason_ar"]


def test_explicit_external_activation_comes_after_ollama(routing):
    keys.set_key("cloudflare", "worker-token-test")
    keys.set_key("groq", "gsk-test-key-123456")
    routing.setattr(config, "EXTERNAL_PROVIDERS", frozenset({"groq"}))
    assert providers.chain() == ["cloudflare", "ollama", "groq"]


def test_naming_a_provider_is_its_explicit_activation(routing):
    keys.set_key("groq", "gsk-test-key-123456")
    routing.setattr(provider_settings, "_state",
                    {"choice": "groq", "models": {}})
    assert providers.external_enabled("groq")
    assert providers.chain()[0] == "groq"
    assert "openai" not in providers.chain()


def test_owner_key_probe_is_explicit_but_does_not_route(routing):
    keys.set_key("groq", "gsk-test-key-123456")
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"data": [{"id": "groq-test"}]})

    routing.setattr(providers, "TRANSPORT", httpx.MockTransport(handler))
    # Status/health never contacts a gated provider...
    assert providers.health("groq", use_cache=False)["reachable"] is False
    assert seen == []
    # ...but the owner's explicit "test this key" probe does, once,
    # without putting the provider in the routing chain.
    state = providers.health("groq", use_cache=False, explicit_probe=True)
    assert state["ok"] is True and len(seen) == 1
    assert "groq" not in providers.chain()


def test_supabase_needs_explicit_enable(monkeypatch):
    from app import supabase_client

    env = {"SUPABASE_URL": "https://x.supabase.co",
           "SUPABASE_PUBLISHABLE_KEY": "pub",
           "SUPABASE_SECRET_KEY": "sec"}
    cfg = supabase_client.load_config(env)
    assert cfg.enabled is False and cfg.configured is False
    assert "SUPABASE_ENABLED" in cfg.status()["reason"]
    cfg = supabase_client.load_config({**env, "SUPABASE_ENABLED": "1"})
    assert cfg.configured is True
    # Plaintext URL never carries keys.
    cfg = supabase_client.load_config(
        {**env, "SUPABASE_ENABLED": "1",
         "SUPABASE_URL": "http://x.supabase.co"})
    assert cfg.configured is False


def test_supabase_storage_paths_cannot_traverse():
    from app.supabase_client import (SupabaseClient, SupabaseConfig,
                                     SupabaseError)

    client = SupabaseClient(SupabaseConfig(
        url="https://x.supabase.co", publishable_key="pub", enabled=True),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={})))
    for bad in ("../other/file", "/abs/file", "a//b", "a/./b", ""):
        with pytest.raises(SupabaseError):
            client.signed_url(bad, "token")


def test_edge_tts_and_web_and_video_default_off(monkeypatch):
    from app import video_provider, voice
    from app.tools.base import ToolError
    from app.tools.practical import web_search
    from app.tools.web import fetch_url

    monkeypatch.setattr(config, "EDGE_TTS_ENABLED", False)
    monkeypatch.setattr(config, "EXTERNAL_PROVIDERS_ENABLED", False)
    monkeypatch.setattr(config, "EXTERNAL_PROVIDERS", frozenset())
    assert voice._edge_enabled() is False
    assert voice.status()["tts"]["available"] is False
    assert voice.prewarm_common_phrases_async() is False

    monkeypatch.setattr(config, "WEB_ACCESS_ENABLED", False)
    with pytest.raises(ToolError):
        web_search("أخبار")
    with pytest.raises(ToolError):
        fetch_url("https://example.com/")

    monkeypatch.setattr(config, "VIDEO_PROVIDER_ENABLED", False)
    keys.set_key("agnes", "agnes-test-key")
    try:
        status = video_provider.provider_status()
        assert status["configured"] is False
        assert status["enabled"] is False
    finally:
        keys.clear_key("agnes")


def test_phone_pairing_single_live_code_and_atomic_ack():
    first = phone_control.create_pairing("harden-user")
    second = phone_control.create_pairing("harden-user")
    with pytest.raises(phone_control.PhoneControlError):
        phone_control.pair_device(first["code"], "old")
    device = phone_control.pair_device(second["code"], "phone")
    with pytest.raises(phone_control.PhoneControlError):
        phone_control.pair_device(second["code"], "again")

    queued = phone_control.enqueue(
        "harden-user", device["device_id"], "open_app", {"app": "TikTok"})
    polled = phone_control.poll(device["device_token"])["commands"]
    assert len(polled) == 1
    command = polled[0]
    assert phone_control.verify_signature(
        command["id"], command["payload"], command["expires_at"],
        command["signature"], device_token=device["device_token"])
    # Without the device token the signature does not verify (no known
    # constant fallback secret).
    assert not phone_control.verify_signature(
        command["id"], command["payload"], command["expires_at"],
        command["signature"])
    assert phone_control.ack(
        device["device_token"], command["id"], True)["ok"] is True
    with pytest.raises(phone_control.PhoneControlError):
        phone_control.ack(device["device_token"], command["id"], False)


def test_phone_payload_is_bounded():
    pairing = phone_control.create_pairing("harden-user-2")
    device = phone_control.pair_device(pairing["code"], "phone")
    with pytest.raises(phone_control.PhoneControlError):
        phone_control.enqueue(
            "harden-user-2", device["device_id"], "type_text",
            {"text": "x" * 9000})


def test_multi_run_respects_daily_task_limit(client, monkeypatch):
    from app.agent.multi import enqueue_multi
    from app import users

    monkeypatch.setattr(config, "USER_DAILY_TASK_LIMIT", 2)
    users.set_current_user(987654)
    try:
        with pytest.raises(ValueError, match="daily task limit"):
            enqueue_multi(None, "هدف أول\nهدف تاني")
    finally:
        users.set_current_user(None)


def test_tool_args_are_bounded(client):
    response = client.post(
        "/api/tools/calculator/run",
        json={"args": {"expression": "1+" * 40000}})
    assert response.status_code == 422


def test_download_refuses_symlink_escape(client, workspace_dir):
    workspace_dir.mkdir(parents=True, exist_ok=True)
    outside = workspace_dir.parent / "outside-secret.txt"
    outside.write_text("secret", encoding="utf-8")
    link = workspace_dir / "link.txt"
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to(outside)
    try:
        response = client.get("/api/files/download",
                              params={"path": "link.txt"})
        assert response.status_code == 404
        assert "secret" not in response.text
    finally:
        link.unlink(missing_ok=True)
        outside.unlink(missing_ok=True)


def test_supabase_jwt_verification_is_cached(monkeypatch):
    from app import supabase_client, users

    calls = []

    class FakeClient:
        def user(self, token):
            calls.append(token)
            return {"id": "11111111-1111-1111-1111-111111111111",
                    "email": "owner@example.com"}

    monkeypatch.setenv("SUPABASE_ENABLED", "1")
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "pub")
    monkeypatch.setattr(supabase_client, "client", lambda: FakeClient())
    users._SUPABASE_CACHE.clear()

    class Req:
        headers = {"authorization": "Bearer aaa.bbb.ccc"}

    first = users.supabase_shadow_user(Req())
    second = users.supabase_shadow_user(Req())
    assert first["supabase_id"] == second["supabase_id"]
    assert len(calls) == 1, "one outbound verification, then cache"
    users._SUPABASE_CACHE.clear()
