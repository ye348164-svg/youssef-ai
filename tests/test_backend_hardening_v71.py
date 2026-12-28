"""Backend hardening: long context, routing/retry, rate limit/audit,
stop control, disconnects and Owner APIs.

Each test pins a failure that used to be possible: a negated fact
stored as its opposite, a 429 retried against its own Retry-After, a
cooling provider tried first on every request, providers after a
keyless segment never tried, leaked race tasks after a disconnect, a
silent provider hiding a disconnect, an unbounded streamed reply,
chat with no rate limit, a caller-dressed owner, LIKE wildcards in
admin search, message content disclosed when its audit write failed,
a duplicate retry queueing duplicate work, and a cancel double-tap
erroring instead of confirming the stop.
"""

import asyncio
import uuid

import httpx
import pytest

from app import admin, config, providers, rate_limit, streams
from app.agent.orchestrator import Orchestrator
from app.conversation_summary import _fact_lines, extract_facts
from app.db import connect


# ---------------------------------------------------------- long context
def test_negated_facts_are_not_stored_as_their_opposite():
    cases = {
        "مش بحب الشاي": "مبحبش الشاي",
        "أنا مش ساكن في حلوان": "مش ساكن في حلوان",
        "أنا مش من حلوان": "مش من حلوان",
        "لوني المفضل مش أخضر": "لوني المفضل مش أخضر",
        "مش شغال في مصنع": "مش شغال في مصنع",
    }
    for said, stored in cases.items():
        facts = extract_facts(said)
        assert facts and facts[0]["text"] == stored, (said, facts)


def test_a_negation_replaces_the_older_positive_fact_in_the_summary():
    lines = _fact_lines([
        {"id": 1, "role": "user", "content": "ساكن في حلوان وبحب الشاي"},
        {"id": 2, "role": "user", "content": "أنا مش ساكن في حلوان"},
        {"id": 3, "role": "user", "content": "مش بحب الشاي"},
    ])
    joined = "\n".join(lines)
    assert "مش ساكن في حلوان" in joined
    assert "مبحبش الشاي" in joined
    assert "- [msg 1] ساكن في حلوان" not in joined
    assert "- [msg 1] بحب الشاي" not in joined


# ------------------------------------------------------- routing / retry
def test_retry_after_is_parsed_and_bounds_inline_retry():
    response = httpx.Response(429, headers={"retry-after": "120"},
                              json={"error": {"code": "rate_limit_exceeded"}})
    failure = providers._error_from_response("groq", response)
    assert failure.retry_after == 120
    assert failure.transient
    # The provider asked for two minutes: no inline retry against it,
    # and the cooldown remembers the wait (capped).
    assert not providers._retry_inline(failure)
    assert providers._cooldown_seconds(failure) == 120

    soon = httpx.Response(503, headers={"retry-after": "2"}, json={})
    failure2 = providers._error_from_response("groq", soon)
    assert providers._retry_inline(failure2)
    assert providers._backoff(1, failure2) >= 2

    junk = httpx.Response(429, headers={"retry-after": "whenever"}, json={})
    assert providers._error_from_response("groq", junk).retry_after is None


def test_a_cooling_provider_moves_to_the_tail_but_is_never_dropped(monkeypatch):
    providers.clear_cooldowns()
    monkeypatch.setattr(providers, "is_configured", lambda name: True)
    monkeypatch.setattr(providers.provider_settings, "choice", lambda: "auto")
    monkeypatch.setattr(config, "AI_FALLBACK_CHAIN", "groq,ollama")
    try:
        assert providers.chain()[:2] == ["groq", "ollama"]
        providers._note_failure("groq", providers.ProviderError(
            "groq", "HTTP 429", transient=True, status=429, kind="busy",
            retry_after=60))
        chain = providers.chain()
        assert chain.index("ollama") < chain.index("groq"), chain
        assert "groq" in chain, "deprioritised, not dropped"
        providers._note_success("groq")
        assert providers.chain()[:2] == ["groq", "ollama"]
    finally:
        providers.clear_cooldowns()


def test_providers_after_a_failed_keyless_segment_still_answer(monkeypatch):
    async def no_race(names, messages, system, attempts):
        attempts.append({"provider": names[0], "detail": "down",
                         "transient": True, "attempt": 1, "kind": "server",
                         "user_message": "x", "retry_after": None})
        return None

    async def attempt(name, messages, system=None):
        assert name == "ollama"
        return "رد المحلي", "model"

    monkeypatch.setattr(providers, "chain",
                        lambda: ["kilo", "pollinations", "ollama"])
    monkeypatch.setattr(providers, "_race_keyless", no_race)
    monkeypatch.setattr(providers, "_attempt", attempt)
    answer = asyncio.run(providers.chat([{"role": "user", "content": "hi"}]))
    assert answer.provider == "ollama"
    assert answer.text == "رد المحلي"


def test_cancelling_the_keyless_race_cancels_every_racer(monkeypatch):
    state = {"cancelled": 0, "finished": 0}

    async def hang(name, messages, system, attempts):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            state["cancelled"] += 1
            raise
        state["finished"] += 1
        return name, "x", None

    monkeypatch.setattr(providers, "_keyless_chat", hang)
    monkeypatch.setattr(providers, "KEYLESS_HEDGE_SECONDS", 0.01)

    async def scenario():
        task = asyncio.ensure_future(
            providers._race_keyless(["kilo", "pollinations"], [], None, []))
        await asyncio.sleep(0.1)  # both racers are running
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert state == {"cancelled": 2, "finished": 0}


# ------------------------------------------------------------- streaming
def _collect(agen):
    async def run():
        return [frame async for frame in agen]

    return asyncio.run(run())


def test_a_disconnect_during_a_silent_provider_stops_the_reply(client, monkeypatch):
    monkeypatch.setattr(streams, "DISCONNECT_POLL_SECONDS", 0.01)
    closed = {"provider": False}

    async def silent(messages):
        try:
            await asyncio.sleep(30)
            yield "متأخر"
        finally:
            closed["provider"] = True

    async def scenario():
        frames = []
        async for frame in streams.stream_reply(
                None, "رسالة والمزود ساكت",
                provider_stream=lambda messages: silent(messages),
                is_disconnected=lambda: True):
            frames.append(frame)
        return frames

    frames = asyncio.run(asyncio.wait_for(scenario(), timeout=5))
    assert closed["provider"], "the upstream stream is closed on disconnect"
    text = "".join(frames)
    assert "event: end" not in text
    reply_id = None
    for frame in frames:
        for line in frame.splitlines():
            if line.startswith("data:") and "reply_id" in line:
                import json

                reply_id = json.loads(line[5:])["reply_id"]
    assert streams.get_reply(reply_id)["status"] == streams.PARTIAL


def test_an_oversized_streamed_reply_stops_as_partial(client, monkeypatch):
    monkeypatch.setattr(streams, "MAX_REPLY_CHARS", 120)

    async def endless(messages):
        for _ in range(50):
            yield "كلام كتير أوي " * 10

    frames = _collect(streams.stream_reply(
        None, "رد طويل", provider_stream=lambda messages: endless(messages)))
    text = "".join(frames)
    assert "event: end" not in text, "a capped reply must not look finished"
    import json

    reply_id = json.loads(
        [line[5:] for frame in frames for line in frame.splitlines()
         if line.startswith("data:")][0])["reply_id"]
    reply = streams.get_reply(reply_id)
    assert reply["status"] == streams.PARTIAL
    assert len(reply["content"]) <= 120


# ------------------------------------------------------ rate limit/audit
def _register(client, tag="user"):
    email = f"{tag}-{uuid.uuid4().hex[:8]}@example.com"
    r = client.post("/api/users/register",
                    json={"username": email, "password": "password-123"})
    assert r.status_code == 200, r.text
    body = r.json()
    return body, {"Authorization": f"Bearer {body['token']}"}


def test_chat_is_rate_limited_per_account_on_the_public_server(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    monkeypatch.setenv("RATE_LIMIT_REGISTER", "1000")
    monkeypatch.setenv("RATE_LIMIT_CHAT", "2")
    user, headers = _register(client, "chatlimit")
    rate_limit.clear("chat", str(user["id"]))
    try:
        for _ in range(2):
            r = client.post("/api/chat", headers=headers,
                            json={"message": "احسب 2+2"})
            assert r.status_code == 200, r.text
        r = client.post("/api/chat", headers=headers,
                        json={"message": "احسب 2+2"})
        assert r.status_code == 429, r.text
        assert r.headers.get("retry-after")
        # The streaming door shares the same bucket.
        r = client.post("/api/chat/stream", headers=headers,
                        json={"message": "احسب 2+2"})
        assert r.status_code == 429, r.text
    finally:
        rate_limit.clear("chat", str(user["id"]))


# ------------------------------------------------------------ Owner APIs
def test_a_caller_cannot_dress_a_regular_account_as_the_owner(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    monkeypatch.setenv("RATE_LIMIT_REGISTER", "1000")
    user, _headers = _register(client, "regular")
    owner_email = f"boss-{uuid.uuid4().hex[:8]}@example.com"
    monkeypatch.setenv("OWNER_EMAILS", owner_email)
    dressed = {"id": user["id"], "email": owner_email,
               "username": owner_email, "supabase_id": str(uuid.uuid4()),
               "role": "admin", "status": "active"}
    actor = admin.actor(dressed)
    assert actor["effective_role"] == "user", actor
    assert actor["is_owner"] is False
    with pytest.raises(admin.NotAdmin):
        admin.require_admin(dressed)


def test_admin_search_treats_like_wildcards_as_literal_text(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    monkeypatch.setenv("RATE_LIMIT_REGISTER", "1000")
    owner, _h = _register(client, "searchowner")
    monkeypatch.setenv("OWNER_USER_IDS", str(owner["id"]))
    result = admin.list_users(owner, q="%")
    assert result["total"] == 0, "a bare % must not match every user"
    result = admin.list_users(owner, q="_")
    assert all("_" in (u["username"] or "") or "_" in (u["email"] or "")
               for u in result["users"])


def test_message_content_is_not_disclosed_when_the_audit_write_fails(
        client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    monkeypatch.setenv("RATE_LIMIT_REGISTER", "1000")
    owner, _h = _register(client, "auditowner")
    monkeypatch.setenv("OWNER_USER_IDS", str(owner["id"]))
    with connect() as c:
        cur = c.execute(
            "INSERT INTO conversations(title, user_id) VALUES ('سرية', ?)",
            (owner["id"],))
        cid = cur.lastrowid
        c.execute(
            "INSERT INTO messages(conversation_id, role, content) "
            "VALUES (?, 'user', 'محتوى خاص')", (cid,))

    from app.services import audit as audit_store

    def boom(*args, **kwargs):
        raise RuntimeError("audit down")

    monkeypatch.setattr(audit_store, "record", boom)
    with pytest.raises(RuntimeError):
        admin.conversation_messages(owner, cid, reason="دعم")


def test_failed_login_count_ignores_rate_limit_buckets(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    monkeypatch.setenv("RATE_LIMIT_REGISTER", "1000")
    owner, _h = _register(client, "countowner")
    monkeypatch.setenv("OWNER_USER_IDS", str(owner["id"]))
    before = admin.security_alerts(owner)["failed_logins_1h"]
    rate_limit.record("chat", "someone")
    rate_limit.record("voice_speak", "someone")
    after = admin.security_alerts(owner)["failed_logins_1h"]
    assert after == before, "chat/voice buckets are not failed logins"


# ------------------------------------------------------------ stop/retry
def test_cancel_is_idempotent_and_retry_never_queues_a_duplicate(client):
    orchestrator = Orchestrator()
    task = orchestrator.enqueue("احسب 9*9")
    cancelled = orchestrator.cancel(task["id"], actor="test")
    assert cancelled["status"] == "canceled"
    again = orchestrator.cancel(task["id"], actor="test")
    assert again["status"] == "canceled", "a cancel double-tap confirms the stop"

    first = orchestrator.enqueue_retry(task["id"], actor="test")
    second = orchestrator.enqueue_retry(task["id"], actor="test")
    assert second["id"] == first["id"], "the same open attempt comes back"
    assert first["attempt"] == 2
    with connect() as c:
        rows = c.execute(
            "SELECT COUNT(*) AS n FROM tasks WHERE retry_of=?",
            (task["id"],)).fetchone()["n"]
    assert rows == 1
    orchestrator.cancel(first["id"], actor="test")

    # After that attempt is cancelled, a new retry is a new attempt
    # with the next number, not a second attempt numbered 2.
    third = orchestrator.enqueue_retry(task["id"], actor="test")
    assert third["id"] != first["id"]
    assert third["attempt"] == 3
    orchestrator.cancel(third["id"], actor="test")
