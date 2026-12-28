"""Cycle 19: chat actually routes to tools and delivers results."""
import shutil
import uuid

import pytest

from app import config
from app.agent.planner import BasicPlanner
from app.tools import practical
from app.tools.registry import build_default_registry


def guest_headers(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    guest = client.post("/api/users/guest",
                        json={"name": "tools", "age": 20})
    return {"Authorization": f"Bearer {guest.json()['token']}"}


def test_many_practical_tools_registered_with_approvals():
    registry = build_default_registry()
    for name in ("web_search", "web_fetch", "workspace_list", "workspace_read",
                 "workspace_write", "code_search", "code_test", "calculator",
                 "chart_svg", "image_poster", "text_video", "video_generate",
                 "csv_create", "csv_summary", "text_extract", "project_scaffold",
                 "memory_search", "memory_save", "reminder_create",
                 "reminder_list", "phone_command", "media_info"):
        assert registry.has(name), name
    for sensitive in ("project_scaffold", "text_video", "csv_create",
                      "reminder_create", "phone_command", "code_test"):
        assert registry.needs_approval(sensitive)


@pytest.mark.parametrize("goal,tool", [
    ("اعمل تطبيق", "project_build"),
    ("اعمل لعبة", "project_build"),
    ("اعمل فيديو عن الفضاء", "text_video"),
    ("ابحث على النت عن مصر", "web_search"),
    ("احسب 12*8", "calculator"),
    ("فكرني أشرب مية", "reminder_create"),
    ("مهامي", "reminder_list"),
    ("اعمل جدول: الاسم,العمر", "csv_create"),
    ("اعمل صورة: أهلا", "image_poster"),
    ("افتح تيك توك", "phone_command"),
])
def test_planner_routes_chat_requests_to_tools(goal, tool):
    steps = BasicPlanner().plan(goal)
    assert steps[0].action == "tool" and steps[0].tool == tool


def test_web_search_parses_results(monkeypatch):
    page = ('<a class="result__a" href="//duckduckgo.com/l/?uddg='
            'https%3A%2F%2Fexample.com">Example</a>'
            '<a class="result__snippet">نتيجة</a>')
    seen = []

    def fake_get(url):
        seen.append(url)
        return 200, {}, page

    monkeypatch.setattr(practical, "_search_http_get", fake_get)
    out = practical.web_search("example")
    assert out["count"] == 1
    assert out["results"][0]["url"] == "https://example.com"
    assert seen[0].startswith("https://html.duckduckgo.com/html/?q=")


def test_csv_poster_text_and_reminder_tools(client, monkeypatch):
    headers = guest_headers(client, monkeypatch)
    suffix = uuid.uuid4().hex[:6]
    made = client.post("/api/chat", headers=headers, json={
        "message": f"اعمل جدول table-{suffix}.csv: الاسم,العمر\nيوسف,15\nسارة,20"})
    assert made.json()["tool"] == "csv_create"
    done = client.post("/api/chat", headers=headers, json={
        "message": "وافق", "conversation_id": made.json()["conversation_id"]})
    assert "تنزيل" in done.json()["answer"]
    download = client.get("/api/files/download", headers=headers,
                          params={"path": f"table-{suffix}.csv"})
    assert download.status_code == 200 and "يوسف" in download.text
    practical.csv_create(f"direct-{suffix}.csv", "الاسم,العمر\nيوسف,15\nسارة,20")
    summary = practical.csv_summary(f"direct-{suffix}.csv")
    assert summary["rows"] == 2 and summary["numeric"]["العمر"]["sum"] == 35
    poster = practical.image_poster(f"poster-{suffix}.svg", "أهلا")
    assert poster["bytes"] > 100
    assert "يوسف" in practical.text_extract(f"direct-{suffix}.csv")["text"]
    reminder = client.post("/api/chat", headers=headers,
                           json={"message": "فكرني أذاكر"})
    assert reminder.json()["tool"] == "reminder_create"
    client.post("/api/chat", headers=headers, json={
        "message": "وافق", "conversation_id": reminder.json()["conversation_id"]})
    listed = client.post("/api/chat", headers=headers, json={"message": "مهامي"})
    assert "أذاكر" in listed.json()["answer"]


def test_chat_app_request_approval_creates_downloadable_files(client, monkeypatch):
    headers = guest_headers(client, monkeypatch)
    name = "chat-app-" + uuid.uuid4().hex[:6]
    first = client.post("/api/chat", headers=headers,
                        json={"message": f"اعمل تطبيق {name}"})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["tool"] == "project_build"
    assert body["task_status"] == "awaiting_approval"
    assert "وافق" in body["answer"] and "ما أقدرش" not in body["answer"]
    done = client.post("/api/chat", headers=headers, json={
        "message": "وافق", "conversation_id": body["conversation_id"]})
    assert done.status_code == 200, done.text
    # Creation agent: build (plan/write/test/fix) then ZIP delivery step.
    assert done.json()["task_status"] == "awaiting_approval"
    done = client.post("/api/chat", headers=headers, json={
        "message": "وافق", "conversation_id": body["conversation_id"]})
    assert done.json()["task_status"] == "completed"
    assert name in done.json()["answer"]
    assert f"{name}.zip" in done.json()["answer"]
    assert "/api/files/download?path=" in done.json()["answer"]
    download = client.get("/api/files/download", headers=headers,
                          params={"path": f"{name}/index.html"})
    assert download.status_code == 200 and name in download.text
    escape = client.get("/api/files/download", headers=headers,
                        params={"path": "../secret"})
    assert escape.status_code in (400, 404)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg unavailable")
def test_chat_video_request_approval_creates_mp4(client, monkeypatch):
    headers = guest_headers(client, monkeypatch)
    first = client.post("/api/chat", headers=headers,
                        json={"message": "اعمل فيديو عن مدينة المستقبل"})
    body = first.json()
    assert body["tool"] == "text_video"
    assert body["task_status"] == "awaiting_approval"
    done = client.post("/api/chat", headers=headers, json={
        "message": "وافق", "conversation_id": body["conversation_id"]})
    assert done.status_code == 200, done.text
    assert ".mp4" in done.json()["answer"]
    assert "/api/files/download?path=" in done.json()["answer"]


def test_chat_explains_computer_and_phone_honestly(client, monkeypatch):
    headers = guest_headers(client, monkeypatch)
    reply = client.post("/api/chat", headers=headers, json={
        "message": "عايزك يكون عندك كمبيوتر خاص وتليفون خاص"})
    answer = reply.json()["answer"]
    assert "Railway" in answer and "تليفونك المرافق" in answer
    assert "مفيش جهاز تاني" in answer


def test_phone_command_without_pairing_refuses_clearly(client, monkeypatch):
    # Cycle 21: opening an app is a direct command; unpaired fails at once
    # with a clear reason instead of waiting for «وافق».
    headers = guest_headers(client, monkeypatch)
    first = client.post("/api/chat", headers=headers,
                        json={"message": "افتح تيك توك"})
    assert first.json()["tool"] == "phone_command"
    assert first.json()["task_status"] == "failed"
    assert "مش مقترن" in first.json()["answer"]
