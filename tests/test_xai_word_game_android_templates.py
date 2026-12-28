"""Word-game PWA and stronger Android game/app templates."""
import json
import os
import uuid
from pathlib import Path

import pytest

from app.agent.planner import BasicPlanner
from app.tools import creation
from app.tools.sandbox import resolve_path

ROOT = Path(__file__).resolve().parents[1]


def _name(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def test_word_game_pwa_builds_offline_with_progress():
    name = _name("kalimat")
    out = creation.project_build(name, "word-game", "لعبة كلمات عربية")
    folder = resolve_path(name)
    assert out["tests"]["ok"] and out["zip_verified"]
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["display"] == "standalone"
    assert manifest["icons"][0]["purpose"] == "any maskable"
    js = (folder / "game.js").read_text()
    for hook in ("WORD_CATEGORIES", "beforeinstallprompt", "serviceWorker",
                 "xai-word-progress", "xai-word-settings", "finishRound",
                 "useHint"):
        assert hook in js
    sw = (folder / "sw.js").read_text()
    assert "caches.open" in sw and "addAll" in sw
    checks = {c["name"]: c["ok"] for c in out["tests"]["checks"]}
    assert checks["word-game-features"]


def test_planner_routes_autobus_word_game():
    steps = BasicPlanner().plan("اعمل لعبة كلمات زي أتوبيس كومبل")
    builds = [s for s in steps if s.tool == "project_build"]
    assert builds and builds[0].args["kind"] == "word-game"


@pytest.mark.parametrize("kind,package_suffix", [
    ("android-game", "game"), ("android-app", "")])
def test_android_templates_unique_package_icon_workflow_settings(
        kind, package_suffix):
    name = _name("xai-android")
    out = creation.project_build(name, kind, "مشروع أندرويد")
    folder = resolve_path(name)
    tail = name.replace("-", "")
    package = f"com.xai.{tail}{package_suffix}"
    java = list(folder.rglob("MainActivity.java"))
    assert len(java) == 1
    assert f"package {package};" in java[0].read_text()
    assert str(java[0].parent).endswith(package.replace(".", os.sep))
    gradle = (folder / "app/build.gradle").read_text()
    assert f'namespace "{package}"' in gradle
    assert f'applicationId "{package}"' in gradle
    manifest = (folder / "app/src/main/AndroidManifest.xml").read_text()
    assert "@mipmap/ic_launcher" in manifest
    assert (folder / "app/src/main/res/mipmap-anydpi-v26/ic_launcher.xml").is_file()
    assert (folder / "app/src/main/res/drawable/ic_launcher_foreground.xml").is_file()
    workflow = (folder / ".github/workflows/build-apk.yml").read_text()
    assert "assembleDebug" in workflow and "upload-artifact" in workflow
    java_text = java[0].read_text()
    if kind == "android-game":
        for hook in ("setting-sound", "setting-difficulty",
                     "progress-unlocked-level", "progress-games-played"):
            assert hook in java_text
    else:
        for hook in ("cycleSettings", "setting-dark-theme", "setting-sort-mode",
                     "setting-filter-mode", "progress-completed-total"):
            assert hook in java_text
    checks = {c["name"]: c["ok"] for c in out["tests"]["checks"]}
    assert checks["android-icon-workflow"]


def test_android_game_template_has_icon_workflow_settings_progress():
    base = ROOT / "templates/android-game"
    assert (base / ".github/workflows/build-apk.yml").is_file()
    assert (base / "app/src/main/res/mipmap-anydpi-v26/ic_launcher.xml").is_file()
    java = (base / "app/src/main/java/com/youssefai/game/MainActivity.java").read_text()
    for hook in ("setting-sound", "setting-difficulty",
                 "progress-unlocked-level", "progress-wins"):
        assert hook in java
