"""X AI visible identity + clean professional UI, compatibility preserved.

The rename is visible-only: package id, stored session/pairing keys,
server URL, localStorage keys and the legacy wake phrase must not move,
or an upgrade would lose the account, pairing and saved conversations.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ANDROID = ROOT / "android-app" / "app" / "src" / "main"
JAVA = ANDROID / "java" / "com" / "youssefai" / "app"


def _read(path):
    return path.read_text(encoding="utf-8")


def test_android_visible_identity_is_x_ai_with_small_ye_owner_mark():
    manifest = _read(ANDROID / "AndroidManifest.xml")
    main = _read(JAVA / "MainActivity.java")
    assert 'android:label="X AI"' in manifest
    assert 'android:label="X AI تحكم بإذنك"' in manifest
    assert 'text("X AI", 48' in main
    assert "YE علامة صاحب المشروع" in main
    assert "X AI 7.10 · YE" in main
    assert "اسأل X AI…" in main
    assert "X AI لايف" in main
    # No old visible name left in the app sources (the TTS cleanup that
    # rewrites legacy server replies is the one deliberate exception).
    for src in JAVA.glob("*.java"):
        text = _read(src)
        assert text.count("YOUSSEF AI") <= 1, src.name
    assert "YOUSSEF AI" not in manifest
    assert "YOUSSEF AI" not in _read(ANDROID / "res/values/strings.xml")


def test_android_compatibility_package_session_pairing_server():
    gradle = _read(ROOT / "android-app" / "app" / "build.gradle")
    store = _read(JAVA / "Store.java")
    main = _read(JAVA / "MainActivity.java")
    assert 'applicationId "com.youssefai.app"' in gradle
    assert 'namespace "com.youssefai.app"' in gradle
    assert 'PREFS = "youssefai"' in store
    assert 'KEY_ALIAS = "youssef-companion-token"' in store
    assert "railway.app" not in main
    assert "BuildConfig.DEFAULT_SERVER_URL" in store
    assert "supabase" not in main.lower()
    for endpoint in ("/api/users/guest", "/api/users/login",
                     "/api/users/register", "/api/phone/pairing",
                     "/api/phone/pair", "/api/chat"):
        assert endpoint in main


def test_wake_word_new_phrase_and_legacy_phrase_both_work():
    wake = _read(JAVA / "WakeWordService.java")
    assert '{"اكس", "ايه", "اي"}' in wake
    assert '{"x", "ai"}' in wake
    assert '{"يوسف", "ايه", "اي"}' in wake  # legacy, kept on purpose
    assert 'CHANNEL = "youssef-wake-word"' in wake  # channel id unchanged
    assert '"X AI: المايك شغال لكلمة التنبيه"' in wake
    assert '"إيقاف كلمة التنبيه"' in wake


def test_android_clean_design_system():
    main = _read(JAVA / "MainActivity.java")
    for needle in ("primaryButton", "secondaryButton", "addSuggestionChips",
                   "dp(999), dp(1), BORDER",
                   "setStatusBarColor(Color.TRANSPARENT)",
                   "setOnApplyWindowInsetsListener"):
        assert needle in main
    assert "greenButton" not in main


def test_static_visible_identity_and_theme():
    html = _read(ROOT / "static" / "index.html")
    assert "<title>X AI</title>" in html
    assert 'alt="X AI"' in html
    assert 'class="owner-mark"' in html and ">YE</span>" in html
    assert '<style id="xai-theme">' in html
    assert "clean-theme" not in html
    assert "YOUSSEF AI" not in html
    # Browser storage keys are compatibility, not branding.
    for key in ("youssef.token", "youssef.refresh", "youssef.lang",
                "youssef.read"):
        assert key in html


def test_icons_exist_at_every_density():
    for density in ("mdpi", "hdpi", "xhdpi", "xxhdpi", "xxxhdpi"):
        for name in ("ic_launcher.png", "ic_launcher_round.png"):
            assert (ANDROID / "res" / f"mipmap-{density}" / name).is_file()
    for name in ("icon-192.png", "icon-512.png", "apple-touch-icon.png",
                 "favicon.ico"):
        assert (ROOT / "static" / name).is_file()
