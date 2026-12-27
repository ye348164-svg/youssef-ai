"""Cycle 20: email register/login + owner panel by OWNER_EMAILS email."""

import uuid


def _email(tag):
    return f"{tag}-{uuid.uuid4().hex[:8]}@example.com"


def _register(client, email, password="password-123"):
    r = client.post("/api/users/register",
                    json={"username": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def test_email_register_login_and_owner_flag(client, monkeypatch):
    owner_email = _email("owner")
    monkeypatch.setenv("OWNER_EMAILS", owner_email.upper())
    owner = _register(client, owner_email)
    assert owner["email"] == owner_email
    assert owner["is_owner"] is True
    # Login again with the same email (case-insensitive) keeps owner.
    r = client.post("/api/users/login",
                    json={"username": owner_email.upper(),
                          "password": "password-123"})
    assert r.status_code == 200, r.text
    assert r.json()["is_owner"] is True
    me = client.get("/api/users/me",
                    headers={"Authorization": f"Bearer {owner['token']}"})
    assert me.json()["is_owner"] is True
    # Wrong password rejected.
    r = client.post("/api/users/login",
                    json={"username": owner_email, "password": "wrong-pass-1"})
    assert r.status_code == 401


def test_owner_sees_all_non_owner_and_guest_do_not(client, monkeypatch):
    owner_email = _email("boss")
    monkeypatch.setenv("OWNER_EMAILS", owner_email)
    owner = _register(client, owner_email)
    regular = _register(client, _email("regular"))
    assert regular["is_owner"] is False
    guest = client.post("/api/users/guest",
                        json={"name": "ضيف اختبار", "age": 20}).json()
    owner_h = {"Authorization": f"Bearer {owner['token']}"}
    regular_h = {"Authorization": f"Bearer {regular['token']}"}
    guest_h = {"Authorization": f"Bearer {guest['token']}"}

    # Seed a conversation for the regular user.
    from app.db import connect
    with connect() as c:
        cur = c.execute(
            "INSERT INTO conversations(title, user_id) VALUES (?, ?)",
            ("محادثة مستخدم عادي", regular["id"]))
        conv_id = cur.lastrowid
        c.execute("INSERT INTO messages(conversation_id, role, content) "
                  "VALUES (?, 'user', 'رسالة خاصة')", (conv_id,))

    # Owner: sees everyone + conversations + messages.
    users = client.get("/api/admin/users?per_page=100", headers=owner_h)
    assert users.status_code == 200
    assert any(u["id"] == regular["id"] for u in users.json()["users"])
    convs = client.get(f"/api/admin/users/{regular['id']}/conversations",
                       headers=owner_h)
    assert any(cv["id"] == conv_id for cv in convs.json()["conversations"])
    msgs = client.get(f"/api/admin/conversations/{conv_id}/messages",
                      headers=owner_h)
    assert msgs.json()["messages"][0]["content"] == "رسالة خاصة"

    # Non-owner and guest: 403 everywhere, no leak.
    for h in (regular_h, guest_h):
        assert client.get("/api/admin/users", headers=h).status_code == 403
        assert client.get(
            f"/api/admin/users/{regular['id']}/conversations",
            headers=h).status_code == 403
        assert client.get(f"/api/admin/conversations/{conv_id}/messages",
                          headers=h).status_code == 403
    assert client.get("/api/admin/users").status_code == 403


def test_bad_email_rejected(client):
    r = client.post("/api/users/register",
                    json={"username": "not-an-email@",
                          "password": "password-123"})
    assert r.status_code == 400


def test_register_with_name_and_age(client):
    email = _email("newbie")
    r = client.post("/api/users/register", json={
        "username": email, "password": "password-123",
        "display_name": "يوسف", "age": 15})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["display_name"] == "يوسف" and data["age"] == 15
    me = client.get("/api/users/me",
                    headers={"Authorization": f"Bearer {data['token']}"})
    assert me.json()["display_name"] == "يوسف" and me.json()["age"] == 15
