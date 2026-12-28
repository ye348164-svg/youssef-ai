"""Deep memory + deterministic fast path: the confirmed live failures.

1. «انت مين ومين اللي عملك؟» returned a 503 (empty Kilo reply, no
   fallback). Identity must answer with no model at all.
2. «ساكن في حدايق حلوان وبحب الأخضر» was forgotten in a new
   conversation. Facts must be saved automatically and recalled across
   conversations, with corrections replacing the old fact.
3. Arithmetic went to the model. It must go to the calculator tool.
4. An empty provider reply must retry once, then fall back — not 503.
"""

import asyncio
import time
import uuid

import httpx
import pytest

from app import config, fast_path, main as main_module, provider_settings, providers


def _guest(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    guest = client.post("/api/users/guest", json={
        "name": "deep-" + uuid.uuid4().hex[:8], "age": 20})
    assert guest.status_code == 200, guest.text
    return {"Authorization": f"Bearer {guest.json()['token']}"}


def _chat(client, headers, message, conversation_id=None):
    body = {"message": message}
    if conversation_id is not None:
        body["conversation_id"] = conversation_id
    response = client.post("/api/chat", headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response.json()


# ------------------------------------------------------------------ identity
def test_identity_answers_without_any_model(client, monkeypatch):
    headers = _guest(client, monkeypatch)

    async def dead_model(messages):
        raise providers.ProviderUnavailable(
            [{"provider": "kilo", "detail": "the answer had no message content",
              "transient": True, "attempt": 1, "kind": "empty",
              "user_message": "رد Kilo جه فاضي."}])

    monkeypatch.setattr(main_module, "chat", dead_model)
    started = time.monotonic()
    body = _chat(client, headers, "انت مين ومين اللي عملك؟")
    elapsed = time.monotonic() - started
    assert body["provider"] == "deterministic" and body["tool"] == "identity"
    assert "X AI" in body["answer"] and "يوسف" in body["answer"]
    assert "صاحب المشروع" in body["answer"]
    assert elapsed < 1.0, f"identity took {elapsed:.2f}s"
    for message in ("مين اللي عملك؟", "اسمك إيه؟", "عرفني بنفسك",
                    "who are you?", "who made you?"):
        body = _chat(client, headers, message)
        assert body["tool"] == "identity", message
        assert "X AI" in body["answer"] and (
            "يوسف" in body["answer"] or "Youssef" in body["answer"])


# -------------------------------------------------------------------- memory
def test_facts_survive_into_a_new_conversation(client, monkeypatch):
    headers = _guest(client, monkeypatch)
    first = _chat(client, headers, "ساكن في حدايق حلوان وبحب الأخضر")
    assert "حفظتها" in first["answer"]
    # A brand-new conversation (no conversation_id) still knows.
    body = _chat(client, headers, "أنا ساكن فين وبحب لون إيه؟")
    assert body["provider"] == "deterministic"
    assert body["tool"] == "memory_recall"
    assert "حدايق حلوان" in body["answer"] and "الأخضر" in body["answer"]
    body = _chat(client, headers, "فاكرني؟")
    assert "حدايق حلوان" in body["answer"]


def test_correction_replaces_the_old_fact(client, monkeypatch):
    headers = _guest(client, monkeypatch)
    _chat(client, headers, "ساكن في حدايق حلوان وبحب الأخضر")
    _chat(client, headers, "لأ غيرت رأيي، لوني المفضل أزرق")
    body = _chat(client, headers, "أنا ساكن فين وبحب لون إيه؟")
    assert "حدايق حلوان" in body["answer"]
    assert "أزرق" in body["answer"] and "أخضر" not in body["answer"]


def test_profile_reaches_the_prompt_for_personal_questions(client, monkeypatch):
    headers = _guest(client, monkeypatch)
    _chat(client, headers, "ساكن في حدايق حلوان وبحب الأخضر")
    # A personal phrasing with no shared content word still carries the
    # profile into the assembled prompt for the model path.
    from app import prompt_assembly, users
    from app.db import connect

    with connect() as c:
        row = c.execute(
            "SELECT user_id FROM conversations ORDER BY id DESC LIMIT 1"
        ).fetchone()
    users.set_current_user(row["user_id"])
    try:
        built = prompt_assembly.assemble("رشح لي حاجة على ذوقي وقريبة مني")
        assert "حدايق حلوان" in built["system"]
        assert "الأخضر" in built["system"]
        # An unrelated question carries no profile.
        built = prompt_assembly.assemble("What is the capital of Japan?")
        assert "حدايق حلوان" not in built["system"]
    finally:
        users.set_current_user(None)


def test_questions_hypotheticals_and_secrets_are_not_saved(client, monkeypatch):
    headers = _guest(client, monkeypatch)
    _chat(client, headers, "هو أنا ساكن في حلوان؟")
    _chat(client, headers, "لو كنت ساكن في باريس كنت هبقى مبسوط")
    body = _chat(client, headers, "أنا ساكن فين؟")
    assert "باريس" not in body["answer"] and "حلوان" not in body["answer"]
    assert fast_path.capture_facts("الباسورد بتاعي هو بحب الأخضر") == []


def test_stream_path_identity_memory_and_calculator(client, monkeypatch):
    headers = _guest(client, monkeypatch)
    response = client.post("/api/chat/stream", headers=headers, json={
        "message": "ساكن في حدايق حلوان وبحب الأخضر"})
    assert response.status_code == 200, response.text
    assert "حفظتها" in response.text and "deterministic" in response.text
    response = client.post("/api/chat/stream", headers=headers, json={
        "message": "انت مين ومين اللي عملك؟"})
    assert "X AI" in response.text and "يوسف" in response.text
    response = client.post("/api/chat/stream", headers=headers, json={
        "message": "أنا ساكن فين وبحب لون إيه؟"})
    assert "حدايق حلوان" in response.text and "الأخضر" in response.text
    response = client.post("/api/chat/stream", headers=headers, json={
        "message": "احسب ١٢ × ٣"})
    assert "36" in response.text and "calculator" in response.text


# ---------------------------------------------------------------- calculator
@pytest.mark.parametrize("message,expected", [
    ("احسب ١٢ × ٣", "36"),
    ("كام ٥ زائد ٧؟", "12"),
    ("خمسة في ستة كام؟", "30"),
    ("12*3", "36"),
    ("(2+3)*4 كام؟", "20"),
    ("كام 20% من 500؟", "100"),
    ("احسب 100 ÷ 4", "25"),
    ("كام 9 ناقص 4؟", "5"),
])
def test_arithmetic_goes_to_the_calculator_tool(client, monkeypatch,
                                                message, expected):
    headers = _guest(client, monkeypatch)
    body = _chat(client, headers, message)
    assert body["provider"] == "deterministic"
    assert body["tool"] == "calculator"
    assert expected in body["answer"]


def test_non_arithmetic_is_not_hijacked():
    assert fast_path.calculator_answer("كام الساعة؟") is None
    assert fast_path.calculator_answer("عندي 15 سنة وبحب الأخضر") is None
    assert fast_path.calculator_answer("اشتريت 2 كيلو رز") is None
    assert "صفر" in fast_path.calculator_answer("اقسم 10 على صفر")


# ------------------------------------------------------- empty-reply fallback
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


def _empty():
    return httpx.Response(200, json={
        "model": "free-model",
        "choices": [{"message": {"content": ""}, "finish_reason": "length"}]})


def _ok(text):
    return httpx.Response(200, json={
        "model": "free-model", "choices": [{"message": {"content": text}}]})


def test_empty_kilo_reply_retries_then_answers(keyless):
    calls = {"kilo": 0}

    def handler(request):
        if "kilo.ai" in str(request.url):
            calls["kilo"] += 1
            return _empty() if calls["kilo"] == 1 else _ok("أهلًا بيك من Kilo")
        return _ok("من Pollinations")

    providers.TRANSPORT = httpx.MockTransport(handler)
    answer = asyncio.run(providers.chat([{"role": "user", "content": "اهلا"}]))
    assert answer.provider == "kilo" and "Kilo" in answer.text
    assert calls["kilo"] == 2


def test_empty_kilo_twice_falls_back_to_pollinations(keyless):
    calls = {"kilo": 0}

    def handler(request):
        if "kilo.ai" in str(request.url):
            calls["kilo"] += 1
            return _empty()
        return _ok("أهلًا بيك من Pollinations")

    providers.TRANSPORT = httpx.MockTransport(handler)
    answer = asyncio.run(providers.chat([{"role": "user", "content": "اهلا"}]))
    assert answer.provider == "pollinations"
    assert calls["kilo"] == 2  # one retry, then fallback — never a bare 503
    assert answer.fell_back and answer.notice


def test_empty_stream_falls_back(keyless):
    def handler(request):
        if "kilo.ai" in str(request.url):
            return httpx.Response(
                200, text='data: {"choices":[{"delta":{"content":""},'
                          '"finish_reason":"length"}]}\n\ndata: [DONE]\n\n',
                headers={"content-type": "text/event-stream"})
        return httpx.Response(
            200, text='data: {"choices":[{"delta":{"content":"أهلًا بيك"},'
                      '"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
            headers={"content-type": "text/event-stream"})

    providers.TRANSPORT = httpx.MockTransport(handler)

    async def collect():
        return "".join([piece async for piece in providers.chat_stream(
            [{"role": "user", "content": "اهلا"}])])

    assert "أهلًا بيك" in asyncio.run(collect())


def test_keyless_payload_gives_reasoning_room(keyless):
    _url, _headers, body = providers._payload(
        providers.KILO, [{"role": "user", "content": "ازيك؟"}], stream=False)
    # A 384 ceiling is spent thinking by reasoning free models and the
    # visible reply comes back empty.
    assert body["max_tokens"] >= 1024
