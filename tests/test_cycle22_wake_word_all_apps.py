"""Cycle 22: wake word «يوسف ايه آي» + open any installed app by name."""
from pathlib import Path

import pytest

from app.agent.planner import parse_open_app_command

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "android-app/app/src/main/java/com/youssefai/app"
MANIFEST = (ROOT / "android-app/app/src/main/AndroidManifest.xml").read_text(
    encoding="utf-8")
MAIN = (APP / "MainActivity.java").read_text(encoding="utf-8")
WAKE = (APP / "WakeWordService.java").read_text(encoding="utf-8")
INSTALLED = (APP / "InstalledApps.java").read_text(encoding="utf-8")
CONTROL = (APP / "ControlService.java").read_text(encoding="utf-8")
STORE = (APP / "Store.java").read_text(encoding="utf-8")


@pytest.mark.parametrize("message,app", [
    ("افتح الإعدادات", "الإعدادات"),
    ("افتح شات جي بي تي", "ChatGPT"),
    ("افتح جيمناي", "Gemini"),
    ("افتح متجر بلاي", "Google Play"),
    ("open Google Play", "Google Play"),
    ("افتح انستاباي", "InstaPay"),
    ("افتح طلبات", "Talabat"),
    # Unknown names pass through for on-device resolution against the
    # apps actually installed on the phone.
    ("افتح تطبيق البنك الأهلي المصري", "بنك الاهلي المصري"),
    ("افتح زقزوق", "زقزوق"),
    ("open Some Random App", "some random app"),
])
def test_open_any_app_name(message, app):
    assert parse_open_app_command(message) == app


def test_wake_word_service_is_optional_foreground_microphone():
    assert 'android:foregroundServiceType="microphone"' in MANIFEST
    assert "FOREGROUND_SERVICE_MICROPHONE" in MANIFEST
    assert "POST_NOTIFICATIONS" in MANIFEST
    assert ".WakeWordService" in MANIFEST
    assert 'android:launchMode="singleTop"' in MANIFEST
    # Off by default; only the settings toggle + mic permission turn it on.
    assert 'getBoolean("wake_word_enabled", false)' in STORE
    assert "تشغيل كلمة التنبيه" in MAIN
    assert "إيقاف كلمة التنبيه" in MAIN
    assert 'ensureMicPermission("wake")' in MAIN
    # Battery / privacy / Android-may-stop warnings are shown up front.
    assert "بيستهلك" in MAIN and "بطارية" in MAIN
    assert "أندرويد" in MAIN and "يوقف الخدمة" in MAIN
    assert "إشعار ثابت" in MAIN


def test_wake_phrase_variants_and_greeting_flow():
    for phrase in ('{"يوسف", "ايه", "اي"}', '{"يوسف", "اي", "اي"}',
                   '{"youssef", "ai"}', '{"يوسف", "ai"}'):
        assert phrase in WAKE
    assert "commandAfterWakePhrase" in WAKE
    assert "EXTRA_WAKE" in WAKE and "EXTRA_COMMAND" in WAKE
    assert "handleWakeIntent" in MAIN
    assert "أهلًا عايز إيه؟" in MAIN
    assert "speakWakeGreeting" in MAIN
    # After the greeting it listens, or runs the request said with the phrase.
    assert 'ensureMicPermission("live")' in MAIN
    assert "sendChatMessage(command, true)" in MAIN
    # Wake listener pauses while live/record uses the mic, resumes after.
    assert "WakeWordService.pause(this)" in MAIN
    assert "WakeWordService.resume(this)" in MAIN


def test_installed_app_resolution_is_fuzzy_and_on_device():
    assert "CATEGORY_LAUNCHER" in INSTALLED
    assert "queryIntentActivities" in INSTALLED
    assert "editDistance" in INSTALLED
    assert "tokenOverlap" in INSTALLED
    for alias in ("تيكتوك", "انستاباي", "شات جي بي تي", "متجر بلاي",
                  "كاميرا", "جهات الاتصال"):
        assert alias in INSTALLED
    assert "InstalledApps.resolve(this, label)" in CONTROL
    assert "التطبيق مش موجود على التليفون" in CONTROL
