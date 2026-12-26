"""A saved conversation must come back, from the API and from the interface."""

from pathlib import Path


def test_a_conversation_is_listed_and_its_messages_come_back(client):
    first = client.post("/api/chat", json={"message": "أول رسالة في الاختبار"}).json()
    conversation_id = first["conversation_id"]
    client.post("/api/chat", json={"message": "تاني رسالة", "conversation_id": conversation_id})

    listing = client.get("/api/conversations").json()
    assert any(item["id"] == conversation_id for item in listing)

    messages = client.get(f"/api/conversations/{conversation_id}").json()
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant"]
    assert messages[0]["content"] == "أول رسالة في الاختبار"
    assert messages[2]["content"] == "تاني رسالة"


def test_a_second_conversation_does_not_swallow_the_first(client):
    a = client.post("/api/chat", json={"message": "محادثة أ"}).json()["conversation_id"]
    b = client.post("/api/chat", json={"message": "محادثة ب"}).json()["conversation_id"]
    assert a != b
    listing = {item["id"] for item in client.get("/api/conversations").json()}
    assert {a, b} <= listing


def test_the_interface_loads_what_is_already_saved():
    """Without these the page reloads into an empty chat and the history is lost."""
    html = Path("static/index.html").read_text(encoding="utf-8")
    assert "/api/conversations" in html
    assert "restoreConversations" in html
    assert 'id="conv-list"' in html
    assert "data-conv" in html
