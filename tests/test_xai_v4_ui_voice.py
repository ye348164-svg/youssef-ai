"""X AI v4 (blue UI + voice slice): live, wake, owner, keys, speed.

Server voice stays Egyptian edge-tts with no Google anywhere; the
Android and web UIs share the blue live/composer/drawer language,
sentence splitting, common-phrase prewarm/cache and barge-in.
"""
import threading
import time
from pathlib import Path

from app import voice

ROOT = Path(__file__).resolve().parents[1]
WEB = (ROOT / "static/index.html").read_text(encoding="utf-8")
MAIN = (ROOT / "android-app/app/src/main/java/com/youssefai/app/"
        "MainActivity.java").read_text(encoding="utf-8")
WAKE = (ROOT / "android-app/app/src/main/java/com/youssefai/app/"
        "WakeWordService.java").read_text(encoding="utf-8")


# ------------------------------------------------------------------ voice
def test_split_sentences_first_chunk_short_and_arabic_clauses():
    text = ("أهلًا بيك في X AI. ده رد طويل شوية، وفيه كلام كتير عشان "
            "نتأكد إن التقسيم شغال صح وبسرعة من أول جملة. "
            "الجملة التانية هنا أطول من الأولى بكتير وفيها تفاصيل كتير "
            "جدًا عن الموضوع اللي بنتكلم فيه دلوقتي حالًا.")
    chunks = voice.split_sentences(text)
    assert len(chunks) >= 3
    assert len(chunks[0]) <= 80
    assert all(len(c) <= 180 for c in chunks)
    assert "إكس إيه آي" in chunks[0]
    assert voice.split_sentences("") == []
    assert voice.split_sentences("تمام.") == ["تمام."]


def test_clean_for_speech_strips_markdown_emoji_links():
    clean = voice._clean_for_speech(
        "# عنوان\n- **مهم** 🎙 شوف https://example.com و X AI... تمام!!")
    assert "https" not in clean and "#" not in clean and "*" not in clean
    assert "إكس إيه آي" in clean and "لينك" not in clean
    assert "!!" not in clean and "..." not in clean


def test_common_phrases_prewarm_and_cache(monkeypatch):
    calls = []

    def fake(text, voice_name, rate, pitch, volume="+0%"):
        calls.append(text)
        return b"mp3:" + text.encode()

    monkeypatch.setattr(voice, "_edge_synthesize_uncached", fake)
    monkeypatch.setattr(voice, "_edge_enabled", lambda: True)
    monkeypatch.setattr(voice, "saved_voice_settings", lambda: None)
    monkeypatch.setattr(voice, "_read_owner_profile", lambda: None)
    voice.clear_tts_cache()
    result = voice.prewarm_common_phrases()
    assert result["warmed"] == len(voice.COMMON_PHRASES)
    assert result["failed"] == 0
    assert "أهلًا عايز إيه؟" in voice.COMMON_PHRASES
    # Second run is all cache hits: no new synthesis.
    before = len(calls)
    again = voice.prewarm_common_phrases()
    assert again["warmed"] == len(voice.COMMON_PHRASES)
    assert len(calls) == before
    stats = voice.tts_cache_stats()
    assert stats["entries"] == len(voice.COMMON_PHRASES)
    assert stats["hits"] >= len(voice.COMMON_PHRASES)
    assert stats["prewarmed"] >= len(voice.COMMON_PHRASES)


def test_tts_cache_lru_and_singleflight(monkeypatch):
    calls = []
    lock = threading.Lock()

    def slow(text, voice_name, rate, pitch, volume="+0%"):
        with lock:
            calls.append(text)
        time.sleep(0.05)
        return b"audio-" + text.encode()

    monkeypatch.setattr(voice, "_edge_synthesize_uncached", slow)
    voice.clear_tts_cache()
    results = []
    threads = [threading.Thread(
        target=lambda: results.append(voice._edge_synthesize(
            "سامعك، اتكلم.", "ar-EG-ShakirNeural", "+24%", "+28Hz", "+20%")))
        for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1  # single-flight: one synthesis for six asks
    assert len(set(results)) == 1
    # LRU: touching an entry protects it from eviction order.
    voice._edge_synthesize("أ", "v", "+0%", "+0Hz")
    voice._edge_synthesize("ب", "v", "+0%", "+0Hz")
    voice._edge_synthesize("أ", "v", "+0%", "+0Hz")
    assert list(voice._TTS_CACHE.keys())[-1][0] == "أ"


def test_long_reply_synthesizes_chunks_in_parallel(monkeypatch):
    seen = []

    def fake(text, voice_name, rate, pitch, volume="+0%"):
        seen.append(text)
        return b"[" + text.encode()[:8] + b"]"

    monkeypatch.setattr(voice, "_edge_synthesize_uncached", fake)
    monkeypatch.setattr(voice, "_edge_enabled", lambda: True)
    monkeypatch.setattr(voice, "saved_voice_settings", lambda: None)
    monkeypatch.setattr(voice, "_read_owner_profile", lambda: None)
    voice.clear_tts_cache()
    long_text = " ".join(
        f"دي جملة رقم {i} وفيها كلام كفاية عشان تبقى جملة حقيقية."
        for i in range(12))
    info = voice.speak_with_info(long_text)
    assert info["chunks"] >= 3
    assert info["google_used"] is False
    assert info["voice"] == "ar-EG-ShakirNeural"
    assert len(seen) == info["chunks"]


def test_voice_options_contract_for_clients():
    options = voice.voice_options()
    assert options["google_used"] is False
    assert options["common_phrases"] == list(voice.COMMON_PHRASES)
    assert options["preview_url"] == "/api/voice/preview"
    assert options["cache"]["max_entries"] == voice._TTS_CACHE_MAX
    assert options["sentence_splitting"]["first_chunk_max_chars"] == 80
    egyptian = [v for v in options["voices"] if v["egyptian"]]
    assert {v["id"] for v in egyptian} == set(voice.EGYPTIAN_VOICES)
    assert {p["id"] for p in options["presets"]} >= {
        "natural", "strong", "energetic", "calm", "deep", "clear"}
    status = voice.status()
    assert status["google_used"] is False
    assert status["tts"]["common_phrases"] == list(voice.COMMON_PHRASES)


def test_preview_is_exact_and_saves_nothing(monkeypatch):
    seen = {}

    def fake(text, voice_name, rate, pitch, volume="+0%"):
        seen.update(text=text, voice=voice_name, rate=rate,
                    pitch=pitch, volume=volume)
        return b"preview-mp3"

    monkeypatch.setattr(voice, "_edge_synthesize_uncached", fake)
    monkeypatch.setattr(voice, "_edge_enabled", lambda: True)
    voice.clear_tts_cache()
    info = voice.preview_voice(voice="salma", rate_percent=10,
                               pitch_hz=-5, energy=80)
    assert info["voice"] == "ar-EG-SalmaNeural"
    assert seen["rate"] == "+10%" and seen["pitch"] == "-5Hz"
    assert seen["volume"] == "+30%"


# ---------------------------------------------------------------- android
def test_android_blue_live_composer_drawer_plus():
    assert "Color.rgb(56, 150, 248)" in MAIN
    assert "refreshComposerAction" in MAIN          # ≋ live / ↑ send
    assert "محادثة لايف" in MAIN and '"↑"' in MAIN
    assert "showDrawer" in MAIN and "Drawer slides in" in MAIN
    for needle in ("صور", "مكتبة", "تخصيص", "مشاريع", "تحكم",
                   "استكشاف", "المحادثات", "محادثة جديدة",
                   "كلمة التنبيه", "المفاتيح والإعدادات", "لوحة المالك"):
        assert needle in MAIN
    assert "showPlusMenu" in MAIN
    for needle in ("كاميرا", "صور", "ملفات", "إعدادات وأدوات",
                   "تفكير أعمق", "محادثة لايف"):
        assert needle in MAIN
    assert 'pickAttachment("image/*")' in MAIN
    for needle in ("تعلّم", "كتابة", "لعبة", "خطة"):
        assert needle in MAIN


def test_android_live_barge_in_rms_and_states():
    assert "interruptAndListen" in MAIN
    assert "chatGeneration++" in MAIN               # cancel while thinking
    assert "onRmsChanged" in MAIN                   # orb follows voice
    for state in ("بيسمع", "بيفكر", "بيتكلم", "خطأ", "جاهز"):
        assert state in MAIN
    assert "أهلًا عايز إيه؟" in MAIN
    assert "COMMON_PHRASES" in MAIN and "prewarmVoiceCache" in MAIN
    assert "speechFileCache" in MAIN
    # Server settings, preview endpoint, no local double-processing.
    assert "/api/voice/preview" in MAIN
    assert '"rate_percent"' in MAIN and '"pitch_hz"' in MAIN
    assert "setPlaybackParams" not in MAIN
    assert "TextToSpeech" not in MAIN               # never Google TTS


def test_android_voice_catalog_presets_owner_keys():
    assert "/api/voice/options" in MAIN             # full catalog
    assert "كل الأصوات العربية" in MAIN
    for preset in ("طبيعي", "قوي", "حماسي", "هادي", "عميق", "واضح"):
        assert preset in MAIN
    assert "/api/voice/settings" in MAIN            # save on account
    assert "refreshOwnerVoiceSlot" in MAIN          # owner-only section
    assert "إظهار" in MAIN and "حذف المحفوظ" in MAIN
    assert "/api/settings/keys/" in MAIN


def test_android_wake_word_stable_partial_and_variants():
    assert "pendingWake" in WAKE                    # wait for full command
    assert "commandFrom" in WAKE
    assert "errorStreak" in WAKE                    # backoff, no hammering
    for phrase in ("اكس", "ايكس", "يوسف", "xai"):
        assert phrase in WAKE
    assert "أهلًا عايز إيه؟" in MAIN


# -------------------------------------------------------------------- web
def test_web_blue_live_overlay_and_barge_in():
    assert "xai-v4-blue-live" in WEB
    assert 'id="live-overlay"' in WEB and 'id="live-orb"' in WEB
    assert "#3b82f6" in WEB
    for needle in ("X AI لايف", "قاطع واتكلم", "اكتم الرد",
                   "إنهاء والرجوع للشات", "أهلًا عايز إيه؟"):
        assert needle in WEB
    assert "__xaiOpenLive" in WEB and "__xaiLiveActive" in WEB
    assert "drawer-open" in WEB and "drawer-toggle" in WEB
    assert "starter-live" in WEB


def test_web_composer_morph_plus_starters_states():
    assert "paintSend" in WEB and "live-mode" in WEB
    assert "plus-menu" in WEB and "plus-pop" in WEB
    for needle in ("كاميرا", "صور", "ملفات", "إضافات", "تفكير أعمق",
                   "تعلّم", "كتابة"):
        assert needle in WEB
    assert "state-loading" in WEB and "state-error" in WEB
    assert "prefers-reduced-motion" in WEB
    assert 'aria-live="polite"' in WEB


def test_web_server_voice_only_no_google_tts():
    assert "SpeechSynthesisUtterance" not in WEB
    assert "speechSynthesis.speak" not in WEB
    assert "__xaiSpeakQueue" in WEB
    assert "/api/voice/speak" in WEB
    assert "/api/voice/preview" in WEB
    assert "/api/voice/options" in WEB
    assert "/api/voice/settings" in WEB
    assert "common_phrases" in WEB and "prewarm" in WEB
    assert "rate_percent" in WEB


def test_web_owner_voice_and_keys_and_wake():
    assert "/api/voice/sample" in WEB
    assert "is_owner" in WEB
    assert "صوت المالك — للمالك فقط" in WEB
    assert "data-card-eye" in WEB and "data-card-del" in WEB
    assert "wake-web-toggle" in WEB
    assert "كلمة التنبيه" in WEB
