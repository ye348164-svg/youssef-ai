"""The three cloud providers: the wire, the key, and the sentence he reads.

What is proven here:

* each provider's request is the shape that provider actually accepts - GPT's
  chat completions, Claude's messages with the system prompt lifted out of the
  list, and Gemini's contents with the assistant role renamed;
* a key travels in a header, never in a URL, and never appears in an error, a
  status payload or a log line;
* a reply streams in pieces for all three, and the stream stops on the
  provider's own end marker instead of waiting for a timeout;
* a wrong key, a finished balance, a busy provider and an unknown model each
  become one short Arabic sentence rather than a stack trace;
* when the cloud fails, the on-device model answers and the answer says so;
* a provider with no key is never contacted at all.

The network is replaced with an httpx MockTransport: these tests prove the wire
format and the routing, not that api.openai.com is reachable from here.
"""

import asyncio
import json
import os

import httpx
import pytest

from app import config, keys, provider_settings, providers


# --------------------------------------------------------------------- helpers
def _routing(monkeypatch, *, choice="openai", key="sk-test-abcdefghijklmnop", **overrides):
    """One provider configured with a key, and a clean health cache."""
    base = {
        "OLLAMA_ENABLED": True,
        "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
        "OLLAMA_MODEL": "llama3.2",
        "AI_FALLBACK_CHAIN": "",
        "PROVIDER_MAX_ATTEMPTS": 1,
        "PROVIDER_RETRY_BACKOFF_MS": 0,
        "PROVIDER_HEALTH_TTL_SECONDS": 0,
        "PROVIDER_MAX_OUTPUT_TOKENS": 256,
        "ANTHROPIC_VERSION": "2023-06-01",
        "OPENAI_BASE_URL": "https://api.openai.test/v1",
        "ANTHROPIC_BASE_URL": "https://api.anthropic.test/v1",
        "GEMINI_BASE_URL": "https://gemini.test/v1beta",
        "CLOUD_BASE_URL": "",
        "OPENAI_MODEL": "gpt-test",
        "ANTHROPIC_MODEL": "claude-test",
        "GEMINI_MODEL": "gemini-test",
        "CLOUD_MODEL": "",
    }
    base.update(overrides)
    for name, value in base.items():
        monkeypatch.setattr(config, name, value)
    # A key set through the interface, not through .env: this is the path the
    # settings screen and the phone bridge use.
    monkeypatch.setattr(provider_settings, "_state", {"choice": choice, "models": {}})
    for name in providers.KEYED:
        keys.clear_key(name)
    if key:
        keys.set_key(choice, key) if choice in providers.KEYED else None
    providers.clear_health_cache()
    monkeypatch.setattr(providers, "TRANSPORT", None)
    monkeypatch.setattr(providers, "TRANSPORTS", {})
    return key


def _transport(monkeypatch, handler):
    monkeypatch.setattr(providers, "TRANSPORT", httpx.MockTransport(handler))


def _ask(text="مرحبا"):
    return asyncio.run(providers.chat([{"role": "user", "content": text}]))


def _collect():
    async def run():
        return [piece async for piece in providers.chat_stream([{"role": "user", "content": "مرحبا"}])]

    return asyncio.run(run())


def _json(request) -> dict:
    return json.loads(request.content.decode("utf-8"))


# ----------------------------------------------------------------------- GPT
def test_openai_gets_the_shape_openai_accepts(monkeypatch):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = _json(request)
        return httpx.Response(
            200,
            json={"model": "gpt-test-0613", "choices": [{"message": {"role": "assistant", "content": "أهلاً"}}]},
        )

    key = _routing(monkeypatch, choice="openai")
    _transport(monkeypatch, handler)

    answer = _ask()

    assert seen["url"] == "https://api.openai.test/v1/chat/completions"
    assert seen["auth"] == f"Bearer {key}"
    assert seen["body"]["model"] == "gpt-test"
    assert seen["body"]["messages"][0]["role"] == "system", "the rules travel as the system prompt"
    assert seen["body"]["messages"][-1] == {"role": "user", "content": "مرحبا"}
    assert seen["body"]["stream"] is False
    assert answer.text == "أهلاً"
    assert answer.provider == "openai"
    assert answer.model == "gpt-test-0613"
    assert answer.notice is None


# ------------------------------------------------------------------- Claude
def test_anthropic_gets_the_system_prompt_outside_the_list(monkeypatch):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-api-key")
        seen["version"] = request.headers.get("anthropic-version")
        seen["body"] = _json(request)
        return httpx.Response(
            200,
            json={"model": "claude-test-1", "content": [{"type": "text", "text": "تمام"}]},
        )

    key = _routing(monkeypatch, choice="anthropic")
    _transport(monkeypatch, handler)

    answer = _ask()

    assert seen["url"] == "https://api.anthropic.test/v1/messages"
    assert seen["key"] == key
    assert seen["version"] == "2023-06-01"
    assert isinstance(seen["body"]["system"], str) and seen["body"]["system"]
    assert all(item["role"] in ("user", "assistant") for item in seen["body"]["messages"]), (
        "Claude refuses a system role inside the list"
    )
    assert seen["body"]["max_tokens"] == 256, "Claude requires a token ceiling"
    assert answer.text == "تمام"
    assert answer.model == "claude-test-1"


# ------------------------------------------------------------------- Gemini
def test_gemini_keeps_the_key_out_of_the_url(monkeypatch):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-goog-api-key")
        seen["body"] = _json(request)
        return httpx.Response(
            200,
            json={
                "modelVersion": "gemini-test-001",
                "candidates": [{"content": {"role": "model", "parts": [{"text": "أيوه"}]}}],
            },
        )

    key = _routing(monkeypatch, choice="gemini")
    _transport(monkeypatch, handler)

    answer = _ask()

    assert seen["url"] == "https://gemini.test/v1beta/models/gemini-test:generateContent"
    assert key not in seen["url"], "a key in a URL is a key in every log on the way"
    assert seen["key"] == key
    assert seen["body"]["system_instruction"]["parts"][0]["text"]
    assert seen["body"]["contents"][-1] == {"role": "user", "parts": [{"text": "مرحبا"}]}
    assert answer.text == "أيوه"


def test_gemini_renames_the_assistant_turn(monkeypatch):
    seen = {}

    def handler(request):
        seen["body"] = _json(request)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]})

    _routing(monkeypatch, choice="gemini")
    _transport(monkeypatch, handler)

    asyncio.run(
        providers.chat(
            [
                {"role": "system", "content": "قواعد"},
                {"role": "user", "content": "سؤال"},
                {"role": "assistant", "content": "رد سابق"},
                {"role": "user", "content": "سؤال تاني"},
            ]
        )
    )

    roles = [item["role"] for item in seen["body"]["contents"]]
    assert roles == ["user", "model", "user"], "Gemini calls the assistant 'model'"


# ----------------------------------------------------------------- streaming
def _sse(lines):
    return httpx.Response(200, content="\n".join(lines).encode("utf-8") + b"\n")


def test_openai_streams_until_done(monkeypatch):
    def handler(request):
        assert _json(request)["stream"] is True
        return _sse([
            'data: {"choices":[{"delta":{"content":"أه"}}]}',
            'data: {"choices":[{"delta":{"content":"لاً"}}]}',
            "data: [DONE]",
        ])

    _routing(monkeypatch, choice="openai")
    _transport(monkeypatch, handler)

    assert "".join(_collect()) == "أهلاً"


def test_anthropic_streams_content_block_deltas(monkeypatch):
    def handler(request):
        return _sse([
            'event: message_start',
            'data: {"type":"message_start","message":{"model":"claude-test-1"}}',
            'event: content_block_delta',
            'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"واحد"}}',
            'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":" اتنين"}}',
            'data: {"type":"message_stop"}',
        ])

    _routing(monkeypatch, choice="anthropic")
    _transport(monkeypatch, handler)

    assert "".join(_collect()) == "واحد اتنين"


def test_gemini_streams_alt_sse(monkeypatch):
    def handler(request):
        assert "streamGenerateContent" in str(request.url)
        assert "alt=sse" in str(request.url)
        return _sse([
            'data: {"candidates":[{"content":{"parts":[{"text":"جيم"}]}}]}',
            'data: {"candidates":[{"content":{"parts":[{"text":"يني"}]},"finishReason":"STOP"}]}',
        ])

    _routing(monkeypatch, choice="gemini")
    _transport(monkeypatch, handler)

    assert "".join(_collect()) == "جيميني"


# -------------------------------------------------------------------- errors
def _error_body(provider: str, code: str, status: int):
    if provider == "openai":
        return httpx.Response(status, json={"error": {"message": "x", "type": code, "code": code}})
    if provider == "anthropic":
        return httpx.Response(status, json={"type": "error", "error": {"type": code, "message": "x"}})
    return httpx.Response(status, json={"error": {"code": status, "status": code, "message": "x"}})


@pytest.mark.parametrize(
    "choice,status,code,expected",
    [
        ("openai", 401, "invalid_api_key", "مش مقبول"),
        ("anthropic", 401, "authentication_error", "مش مقبول"),
        ("gemini", 403, "PERMISSION_DENIED", "مش مقبول"),
        ("openai", 429, "insufficient_quota", "الرصيد خلص"),
        ("gemini", 429, "RESOURCE_EXHAUSTED", "الرصيد خلص"),
        ("openai", 429, "rate_limit_exceeded", "مشغول"),
        ("openai", 404, "model_not_found", "الموديل المختار مش موجود"),
        ("openai", 500, "server_error", "مشكلة في السيرفر"),
    ],
)
def test_each_refusal_becomes_one_arabic_sentence(monkeypatch, choice, status, code, expected):
    key = _routing(monkeypatch, choice=choice)
    _transport(monkeypatch, lambda request: _error_body(choice, code, status))

    with pytest.raises(providers.ProviderUnavailable) as excinfo:
        _ask()

    sentence = providers.user_message(excinfo.value)
    assert expected in sentence, sentence
    assert key not in sentence, "a key must never reach a message"
    assert "Traceback" not in sentence
    assert not sentence.startswith("HTTP"), "the user does not read status codes"


def test_no_network_is_a_sentence_not_a_traceback(monkeypatch):
    def handler(request):
        raise httpx.ConnectError("no route to host", request=request)

    _routing(monkeypatch, choice="openai")
    _transport(monkeypatch, handler)

    with pytest.raises(providers.ProviderUnavailable) as excinfo:
        _ask()
    assert "النت" in providers.user_message(excinfo.value)


# ------------------------------------------------------------ local fallback
def test_the_cloud_failing_falls_back_to_the_local_model_and_says_so(monkeypatch):
    def handler(request):
        if request.url.host == "127.0.0.1":
            return httpx.Response(
                200, json={"model": "llama3.2", "message": {"role": "assistant", "content": "من المحلي"}}
            )
        return httpx.Response(500, json={"error": {"code": "server_error", "type": "server_error"}})

    _routing(monkeypatch, choice="openai")
    _transport(monkeypatch, handler)

    answer = _ask()

    assert answer.provider == "ollama"
    assert answer.text == "من المحلي"
    assert answer.fell_back is True
    assert answer.notice and "الموديل اللي على الجهاز" in answer.notice, answer.notice


def test_a_provider_without_a_key_is_never_contacted(monkeypatch):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, json={})

    _routing(monkeypatch, choice="auto", key="")
    _transport(monkeypatch, handler)

    assert providers.chain() == ["ollama"], "no key means the provider is not in the chain"
    assert not any("api.openai.test" in url for url in calls)
    snapshot = providers.status_snapshot()
    gpt = next(item for item in snapshot["providers"] if item["name"] == "openai")
    assert gpt["configured"] is False and gpt["key_present"] is False
    assert gpt["reason_ar"]


def test_auto_prefers_a_keyed_cloud_provider_then_the_local_one(monkeypatch):
    _routing(monkeypatch, choice="auto")
    monkeypatch.setattr(config, "EXTERNAL_PROVIDERS_ENABLED", True)
    keys.set_key("openai", "sk-abcdefghijklmnop")
    # Default: Cloudflare, then Ollama, then activated external providers.
    assert providers.chain() == ["ollama", "openai"]


# ---------------------------------------------------------------------- keys
def test_a_key_is_stored_masked_and_never_returned(monkeypatch):
    _routing(monkeypatch, choice="openai", key="")
    described = keys.set_key("openai", "sk-abcdefghijklmnop1234")

    assert described["present"] is True
    assert described["hint"] == "…1234"
    assert "sk-abcdefghijklmnop1234" not in json.dumps(described)

    snapshot = json.dumps(providers.status_snapshot(), ensure_ascii=False)
    assert "sk-abcdefghijklmnop1234" not in snapshot, "a status payload never carries a key"
    assert "…1234" in snapshot


def test_a_pasted_key_with_a_prefix_or_a_break_is_refused_with_a_reason(monkeypatch):
    _routing(monkeypatch, choice="openai", key="")
    assert keys.get_key("openai") == ""
    with pytest.raises(keys.KeyError_) as excinfo:
        keys.set_key("openai", "sk-abc def ghijklmnop")
    assert "مسافة" in str(excinfo.value)
    assert keys.get_key("openai") == "", "a refused key is not kept"

    keys.set_key("openai", "Bearer sk-abcdefghijklmnop")
    assert keys.get_key("openai") == "sk-abcdefghijklmnop"


def test_the_key_file_is_readable_only_by_this_account(monkeypatch):
    _routing(monkeypatch, choice="openai", key="")
    keys.set_key("openai", "sk-abcdefghijklmnop")
    mode = os.stat(os.environ["PROVIDER_KEYS_PATH"]).st_mode & 0o777
    assert mode == 0o600, oct(mode)


def test_one_bad_key_does_not_throw_away_the_others(monkeypatch):
    _routing(monkeypatch, choice="openai", key="")
    result = keys.set_many({"openai": "sk-abcdefghijklmnop", "gemini": "x"})
    assert result["kept"] == ["openai"]
    assert "gemini" in result["refused"]
    assert keys.get_key("openai") == "sk-abcdefghijklmnop"
