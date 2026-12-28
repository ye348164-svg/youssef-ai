"""X Ai v5 creation quality: richer projects, playable game, web/Android
apps, and a self-verified local video — accepted end to end, incl. chat ZIP.
"""
import io
import json
import math
import shutil
import struct
import subprocess
import sys
import uuid
import wave
import zipfile

import pytest

from app import config
from app.tools import creation, video
from app.tools.base import ToolError
from app.tools.registry import build_default_registry
from app.tools.sandbox import resolve_path


def _name(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def test_v5_tools_registered_with_preview():
    registry = build_default_registry()
    assert registry.has("video_create")
    assert not registry.needs_approval("video_create")  # local, free, new files
    preview = creation.preview_build("demo-app", "android-app", "مهامي")
    assert preview["kind"] == "android-app" and preview["features"]
    assert preview["file_count"] >= 6
    vpreview = video.preview_video_create("x.mp4", "عنوان", "مشهد", "neon", 6)
    assert vpreview["delivers"] == ["x.mp4", "x.srt", "x.jpg"]
    assert "محلي" in vpreview["note"]  # honest: not generated footage


def test_python_project_is_rich_and_cli_actually_runs():
    name = _name("pyv5")
    out = creation.project_build(name, "python-app", "إدارة مهام احترافية")
    assert out["count"] >= 16 and out["zip_verified"]
    assert out["tests"]["checks_passed"] == out["tests"]["checks_total"]
    detail = next(c["detail"] for c in out["tests"]["checks"]
                  if c["name"] == "python-tests")
    assert "tests ran" in detail and int(detail.split()[0]) >= 6
    folder = resolve_path(name)
    for rel in ("Makefile", ".gitignore"):
        assert (folder / rel).is_file(), rel
    pkg = name.replace("-", "_")
    for rel in ("analytics.py", "exporters.py", "service.py", "cli.py"):
        assert (folder / pkg / rel).is_file(), rel

    def run(*args):
        proc = subprocess.run([sys.executable, "main.py", *args], cwd=folder,
                              capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0, proc.stderr
        return proc.stdout

    run("add", "اشتري لبن", "--priority", "high", "--category", "بيت",
        "--due", "2020-01-01")
    assert "اشتري لبن" in run("overdue")
    stats = json.loads(run("stats", "--json"))
    assert stats["total"] == 1 and stats["overdue"] == 1
    assert "اشتري لبن" in run("export", "--format", "csv")
    assert "- [ ] اشتري لبن" in run("export", "--format", "md")
    run("done", "1")
    assert json.loads(run("list", "--json"))[0]["done"] is True


def test_company_project_api_and_reports():
    name = _name("cov5")
    out = creation.project_build(name, "company-app", "نظام مهام شركة")
    assert out["count"] >= 22 and out["tests"]["ok"]
    folder = resolve_path(name)
    assert (folder / "docs/ARCHITECTURE.md").is_file()
    assert (folder / ".github/workflows/ci.yml").is_file()
    with zipfile.ZipFile(resolve_path(out["zip"])) as archive:
        assert archive.testzip() is None
        names = archive.namelist()
    assert any(n.endswith("api.py") for n in names)
    assert any(n.endswith("tests/test_api.py") for n in names)


def test_web_app_pwa_theme_import_undo():
    name = _name("webv5")
    out = creation.project_build(name, "web-app", "تطبيق مهام عربي")
    assert out["count"] >= 8 and out["tests"]["ok"]
    folder = resolve_path(name)
    app_js = (folder / "app.js").read_text(encoding="utf-8")
    for hook in ("serviceWorker", "FileReader", "undo", "applyTheme",
                 "visibleTasks", "isOverdue", "localStorage"):
        assert hook in app_js or hook in (folder / "store.js").read_text(
            encoding="utf-8"), hook
    assert (folder / "sw.js").is_file()
    index = (folder / "index.html").read_text(encoding="utf-8")
    for hook in ('id="theme"', 'id="import"', 'id="sort"', 'id="due"',
                 'dir="rtl"'):
        assert hook in index, hook
    assert "http://" not in index and "https://" not in index


def test_game_levels_powerups_music_top_scores():
    name = _name("gamev5")
    out = creation.project_build(name, "game", "اجمع النجوم واهرب")
    assert out["count"] >= 7 and out["tests"]["ok"]
    folder = resolve_path(name)
    js = (folder / "game.js").read_text(encoding="utf-8")
    for hook in ("requestAnimationFrame", "pointermove", "AudioContext",
                 "powerup", "difficulty", "startMusic", "topScores",
                 "combo", "shieldUntil", "slowUntil", "visibilitychange",
                 "togglePause", "localStorage"):
        assert hook in js, hook
    levels = (folder / "levels.js").read_text(encoding="utf-8")
    assert levels.count("name:") == 5 and "GAME_LEVELS" in levels
    index = (folder / "index.html").read_text(encoding="utf-8")
    for hook in ('id="difficulty"', 'id="music"', 'id="combo"',
                 'id="top-scores"', 'src="levels.js"'):
        assert hook in index, hook


def test_android_game_and_app_projects():
    game = _name("agv5")
    out = creation.project_build(game, "android-game", "لعبة نجومي")
    assert out["tests"]["ok"] and out["zip_verified"]
    folder = resolve_path(game)
    java = next(folder.rglob("MainActivity.java")).read_text(encoding="utf-8")
    for hook in ("score", "level", "lives", "combo", "SharedPreferences",
                 "ToneGenerator", "onTouchEvent", "onDraw", "pauseGame"):
        assert hook in java, hook
    manifest = (folder / "app/src/main/AndroidManifest.xml").read_text(
        encoding="utf-8")
    assert "لعبة نجومي" in manifest  # personalised launcher label

    app = _name("aav5")
    out = creation.project_build(app, "android-app", "تطبيق مهامي")
    assert out["tests"]["ok"] and out["count"] >= 6
    folder = resolve_path(app)
    java_path = next(folder.rglob("MainActivity.java"))
    java = java_path.read_text(encoding="utf-8")
    for hook in ("ListView", "SharedPreferences", "setOnItemClickListener",
                 "setOnItemLongClickListener", "TextWatcher", "PRIORITIES"):
        assert hook in java, hook
    # Package matches its directory, so Gradle can actually build it.
    package = java.splitlines()[0].removeprefix("package ").rstrip(";")
    assert str(java_path.parent).replace("\\", "/").endswith(
        package.replace(".", "/"))
    assert package in (folder / "app/build.gradle").read_text(encoding="utf-8")


def test_repair_loop_restores_broken_web_file(monkeypatch):
    real_verify = creation._verify_folder
    calls = {"n": 0}

    def flaky(folder, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            (folder / "app.js").write_text("broken {{{", encoding="utf-8")
            return {"ok": False, "failures": ["js-syntax:app.js"],
                    "checks_passed": 0, "checks_total": 1,
                    "checks": [{"name": "js-syntax:app.js", "ok": False,
                                "detail": "syntax"}]}
        return real_verify(folder)

    monkeypatch.setattr(creation, "_verify_folder", flaky)
    out = creation.project_build(_name("fixv5"), "web-app", "تجربة إصلاح")
    assert out["tests"]["ok"] and "app.js" in out["repairs"]
    assert out["quality"]["repairs"] >= 1


def test_chat_game_delivers_verified_zip(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    guest = client.post("/api/users/guest", json={"name": "creator", "age": 20})
    headers = {"Authorization": f"Bearer {guest.json()['token']}"}
    suffix = uuid.uuid4().hex[:6]
    reply = client.post("/api/chat", headers=headers, json={
        "message": f"اعمل لعبة starsv-{suffix}: اجمع النجوم واهرب من الأعداء"})
    body = reply.json()
    assert body["tool"] == "project_build", body
    assert body["task_status"] == "completed", body
    assert f"starsv-{suffix}.zip" in body["answer"]
    download = client.get("/api/files/download", headers=headers,
                          params={"path": f"starsv-{suffix}.zip"})
    assert download.status_code == 200 and download.content[:2] == b"PK"
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        assert archive.testzip() is None
        names = archive.namelist()
    assert any(n.endswith("levels.js") for n in names)
    assert any(n.endswith("game.js") for n in names)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg unavailable")
def test_video_create_real_mp4_srt_poster_and_refusals():
    output = f"v5-{uuid.uuid4().hex[:8]}.mp4"
    out = video.video_create(output, "بطل بيطير", "فوق المدينة؛وبينقذ صديقه",
                             "anime", 6)
    assert out["verified"], out["checks"]
    assert out["bytes"] > 50_000 and len(out["sha256"]) == 64
    assert out["scenes"][-1] == "اتعمل بواسطة X Ai"
    mp4 = resolve_path(output)
    assert mp4.read_bytes()[4:8] == b"ftyp"
    srt = resolve_path(out["captions"]).read_text(encoding="utf-8")
    assert srt.count(" --> ") == len(out["scenes"]) and "بطل بيطير" in srt
    poster = resolve_path(out["poster"])
    assert poster.read_bytes()[:3] == b"\xff\xd8\xff"
    with pytest.raises(ToolError, match="already exists"):
        video.video_create(output, "تاني")
    with pytest.raises(ToolError, match="audio does not exist"):
        video.video_create(f"v5-{uuid.uuid4().hex[:8]}.mp4", "x",
                           audio="missing-voice.wav")


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg unavailable")
def test_video_create_voiceover_mix_and_repair_retry(monkeypatch):
    voice = f"voice-{uuid.uuid4().hex[:8]}.wav"
    with wave.open(str(resolve_path(voice)), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"".join(
            struct.pack("<h", int(8000 * math.sin(
                2 * math.pi * 300 * i / 16000))) for i in range(48000)))
    real_render = video._render_local
    attempts = {"n": 0}

    def flaky_render(plan, rich):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return False, "simulated rich-render failure"
        return real_render(plan, rich)

    monkeypatch.setattr(video, "_render_local", flaky_render)
    output = f"v5voice-{uuid.uuid4().hex[:8]}.mp4"
    out = video.video_create(output, "شرح سريع", "الخطوة الأولى؛الخطوة التانية",
                             "explainer", 5, "16:9", "energetic", voice)
    assert out["verified"], out["checks"]
    assert out["repairs"] and attempts["n"] == 2  # self-repair actually ran
    assert out["voiceover"] == voice and out["width"] == 1280
