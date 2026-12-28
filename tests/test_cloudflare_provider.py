"""Cloudflare control Worker provider (cloudflare/control-worker).

What is proven here, with an httpx MockTransport instead of a real Worker:

* the provider is configured only with address + token + model, and an
  unconfigured Cloudflare is never contacted;
* in ``auto`` it is tried before Ollama, and choosing it puts it first;
* the wire is the OpenAI chat shape the Worker accepts, token in the
  Authorization header, streaming included;
* in Cloudflare mode the keyless tail (Kilo/Pollinations) is OFF by default
  and only an explicit KEYLESS_FALLBACK_ENABLED=1 turns it back on, while
  outside Cloudflare mode the old keyless default is unchanged;
* the token never appears in a status payload, only its hint.
"""

import asyncio
import json

import httpx
import pytest

from app import config, keys, provider_settings, providers

TOKEN = "test-worker-token-not-a-real-secret"
MODEL = "@cf/meta/llama-3.1-8b-instruct"


@pytest.fixture()
def cloudflare(monkeypatch):
    """Cloudflare configured, Ollama on, keyless at its (unset) default."""
    values = {
        "OLLAMA_ENABLED": True,
        "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
        "OLLAMA_MODEL": "llama3.2",
        "AI_FALLBACK_CHAIN": "",
        "PROVIDER_MAX_ATTEMPTS": 1,
        "PROVIDER_RETRY_BACKOFF_MS": 0,
        "PROVIDER_HEALTH_TTL_SECONDS": 0,
        "CLOUD_BASE_URL": "",
        # No ambient env key may decide this test's routing.
        "OPENAI_API_KEY": "",
        "ANTHROPIC_API_KEY": "",
        "GEMINI_API_KEY": "",
        "CLOUD_API_KEY": "",
        "GROQ_API_KEY": "",
        "OPENROUTER_API_KEY": "",
        "CLOUDFLARE_API_TOKEN": "",
        "CLOUDFLARE_BASE_URL": "https://worker.test/v1",
        "CLOUDFLARE_MODEL": MODEL,
        # Enabled-but-not-explicit is what an unset env var means; that is
        # exactly the state whose Cloudflare-mode default is under test.
        "KEYLESS_FALLBACK_ENABLED": True,
        "KEYLESS_FALLBACK_EXPLICIT": False,
        "KILO_BASE_URL": "https://ai-gateway.kilo.ai/api/v1",
        "KILO_MODEL": "kilo-auto/free",
        "POLLINATIONS_BASE_URL": "https://text.pollinations.ai",
        "POLLINATIONS_MODEL": "openai-fast",
    }
    for name, value in values.items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(
        provider_settings, "_state", {"choice": "auto", "models": {}}
    )
    for name in providers.KEYED:
        keys.clear_key(name)
    keys.set_key("cloudflare", TOKEN)
    providers.clear_health_cache()
    monkeypatch.setattr(providers, "TRANSPORT", None)
    monkeypatch.setattr(providers, "TRANSPORTS", {})
    yield
    keys.clear_key("cloudflare")
    providers.clear_health_cache()


def _transport(monkeypatch, handler):
    monkeypatch.setattr(providers, "TRANSPORT", httpx.MockTransport(handler))


def _ask():
    return asyncio.run(providers.chat([{"role": "user", "content": "اهلا"}]))


def test_auto_tries_cloudflare_before_ollama_and_keyless_stays_off(cloudflare):
    assert providers.is_configured("cloudflare")
    assert providers.chain() == ["cloudflare", "ollama"], (
        "Cloudflare before Ollama in auto, and no keyless tail by default "
        "in Cloudflare mode"
    )
    assert not providers.keyless_enabled()
    assert not providers.is_configured("kilo")


def test_explicit_keyless_opt_in_reenables_the_tail_in_cloudflare_mode(
    cloudflare, monkeypatch
):
    monkeypatch.setattr(config, "KEYLESS_FALLBACK_EXPLICIT", True)
    assert providers.keyless_enabled()
    assert providers.chain() == ["cloudflare", "ollama", "kilo", "pollinations"]


def test_keyless_default_is_unchanged_outside_cloudflare_mode(cloudflare):
    keys.clear_key("cloudflare")
    assert not providers.cloudflare_mode()
    assert providers.keyless_enabled()
    assert providers.chain() == ["ollama", "kilo", "pollinations"]


def test_choosing_cloudflare_alone_also_closes_keyless_by_default(
    cloudflare, monkeypatch
):
    keys.clear_key("cloudflare")
    monkeypatch.setattr(
        provider_settings, "_state", {"choice": "cloudflare", "models": {}}
    )
    assert providers.cloudflare_mode()
    assert not providers.keyless_enabled()
    assert providers.chain() == ["ollama"]


def test_ai_provider_env_can_choose_cloudflare(cloudflare, monkeypatch):
    monkeypatch.setattr(config, "AI_PROVIDER", "cloudflare")
    monkeypatch.setattr(provider_settings, "_state", {"models": {}})
    assert provider_settings.choice() == "cloudflare"
    assert providers.chain()[0] == "cloudflare"


def test_chat_uses_the_openai_wire_with_the_worker_token(cloudflare, monkeypatch):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": MODEL,
                "choices": [{"message": {"role": "assistant", "content": "أهلًا"}}],
            },
        )

    _transport(monkeypatch, handler)
    answer = _ask()

    assert seen["url"] == "https://worker.test/v1/chat/completions"
    assert seen["auth"] == f"Bearer {TOKEN}"
    assert TOKEN not in seen["url"]
    assert seen["body"]["model"] == MODEL
    assert seen["body"]["messages"][-1] == {"role": "user", "content": "اهلا"}
    assert answer.provider == "cloudflare"
    assert answer.text == "أهلًا"
    assert answer.notice is None


def test_cloudflare_streams_openai_chunks(cloudflare, monkeypatch):
    def handler(request):
        assert json.loads(request.content.decode("utf-8"))["stream"] is True
        return httpx.Response(
            200,
            content=(
                'data: {"choices":[{"delta":{"content":"أه"}}]}\n'
                'data: {"choices":[{"delta":{"content":"لًا"}}]}\n'
                "data: [DONE]\n"
            ).encode("utf-8"),
        )

    _transport(monkeypatch, handler)

    async def collect():
        return [
            piece
            async for piece in providers.chat_stream(
                [{"role": "user", "content": "اهلا"}]
            )
        ]

    assert "".join(asyncio.run(collect())) == "أهلًا"


def test_worker_failure_falls_back_to_ollama_and_says_so(cloudflare, monkeypatch):
    def handler(request):
        if request.url.host == "127.0.0.1":
            return httpx.Response(
                200,
                json={
                    "model": "llama3.2",
                    "message": {"role": "assistant", "content": "من المحلي"},
                },
            )
        return httpx.Response(
            502, json={"error": {"code": "upstream_error", "type": "server_error"}}
        )

    _transport(monkeypatch, handler)
    answer = _ask()
    assert answer.provider == "ollama"
    assert answer.fell_back is True
    assert answer.notice and "الموديل اللي على الجهاز" in answer.notice


def test_unconfigured_cloudflare_is_never_contacted(cloudflare, monkeypatch):
    keys.clear_key("cloudflare")
    monkeypatch.setattr(config, "OLLAMA_ENABLED", False)
    monkeypatch.setattr(config, "KEYLESS_FALLBACK_ENABLED", False)
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, json={})

    _transport(monkeypatch, handler)
    assert providers.chain() == []
    with pytest.raises(providers.ProviderUnavailable):
        _ask()
    assert calls == [], "no token means the Worker is not contacted at all"


def test_status_reports_cloudflare_without_the_token(cloudflare, monkeypatch):
    def handler(request):
        if request.url.path.endswith("/models"):
            assert request.headers.get("authorization") == f"Bearer {TOKEN}"
            return httpx.Response(200, json={"data": [{"id": MODEL}]})
        return httpx.Response(200, json={"models": []})

    _transport(monkeypatch, handler)
    snapshot = providers.status_snapshot()
    entry = next(
        item for item in snapshot["providers"] if item["name"] == "cloudflare"
    )
    assert entry["configured"] is True
    assert entry["key_present"] is True
    assert entry["model"] == MODEL
    assert entry["models"] == [MODEL]
    assert snapshot["chain"] == ["cloudflare", "ollama"]
    raw = json.dumps(snapshot, ensure_ascii=False)
    assert TOKEN not in raw, "a status payload never carries the token"
    assert "…" + TOKEN[-4:] in raw
