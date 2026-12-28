"""Live voice without Google: Egyptian server TTS, honest STT, personal tone.

Text-to-speech runs on the server through edge-tts (Microsoft Edge's
online voices) with the two Egyptian voices, ar-EG-SalmaNeural and
ar-EG-ShakirNeural. It is free and needs no account, key or card — only
internet from the server. If that path fails (offline, rate-limited,
voice closed by the service), the other Egyptian voice is tried, then an
operator-configured OpenAI-compatible provider (VOICE_BASE_URL +
VOICE_API_KEY) when one exists. Google TTS and Google Translator are
never used, on any path.

Speech-to-text is different, and status() says so plainly: there is no
reliable free server STT without a key. With a saved Groq key, voice
notes are transcribed by Groq Whisper (whisper-large-v3-turbo); with a
configured provider, its transcription endpoint is used; with neither,
the server refuses and the phone's own recognizer is the live fallback.

Voice options: every user picks from the Arabic edge-tts catalog
(Egyptian Salma/Shakir first, then Saudi, Emirati, Levantine and the
rest — male and female), with speed, pitch and energy controls and
presets, previews a candidate before choosing, and saves the choice on
their own account. That choice changes only their own playback.

Owner voice: only the verified owner may record/upload a sample of his
own voice; it becomes the default X AI voice for everyone. A regular
user cannot record, replace, disable or delete that global voice (403).
The owner supplied a 9.0s sample on 2026-12-28; measured locally at
about 148 Hz median pitch, 5.2 syllables/sec and -16.5 dBFS RMS. Only
those measurements are baked in below as the default tone — the audio
sample itself is not in this repository, is never published, and is
never downloadable through the API. Pitch/rate/energy offsets on the
Egyptian Shakir voice are a tone approximation, not voice cloning,
and this module never claims otherwise.
"""

from __future__ import annotations

import asyncio
import io
import json
import math
import os
import re
import shutil
import ssl
import struct
import subprocess
import threading
import time
import wave
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from . import config

MAX_AUDIO_BYTES = 15 * 1024 * 1024
MAX_SPEAK_CHARS = 2000
MAX_SAMPLE_BYTES = 10 * 1024 * 1024
MIN_SAMPLE_SECONDS = 2.0
MAX_SAMPLE_SECONDS = 60.0

EGYPTIAN_VOICES = ("ar-EG-SalmaNeural", "ar-EG-ShakirNeural")
# Owner-measured default tone (sample analysed locally, audio not stored
# in the repo): Shakir +28 Hz, +24% rate, energy 70. Approximation only.
OWNER_TONE = {"base_voice": EGYPTIAN_VOICES[1], "pitch_hz": 28,
              "rate_percent": 24, "energy": 70,
              "measured_f0_hz": 148.1, "syllables_per_sec": 5.2,
              "rms_dbfs": -16.5, "duration_s": 9.01,
              "cloning": "approximation_only"}
DEFAULT_VOICE = OWNER_TONE["base_voice"]

# The Arabic edge-tts catalog, Egyptian voices first. Every id here is a
# real Microsoft Edge neural voice (verified against edge-tts
# list_voices); synthesis still falls back to the Egyptian pair if the
# service ever closes one. (id, Arabic name, gender, country, dialect)
_VOICE_CATALOG = (
    ("ar-EG-SalmaNeural", "سلمى", "female", "مصر", "مصري"),
    ("ar-EG-ShakirNeural", "شاكر", "male", "مصر", "مصري"),
    ("ar-SA-ZariyahNeural", "زارية", "female", "السعودية", "سعودي"),
    ("ar-SA-HamedNeural", "حامد", "male", "السعودية", "سعودي"),
    ("ar-AE-FatimaNeural", "فاطمة", "female", "الإمارات", "إماراتي"),
    ("ar-AE-HamdanNeural", "حمدان", "male", "الإمارات", "إماراتي"),
    ("ar-KW-NouraNeural", "نورة", "female", "الكويت", "كويتي"),
    ("ar-KW-FahedNeural", "فهد", "male", "الكويت", "كويتي"),
    ("ar-QA-AmalNeural", "أمل", "female", "قطر", "قطري"),
    ("ar-QA-MoazNeural", "معاذ", "male", "قطر", "قطري"),
    ("ar-BH-LailaNeural", "ليلى", "female", "البحرين", "بحريني"),
    ("ar-BH-AliNeural", "علي", "male", "البحرين", "بحريني"),
    ("ar-OM-AyshaNeural", "عائشة", "female", "عُمان", "عُماني"),
    ("ar-OM-AbdullahNeural", "عبدالله", "male", "عُمان", "عُماني"),
    ("ar-LB-LaylaNeural", "ليلى", "female", "لبنان", "لبناني"),
    ("ar-LB-RamiNeural", "رامي", "male", "لبنان", "لبناني"),
    ("ar-SY-AmanyNeural", "أماني", "female", "سوريا", "سوري"),
    ("ar-SY-LaithNeural", "ليث", "male", "سوريا", "سوري"),
    ("ar-JO-SanaNeural", "سناء", "female", "الأردن", "أردني"),
    ("ar-JO-TaimNeural", "تيم", "male", "الأردن", "أردني"),
    ("ar-IQ-RanaNeural", "رنا", "female", "العراق", "عراقي"),
    ("ar-IQ-BasselNeural", "باسل", "male", "العراق", "عراقي"),
    ("ar-LY-ImanNeural", "إيمان", "female", "ليبيا", "ليبي"),
    ("ar-LY-OmarNeural", "عمر", "male", "ليبيا", "ليبي"),
    ("ar-DZ-AminaNeural", "أمينة", "female", "الجزائر", "جزائري"),
    ("ar-DZ-IsmaelNeural", "إسماعيل", "male", "الجزائر", "جزائري"),
    ("ar-MA-MounaNeural", "منى", "female", "المغرب", "مغربي"),
    ("ar-MA-JamalNeural", "جمال", "male", "المغرب", "مغربي"),
    ("ar-TN-ReemNeural", "ريم", "female", "تونس", "تونسي"),
    ("ar-TN-HediNeural", "الهادي", "male", "تونس", "تونسي"),
    ("ar-YE-MaryamNeural", "مريم", "female", "اليمن", "يمني"),
    ("ar-YE-SalehNeural", "صالح", "male", "اليمن", "يمني"),
)
ARABIC_VOICES = tuple(entry[0] for entry in _VOICE_CATALOG)

# Speed / pitch / energy presets. Energy is loudness (edge-tts volume);
# the strong presets also nudge rate and pitch so the voice carries.
VOICE_PRESETS = {
    "natural": {"label": "طبيعي", "rate_percent": 0, "pitch_hz": 0,
                "energy": 50, "note": "الصوت زي ما هو من غير تعديل."},
    "strong": {"label": "قوي", "rate_percent": 5, "pitch_hz": 5,
               "energy": 85, "note": "أعلى وأوضح، حضور أقوى."},
    "energetic": {"label": "حماسي", "rate_percent": 15, "pitch_hz": 10,
                  "energy": 100, "note": "سريع وحيوي على الآخر."},
    "calm": {"label": "هادي", "rate_percent": -10, "pitch_hz": -5,
             "energy": 35, "note": "أبطأ وأهدى."},
    "deep": {"label": "عميق", "rate_percent": -5, "pitch_hz": -20,
             "energy": 70, "note": "نبرة أعمق وأتقل."},
    "clear": {"label": "واضح", "rate_percent": -5, "pitch_hz": 0,
              "energy": 65, "note": "أبطأ شوية وأعلى، للشرح والقراءة."},
}
RATE_RANGE = (-50, 50)      # percent
PITCH_RANGE = (-50, 50)     # Hz offset
ENERGY_RANGE = (0, 100)     # 50 = unchanged loudness
PREVIEW_TEXT = ("أهلًا بيك في X AI. ده صوت تجريبي، "
                "اسمعه كويس واختار الصوت اللي يعجبك.")
# Short Egyptian phrases the live UI says again and again. They are
# prewarmed into the TTS cache (server + clients fetch the same list
# from /api/voice/options) so the wake greeting and live prompts play
# instantly instead of waiting on a fresh synthesis every time.
COMMON_PHRASES = (
    "أهلًا عايز إيه؟",
    "سامعك، اتكلم.",
    "تمام، سامعك، اتكلم.",
    "دورك، سامعك.",
    "استنى شوية، لسه بيفكر.",
    "ما سمعتش كلام واضح، حاول تاني.",
    "حاضر، بجهز الرد.",
    "تمام، خلصت.",
)
DEFAULT_SETTINGS = {"voice": DEFAULT_VOICE, "preset": "custom",
                    "rate_percent": OWNER_TONE["rate_percent"],
                    "pitch_hz": OWNER_TONE["pitch_hz"],
                    "energy": OWNER_TONE["energy"]}

_VOICE_ALIASES = {
    "": DEFAULT_VOICE,
    "female": EGYPTIAN_VOICES[0], "woman": EGYPTIAN_VOICES[0],
    "ست": EGYPTIAN_VOICES[0], "بنت": EGYPTIAN_VOICES[0],
    "male": EGYPTIAN_VOICES[1], "man": EGYPTIAN_VOICES[1],
    "راجل": EGYPTIAN_VOICES[1], "ولد": EGYPTIAN_VOICES[1],
}
for _voice_id, _arabic_name, _gender, _country, _dialect in _VOICE_CATALOG:
    _VOICE_ALIASES.setdefault(_voice_id.lower(), _voice_id)
    _VOICE_ALIASES.setdefault(
        _voice_id.split("-")[-1].replace("Neural", "").lower(), _voice_id)
    _VOICE_ALIASES.setdefault(_arabic_name, _voice_id)
# Rough natural pitch of each base voice, used only to turn a measured
# sample pitch into a small offset. Offsets are clamped hard: this is a
# tone nudge, not a caricature.
_BASE_PITCH_HZ = {EGYPTIAN_VOICES[0]: 200.0, EGYPTIAN_VOICES[1]: 120.0}
CLONING_NOTE = (
    "صوت المالك تقريب لنبرته (درجة الصوت وسرعة الكلام) على صوت مصري "
    "جاهز، مش استنساخ كامل؛ الاستنساخ الحقيقي تقيل على سيرفر Railway "
    "المجاني. العينة مش بتتنشر ومش بتتزل من الـAPI، والمالك بس هو اللي "
    "يقدر يسجلها أو يبدلها أو يوقفها أو يحذفها، والحذف فعلي من السيرفر. "
    "أي مستخدم يقدر يختار صوت جاهز وإعدادات سرعة ونبرة وطاقة لنفسه بس، "
    "من غير ما يغير صوت X AI العام."
)
STT_REASON = (
    "تفريغ الصوت على السيرفر محتاج مفتاح Groq المجاني (Whisper) في خانة "
    "المفاتيح في الإعدادات؛ من غيره مفيش STT سيرفر مجاني موثوق. لحد ما "
    "يتحط، المايك اللايف بيشتغل بتعرّف أندرويد نفسه على التليفون. "
    "الصوت اللي بيطلع مني (TTS) شغال من السيرفر بالمصري من غير مفتاح "
    "ومن غير جوجل."
)


class VoiceUnavailable(RuntimeError):
    pass


# ------------------------------------------------------------------ providers
def _base_url() -> str:
    if config.VOICE_BASE_URL:
        return config.VOICE_BASE_URL.rstrip("/")
    if config.VOICE_PROVIDER == "openai":
        return "https://api.openai.com/v1"
    return ""


def _configured_provider() -> bool:
    return bool(_base_url() and config.VOICE_API_KEY)


def _groq_key() -> str:
    """Groq STT only when Groq is explicitly activated (same rule as chat).

    A saved key alone does not send voice notes to a third party.
    """
    try:
        from . import keys, providers

        if not providers.external_enabled("groq"):
            return ""
        return keys.get_key("groq")
    except Exception:
        return ""


def _edge_enabled() -> bool:
    # Keyless third-party TTS: OFF unless EDGE_TTS_ENABLED=1 (or the
    # global external opt-in) is set on the server. No boot prewarm,
    # no synthesis, nothing leaves the machine before that.
    if not (config.EDGE_TTS_ENABLED
            or config.external_service_enabled("edge_tts")):
        return False
    try:
        import edge_tts  # noqa: F401
    except Exception:
        return False
    return True


def resolve_voice(voice: str = "") -> str | None:
    """Canonical catalog voice for an id/name/alias, or None if unknown."""
    return _VOICE_ALIASES.get((voice or "").strip().lower())


def voice_options() -> dict:
    """The full picker contract: voices, presets, ranges, current choice."""
    return {
        "voices": [
            {"id": voice_id, "name": name, "gender": gender,
             "gender_ar": "ست" if gender == "female" else "رجل",
             "country": country, "dialect": dialect,
             "locale": "-".join(voice_id.split("-")[:2]),
             "provider": "edge-tts", "previewable": True,
             "egyptian": voice_id in EGYPTIAN_VOICES}
            for voice_id, name, gender, country, dialect in _VOICE_CATALOG
        ],
        "presets": [
            {"id": preset_id, **preset}
            for preset_id, preset in VOICE_PRESETS.items()
        ],
        "ranges": {
            "rate_percent": {"min": RATE_RANGE[0], "max": RATE_RANGE[1]},
            "pitch_hz": {"min": PITCH_RANGE[0], "max": PITCH_RANGE[1]},
            "energy": {"min": ENERGY_RANGE[0], "max": ENERGY_RANGE[1]},
        },
        "default_voice": DEFAULT_VOICE,
        "default_settings": dict(DEFAULT_SETTINGS),
        "owner_tone": dict(OWNER_TONE),
        "egyptian_voices": list(EGYPTIAN_VOICES),
        "preview_text": PREVIEW_TEXT,
        "preview_url": "/api/voice/preview",
        "speak_url": "/api/voice/speak",
        "settings_url": "/api/voice/settings",
        "google_used": False,
        "common_phrases": list(COMMON_PHRASES),
        "cache": tts_cache_stats(),
        "sentence_splitting": {
            "first_chunk_max_chars": 80, "chunk_max_chars": 180,
            "note": ("الرد الطويل بيتقسم جمل: أول جملة قصيرة توصل "
                     "بسرعة والباقي بيتحضر وراها.")},
        "settings": voice_settings(),
        "owner_voice": owner_voice_profile() or {
            "exists": False, "enabled": False, "scope": "global",
            "owner_only": True, "can_manage": can_manage_owner_voice(),
            "cloning": "approximation_only", "note": CLONING_NOTE},
        "note": ("اختار صوت واسمع معاينته قبل ما تحفظه؛ اختيارك بيتحفظ "
                 "على حسابك وبيغير الصوت عندك إنت بس. صوت المالك العام "
                 "المالك بس اللي يقدر يسجله أو يبدله."),
    }


def _clamp(value, bounds) -> float:
    return max(bounds[0], min(bounds[1], float(value)))


def normalize_voice_settings(voice=None, preset=None, rate_percent=None,
                             pitch_hz=None, energy=None, base=None) -> dict:
    """Validate/merge a settings choice over ``base`` (or the default)."""
    settings = dict(DEFAULT_SETTINGS)
    if base:
        settings.update({k: base[k] for k in DEFAULT_SETTINGS if k in base})
    if preset is not None:
        preset_id = str(preset).strip().lower()
        if preset_id == "custom":
            settings["preset"] = "custom"
        elif preset_id in VOICE_PRESETS:
            chosen = VOICE_PRESETS[preset_id]
            settings.update(preset=preset_id,
                            rate_percent=chosen["rate_percent"],
                            pitch_hz=chosen["pitch_hz"],
                            energy=chosen["energy"])
        else:
            raise ValueError(
                "البريست ده مش معروف. المتاح: "
                + ", ".join(VOICE_PRESETS) + " أو custom.")
    if voice is not None and str(voice).strip():
        resolved = resolve_voice(str(voice))
        if resolved is None:
            raise ValueError(
                "الصوت ده مش معروف. شوف الخيارات من /api/voice/options "
                "واختار صوت مصري أو عربي من الكتالوج.")
        settings["voice"] = resolved
    custom = False
    if rate_percent is not None:
        settings["rate_percent"] = _clamp(rate_percent, RATE_RANGE)
        custom = True
    if pitch_hz is not None:
        settings["pitch_hz"] = _clamp(pitch_hz, PITCH_RANGE)
        custom = True
    if energy is not None:
        settings["energy"] = int(round(_clamp(energy, ENERGY_RANGE)))
        custom = True
    if custom and preset is None:
        settings["preset"] = "custom"
    settings["rate_percent"] = int(round(float(settings["rate_percent"])))
    settings["pitch_hz"] = int(round(float(settings["pitch_hz"])))
    settings["energy"] = int(round(float(settings["energy"])))
    return settings


def _settings_user_key() -> str | None:
    """Whose saved choice this is; None = nobody (public, signed out)."""
    uid = _current_user_id()
    if uid is not None:
        return str(int(uid))
    if config.AUTH_MODE == "public":
        return None
    return "local"  # local single-owner mode


def _ensure_voice_preferences(c) -> None:
    c.execute(
        "CREATE TABLE IF NOT EXISTS voice_preferences("
        "user_key TEXT PRIMARY KEY, voice TEXT NOT NULL, preset TEXT,"
        "rate_percent REAL, pitch_hz REAL, energy INTEGER,"
        "updated_at TEXT DEFAULT CURRENT_TIMESTAMP)")


def saved_voice_settings() -> dict | None:
    """The caller's saved choice, or None if they never saved one."""
    user_key = _settings_user_key()
    if user_key is None:
        return None
    try:
        from .db import connect

        with connect() as c:
            _ensure_voice_preferences(c)
            row = c.execute(
                "SELECT voice, preset, rate_percent, pitch_hz, energy "
                "FROM voice_preferences WHERE user_key=?",
                (user_key,)).fetchone()
    except Exception:
        return None
    if row is None:
        return None
    try:
        return normalize_voice_settings(
            voice=row["voice"], preset=row["preset"] or "custom",
            rate_percent=row["rate_percent"], pitch_hz=row["pitch_hz"],
            energy=row["energy"])
    except (ValueError, TypeError):
        return None


def voice_settings() -> dict:
    """Effective settings for the caller, naming where they came from."""
    saved = saved_voice_settings()
    if saved:
        return {**saved, "saved": True, "source": "saved"}
    return {**DEFAULT_SETTINGS, "saved": False, "source": "default"}


def save_voice_settings(voice=None, preset=None, rate_percent=None,
                        pitch_hz=None, energy=None) -> dict:
    """Save the caller's own choice. Never touches the global voice."""
    user_key = _settings_user_key()
    if user_key is None:
        raise PermissionError("سجل دخول الأول عشان تحفظ اختيار الصوت.")
    settings = normalize_voice_settings(
        voice=voice, preset=preset, rate_percent=rate_percent,
        pitch_hz=pitch_hz, energy=energy,
        base=saved_voice_settings() or DEFAULT_SETTINGS)
    from .db import connect

    with connect() as c:
        _ensure_voice_preferences(c)
        c.execute(
            "INSERT INTO voice_preferences(user_key, voice, preset,"
            "rate_percent, pitch_hz, energy, updated_at) "
            "VALUES(?,?,?,?,?,?,CURRENT_TIMESTAMP) "
            "ON CONFLICT(user_key) DO UPDATE SET voice=excluded.voice,"
            "preset=excluded.preset, rate_percent=excluded.rate_percent,"
            "pitch_hz=excluded.pitch_hz, energy=excluded.energy,"
            "updated_at=CURRENT_TIMESTAMP",
            (user_key, settings["voice"], settings["preset"],
             settings["rate_percent"], settings["pitch_hz"],
             settings["energy"]))
    return {**settings, "saved": True, "source": "saved"}


def reset_voice_settings() -> bool:
    """Drop the caller's saved choice (back to default/owner voice)."""
    user_key = _settings_user_key()
    if user_key is None:
        raise PermissionError("سجل دخول الأول عشان تغير اختيار الصوت.")
    from .db import connect

    with connect() as c:
        _ensure_voice_preferences(c)
        cur = c.execute(
            "DELETE FROM voice_preferences WHERE user_key=?", (user_key,))
        return cur.rowcount > 0


def can_manage_owner_voice() -> bool:
    """True only for the verified owner (or local single-owner mode)."""
    try:
        from . import identity

        if identity.current_is_owner():
            return True
    except Exception:
        pass
    return _current_user_id() is None and config.AUTH_MODE != "public"


def status() -> dict:
    configured = _configured_provider()
    groq = bool(_groq_key())
    edge = _edge_enabled()
    stt_available = configured or groq
    tts_available = edge or configured
    profile = owner_voice_profile()
    settings = voice_settings()
    return {
        # Back-compatible summary fields.
        "configured": bool(tts_available or stt_available),
        "provider": ("edge-tts" if edge else
                     config.VOICE_PROVIDER or ("groq" if groq else None)),
        "stt_model": (config.STT_MODEL if configured else
                      "whisper-large-v3-turbo" if groq else None),
        "tts_model": "edge-tts" if edge else (config.TTS_MODEL if configured else None),
        "fallback": "android_speech_recognizer",
        "reason": "" if stt_available else STT_REASON,
        # The honest split: TTS needs no key; STT does.
        "google_used": False,
        "tts": {
            "available": tts_available,
            "provider": "edge-tts" if edge else (config.VOICE_PROVIDER or None),
            "requires_key": False if edge else True,
            "needs_internet": True,
            "language": "ar-EG",
            "voices": list(ARABIC_VOICES),
            "egyptian_voices": list(EGYPTIAN_VOICES),
            "voice_count": len(ARABIC_VOICES),
            "default_voice": DEFAULT_VOICE,
            "default_settings": dict(DEFAULT_SETTINGS),
            "owner_tone": dict(OWNER_TONE),
            "options_url": "/api/voice/options",
            "preview_url": "/api/voice/preview",
            "common_phrases": list(COMMON_PHRASES),
            "cache": tts_cache_stats(),
            "settings": settings,
            "fallback_provider": (config.VOICE_PROVIDER or "configured")
            if configured else None,
            "note": ("أصوات مصرية وعربية من السيرفر بـedge-tts (سلمى/شاكر "
                     "المصريين أولًا وبعدهم أصوات عربية رجل وست)، مجاني "
                     "ومن غير مفتاح ومن غير جوجل؛ محتاج نت من السيرفر. "
                     "سرعة ونبرة وطاقة قابلة للظبط، ومعاينة قبل الاختيار، "
                     "واختيارك بيتحفظ على حسابك. لو صوت فشل، بيجرب "
                     "المصري البديل وبعده أي مزود مهيأ."
                     if edge else
                     "edge-tts مش مفعّل على السيرفر ده: هو خدمة خارجية "
                     "من غير مفتاح ومقفولة افتراضيًا، وتفعيلها بـ"
                     "EDGE_TTS_ENABLED=1 في إعدادات السيرفر."),
        },
        "stt": {
            "available": stt_available,
            "provider": (config.VOICE_PROVIDER or "configured") if configured
            else ("groq" if groq else None),
            "model": (config.STT_MODEL if configured else
                      "whisper-large-v3-turbo" if groq else None),
            "requires_key": True,
            "free_server_without_key": False,
            "reason": "" if stt_available else STT_REASON,
        },
        "settings": settings,
        "owner_voice": profile or {
            "exists": False, "enabled": False, "scope": "global",
            "owner_only": True, "can_manage": can_manage_owner_voice(),
            "cloning": "approximation_only", "note": CLONING_NOTE},
        # Back-compatible alias: this is the owner's global voice now,
        # not a per-user sample.
        "personal_voice": {
            "exists": bool(profile),
            "enabled": bool(profile and profile.get("enabled")),
            "scope": "global", "owner_only": True,
            "can_manage": can_manage_owner_voice(),
            "cloning": "approximation_only",
            "note": CLONING_NOTE,
        },
    }


# ------------------------------------------------------------------------ STT
def transcribe(audio: bytes, filename: str = "voice.webm",
               content_type: str = "audio/webm", language: str = "ar") -> dict:
    if not audio:
        raise ValueError("الملف الصوتي فاضي")
    if len(audio) > MAX_AUDIO_BYTES:
        raise ValueError("الملف الصوتي أكبر من الحد المسموح (15MB)")
    # A saved Groq key (free tier) transcribes voice notes with Whisper.
    if not _configured_provider() and _groq_key():
        with httpx.Client(timeout=45, trust_env=False) as client:
            response = client.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {_groq_key()}"},
                files={"file": (filename or "voice.m4a", audio,
                                content_type or "audio/mp4")},
                data={"model": "whisper-large-v3-turbo",
                      "language": language or "ar"},
            )
        if response.status_code != 200:
            raise VoiceUnavailable(
                f"Groq رفض تفريغ الريكورد ({response.status_code}). "
                "استخدم المايك اللايف بتعرّف أندرويد.")
        text = str(response.json().get("text") or "").strip()
        return {"text": text, "model": "whisper-large-v3-turbo",
                "provider": "groq"}
    if not _configured_provider():
        raise VoiceUnavailable(STT_REASON)
    with httpx.Client(timeout=60, trust_env=False) as client:
        response = client.post(
            f"{_base_url()}/audio/transcriptions",
            headers={"Authorization": f"Bearer {config.VOICE_API_KEY}"},
            files={"file": (filename or "voice.webm", audio,
                            content_type or "audio/webm")},
            data={"model": config.STT_MODEL, "language": language or "ar"},
        )
    if response.status_code != 200:
        raise VoiceUnavailable(f"مزود الصوت رفض التحويل ({response.status_code})")
    text = str(response.json().get("text") or "").strip()
    return {"text": text, "model": config.STT_MODEL,
            "provider": config.VOICE_PROVIDER or "configured"}


# ------------------------------------------------------------------------ TTS
def _clean_for_speech(text: str) -> str:
    """Written reply -> text an Egyptian voice can say naturally.

    Markdown, links, emoji and code never reach the synthesizer; the
    product name is spelled the way it is pronounced, and ellipsis /
    repeated punctuation become a single spoken pause.
    """
    clean = (text or "").strip()
    try:
        from .providers import clean_reply

        clean = clean_reply(clean)
    except Exception:  # noqa: BLE001 - speech cleanup must not fail TTS
        pass
    clean = re.sub(r"```.*?```", " ", clean, flags=re.S)
    clean = re.sub(r"`([^`]*)`", r"\1", clean)
    clean = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", clean)
    clean = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", clean)
    clean = re.sub(r"https?://\S+", " ", clean)
    clean = re.sub(r"\bwww\.\S+", " ", clean)
    clean = clean.replace("%", " في المية ").replace("٪", " في المية ")
    clean = clean.replace("&", " و ").replace("@", " ").replace("/", " ")
    clean = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", clean)
    clean = re.sub(r"(?m)^\s*[-*+•]\s+", "", clean)
    clean = re.sub(r"(?m)^\s*\d+[.)]\s+", "", clean)
    clean = clean.replace("X AI", "إكس إيه آي").replace("x ai", "إكس إيه آي")
    for a,b in (("AI","إيه آي"),("APK","إيه بي كيه"),("ZIP","زيب"),("MP4","إم بي فور"),("PDF","بي دي إف"),("يعني ايه","يعني إيه"),("علشان","عشان"),("لأجل","عشان"),("سوف ","ه"),("لن ","مش ه")):
        clean=clean.replace(a,b)
    clean=re.sub(r"(\d+)\s*جنيه",r"\1 جنيه",clean)
    clean=clean.replace(" + "," زائد ").replace(" = "," يساوي ").replace(" × "," في ").replace(" ÷ "," على ")
    clean = clean.replace("YOUSSEF AI", "إكس إيه آي")
    # Emoji / pictographs / dingbats: spoken as nothing, not as names.
    clean = re.sub(
        "[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]", " ", clean)
    clean = re.sub(r"[*_#>`~|\\]", " ", clean)
    clean = clean.replace("…", "، ").replace("...", "، ")
    clean = re.sub(r"([.!؟?،؛:])\1+", r"\1", clean)
    clean = re.sub(r"\s+([.!؟?،؛:])", r"\1", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean


_SENTENCE_END = re.compile(r"(?<=[.!؟?…])\s+|(?<=[،؛:])\s+|\n+")


def split_sentences(text: str, max_chars: int = 180,
                    first_max_chars: int = 80) -> list[str]:
    """Split a reply into speakable chunks, first one deliberately short.

    Live playback starts on the first chunk while the rest is still
    being synthesized, so a short first chunk is what makes the voice
    feel instant. Arabic clause punctuation (، ؛) counts as a break,
    tiny fragments merge into their neighbour, and an over-long
    sentence is cut at the last space before the limit.
    """
    clean = _clean_for_speech(text)
    if not clean:
        return []
    max_chars = max(40, int(max_chars))
    first_max_chars = max(30, min(int(first_max_chars), max_chars))
    pieces = [p.strip() for p in _SENTENCE_END.split(clean) if p.strip()]
    # Re-attach a soft terminator so each chunk keeps its prosody.
    chunks: list[str] = []
    for piece in pieces:
        limit = first_max_chars if not chunks else max_chars
        merge_limit = first_max_chars if len(chunks) == 1 else max_chars
        if chunks and len(chunks[-1]) < 28 and \
                len(chunks[-1]) + 1 + len(piece) <= merge_limit:
            chunks[-1] = f"{chunks[-1]} {piece}"
            continue
        while len(piece) > limit:
            cut = piece.rfind(" ", 0, limit)
            if cut < limit // 3:
                cut = limit
            chunks.append(piece[:cut].strip())
            piece = piece[cut:].strip()
            limit = max_chars
        if piece:
            chunks.append(piece)
    return [c for c in chunks if c]


def _load_edge_tts():
    import edge_tts

    # Respect an operator CA bundle (SSL_CERT_FILE, e.g. behind a TLS
    # proxy): edge-tts pins certifi and would otherwise fail the
    # handshake even though the operator configured trust correctly.
    # Verification stays on; only the trust store changes.
    cafile = os.getenv("SSL_CERT_FILE", "").strip()
    if cafile and os.path.isfile(cafile):
        try:
            from edge_tts import communicate as _communicate
            from edge_tts import network as _network
            from edge_tts import voices as _voices

            if getattr(_network, "_xai_cafile", None) != cafile:
                ctx = ssl.create_default_context(cafile=cafile)
                _network.SSL_CTX = ctx
                _communicate.SSL_CTX = ctx
                _voices.SSL_CTX = ctx
                _network._xai_cafile = cafile
        except Exception:
            pass
    return edge_tts


async def _edge_synthesize_async(text: str, voice: str, rate: str,
                                 pitch: str, volume: str = "+0%") -> bytes:
    edge_tts = _load_edge_tts()
    proxy = (os.getenv("https_proxy") or os.getenv("HTTPS_PROXY")
             or os.getenv("all_proxy") or os.getenv("ALL_PROXY") or None)
    communicate = edge_tts.Communicate(
        text, voice, rate=rate, pitch=pitch, volume=volume, proxy=proxy,
        connect_timeout=6, receive_timeout=15,
        max_retries=1, retry_delay=0.5,
    )
    audio = bytearray()

    async def _collect() -> None:
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio":
                audio.extend(chunk.get("data") or b"")

    await asyncio.wait_for(_collect(), timeout=20)
    if not audio:
        raise VoiceUnavailable("edge-tts رجع صوت فاضي")
    return bytes(audio)


_TTS_CACHE: OrderedDict[tuple, bytes] = OrderedDict()
_TTS_CACHE_ORDER: list[tuple] = []  # mirror of cache order (back-compat)
_TTS_CACHE_LOCK = threading.Lock()
_TTS_CACHE_MAX = 96
_TTS_CACHE_MAX_BYTES = 8 * 1024 * 1024
_TTS_CACHE_BYTES = 0
_TTS_STATS = {"hits": 0, "misses": 0, "evictions": 0, "prewarmed": 0}
_TTS_INFLIGHT: dict[tuple, threading.Event] = {}
_VOICE_DOWN_UNTIL: dict[str, float] = {}


def tts_cache_stats() -> dict:
    with _TTS_CACHE_LOCK:
        return {"entries": len(_TTS_CACHE), "bytes": _TTS_CACHE_BYTES,
                "max_entries": _TTS_CACHE_MAX,
                "max_bytes": _TTS_CACHE_MAX_BYTES, **_TTS_STATS}


def clear_tts_cache() -> None:
    global _TTS_CACHE_BYTES
    with _TTS_CACHE_LOCK:
        _TTS_CACHE.clear()
        _TTS_CACHE_ORDER.clear()
        _TTS_CACHE_BYTES = 0


def _cache_put_locked(key: tuple, audio: bytes) -> None:
    global _TTS_CACHE_BYTES
    if len(audio) > _TTS_CACHE_MAX_BYTES:
        return  # one huge reply must not flush every common phrase
    # Recompute from the dict so an external clear() can never leave
    # the byte counter lying (the cache is capped at 96 entries).
    _TTS_CACHE_BYTES = sum(len(v) for v in _TTS_CACHE.values())
    old = _TTS_CACHE.pop(key, None)
    if old is not None:
        _TTS_CACHE_BYTES -= len(old)
    _TTS_CACHE[key] = audio
    _TTS_CACHE_BYTES += len(audio)
    while len(_TTS_CACHE) > _TTS_CACHE_MAX or \
            _TTS_CACHE_BYTES > _TTS_CACHE_MAX_BYTES:
        _evicted_key, evicted = _TTS_CACHE.popitem(last=False)
        _TTS_CACHE_BYTES -= len(evicted)
        _TTS_STATS["evictions"] += 1
    _TTS_CACHE_ORDER[:] = list(_TTS_CACHE.keys())


def _edge_synthesize(text: str, voice: str, rate: str, pitch: str,
                     volume: str = "+0%") -> bytes:
    """Cached synthesis: LRU, byte-capped, single-flight per phrase.

    Two live replies asking for the same sentence at once share one
    synthesis instead of racing the free service twice.
    """
    key = (text, voice, rate, pitch, volume)
    while True:
        with _TTS_CACHE_LOCK:
            cached = _TTS_CACHE.get(key)
            if cached:
                _TTS_CACHE.move_to_end(key)
                _TTS_CACHE_ORDER[:] = list(_TTS_CACHE.keys())
                _TTS_STATS["hits"] += 1
                return cached
            event = _TTS_INFLIGHT.get(key)
            if event is None:
                event = threading.Event()
                _TTS_INFLIGHT[key] = event
                _TTS_STATS["misses"] += 1
                break  # we are the leader
        event.wait(timeout=45)  # follower: leader fills the cache
    try:
        audio = _edge_synthesize_uncached(text, voice, rate, pitch, volume)
    except BaseException:
        with _TTS_CACHE_LOCK:
            _TTS_INFLIGHT.pop(key, None)
        event.set()
        raise
    with _TTS_CACHE_LOCK:
        _cache_put_locked(key, audio)
        _TTS_INFLIGHT.pop(key, None)
    event.set()
    return audio


def _edge_synthesize_uncached(text: str, voice: str, rate: str, pitch: str,
                              volume: str = "+0%") -> bytes:
    """Sync wrapper; safe from a threadpool endpoint or an event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(
            _edge_synthesize_async(text, voice, rate, pitch, volume))
    result: dict = {}

    def _run() -> None:
        try:
            result["audio"] = asyncio.run(
                _edge_synthesize_async(text, voice, rate, pitch, volume))
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            result["error"] = exc

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    thread.join(timeout=40)
    if thread.is_alive():
        raise VoiceUnavailable("edge-tts أخد وقت طويل")
    if "error" in result:
        raise result["error"]
    return result["audio"]


def _configured_speak(text: str, voice: str) -> bytes:
    audio = b""
    with httpx.Client(timeout=60, trust_env=False,
                      follow_redirects=False) as client:
        with client.stream(
                "POST", f"{_base_url()}/audio/speech",
                headers={"Authorization": f"Bearer {config.VOICE_API_KEY}"},
                json={"model": config.TTS_MODEL,
                      "voice": voice or config.TTS_VOICE,
                      "input": text, "response_format": "mp3"}) as response:
            status = response.status_code
            for chunk in response.iter_bytes():
                audio += chunk
                if len(audio) > 20 * 1024 * 1024:
                    raise VoiceUnavailable("مزود الصوت رجع ملف أكبر من الحد")
    if status != 200 or not audio:
        raise VoiceUnavailable(f"مزود الصوت رفض التوليد ({status})")
    return audio


def _format_rate(percent: float) -> str:
    value = max(RATE_RANGE[0], min(RATE_RANGE[1], int(round(percent))))
    return f"{value:+d}%"


def _format_pitch(hz: float) -> str:
    value = max(PITCH_RANGE[0], min(PITCH_RANGE[1], int(round(hz))))
    return f"{value:+d}Hz"


def _format_volume(energy: float) -> str:
    """Energy 0..100 -> edge-tts volume offset (50 = unchanged)."""
    value = int(round(_clamp(energy, ENERGY_RANGE))) - 50
    return f"{value:+d}%"


def _synthesize_candidate(clean: str, candidate: str, rate: str,
                          pitch: str, volume: str) -> tuple[bytes, int]:
    """One voice, whole text. Long replies synthesize sentence chunks
    in parallel (each chunk cached on its own) and join the MP3
    frames, so a long answer is not one slow serial synthesis."""
    if len(clean) <= 300:
        return _edge_synthesize(clean, candidate, rate, pitch, volume), 1
    chunks = split_sentences(clean)
    if len(chunks) <= 1:
        return _edge_synthesize(clean, candidate, rate, pitch, volume), 1
    with ThreadPoolExecutor(max_workers=min(3, len(chunks))) as pool:
        parts = list(pool.map(
            lambda chunk: _edge_synthesize(
                chunk, candidate, rate, pitch, volume), chunks))
    return b"".join(parts), len(chunks)


def speak_with_info(text: str, voice: str = "",
                    use_personal_voice: bool = True,
                    rate_percent=None, pitch_hz=None, energy=None,
                    preset=None, use_saved_settings: bool = True,
                    use_owner_voice: bool | None = None) -> dict:
    """Arabic MP3 + who actually produced it. No VOICE_API_KEY needed.

    Precedence: an explicit voice/settings in this call, then the
    caller's saved choice, then the owner's global voice (when the
    owner has recorded one and enabled it), then Egyptian Salma.
    A saved/explicit choice changes only this caller's playback; it
    never replaces the global owner voice.
    """
    clean = _clean_for_speech(text)
    if not clean:
        raise ValueError("اكتب نص الأول")
    if len((text or "").strip()) > MAX_SPEAK_CHARS:
        raise ValueError(f"النص أطول من الحد المسموح ({MAX_SPEAK_CHARS} حرف)")

    owner_flag = use_personal_voice if use_owner_voice is None \
        else use_owner_voice
    explicit = bool((voice or "").strip()) or preset is not None or \
        rate_percent is not None or pitch_hz is not None or energy is not None
    saved = saved_voice_settings() if use_saved_settings else None
    requested = resolve_voice(voice) if (voice or "").strip() else None
    if (voice or "").strip() and requested is None \
            and not _configured_provider():
        raise ValueError(
            "الصوت ده مش معروف. شوف الخيارات من /api/voice/options "
            "واختار صوت مصري أو عربي من الكتالوج.")
    neutral = {"voice": requested or EGYPTIAN_VOICES[0],
               "preset": "natural", "rate_percent": 0,
               "pitch_hz": 0, "energy": 50}
    settings = normalize_voice_settings(
        voice=requested, preset=preset, rate_percent=rate_percent,
        pitch_hz=pitch_hz, energy=energy,
        base=saved or (neutral if explicit else DEFAULT_SETTINGS))
    owner = None
    if owner_flag and not explicit and not saved:
        profile = _read_owner_profile()
        if profile and profile.get("enabled"):
            owner = profile
    if explicit:
        source = "explicit"
    elif saved:
        source = "saved"
    elif owner:
        source = "owner"
    else:
        source = "owner_tone_default"
    base_voice = settings["voice"]
    owner_rate = owner_pitch = 0.0
    energy = settings["energy"]
    if owner:
        # DEFAULT_SETTINGS already carries the baked-in owner tone; an
        # uploaded owner profile replaces it instead of stacking on it.
        base_voice = owner["tts"]["base_voice"]
        owner_rate = float(owner["tts"]["rate_percent"])
        owner_pitch = float(owner["tts"]["pitch_hz"])
        energy = int(owner["tts"].get("energy", energy))
        settings = {**settings, "voice": base_voice, "preset": "custom",
                    "rate_percent": int(round(owner_rate)),
                    "pitch_hz": int(round(owner_pitch)), "energy": energy}
        owner_rate = owner_pitch = 0.0
    rate = _format_rate(settings["rate_percent"] + owner_rate)
    volume = _format_volume(energy)

    errors: list[str] = []
    # An unknown explicit voice name belongs to the configured provider;
    # everything else goes through the free Arabic edge-tts path first,
    # falling back to the Egyptian pair.
    if _edge_enabled() and (requested is not None
                             or not (voice or "").strip()):
        order = [base_voice] + [v for v in EGYPTIAN_VOICES
                                if v != base_voice]
        # Circuit breaker: a voice the service just closed on (live:
        # Shakir) is skipped for 10 minutes when the other Egyptian
        # voice can answer immediately, instead of every live reply
        # paying the failure delay. Explicit previews still try it.
        if not explicit:
            healthy = [v for v in order
                       if _VOICE_DOWN_UNTIL.get(v, 0) <= time.monotonic()]
            if healthy:
                order = healthy
        for candidate in order:
            # The owner's pitch offset is relative to its base voice; on
            # a fallback voice keep the caller's own pitch only.
            cand_pitch = _format_pitch(
                settings["pitch_hz"]
                + (owner_pitch if owner and candidate == base_voice else 0))
            try:
                audio, chunk_count = _synthesize_candidate(
                    clean, candidate, rate, cand_pitch, volume)
                _VOICE_DOWN_UNTIL.pop(candidate, None)
                owner_applied = bool(owner and candidate == base_voice)
                return {
                    "audio": audio, "media_type": "audio/mpeg",
                    "chunks": chunk_count, "google_used": False,
                    "provider": "edge-tts", "voice": candidate,
                    "rate": rate, "pitch": cand_pitch, "volume": volume,
                    "energy": energy,
                    "preset": settings["preset"], "source": source,
                    "settings": settings,
                    "owner_applied": bool(owner_applied or (source == "owner_tone_default" and candidate == base_voice)),
                    "personal_applied": bool(owner_applied or (source == "owner_tone_default" and candidate == base_voice)),
                    "cloning": "approximation_only" if owner or source == "owner_tone_default" else None,
                }
            except Exception as exc:  # noqa: BLE001 - fallback chain
                _VOICE_DOWN_UNTIL[candidate] = time.monotonic() + 600
                errors.append(f"{candidate}: {type(exc).__name__}")
    if _configured_provider():
        provider_voice = voice if requested is None else ""
        audio = _configured_speak(clean, provider_voice)
        return {
            "audio": audio, "media_type": "audio/mpeg",
            "provider": config.VOICE_PROVIDER or "configured",
            "voice": provider_voice or config.TTS_VOICE,
            "rate": rate, "pitch": _format_pitch(settings["pitch_hz"]),
            "volume": volume, "energy": energy,
            "preset": settings["preset"], "source": source,
            "settings": settings,
            # The configured provider has no pitch/rate/volume knobs here.
            "owner_applied": False, "personal_applied": False,
            "cloning": "approximation_only" if owner else None,
        }
    raise VoiceUnavailable(
        "الصوت العربي من السيرفر (edge-tts) معرفش يشتغل دلوقتي"
        + (f" ({'; '.join(errors)})" if errors else "")
        + " ومفيش مزود صوت مهيأ كبديل. اتأكد إن السيرفر واصل للنت "
          "وحاول تاني؛ مفيش جوجل في المسار ده.")


def speak(text: str, voice: str = "",
          use_personal_voice: bool = True, **settings) -> tuple[bytes, str]:
    info = speak_with_info(text, voice, use_personal_voice, **settings)
    return info["audio"], info["media_type"]


def preview_voice(voice: str = "", rate_percent=None, pitch_hz=None,
                  energy=None, preset=None, text: str = "") -> dict:
    """Synthesize a candidate exactly as chosen, saving nothing.

    Preview never applies the caller's saved choice or the owner voice:
    what you hear is precisely the voice/settings being considered.
    """
    sample = (text or "").strip() or PREVIEW_TEXT
    if len(sample) > 300:
        raise ValueError("نص المعاينة أطول من الحد المسموح (300 حرف)")
    return speak_with_info(
        sample, voice=voice, rate_percent=rate_percent,
        pitch_hz=pitch_hz, energy=energy, preset=preset,
        use_saved_settings=False, use_owner_voice=False)


def prewarm_common_phrases(phrases=None) -> dict:
    """Fill the cache with the live phrases, default owner tone.

    Best-effort by design: a phrase that fails (offline server, rate
    limit) is counted, never raised — prewarm must not break startup
    or a request. Already-cached phrases cost nothing.
    """
    wanted = [str(p).strip() for p in (phrases or COMMON_PHRASES)
              if str(p).strip()][:16]
    warmed = failed = 0
    for phrase in wanted:
        try:
            speak_with_info(phrase, use_saved_settings=False)
            warmed += 1
        except Exception:  # noqa: BLE001 - prewarm is best-effort
            failed += 1
    with _TTS_CACHE_LOCK:
        _TTS_STATS["prewarmed"] += warmed
    return {"warmed": warmed, "failed": failed,
            "phrases": wanted, "cache": tts_cache_stats()}


_PREWARM_STARTED = False
_PREWARM_LOCK = threading.Lock()


def prewarm_common_phrases_async() -> bool:
    """Start one background prewarm; returns False if already started
    or edge-tts is unavailable. Safe to call on every boot/request."""
    global _PREWARM_STARTED
    with _PREWARM_LOCK:
        if _PREWARM_STARTED or not _edge_enabled():
            return False
        _PREWARM_STARTED = True
    threading.Thread(target=prewarm_common_phrases, daemon=True,
                     name="xai-voice-prewarm").start()
    return True


# ---------------------------------------------------------- owner voice
_SAMPLE_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus",
                ".webm", ".flac"}
# The owner's sample lives at the unscoped workspace root, outside every
# account's users/<id> tree: no regular user's workspace tools can read
# it, and no API endpoint serves it. Only its measured tone is applied.
_OWNER_VOICE_DIR = "xai_voice"
_PROFILE_DIR = _OWNER_VOICE_DIR  # back-compatible name


def _current_user_id() -> int | None:
    try:
        from .users import current_user_id
        return current_user_id()
    except Exception:
        return None


def _owner_voice_dir() -> Path:
    root = Path(config.WORKSPACE_DIR)
    if not root.is_absolute():
        root = Path(__file__).resolve().parent.parent / root
    folder = root / _OWNER_VOICE_DIR
    if folder.is_symlink() or root.is_symlink():
        raise VoiceUnavailable("مسار صوت المالك مش آمن")
    return folder


def _profile_dir() -> Path:  # back-compatible alias
    return _owner_voice_dir()


def _read_owner_profile() -> dict | None:
    """The global owner profile, or None. Internal: carries file names."""
    try:
        folder = _owner_voice_dir()
    except Exception:
        return None
    path = folder / "profile.json"
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("scope") != "global":
        return None
    sample = folder / str(data.get("sample_file") or "")
    if sample.is_symlink() or not sample.is_file():
        return None
    tts = data.get("tts") or {}
    if tts.get("base_voice") not in EGYPTIAN_VOICES:
        return None
    return data


def _read_profile_file() -> dict | None:  # back-compatible alias
    return _read_owner_profile()


def owner_voice_profile() -> dict | None:
    """Public view of the global owner voice (never paths or the sample).

    Everyone may see that it exists and whether it is on; only the
    owner sees the measured analysis, and only the owner can change it.
    """
    data = _read_owner_profile()
    if not data:
        return None
    manage = can_manage_owner_voice()
    profile = {
        "exists": True,
        "enabled": bool(data.get("enabled")),
        "scope": "global",
        "owner_only": True,
        "can_manage": manage,
        "cloning": "approximation_only",
        "note": CLONING_NOTE,
        "private": True,
    }
    if manage:
        sample = data.get("sample") or {}
        profile.update({
            "consent_at": data.get("consent_at"),
            "sample": {key: sample.get(key)
                       for key in ("bytes", "format", "duration_s")},
            "analysis": data.get("analysis") or {},
            "tts": data.get("tts") or {},
        })
    return profile


def personal_profile() -> dict | None:
    """Back-compatible alias: the owner's global voice profile."""
    return owner_voice_profile()


def _require_owner_voice_manager() -> None:
    if not can_manage_owner_voice():
        raise PermissionError(
            "صوت X AI العام للمالك بس: المستخدم العادي ما يقدرش يسجل "
            "أو يبدل أو يوقف أو يحذف الصوت العام. تقدر تختار صوت جاهز "
            "وإعداداتك من خيارات الصوت لنفسك بس.")


def _decode_pcm16(audio: bytes) -> tuple[list[int], int]:
    """Mono 16 kHz samples via ffmpeg (in the Railway image), else WAV."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        try:
            proc = subprocess.run(
                [ffmpeg, "-v", "error", "-i", "pipe:0",
                 "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"],
                input=audio, capture_output=True, timeout=30, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            proc = None
        if proc is not None and proc.returncode == 0 and proc.stdout:
            raw = proc.stdout[: 16000 * 2 * int(MAX_SAMPLE_SECONDS + 5)]
            count = len(raw) // 2
            return list(struct.unpack(f"<{count}h", raw[: count * 2])), 16000
    # Stdlib WAV fallback (PCM 8/16/24/32-bit, any channel count).
    try:
        with wave.open(io.BytesIO(audio), "rb") as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            rate = handle.getframerate()
            frames = handle.readframes(handle.getnframes())
    except Exception:
        raise ValueError(
            "معرفناش نقرا العينة الصوتية دي. سجلها wav أو m4a وحاول تاني."
        ) from None
    samples: list[int] = []
    if width == 2:
        values = struct.unpack(f"<{len(frames) // 2}h", frames)
    elif width == 1:
        values = tuple((b - 128) * 256 for b in frames)
    elif width == 4:
        values = tuple(v >> 16 for v in
                       struct.unpack(f"<{len(frames) // 4}i", frames))
    elif width == 3:
        values = tuple(
            int.from_bytes(frames[i:i + 3], "little", signed=True) >> 8
            for i in range(0, len(frames) - 2, 3))
    else:
        raise ValueError("صيغة العينة الصوتية مش مدعومة")
    for i in range(0, len(values) - channels + 1, channels):
        samples.append(int(sum(values[i:i + channels]) / channels))
    return samples, rate


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def analyze_sample(audio: bytes) -> dict:
    """Light pitch/rate measurement. Approximation in, approximation out."""
    samples, rate = _decode_pcm16(audio)
    duration = len(samples) / rate if rate else 0
    if duration < MIN_SAMPLE_SECONDS:
        raise ValueError(
            f"العينة قصيرة أوي ({duration:.1f} ثانية)؛ سجل على الأقل "
            f"{int(MIN_SAMPLE_SECONDS)} ثواني كلام واضح.")
    if duration > MAX_SAMPLE_SECONDS:
        raise ValueError(
            f"العينة طويلة أوي ({duration:.0f} ثانية)؛ الحد "
            f"{int(MAX_SAMPLE_SECONDS)} ثانية.")
    # Downsample to ~4 kHz by pair-averaging: pitch lags stay small and
    # the autocorrelation stays cheap on a free-tier CPU.
    work, work_rate = samples, rate
    while work_rate > 5000:
        work = [(work[i] + work[i + 1]) // 2
                for i in range(0, len(work) - 1, 2)]
        work_rate //= 2
    peak = max((abs(s) for s in work), default=0)
    if peak < 300:
        raise ValueError("العينة هادية أوي أو فاضية؛ قرب من المايك وسجل تاني.")
    frame = max(64, int(work_rate * 0.032))
    hop = frame
    min_lag = max(2, int(work_rate / 400))   # 400 Hz ceiling
    max_lag = min(frame - 1, int(work_rate / 60))  # 60 Hz floor
    pitches: list[float] = []
    energies: list[float] = []
    limit = min(len(work), int(work_rate * 20))  # first 20s is plenty
    for start in range(0, max(0, limit - frame), hop):
        window = work[start:start + frame]
        rms = math.sqrt(sum(s * s for s in window) / len(window))
        energies.append(rms)
        if rms < peak * 0.08:
            continue
        best_lag, best_corr = None, 0.0
        energy = sum(s * s for s in window) or 1
        for lag in range(min_lag, max_lag + 1):
            corr = sum(window[i] * window[i + lag]
                       for i in range(frame - lag)) / energy
            if corr > best_corr:
                best_corr, best_lag = corr, lag
        if best_lag and best_corr > 0.35:
            pitches.append(work_rate / best_lag)
    if len(pitches) < 5:
        raise ValueError(
            "معرفناش نلقط نبرة واضحة من العينة؛ سجل كلام عادي بصوتك "
            "الطبيعي في مكان هادي.")
    f0 = _median(pitches)
    # Speaking rate proxy: syllable-like energy peaks per voiced second.
    threshold = max(energies) * 0.25 if energies else 0
    voiced = [e for e in energies if e >= threshold]
    voiced_ratio = len(voiced) / len(energies) if energies else 0
    peaks, last_peak = 0, -10
    smoothed = [
        sum(energies[max(0, i - 1):i + 2]) / len(energies[max(0, i - 1):i + 2])
        for i in range(len(energies))
    ]
    for i in range(1, len(smoothed) - 1):
        if (smoothed[i] >= threshold and smoothed[i] >= smoothed[i - 1]
                and smoothed[i] > smoothed[i + 1] and i - last_peak >= 4):
            peaks += 1
            last_peak = i
    voiced_seconds = max(0.5, duration * max(voiced_ratio, 0.2))
    syllables_per_sec = peaks / voiced_seconds if peaks else 4.2
    syllables_per_sec = max(2.0, min(7.0, syllables_per_sec))
    rms_all = math.sqrt(sum(s * s for s in work) / len(work)) if work else 0
    return {
        "duration_s": round(duration, 2),
        "f0_hz": round(f0, 1),
        "syllables_per_sec": round(syllables_per_sec, 2),
        "voiced_ratio": round(voiced_ratio, 3),
        "rms_dbfs": round(20 * math.log10(rms_all / 32768), 1)
        if rms_all else None,
        "quality": "pitch_rate_estimate",
    }


def _tts_from_analysis(analysis: dict) -> dict:
    f0 = float(analysis["f0_hz"])
    base = EGYPTIAN_VOICES[1] if f0 < 165 else EGYPTIAN_VOICES[0]
    pitch_hz = max(-30.0, min(30.0, f0 - _BASE_PITCH_HZ[base]))
    # ~4.2 syllables/sec is a neutral Egyptian pace for these voices.
    rate_percent = max(-20.0, min(25.0,
                                   (float(analysis["syllables_per_sec"]) / 4.2 - 1) * 100))
    rms_dbfs = analysis.get("rms_dbfs")
    energy = 50 if rms_dbfs is None else max(
        25, min(90, round(50 + (float(rms_dbfs) + 23) * 3)))
    return {
        "base_voice": base,
        "pitch_hz": round(pitch_hz, 1),
        "rate_percent": round(rate_percent, 1),
        "energy": energy,
    }


def save_owner_sample(audio: bytes, filename: str = "sample.wav",
                      consent: bool = False) -> dict:
    """Store the OWNER's sample as the global X AI voice. Owner only.

    A regular user calling this gets PermissionError (API: 403) and
    nothing is analysed or written.
    """
    _require_owner_voice_manager()
    if not consent:
        raise ValueError(
            "لازم موافقة صريحة الأول: العينة دي صوتك إنت كمالك وموافق إن "
            "X AI يستخدم تقريب نبرتها كصوته العام لكل المستخدمين، "
            "والعينة نفسها مش هتتنشر.")
    if not audio:
        raise ValueError("الملف الصوتي فاضي")
    if len(audio) > MAX_SAMPLE_BYTES:
        raise ValueError("العينة أكبر من الحد المسموح (10MB)")
    ext = Path(filename or "sample.wav").suffix.lower()
    if ext not in _SAMPLE_EXTS:
        raise ValueError("صيغة العينة مش مدعومة؛ سجل wav أو m4a أو mp3 أو webm.")
    analysis = analyze_sample(audio)  # validate + measure before writing
    folder = _owner_voice_dir()
    folder.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(folder, 0o700)
    except OSError:
        pass
    sample_name = f"sample{ext}"
    # Replace any previous sample (possibly another extension) for real.
    for old in folder.glob("sample.*"):
        if not old.is_symlink():
            old.unlink(missing_ok=True)
    tmp = folder / f".sample{ext}.tmp"
    tmp.write_bytes(audio)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(folder / sample_name)
    data = {
        "version": 2,
        "scope": "global",
        "owner_user_id": _current_user_id(),
        "consent_at": int(time.time()),
        "enabled": True,
        "sample_file": sample_name,
        "sample": {
            "bytes": len(audio),
            "format": ext.lstrip("."),
            "duration_s": analysis["duration_s"],
        },
        "analysis": analysis,
        "tts": _tts_from_analysis(analysis),
        "cloning": "approximation_only",
    }
    profile_tmp = folder / ".profile.json.tmp"
    profile_tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(profile_tmp, 0o600)
    except OSError:
        pass
    profile_tmp.replace(folder / "profile.json")
    return owner_voice_profile() or {}


def save_personal_sample(audio: bytes, filename: str = "sample.wav",
                         consent: bool = False) -> dict:
    """Back-compatible alias: saving a sample is owner-only now."""
    return save_owner_sample(audio, filename, consent=consent)


def set_owner_voice_enabled(enabled: bool) -> dict | None:
    """Enable/disable the global owner voice. Owner only (else 403)."""
    _require_owner_voice_manager()
    data = _read_owner_profile()
    if not data:
        return None
    data["enabled"] = bool(enabled)
    folder = _owner_voice_dir()
    tmp = folder / ".profile.json.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(folder / "profile.json")
    return owner_voice_profile()


def set_personal_voice_enabled(enabled: bool) -> dict | None:
    """Back-compatible alias: toggling the global voice is owner-only."""
    return set_owner_voice_enabled(enabled)


def delete_owner_voice() -> bool:
    """Real deletion of the global sample + profile. Owner only (403)."""
    _require_owner_voice_manager()
    try:
        folder = _owner_voice_dir()
    except Exception:
        return False
    if not folder.is_dir():
        return False
    deleted = False
    for path in list(folder.iterdir()):
        if path.is_file() or path.is_symlink():
            path.unlink(missing_ok=True)
            deleted = True
    try:
        folder.rmdir()
    except OSError:
        pass
    return deleted


def delete_personal_voice() -> bool:
    """Back-compatible alias: deleting the global voice is owner-only."""
    return delete_owner_voice()
