"""Cycle 12: keyless free fallback (Kilo, then Pollinations).

No account, key or card: these providers answer only after every keyed
provider and the local model, and before the explicit unavailable message.
"""

import asyncio

import httpx
import pytest

from app import config, keys, provider_settings, providers


@pytest.fixture()
def keyless(monkeypatch):
    monkeypatch.setattr(config, "KEYLESS_FALLBACK_ENABLED", True)
    monkeypatch.setattr(config, "OLLAMA_ENABLED", False)
    provider_settings.update(choice_name="auto")
    providers.clear_health_cache()
    yield
    providers.TRANSPORT = None
    providers.clear_health_cache()
    import os

    if config.PROVIDER_SETTINGS_PATH and os.path.exists(config.PROVIDER_SETTINGS_PATH):
        os.remove(config.PROVIDER_SETTINGS_PATH)
    provider_settings._state = None


def _ok(text="أهلًا بيك"):
    return httpx.Response(
        200,
        json={"model": "free-model", "choices": [{"message": {"content": text}}]},
    )


def test_keyless_is_last_after_keyed_and_local(keyless, monkeypatch):
    monkeypatch.setattr(config, "OLLAMA_ENABLED", True)
    monkeypatch.setattr(config, "EXTERNAL_PROVIDERS_ENABLED", True)
    keys.set_key("groq", "gsk-test-key-123456")
    try:
        assert providers.chain() == ["ollama", "groq", "kilo", "pollinations"]
    finally:
        keys.clear_key("groq")


def test_no_key_still_answers_via_kilo_without_authorization(keyless):
    seen = []

    def handler(request):
        seen.append(request)
        return _ok()

    providers.TRANSPORT = httpx.MockTransport(handler)
    answer = asyncio.run(providers.chat([{"role": "user", "content": "اهلا"}]))
    assert answer.provider == "kilo"
    assert answer.text == "أهلًا بيك"
    assert "authorization" not in seen[0].headers
    assert str(seen[0].url) == "https://ai-gateway.kilo.ai/api/v1/chat/completions"


def test_kilo_failure_falls_back_to_pollinations(keyless):
    def handler(request):
        if "kilo.ai" in str(request.url):
            return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})
        assert "authorization" not in request.headers
        return _ok("من Pollinations")

    providers.TRANSPORT = httpx.MockTransport(handler)
    answer = asyncio.run(providers.chat([{"role": "user", "content": "اهلا"}]))
    assert answer.provider == "pollinations"
    assert answer.text == "من Pollinations"
    assert answer.notice and "Pollinations" in answer.notice


def test_keyless_quota_message_never_says_charge(keyless):
    providers.TRANSPORT = httpx.MockTransport(
        lambda request: httpx.Response(402, json={"error": {"code": "FREE_LIMIT"}})
    )
    with pytest.raises(providers.ProviderUnavailable) as excinfo:
        asyncio.run(providers.chat([{"role": "user", "content": "اهلا"}]))
    message = providers.user_message(excinfo.value)
    assert "المجاني" in message
    assert "اشحن" not in message


def test_keyless_can_be_turned_off(keyless, monkeypatch):
    monkeypatch.setattr(config, "KEYLESS_FALLBACK_ENABLED", False)
    assert providers.chain() == []
    assert not providers.is_configured("kilo")


def test_mock_never_reaches_keyless(keyless):
    provider_settings.update(choice_name="mock")
    assert providers.chain() == ["mock"]
