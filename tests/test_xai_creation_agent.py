"""X Ai creation agent: plan/write/test/fix/ZIP, playable games, local video
with a provider-key path, delivered and accepted from chat itself."""
import io
import shutil
import uuid
import zipfile

import pytest

from app import config
from app.agent.planner import BasicPlanner
from app.tools import creation
from app.tools.registry import build_default_registry


def guest_headers(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    guest = client.post("/api/users/guest", json={"name": "creator", "age": 20})
    return {"Authorization": f"Bearer {guest.json()['token']}"}


def approve_until_done(client, headers, body, rounds=4):
    for _ in range(rounds):
        if body.get("task_status") != "awaiting_approval":
            return body
        reply = client.post("/api/chat", headers=headers, json={
            "message": "وافق", "conversation_id": body["conversation_id"]})
        assert reply.status_code == 200, reply.text
        body = reply.json()
    return body


def test_creation_tools_registered_and_safe_creation_is_immediate():
    registry = build_default_registry()
    for name in ("project_build", "workspace_zip"):
        assert registry.has(name) and not registry.needs_approval(name), name
    assert registry.has("project_verify")
    assert registry.needs_approval("project_verify")  # runs code


def test_planner_builds_then_zips_and_routes_video_by_key(monkeypatch):
    steps = BasicPlanner().plan("اعمل مشروع بايثون كبير big-one: إدارة مهام كاملة")
    assert [s.tool for s in steps if s.action == "tool"] == ["project_build"]
    assert steps[0].args["package"] is True
    assert steps[0].args["kind"] == "python-app"
    game = BasicPlanner().plan("اعمل لعبة star-game: اجمع النجوم واهرب")
    assert game[0].tool == "project_build" and game[0].args["kind"] == "game"
    # No provider key: anime request becomes an honest local animated video.
    monkeypatch.setattr("app.video_provider.provider_status",
                        lambda: {"configured": False})
    local = BasicPlanner().plan("اعمل فيديو أنمي عن بطل بيطير فوق المدينة")
    assert local[0].tool == "video_create" and local[0].args["style"] == "anime"
    assert "مفيش مفتاح" in local[0].description
    # With a key configured the same request uses the real generator.
    monkeypatch.setattr("app.video_provider.provider_status",
                        lambda: {"configured": True})
    generated = BasicPlanner().plan("اعمل فيديو أنمي عن بطل بيطير فوق المدينة")
    assert generated[0].tool == "video_generate"
    assert generated[0].args["kind"] == "anime"
    assert generated[0].args["output"] != "video.mp4"  # never overwrites


def test_direct_python_build_tests_and_zip():
    name = "build-" + uuid.uuid4().hex[:8]
    out = creation.project_build(name, "python-app", "إدارة مهام احترافية")
    assert out["count"] >= 10 and out["tests"]["ok"]
    assert [s["stage"] for s in out["stages"]] == [
        "plan", "write", "test", "package"]
    assert any(c["name"] == "python-tests" and c["ok"]
               for c in out["tests"]["checks"])
    from app.tools.sandbox import resolve_path
    with zipfile.ZipFile(resolve_path(out["zip"])) as archive:
        names = archive.namelist()
        assert archive.testzip() is None
    assert f"{name}/main.py" in names
    assert any(n.endswith("tests/test_service.py") for n in names)
    assert creation.project_verify(name)["ok"]


def test_direct_game_is_playable_multi_file():
    name = "game-" + uuid.uuid4().hex[:8]
    out = creation.project_build(name, "game", "اجمع النجوم واهرب من الأعداء")
    assert out["entry"].endswith("index.html") and out["tests"]["ok"]
    from app.tools.sandbox import resolve_path
    js = resolve_path(f"{name}/game.js").read_text(encoding="utf-8")
    for hook in ("requestAnimationFrame", "addEventListener", "localStorage",
                 "lives", "level", "score", "pointermove", "AudioContext"):
        assert hook in js, hook
    html = resolve_path(f"{name}/index.html").read_text(encoding="utf-8")
    assert 'id="board"' in html and 'id="start"' in html
    assert "http://" not in html and "https://" not in html  # self-contained


def test_repair_loop_restores_broken_file_and_reverifies(monkeypatch):
    real_verify = creation._verify_folder
    calls = {"n": 0}

    def flaky(folder):
        calls["n"] += 1
        if calls["n"] == 1:
            # Simulate a broken generated file: the repair pass must restore
            # the canonical content and the checks must run again for real.
            (folder / "game.js").write_text("broken {{{", encoding="utf-8")
            return {"ok": False, "failures": ["js-syntax:game.js"],
                    "checks": [{"name": "js-syntax:game.js", "ok": False,
                                "detail": "syntax"}]}
        return real_verify(folder)

    monkeypatch.setattr(creation, "_verify_folder", flaky)
    name = "repair-" + uuid.uuid4().hex[:8]
    out = creation.project_build(name, "game", "تجربة إصلاح")
    assert out["tests"]["ok"] and "game.js" in out["repairs"]
    assert [s["stage"] for s in out["stages"]] == [
        "plan", "write", "test", "fix", "package"]


def test_chat_big_project_and_game_deliver_zip(client, monkeypatch):
    headers = guest_headers(client, monkeypatch)
    suffix = uuid.uuid4().hex[:6]
    first = client.post("/api/chat", headers=headers, json={
        "message": f"اعمل مشروع بايثون كبير shop-{suffix}: إدارة مهام كاملة متعدد الملفات"})
    body = first.json()
    assert body["tool"] == "project_build"
    assert body["task_status"] == "completed"
    assert "وافق" not in body["answer"]
    done = approve_until_done(client, headers, body)
    assert done["task_status"] == "completed", done
    assert "الاختبارات:" in done["answer"] and f"shop-{suffix}.zip" in done["answer"]
    download = client.get("/api/files/download", headers=headers,
                          params={"path": f"shop-{suffix}.zip"})
    assert download.status_code == 200 and download.content[:2] == b"PK"
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        assert len(archive.namelist()) >= 10

    game = client.post("/api/chat", headers=headers, json={
        "message": f"اعمل لعبة stars-{suffix}: اجمع النجوم واهرب من الأعداء"})
    done = approve_until_done(client, headers, game.json())
    assert done["task_status"] == "completed", done
    page = client.get("/api/files/download", headers=headers,
                      params={"path": f"stars-{suffix}/index.html"})
    assert page.status_code == 200 and 'id="board"' in page.text


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg unavailable")
def test_chat_video_local_fallback_is_real_mp4_with_captions(client, monkeypatch):
    headers = guest_headers(client, monkeypatch)
    monkeypatch.setattr("app.video_provider.provider_status",
                        lambda: {"configured": False})
    first = client.post("/api/chat", headers=headers, json={
        "message": "اعمل فيديو أنمي 6 ثواني: بطل بيطير فوق المدينة؛ وبعدين بينقذ صديقه"})
    body = first.json()
    assert body["tool"] == "video_create", body
    done = approve_until_done(client, headers, body)
    assert done["task_status"] == "completed", done
    assert ".mp4" in done["answer"] and ".srt" in done["answer"]
    assert "محلي" in done["answer"]  # honest: not generated footage
    import re
    match = re.search(r"path=([\w\-.]+\.mp4)", done["answer"])
    assert match, done["answer"]
    download = client.get("/api/files/download", headers=headers,
                          params={"path": match.group(1)})
    assert download.status_code == 200
    assert download.content[4:8] == b"ftyp" and len(download.content) > 20_000


def test_chat_open_app_unpaired_is_honest(client, monkeypatch):
    headers = guest_headers(client, monkeypatch)
    reply = client.post("/api/chat", headers=headers,
                        json={"message": "افتح تيك توك"})
    body = reply.json()
    assert body["tool"] == "phone_command"
    assert body["task_status"] == "failed"
    assert "مش مقترن" in body["answer"]
