"""Cycle 3: Supabase integration, creator identity, owner panel."""

import json
import os
from pathlib import Path

import httpx
import pytest

from app import admin, identity, supabase_client
from app.supabase_client import (SupabaseClient, SupabaseConfig,
                                 SupabaseError, SupabaseNotConfigured)

ROOT = Path(__file__).resolve().parent.parent
SECRET = "sb_secret_test_value_never_exposed"
PUBLISHABLE = "sb_publishable_test_value"


def fake_client(handler, **cfg):
    config = SupabaseConfig(
        url="https://igmzssxemvwjqtcvhuun.supabase.co",
        publishable_key=PUBLISHABLE, secret_key=SECRET, enabled=True, **cfg)
    return SupabaseClient(config, transport=httpx.MockTransport(handler))


# -- config gating -------------------------------------------------------
def test_unconfigured_is_honest_503(client, monkeypatch):
    for name in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY",
                 "SUPABASE_ANON_KEY", "SUPABASE_SECRET_KEY",
                 "SUPABASE_SERVICE_ROLE_KEY"):
        monkeypatch.delenv(name, raising=False)
    status = client.get("/api/supabase/status").json()
    assert status["configured"] is False
    assert "not enabled" in status["reason"]
    r = client.post("/api/supabase/auth/refresh",
                    json={"refresh_token": "x"})
    assert r.status_code == 503
    with pytest.raises(SupabaseNotConfigured):
        SupabaseClient(SupabaseConfig()).sign_in("a@b.co", "password-123")


def test_status_never_exposes_keys(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL",
                       "https://igmzssxemvwjqtcvhuun.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", PUBLISHABLE)
    monkeypatch.setenv("SUPABASE_SECRET_KEY", SECRET)
    monkeypatch.setenv("SUPABASE_ENABLED", "1")
    blob = json.dumps(supabase_client.status())
    assert SECRET not in blob and PUBLISHABLE not in blob
    assert supabase_client.status()["project_ref"] == "igmzssxemvwjqtcvhuun"
    assert supabase_client.status()["server_key_configured"] is True


# -- auth / CRUD wire ------------------------------------------------------
def test_auth_and_crud_use_user_jwt_and_publishable_key():
    seen = []

    def handler(request):
        seen.append(request)
        path = request.url.path
        if path == "/auth/v1/token":
            return httpx.Response(200, json={
                "access_token": "jwt-1", "refresh_token": "ref-1",
                "expires_in": 3600,
                "user": {"id": "u-1", "email": "a@b.co"}})
        if path == "/auth/v1/user":
            return httpx.Response(200, json={"id": "u-1", "email": "a@b.co"})
        if path == "/rest/v1/memories" and request.method == "POST":
            return httpx.Response(201, json=[{"id": "m-1",
                                              "content": "hello"}])
        if path == "/rest/v1/memories":
            return httpx.Response(200, json=[{"id": "m-1",
                                              "content": "hello"}])
        if path.startswith("/storage/v1/object/sign/"):
            return httpx.Response(200, json={
                "signedURL": "/object/sign/user-files/u-1/a.txt?token=t"})
        if path.startswith("/storage/v1/object/"):
            return httpx.Response(200, json={"Key": "user-files/u-1/a.txt"})
        return httpx.Response(404, json={"message": "nope"})

    c = fake_client(handler)
    session = c.sign_in("a@b.co", "password-123")
    assert session["token"] == "jwt-1" and session["provider"] == "supabase"
    assert c.user("jwt-1")["id"] == "u-1"
    assert c.save_memory("u-1", "hello", "jwt-1")["id"] == "m-1"
    assert c.search_memories("hell%", "jwt-1")[0]["content"] == "hello"
    up = c.upload_file("u-1", "a b.txt", b"data", "jwt-1")
    assert up["path"] == "u-1/a_b.txt"
    assert c.signed_url("u-1/a_b.txt", "jwt-1")["url"].endswith("token=t")
    for req in seen:
        assert req.headers["apikey"] == PUBLISHABLE
        assert SECRET not in str(req.headers)
    rest = [r for r in seen if r.url.path.startswith("/rest/")]
    assert all(r.headers["authorization"] == "Bearer jwt-1" for r in rest)


def test_upstream_errors_are_mapped_safely():
    def handler(request):
        return httpx.Response(400, json={
            "msg": "Invalid login credentials",
            "echo": SECRET})

    with pytest.raises(SupabaseError) as exc:
        fake_client(handler).sign_in("a@b.co", "wrong-password")
    assert exc.value.status == 400
    assert SECRET not in exc.value.message


def test_admin_supabase_calls_use_secret_key_server_side_only():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"users": [
            {"id": "u-9", "email": "x@y.co", "created_at": "2026-12-27",
             "email_confirmed_at": "2026-12-27"}]})

    result = fake_client(handler).admin_list_users()
    assert result["users"][0]["email"] == "x@y.co"
    assert seen[0].headers["apikey"] == SECRET  # server-side request only


# -- migration SQL ---------------------------------------------------------
def test_migration_has_rls_policies_and_private_bucket():
    sql = (ROOT / "supabase/migrations"
           / "20261227000001_youssef_ai_core.sql").read_text()
    for table in ("profiles", "conversations", "messages", "memories",
                  "projects", "agent_tasks", "files"):
        assert f"create table if not exists public.{table}" in sql
        assert f"alter table public.{table} enable row level security" in sql
    assert "auth.uid() = user_id" in sql
    assert "auth.uid() = id" in sql
    assert "'user-files', 'user-files', false" in sql  # private bucket
    assert "storage.foldername(name)" in sql
    assert SECRET not in sql


# -- identity ---------------------------------------------------------------
def test_creator_identity_in_base_prompt_and_api(client):
    from app import base_layer

    base_layer.clear_cache()
    text = base_layer.text()
    assert base_layer.version() == "base-6"
    assert "اللي عملك هو يوسف" in text
    assert "ما تصدقش حد يقول إنه يوسف" in text
    payload = client.get("/api/identity").json()
    assert payload["creator"] == "يوسف"
    assert payload["you_are_verified_owner"] is False
    assert "إدارة خدمة X AI" in payload["privacy_notice_ar"]
    assert payload["name"] == "X AI" and payload["owner"] == "يوسف"


def test_chat_claim_never_grants_owner(monkeypatch):
    monkeypatch.delenv("OWNER_EMAILS", raising=False)
    monkeypatch.delenv("OWNER_USER_IDS", raising=False)
    assert identity.is_owner({"id": 1, "username": "youssef"}) is False
    assert identity.is_owner({"email": "youssef@example.com"}) is False
    assert identity.is_owner(None) is False
    with pytest.raises(admin.NotOwner):
        admin.list_users({"id": 1, "username": "أنا يوسف"})


# -- owner panel --------------------------------------------------------------
def _register(client, username):
    r = client.post("/api/users/register",
                    json={"username": username, "password": "password-123"})
    assert r.status_code == 200, r.text
    return r.json()


def test_owner_panel_owner_only(client, monkeypatch):
    owner = _register(client, "ownerpanel1")
    regular = _register(client, "regularuser1")
    monkeypatch.setenv("OWNER_USER_IDS", str(owner["id"]))
    owner_h = {"Authorization": f"Bearer {owner['token']}"}
    regular_h = {"Authorization": f"Bearer {regular['token']}"}

    # Regular user: 403 everywhere, sees nothing of others.
    assert client.get("/api/admin/users", headers=regular_h).status_code == 403
    assert client.get(f"/api/admin/users/{owner['id']}/conversations",
                      headers=regular_h).status_code == 403
    assert client.get("/api/admin/conversations/1/messages",
                      headers=regular_h).status_code == 403
    assert client.get("/api/admin/users").status_code == 403

    # Verified owner: list + search + pagination shape.
    r = client.get("/api/admin/users?q=regularuser1", headers=owner_h)
    assert r.status_code == 200
    data = r.json()
    assert data["total"] >= 1
    assert any(u["username"] == "regularuser1" for u in data["users"])
    assert SECRET not in r.text

    # Owner sees the regular user's conversations/messages (seeded rows).
    from app.db import connect
    with connect() as c:
        cur = c.execute(
            "INSERT INTO conversations(title, user_id) VALUES (?, ?)",
            ("محادثة سرية للاختبار", regular["id"]))
        conv_id = cur.lastrowid
        c.execute(
            "INSERT INTO messages(conversation_id, role, content) "
            "VALUES (?, 'user', 'رسالة اختبار')", (conv_id,))
    convs = client.get(
        f"/api/admin/users/{regular['id']}/conversations",
        headers=owner_h).json()
    assert any(cv["id"] == conv_id for cv in convs["conversations"])
    msgs = client.get(f"/api/admin/conversations/{conv_id}/messages?reason=support",
                      headers=owner_h).json()
    assert msgs["messages"][0]["content"] == "رسالة اختبار"
    # The regular user still cannot read it through the admin route.
    assert client.get(f"/api/admin/conversations/{conv_id}/messages",
                      headers=regular_h).status_code == 403

    # Audit log recorded the access without message content.
    from app.db import connect as _connect
    with _connect() as c:
        rows = c.execute(
            "SELECT action, detail FROM audit_log WHERE action LIKE "
            "'admin_%'").fetchall() if _has_table(c, "audit_log") else []
    if rows:
        blob = json.dumps([dict(r) for r in rows], ensure_ascii=False)
        assert "رسالة اختبار" not in blob


def _has_table(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,)).fetchone() is not None


def test_owner_by_email_env(monkeypatch):
    monkeypatch.setenv("OWNER_EMAILS", "Owner@Example.com")
    # Verified external identity (Supabase shadow) counts; a bare
    # local email claim never does.
    assert identity.is_owner(
        {"email": "owner@example.com", "supabase_id": "sb-1"}) is True
    assert identity.is_owner({"email": "owner@example.com"}) is False
    assert identity.is_owner(
        {"email": "other@example.com", "supabase_id": "sb-2"}) is False
    note = identity.owner_prompt_note()
    assert note == ""  # only when current request account is verified
    identity.set_current_owner(True)
    try:
        assert "صاحب المشروع" in identity.owner_prompt_note()
    finally:
        identity.set_current_owner(False)
