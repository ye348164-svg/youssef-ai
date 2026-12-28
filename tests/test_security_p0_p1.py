"""P0/P1 security fixes: code execution, IDOR, owner email, rate
limits, sensitive tap_text, voice/workspace limits, key deletion."""

import uuid

import pytest

from app import config, rate_limit, voice
from app.db import connect
from app.tools.base import ToolError
from app.tools.sandbox import set_workspace_user
from app.tools.workspace import write_file


@pytest.fixture()
def public(monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    for name in ("RATE_LIMIT_REGISTER", "RATE_LIMIT_GUEST",
                 "RATE_LIMIT_LOGIN_FAILURES",
                 "RATE_LIMIT_LOGIN_CLIENT_FAILURES",
                 "RATE_LIMIT_PHONE_PAIR_FAILURES",
                 "RATE_LIMIT_PHONE_PAIRING_CREATE"):
        monkeypatch.setenv(name, "1000")
    return monkeypatch


def _register(client, tag="user"):
    email = f"{tag}-{uuid.uuid4().hex[:8]}@example.com"
    r = client.post("/api/users/register",
                    json={"username": email, "password": "password-123"})
    assert r.status_code == 200, r.text
    body = r.json()
    return body, {"Authorization": f"Bearer {body['token']}"}


def _owner(client, monkeypatch):
    owner, headers = _register(client, "owner")
    monkeypatch.setenv("OWNER_USER_IDS", str(owner["id"]))
    return owner, headers


# ------------------------------------------------------------ code execution
def test_public_non_owner_cannot_run_shell_or_code(client, public):
    _regular, headers = _register(client, "regular")
    calls = {
        "shell_run": {"command": "echo pwned"},
        "code_test": {"path": "", "framework": "pytest"},
        "project_verify": {"path": "."},
    }
    for tool, args in calls.items():
        r = client.post(f"/api/tools/{tool}/run", headers=headers,
                        json={"args": args})
        assert r.status_code == 400, (tool, r.text)
        assert "للمالك بس" in r.json()["detail"]
        assert "approval" not in r.json()
    # project_build still builds for a regular account, but its test
    # stage does not execute code on the public server.
    name = "sec-build-" + uuid.uuid4().hex[:6]
    r = client.post("/api/tools/project_build/run", headers=headers,
                    json={"args": {"name": name, "kind": "python-app",
                                   "spec": "x", "package": True}})
    assert r.status_code == 200, r.text
    output = r.json()["output"]
    assert output["tests"]["code_execution"] == "skipped_non_owner"
    assert output["quality"]["code_tests_ran"] is False


def test_public_owner_still_gets_approval_gate_for_shell(client, public):
    _owner_user, headers = _owner(client, public)
    r = client.post("/api/tools/shell_run/run", headers=headers,
                    json={"args": {"command": "echo owner-ok"}})
    assert r.status_code == 409, r.text  # approval gate, not a refusal
    assert r.json()["approval"]["tool"] == "shell_run"


# --------------------------------------------------------------------- IDOR
def test_stream_jobs_prompt_audit_idor(client, public):
    alice, alice_h = _register(client, "alice")
    _bob, bob_h = _register(client, "bob")
    _owner_user, owner_h = _owner(client, public)

    with connect() as c:
        cur = c.execute(
            "INSERT INTO conversations(title, user_id) VALUES (?, ?)",
            ("alice private", alice["id"]))
        conv_id = cur.lastrowid
        c.execute(
            "INSERT INTO messages(conversation_id, role, content) "
            "VALUES (?, 'user', 'alice-secret')", (conv_id,))
        c.execute(
            "INSERT INTO stream_replies(reply_id, conversation_id, status, content) "
            "VALUES (?, ?, 'complete', 'alice-secret')",
            (uuid.uuid4().hex, conv_id))
        cur = c.execute(
            "INSERT INTO tool_jobs(approval_id, tool, args, status, user_id) "
            "VALUES (?, 'shell_run', '{}', 'done', ?)",
            (uuid.uuid4().int % 10**9 + 10**9, alice["id"]))
        job_id = cur.lastrowid

    # Stream replay/replies: owner of the conversation only.
    assert client.get(f"/api/chat/stream/{conv_id}",
                      headers=bob_h).status_code == 404
    assert client.get(f"/api/chat/stream/{conv_id}/replies",
                      headers=bob_h).status_code == 404
    assert client.get(f"/api/chat/stream/{conv_id}",
                      headers=alice_h).status_code == 200
    assert client.get(f"/api/chat/stream/{conv_id}/replies",
                      headers=alice_h).status_code == 200

    # Tool job result: its account only.
    assert client.get(f"/api/tools/jobs/{job_id}",
                      headers=bob_h).status_code == 404
    assert client.get(f"/api/tools/jobs/{job_id}",
                      headers=alice_h).status_code == 200

    # Prompt internals + audit logs: verified owner only in public mode.
    for path in ("/api/prompt/base", "/api/prompt/preview?message=hi",
                 "/api/audit", "/api/tools/audit"):
        assert client.get(path, headers=bob_h).status_code == 403, path
        assert client.get(path, headers=owner_h).status_code == 200, path
    # Even the owner cannot preview another account's conversation.
    r = client.get("/api/prompt/preview", headers=owner_h,
                   params={"message": "hi", "conversation_id": conv_id})
    assert r.status_code == 404
    assert "alice-secret" not in r.text


# --------------------------------------------------------------- owner email
def test_owner_email_cannot_register_locally(client, public):
    owner_email = f"boss-{uuid.uuid4().hex[:8]}@example.com"
    public.setenv("OWNER_EMAILS", owner_email)
    r = client.post("/api/users/register",
                    json={"username": owner_email,
                          "password": "password-123"})
    assert r.status_code == 400, r.text
    # And a local account that merely uses an email is never owner.
    user, _headers = _register(client, "notboss")
    assert user["is_owner"] is False


# --------------------------------------------------------------- rate limits
def test_login_register_guest_and_pairing_rate_limits(client, public):
    client_key = "testclient"
    try:
        # Login failures: 2 allowed, then 429 even with the right password.
        user, _h = _register(client, "ratelimit")
        email = user["email"]
        account = f"{client_key}\0{email}"
        rate_limit.clear("login_failure_account", account)
        rate_limit.clear("login_failure_client", client_key)
        public.setenv("RATE_LIMIT_LOGIN_FAILURES", "2")
        for _ in range(2):
            r = client.post("/api/users/login",
                            json={"username": email,
                                  "password": "wrong-password"})
            assert r.status_code == 401, r.text
        r = client.post("/api/users/login",
                        json={"username": email,
                              "password": "password-123"})
        assert r.status_code == 429, r.text
        assert r.headers.get("retry-after")

        # Register: 2 per window, third refused.
        rate_limit.clear("register", client_key)
        public.setenv("RATE_LIMIT_REGISTER", "2")
        _register(client, "rl-a")
        _register(client, "rl-b")
        r = client.post(
            "/api/users/register",
            json={"username": f"rl-c-{uuid.uuid4().hex[:8]}@example.com",
                  "password": "password-123"})
        assert r.status_code == 429, r.text

        # Guest: same shape.
        rate_limit.clear("guest", client_key)
        public.setenv("RATE_LIMIT_GUEST", "2")
        for _ in range(2):
            r = client.post("/api/users/guest",
                            json={"name": "ضيف", "age": 20})
            assert r.status_code == 200, r.text
        r = client.post("/api/users/guest",
                        json={"name": "ضيف", "age": 20})
        assert r.status_code == 429, r.text

        # Phone pairing code guessing: failures are limited.
        rate_limit.clear("phone_pair_failure", client_key)
        public.setenv("RATE_LIMIT_PHONE_PAIR_FAILURES", "2")
        for _ in range(2):
            r = client.post("/api/phone/pair",
                            json={"code": "000000", "name": "x"})
            assert r.status_code == 400, r.text
        r = client.post("/api/phone/pair",
                        json={"code": "000000", "name": "x"})
        assert r.status_code == 429, r.text
    finally:
        for kind in ("register", "guest", "phone_pair_failure",
                     "login_failure_client"):
            rate_limit.clear(kind, client_key)


# ------------------------------------------------------------------ tap_text
def test_tap_text_needs_confirmation(client, public):
    _user, headers = _register(client, "phone")
    code = client.post("/api/phone/pairing", headers=headers).json()["code"]
    paired = client.post("/api/phone/pair",
                         json={"code": code, "name": "phone"}).json()
    r = client.post("/api/phone/commands", headers=headers, json={
        "device_id": paired["device_id"], "type": "tap_text",
        "payload": {"text": "تأكيد الشراء"}})
    assert r.status_code == 200, r.text
    command = r.json()
    assert command["status"] == "awaiting_confirmation"
    assert command["needs_confirmation"] is True
    # Not delivered to the phone before confirmation.
    poll = client.get("/api/phone/poll", headers={
        "x-device-token": paired["device_token"]}).json()
    assert poll["commands"] == []
    confirmed = client.post(
        f"/api/phone/commands/{command['command_id']}/confirm",
        headers=headers, json={"approve": True})
    assert confirmed.json()["status"] == "pending"
    poll = client.get("/api/phone/poll", headers={
        "x-device-token": paired["device_token"]}).json()
    assert [c["type"] for c in poll["commands"]] == ["tap_text"]


# ------------------------------------------------------------ voice/workspace
def test_voice_upload_size_enforced_while_reading(client, public):
    _user, headers = _register(client, "voice")
    public.setattr(voice, "MAX_AUDIO_BYTES", 10)
    r = client.post("/api/voice/transcribe", headers=headers,
                    files={"file": ("v.webm", b"x" * 11, "audio/webm")})
    assert r.status_code == 413, r.text

    _owner_user, owner_h = _owner(client, public)
    public.setattr(voice, "MAX_SAMPLE_BYTES", 10)
    r = client.post("/api/voice/sample", headers=owner_h,
                    files={"file": ("s.wav", b"x" * 11, "audio/wav")},
                    data={"consent": "true"})
    assert r.status_code == 413, r.text


def test_workspace_quota_blocks_upload_and_write(client, public):
    user, headers = _register(client, "quota")
    public.setenv("WORKSPACE_QUOTA_BYTES", "1024")
    r = client.post("/api/files/upload", headers=headers,
                    files={"file": ("big.bin", b"x" * 2048,
                                    "application/octet-stream")})
    assert r.status_code == 413, r.text

    set_workspace_user(user["id"])
    try:
        with pytest.raises(ToolError, match="quota"):
            write_file("big.txt", "x" * 2048)
        # A small write inside the quota still works.
        assert write_file("small.txt", "hello")["bytes"] == 5
    finally:
        set_workspace_user(None)


# ---------------------------------------------------------------- key delete
def test_delete_keys_scoped_private_vs_global(client, public):
    _regular, regular_h = _register(client, "keyuser")
    _owner_user, owner_h = _owner(client, public)

    # Owner saves the global key; regular saves a private one.
    r = client.post("/api/settings/groq-key", headers=owner_h,
                    json={"key": "global-key-123456"})
    assert r.json()["scope"] == "global", r.text
    r = client.post("/api/settings/groq-key", headers=regular_h,
                    json={"key": "private-key-123456"})
    assert r.json()["scope"] == "private", r.text

    # Regular delete removes only the private key; global survives.
    r = client.delete("/api/settings/keys/groq", headers=regular_h)
    assert r.status_code == 200, r.text
    assert r.json()["scope"] == "private"
    card = client.get("/api/settings/keys-card", headers=owner_h).json()
    groq = next(f for f in card["fields"] if f["provider"] == "groq")
    assert groq["saved"] is True and groq["scope"] == "global"
    # Regular now falls back to seeing the global key exists (not value).
    status = client.get("/api/settings/groq-key", headers=regular_h).json()
    assert status["saved"] is True

    # Owner delete removes the global key for real.
    r = client.delete("/api/settings/keys-card/groq", headers=owner_h)
    assert r.status_code == 200, r.text
    assert r.json()["scope"] == "global"
    status = client.get("/api/settings/groq-key", headers=regular_h).json()
    assert status["saved"] is False

    # Unknown provider is a clean 400, anonymous public is 401.
    assert client.delete("/api/settings/keys/nope",
                         headers=regular_h).status_code == 400
    assert client.delete("/api/settings/keys/groq").status_code == 401
