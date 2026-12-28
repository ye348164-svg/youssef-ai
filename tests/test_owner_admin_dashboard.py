"""Owner Admin Dashboard: roles, search, stats, audit, alerts, refusal.

Owner is config-fixed (OWNER_USER_IDS here; verified OWNER_EMAILS in
production). Admin is owner-granted and strictly weaker. Regular and
anonymous direct-API access is 403 and audit-logged as a security event.
"""

import uuid


def _email(tag):
    return f"{tag}-{uuid.uuid4().hex[:8]}@example.com"


def _register(client, email, name="", password="password-123"):
    # Direct account creation: the full suite would otherwise trip the
    # register rate limit; every dashboard assertion still goes via API.
    from app import users
    return users.register(email, password, name, 20)


def _h(user):
    return {"Authorization": f"Bearer {user['token']}"}


def _setup(client, monkeypatch):
    owner = _register(client, _email("boss"), "يوسف")
    monkeypatch.setenv("OWNER_USER_IDS", str(owner["id"]))
    mohamed = _register(client, _email("mohamed"), "محمد أحمد")
    regular = _register(client, _email("regular"), "سارة")
    return owner, mohamed, regular


def test_search_mohamed_open_account_usage_and_conversations(client, monkeypatch):
    owner, mohamed, regular = _setup(client, monkeypatch)
    from app.db import connect
    with connect() as c:
        cur = c.execute(
            "INSERT INTO conversations(title, user_id) VALUES (?, ?)",
            ("محادثة محمد", mohamed["id"]))
        conv_id = cur.lastrowid
        c.execute("INSERT INTO messages(conversation_id, role, content)"
                  " VALUES (?, 'user', 'أهلًا')", (conv_id,))
        c.execute("INSERT INTO usage_events(user_id, kind, path)"
                  " VALUES (?, 'chat', 'POST /api/chat')", (mohamed["id"],))

    # Search by Arabic display name, email fragment and id.
    for q in ("محمد", mohamed["email"][:12], str(mohamed["id"])):
        r = client.get(f"/api/admin/users?q={q}", headers=_h(owner))
        assert r.status_code == 200, r.text
        assert any(u["id"] == mohamed["id"] for u in r.json()["users"]), q

    detail = client.get(f"/api/admin/users/{mohamed['id']}",
                        headers=_h(owner)).json()
    u = detail["user"]
    assert u["email"] == mohamed["email"] and u["id"] == mohamed["id"]
    assert u["created_at"] and u["last_seen_at"]
    assert u["conversations"] >= 1 and u["messages"] >= 1
    assert u["requests"] >= 1
    assert "password_hash" not in u and "salt" not in u
    assert detail["usage_by_kind"] and detail["recent_usage"]

    # Message content needs a stated reason, then works and is audited.
    no_reason = client.get(f"/api/admin/conversations/{conv_id}/messages",
                           headers=_h(owner))
    assert no_reason.status_code == 400
    msgs = client.get(
        f"/api/admin/conversations/{conv_id}/messages?reason=دعم فني",
        headers=_h(owner))
    assert msgs.status_code == 200
    assert msgs.json()["messages"][0]["content"] == "أهلًا"
    assert msgs.json()["conversation"]["created_at"]

    overview = client.get("/api/admin/overview", headers=_h(owner)).json()
    assert overview["your_role"] == "owner"
    assert overview["stats"]["total_users"] >= 3
    assert "requests_today" in overview["stats"]
    assert "active_24h" in overview["stats"]


def test_regular_and_anonymous_refused_everywhere_and_logged(client, monkeypatch):
    owner, mohamed, regular = _setup(client, monkeypatch)
    paths = ["/api/admin/overview", "/api/admin/users",
             f"/api/admin/users/{mohamed['id']}",
             f"/api/admin/users/{mohamed['id']}/conversations",
             "/api/admin/conversations/1/messages?reason=x",
             "/api/admin/audit", "/api/admin/alerts"]
    for path in paths:
        assert client.get(path, headers=_h(regular)).status_code == 403, path
        assert client.get(path).status_code == 403, path
    assert client.post(f"/api/admin/users/{mohamed['id']}/role",
                       json={"role": "admin"},
                       headers=_h(regular)).status_code == 403
    assert client.post(f"/api/admin/users/{mohamed['id']}/status",
                       json={"status": "disabled"},
                       headers=_h(regular)).status_code == 403
    # Refusals are security alerts for the owner, without content leaks.
    alerts = client.get("/api/admin/alerts", headers=_h(owner)).json()
    assert alerts["refused_admin_access_24h"] >= len(paths)
    assert any(a["action"] == "admin_access_refused"
               for a in alerts["alerts"])


def test_admin_is_weaker_than_owner(client, monkeypatch):
    owner, mohamed, regular = _setup(client, monkeypatch)
    # Only the owner grants admin.
    assert client.post(f"/api/admin/users/{mohamed['id']}/role",
                       json={"role": "admin"},
                       headers=_h(regular)).status_code == 403
    r = client.post(f"/api/admin/users/{mohamed['id']}/role",
                    json={"role": "admin"}, headers=_h(owner))
    assert r.status_code == 200 and r.json()["user"]["effective_role"] == "admin"

    # Admin: dashboard yes; audit/alerts/granting no; owner untouchable.
    assert client.get("/api/admin/overview",
                      headers=_h(mohamed)).json()["your_role"] == "admin"
    assert client.get("/api/admin/users", headers=_h(mohamed)).status_code == 200
    assert client.get("/api/admin/audit", headers=_h(mohamed)).status_code == 403
    assert client.get("/api/admin/alerts", headers=_h(mohamed)).status_code == 403
    assert client.post(f"/api/admin/users/{regular['id']}/role",
                       json={"role": "admin"},
                       headers=_h(mohamed)).status_code == 403
    assert client.post(f"/api/admin/users/{owner['id']}/status",
                       json={"status": "disabled"},
                       headers=_h(mohamed)).status_code == 403
    # Owner cannot be demoted/disabled even by the owner via the panel.
    assert client.post(f"/api/admin/users/{owner['id']}/role",
                       json={"role": "user"},
                       headers=_h(owner)).status_code == 403
    assert client.post(f"/api/admin/users/{owner['id']}/status",
                       json={"status": "disabled"},
                       headers=_h(owner)).status_code == 403

    # Admin disables a regular user: sessions die, login is refused.
    r = client.post(f"/api/admin/users/{regular['id']}/status",
                    json={"status": "disabled"}, headers=_h(mohamed))
    assert r.status_code == 200 and r.json()["sessions_revoked"] >= 1
    assert client.get("/api/users/me",
                      headers=_h(regular)).status_code == 401
    login = client.post("/api/users/login",
                        json={"username": regular["email"],
                              "password": "password-123"})
    assert login.status_code == 403
    # Re-enable restores login.
    client.post(f"/api/admin/users/{regular['id']}/status",
                json={"status": "active"}, headers=_h(owner))
    assert client.post("/api/users/login",
                       json={"username": regular["email"],
                             "password": "password-123"}).status_code == 200
    # Revoke admin again.
    client.post(f"/api/admin/users/{mohamed['id']}/role",
                json={"role": "user"}, headers=_h(owner))
    assert client.get("/api/admin/users",
                      headers=_h(mohamed)).status_code == 403


def test_audit_log_records_access_without_content_or_passwords(client, monkeypatch):
    owner, mohamed, regular = _setup(client, monkeypatch)
    client.get("/api/admin/users?q=محمد", headers=_h(owner))
    audit = client.get("/api/admin/audit?per_page=100&q=admin_list_users",
                       headers=_h(owner)).json()
    actions = {e["action"] for e in audit["entries"]}
    assert "admin_list_users" in actions
    blob = str(audit)
    assert "password-123" not in blob and "password_hash" not in blob


def test_privacy_policy_declared(client):
    r = client.get("/api/privacy")
    assert r.status_code == 200
    body = r.json()
    assert body["every_admin_access_logged"] is True
    assert "بيتسجل" in body["privacy_notice_ar"]
    from app.users import _public
    reg = _public(0, "privacy@example.com", "token")
    assert "بيتسجل" in reg["privacy_notice_ar"]
