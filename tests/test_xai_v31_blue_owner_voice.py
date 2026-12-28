"""X AI 5.0: owner-measured default tone, blue simple UI, TTS cache."""
from pathlib import Path

from app import voice

ROOT = Path(__file__).resolve().parents[1]


def test_owner_tone_default_is_measured_approximation():
    assert voice.OWNER_TONE["base_voice"] == "ar-EG-ShakirNeural"
    assert voice.OWNER_TONE["pitch_hz"] == 28
    assert voice.OWNER_TONE["rate_percent"] == 24
    assert voice.OWNER_TONE["energy"] == 70
    assert voice.OWNER_TONE["cloning"] == "approximation_only"
    assert voice.DEFAULT_SETTINGS == {
        "voice": "ar-EG-ShakirNeural", "preset": "custom",
        "rate_percent": 24, "pitch_hz": 28, "energy": 70}
    # The owner's audio sample itself must never enter the repo.
    assert not list(ROOT.rglob("upload-6524a3db.ogg"))


def test_default_speak_uses_owner_tone_and_cache(monkeypatch):
    calls = []
    def fake(text, voice_name, rate, pitch, volume="+0%"):
        calls.append((text, voice_name, rate, pitch, volume))
        return b"mp3-bytes"
    monkeypatch.setattr(voice, "_edge_synthesize_uncached", fake)
    monkeypatch.setattr(voice, "_edge_enabled", lambda: True)
    monkeypatch.setattr(voice, "saved_voice_settings", lambda: None)
    monkeypatch.setattr(voice, "_read_owner_profile", lambda: None)
    voice._TTS_CACHE.clear(); voice._TTS_CACHE_ORDER.clear()
    first = voice.speak_with_info("أهلًا، أنا X AI")
    second = voice.speak_with_info("أهلًا، أنا X AI")
    assert first["voice"] == "ar-EG-ShakirNeural"
    assert first["rate"] == "+24%" and first["pitch"] == "+28Hz"
    assert first["energy"] == 70 and first["source"] == "owner_tone_default"
    assert first["owner_applied"] is True
    assert first["cloning"] == "approximation_only"
    assert second["audio"] == first["audio"] and len(calls) == 1  # cache


def test_blue_simple_ui_android_and_web():
    web = (ROOT / "static/index.html").read_text(encoding="utf-8")
    main = (ROOT / "android-app/app/src/main/java/com/youssefai/app/"
            "MainActivity.java").read_text(encoding="utf-8")
    assert "#3b82f6" in web and "#a3e635" not in web
    assert "xai-blue-simple" in web
    assert "Color.rgb(56, 150, 248)" in main
    assert "Color.rgb(170, 238, 58)" not in main
    assert 'draftVoice = "eg_male"' in main
    assert "X AI 7.10" in main


def test_reference_layout_drawer_starters_plus_live():
    web = (ROOT / "static/index.html").read_text(encoding="utf-8")
    main = (ROOT / "android-app/app/src/main/java/com/youssefai/app/"
            "MainActivity.java").read_text(encoding="utf-8")
    for needle in ("صور", "مكتبة", "تخصيص", "مشاريع", "تحكم",
                   "استكشاف", "المحادثات", "محادثة جديدة",
                   "تعلّم", "كتابة", "كاميرا", "ملفات",
                   "إضافات", "تفكير أعمق"):
        assert needle in web and needle in main
    assert "showDrawer" in main and "showPlusMenu" in main
    assert "drawer-new" in web and "plus-menu" in web
