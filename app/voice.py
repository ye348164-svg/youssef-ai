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

Personal voice: a user may upload a short sample of their own voice,
only with explicit consent, only into their own isolated workspace.
We measure two light things from it — median pitch and speaking rate —
and apply them as pitch/rate offsets on the Egyptian edge-tts voice.
That is a tone approximation, not voice cloning: real cloning models
are too heavy for the free Railway server, and this module never claims
otherwise. The sample is never published, never downloadable through
the API, never used for another account, and delete removes the files.
"""

from __future__ import annotations

import asyncio
import hashlib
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
from pathlib import Path

import httpx

from . import config

MAX_AUDIO_BYTES = 15 * 1024 * 1024
MAX_SPEAK_CHARS = 2000
MAX_SAMPLE_BYTES = 10 * 1024 * 1024
MIN_SAMPLE_SECONDS = 2.0
MAX_SAMPLE_SECONDS = 60.0

EGYPTIAN_VOICES = ("ar-EG-SalmaNeural", "ar-EG-ShakirNeural")
DEFAULT_VOICE = EGYPTIAN_VOICES[0]
_VOICE_ALIASES = {
    "": DEFAULT_VOICE,
    "salma": EGYPTIAN_VOICES[0], "female": EGYPTIAN_VOICES[0],
    "woman": EGYPTIAN_VOICES[0], "ست": EGYPTIAN_VOICES[0],
    "بنت": EGYPTIAN_VOICES[0], "سلمى": EGYPTIAN_VOICES[0],
    "shakir": EGYPTIAN_VOICES[1], "male": EGYPTIAN_VOICES[1],
    "man": EGYPTIAN_VOICES[1], "راجل": EGYPTIAN_VOICES[1],
    "ولد": EGYPTIAN_VOICES[1], "شاكر": EGYPTIAN_VOICES[1],
    EGYPTIAN_VOICES[0].lower(): EGYPTIAN_VOICES[0],
    EGYPTIAN_VOICES[1].lower(): EGYPTIAN_VOICES[1],
}
# Rough natural pitch of each base voice, used only to turn a measured
# sample pitch into a small offset. Offsets are clamped hard: this is a
# tone nudge, not a caricature.
_BASE_PITCH_HZ = {EGYPTIAN_VOICES[0]: 200.0, EGYPTIAN_VOICES[1]: 120.0}
CLONING_NOTE = (
    "ده تقريب لنبرة صوتك (درجة الصوت وسرعة الكلام) على صوت مصري جاهز، "
    "مش استنساخ كامل لصوتك؛ الاستنساخ الحقيقي تقيل على سيرفر Railway "
    "المجاني. العينة خاصة بحسابك بس، مش بتتنشر ومش بتتستخدم لحد غيرك، "
    "وتقدر تحذفها في أي وقت والحذف فعلي من السيرفر."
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
    try:
        from . import keys
        return keys.get_key("groq")
    except Exception:
        return ""


def _edge_enabled() -> bool:
    if os.getenv("EDGE_TTS_ENABLED", "1").strip() in {"0", "false", "no"}:
        return False
    try:
        import edge_tts  # noqa: F401
    except Exception:
        return False
    return True


def resolve_voice(voice: str = "") -> str | None:
    """Canonical Egyptian voice for a name/alias, or None if unknown."""
    return _VOICE_ALIASES.get((voice or "").strip().lower())


def status() -> dict:
    configured = _configured_provider()
    groq = bool(_groq_key())
    edge = _edge_enabled()
    stt_available = configured or groq
    tts_available = edge or configured
    profile = personal_profile()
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
            "voices": list(EGYPTIAN_VOICES),
            "default_voice": DEFAULT_VOICE,
            "fallback_provider": (config.VOICE_PROVIDER or "configured")
            if configured else None,
            "note": ("صوت مصري من السيرفر بـedge-tts (Salma/Shakir)، مجاني "
                     "ومن غير مفتاح ومن غير جوجل؛ محتاج نت من السيرفر. "
                     "لو فشل، بيجرب الصوت المصري التاني وبعده أي مزود مهيأ."
                     if edge else
                     "edge-tts مش متاح على السيرفر ده دلوقتي."),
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
        "personal_voice": {
            "exists": bool(profile),
            "enabled": bool(profile and profile.get("enabled")),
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
    clean = (text or "").strip()
    clean = re.sub(r"```.*?```", " ", clean, flags=re.S)
    clean = re.sub(r"https?://\S+", "لينك", clean)
    clean = re.sub(r"[*_#>`~|]", " ", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean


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
                                 pitch: str) -> bytes:
    edge_tts = _load_edge_tts()
    proxy = (os.getenv("https_proxy") or os.getenv("HTTPS_PROXY")
             or os.getenv("all_proxy") or os.getenv("ALL_PROXY") or None)
    communicate = edge_tts.Communicate(
        text, voice, rate=rate, pitch=pitch, proxy=proxy,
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


def _edge_synthesize(text: str, voice: str, rate: str, pitch: str) -> bytes:
    """Sync wrapper; safe from a threadpool endpoint or an event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_edge_synthesize_async(text, voice, rate, pitch))
    result: dict = {}

    def _run() -> None:
        try:
            result["audio"] = asyncio.run(
                _edge_synthesize_async(text, voice, rate, pitch))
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
    with httpx.Client(timeout=60, trust_env=False) as client:
        response = client.post(
            f"{_base_url()}/audio/speech",
            headers={"Authorization": f"Bearer {config.VOICE_API_KEY}"},
            json={"model": config.TTS_MODEL,
                  "voice": voice or config.TTS_VOICE,
                  "input": text, "response_format": "mp3"},
        )
    if response.status_code != 200 or not response.content:
        raise VoiceUnavailable(
            f"مزود الصوت رفض التوليد ({response.status_code})")
    return response.content


def _format_rate(percent: float) -> str:
    value = max(-40, min(40, int(round(percent))))
    return f"{value:+d}%"


def _format_pitch(hz: float) -> str:
    value = max(-40, min(40, int(round(hz))))
    return f"{value:+d}Hz"


def speak_with_info(text: str, voice: str = "",
                    use_personal_voice: bool = True) -> dict:
    """Egyptian MP3 + who actually produced it. No VOICE_API_KEY needed."""
    clean = _clean_for_speech(text)
    if not clean:
        raise ValueError("اكتب نص الأول")
    if len((text or "").strip()) > MAX_SPEAK_CHARS:
        raise ValueError(f"النص أطول من الحد المسموح ({MAX_SPEAK_CHARS} حرف)")

    profile = personal_profile() if use_personal_voice else None
    personal = bool(profile and profile.get("enabled"))
    requested = resolve_voice(voice) if (voice or "").strip() else None
    if (voice or "").strip() and requested is None and not _configured_provider():
        raise ValueError(
            "الصوت ده مش معروف. المتاح: Salma أو Shakir (مصري ar-EG).")
    base_voice = requested or (
        profile["tts"]["base_voice"] if personal else DEFAULT_VOICE)
    rate = _format_rate(profile["tts"]["rate_percent"] if personal else 0)
    pitch = _format_pitch(profile["tts"]["pitch_hz"] if personal else 0)

    errors: list[str] = []
    # An unknown explicit voice name belongs to the configured provider;
    # everything else (no voice, Egyptian name/alias, personal profile)
    # goes through the free Egyptian edge-tts path first.
    if _edge_enabled() and (requested is not None or not (voice or "").strip()):
        # Requested Egyptian voice first, then the other Egyptian voice:
        # one voice can be closed/rate-limited while the other answers.
        order = [base_voice] + [v for v in EGYPTIAN_VOICES if v != base_voice]
        for candidate in order:
            # A personal pitch offset is relative to its base voice; on
            # the fallback voice keep rate only, pitch would be wrong.
            cand_pitch = pitch if candidate == base_voice else "+0Hz"
            try:
                audio = _edge_synthesize(clean, candidate, rate, cand_pitch)
                return {
                    "audio": audio, "media_type": "audio/mpeg",
                    "provider": "edge-tts", "voice": candidate,
                    "rate": rate, "pitch": cand_pitch,
                    "personal_applied": bool(personal and candidate == base_voice),
                    "cloning": "approximation_only" if personal else None,
                }
            except Exception as exc:  # noqa: BLE001 - fallback chain
                errors.append(f"{candidate}: {type(exc).__name__}")
    if _configured_provider():
        provider_voice = voice if requested is None else ""
        audio = _configured_speak(clean, provider_voice)
        return {
            "audio": audio, "media_type": "audio/mpeg",
            "provider": config.VOICE_PROVIDER or "configured",
            "voice": provider_voice or config.TTS_VOICE,
            "rate": rate, "pitch": pitch,
            # The configured provider has no pitch/rate knobs here.
            "personal_applied": False,
            "cloning": "approximation_only" if personal else None,
        }
    raise VoiceUnavailable(
        "الصوت المصري من السيرفر (edge-tts) معرفش يشتغل دلوقتي"
        + (f" ({'; '.join(errors)})" if errors else "")
        + " ومفيش مزود صوت مهيأ كبديل. اتأكد إن السيرفر واصل للنت "
          "وحاول تاني؛ مفيش جوجل في المسار ده.")


def speak(text: str, voice: str = "",
          use_personal_voice: bool = True) -> tuple[bytes, str]:
    info = speak_with_info(text, voice, use_personal_voice)
    return info["audio"], info["media_type"]


# ------------------------------------------------------------- personal voice
_SAMPLE_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus",
                ".webm", ".flac"}
_PROFILE_DIR = "voice_profile"


def _current_user_id() -> int | None:
    try:
        from .users import current_user_id
        return current_user_id()
    except Exception:
        return None


def _profile_dir() -> Path:
    """The caller's own workspace folder — isolation is by construction.

    workspace_root() already scopes to users/<id> in public mode, so one
    account's sample physically lives outside every other account's tree.
    """
    from .tools.sandbox import workspace_root

    root = workspace_root()
    folder = root / _PROFILE_DIR
    if folder.is_symlink():
        raise VoiceUnavailable("مسار ملف الصوت الشخصي مش آمن")
    return folder


def _read_profile_file() -> dict | None:
    try:
        folder = _profile_dir()
    except Exception:
        return None
    path = folder / "profile.json"
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    # Never apply another account's profile, even if files were moved.
    if data.get("owner_user_id") != _current_user_id():
        return None
    sample = folder / str(data.get("sample_file") or "")
    if sample.is_symlink() or not sample.is_file():
        return None
    return data


def personal_profile() -> dict | None:
    """Public view of the caller's profile (no filesystem paths)."""
    data = _read_profile_file()
    if not data:
        return None
    return {
        "exists": True,
        "enabled": bool(data.get("enabled")),
        "consent_at": data.get("consent_at"),
        "sample": data.get("sample") or {},
        "analysis": data.get("analysis") or {},
        "tts": data.get("tts") or {},
        "cloning": "approximation_only",
        "note": CLONING_NOTE,
        "private": True,
    }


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
    return {
        "base_voice": base,
        "pitch_hz": round(pitch_hz, 1),
        "rate_percent": round(rate_percent, 1),
    }


def save_personal_sample(audio: bytes, filename: str = "sample.wav",
                         consent: bool = False) -> dict:
    """Store the caller's own sample + tone profile. Consent is explicit."""
    if not consent:
        raise ValueError(
            "لازم موافقة صريحة الأول: العينة دي صوتك إنت وموافق إن X AI "
            "يستخدمها لتقريب نبرتك في حسابك بس.")
    if not audio:
        raise ValueError("الملف الصوتي فاضي")
    if len(audio) > MAX_SAMPLE_BYTES:
        raise ValueError("العينة أكبر من الحد المسموح (10MB)")
    ext = Path(filename or "sample.wav").suffix.lower()
    if ext not in _SAMPLE_EXTS:
        raise ValueError("صيغة العينة مش مدعومة؛ سجل wav أو m4a أو mp3 أو webm.")
    analysis = analyze_sample(audio)  # validate + measure before writing
    folder = _profile_dir()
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
        "version": 1,
        "owner_user_id": _current_user_id(),
        "consent_at": int(time.time()),
        "enabled": True,
        "sample_file": sample_name,
        "sample": {
            "bytes": len(audio),
            "format": ext.lstrip("."),
            "duration_s": analysis["duration_s"],
            "sha256": hashlib.sha256(audio).hexdigest(),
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
    return personal_profile() or {}


def set_personal_voice_enabled(enabled: bool) -> dict | None:
    data = _read_profile_file()
    if not data:
        return None
    data["enabled"] = bool(enabled)
    folder = _profile_dir()
    tmp = folder / ".profile.json.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(folder / "profile.json")
    return personal_profile()


def delete_personal_voice() -> bool:
    """Real deletion: sample + profile files are removed from disk."""
    try:
        folder = _profile_dir()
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
