"""Voice in and out through a configurable provider — or an honest "no".

Speech-to-text and text-to-speech need a model. On the phone the native
app uses Android's own recognizer/TTS; on a server there is no microphone
or speaker, so voice goes through an OpenAI-compatible HTTP provider the
operator configures with environment variables (VOICE_PROVIDER,
VOICE_BASE_URL, VOICE_API_KEY, STT_MODEL, TTS_MODEL, TTS_VOICE). The key
lives only in the server environment, never in the client or the repo.

When no provider is configured, status says so plainly and the endpoints
refuse with the reason. Nothing here fabricates a transcript or audio.
"""

import httpx

from . import config

MAX_AUDIO_BYTES = 15 * 1024 * 1024
MAX_SPEAK_CHARS = 2000


class VoiceUnavailable(RuntimeError):
    pass


def _base_url() -> str:
    if config.VOICE_BASE_URL:
        return config.VOICE_BASE_URL.rstrip("/")
    if config.VOICE_PROVIDER == "openai":
        return "https://api.openai.com/v1"
    return ""


def status() -> dict:
    configured = bool(_base_url() and config.VOICE_API_KEY)
    return {
        "configured": configured,
        "provider": config.VOICE_PROVIDER or None,
        "stt_model": config.STT_MODEL if configured else None,
        "tts_model": config.TTS_MODEL if configured else None,
        "reason": "" if configured else (
            "الصوت مش مفعّل على السيرفر ده: محتاج مزود صوت (VOICE_PROVIDER وVOICE_API_KEY) "
            "في إعدادات السيرفر. على تطبيق التليفون الصوت بيشتغل بصوت أندرويد نفسه."
        ),
    }


def _require() -> str:
    base = _base_url()
    if not base or not config.VOICE_API_KEY:
        raise VoiceUnavailable(status()["reason"])
    return base


def transcribe(audio: bytes, filename: str = "voice.webm",
               content_type: str = "audio/webm", language: str = "ar") -> dict:
    base = _require()
    if not audio:
        raise ValueError("الملف الصوتي فاضي")
    if len(audio) > MAX_AUDIO_BYTES:
        raise ValueError("الملف الصوتي أكبر من الحد المسموح (15MB)")
    with httpx.Client(timeout=60, trust_env=False) as client:
        response = client.post(
            f"{base}/audio/transcriptions",
            headers={"Authorization": f"Bearer {config.VOICE_API_KEY}"},
            files={"file": (filename or "voice.webm", audio, content_type or "audio/webm")},
            data={"model": config.STT_MODEL, "language": language or "ar"},
        )
    if response.status_code != 200:
        raise VoiceUnavailable(f"مزود الصوت رفض التحويل ({response.status_code})")
    text = str(response.json().get("text") or "").strip()
    return {"text": text, "model": config.STT_MODEL}


def speak(text: str, voice: str = "") -> tuple[bytes, str]:
    base = _require()
    clean = (text or "").strip()
    if not clean:
        raise ValueError("اكتب نص الأول")
    if len(clean) > MAX_SPEAK_CHARS:
        raise ValueError(f"النص أطول من الحد المسموح ({MAX_SPEAK_CHARS} حرف)")
    with httpx.Client(timeout=60, trust_env=False) as client:
        response = client.post(
            f"{base}/audio/speech",
            headers={"Authorization": f"Bearer {config.VOICE_API_KEY}"},
            json={"model": config.TTS_MODEL, "voice": voice or config.TTS_VOICE,
                  "input": clean, "response_format": "mp3"},
        )
    if response.status_code != 200 or not response.content:
        raise VoiceUnavailable(f"مزود الصوت رفض التوليد ({response.status_code})")
    return response.content, "audio/mpeg"
