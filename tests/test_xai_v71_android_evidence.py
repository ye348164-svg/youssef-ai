"""7.8 must change Android code, not only the version label.

Regression guard for the 6.2 -> 7.0 delivery where classes.dex and
resources were byte-identical because no Java source changed.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JAVA = ROOT / "android-app/app/src/main/java/com/youssefai/app"


def _all_java():
    return "\n".join(p.read_text(encoding="utf-8") for p in JAVA.glob("*.java"))


def test_android_71_owner_agent_voice_files_control_are_real_code():
    main = (JAVA / "MainActivity.java").read_text(encoding="utf-8")
    api = (JAVA / "Api.java").read_text(encoding="utf-8")
    control = (JAVA / "ControlService.java").read_text(encoding="utf-8")
    for needle in (
        "كل الأدوار", "بحث في المحادثات", "الوكيل والمهام والموافقات",
        "/api/agent/run", "/api/agent/multi-run", "/api/approvals",
        "/api/worker/status", "/api/phone/stop",
        "إيقاف فوري لتحكم التليفون",
    ):
        assert needle in main
    assert "role=" in main and "status=" in main and "sort=" in main
    assert "isValidServer" in api
    assert "MAX" in api  # bounded request/response/file handling
    assert "stopped" in control


def test_android_71_no_trial_host_or_database_secret_in_source():
    java = _all_java()
    assert "railway.app" not in java
    assert "supabase" not in java.lower()
    store = (JAVA / "Store.java").read_text(encoding="utf-8")
    assert "BuildConfig.DEFAULT_SERVER_URL" in store
    gradle = (ROOT / "android-app/app/build.gradle").read_text(encoding="utf-8")
    manifest = (ROOT / "android-app/app/src/main/AndroidManifest.xml").read_text(
        encoding="utf-8")
    assert 'versionName "7.10"' in gradle
    assert 'android:versionName="7.10"' in manifest
