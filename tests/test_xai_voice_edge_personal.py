"""Egyptian/Arabic server TTS without Google/key + owner-only voice.

edge-tts is mocked here (the live synthesis is verified separately and
recorded in the delivery report); these tests pin the wiring: Salma/
Shakir ar-EG first, the other Egyptian voice next, a configured
provider last, honest status, and that a regular account can no longer
record/replace/delete the global voice (owner-only; full owner flow
and voice options live in tests/test_xai_v3_agent.py).
"""

import io
import math
import struct
import uuid
import wave
from pathlib import Path

import pytest

from app import config, voice


def _no_voice_key(monkeypatch):
    monkeypatch.setattr(config, "VOICE_PROVIDER", "")
    monkeypatch.setattr(config, "VOICE_BASE_URL", "")
    monkeypatch.setattr(config, "VOICE_API_KEY", "")
    monkeypatch.setattr(voice, "_groq_key", lambda: "")


def _fake_edge(monkeypatch, fail_voices=()):
    calls = []

    def fake(text, voice_name, rate, pitch, volume="+0%"):
        calls.append({"text": text, "voice": voice_name,
                      "rate": rate, "pitch": pitch, "volume": volume})
        if voice_name in fail_voices:
            raise RuntimeError("service closed the connection")
        return b"\xff\xf3fake-mp3-" + voice_name.encode()

    monkeypatch.setattr(voice, "_edge_synthesize", fake)
    monkeypatch.setattr(voice, "_edge_enabled", lambda: True)
    return calls


def _guest(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    guest = client.post("/api/users/guest", json={
        "name": "voice-" + uuid.uuid4().hex[:8], "age": 20})
    assert guest.status_code == 200, guest.text
    body = guest.json()
    return body, {"Authorization": f"Bearer {body['token']}"}


def _wav(freq=140.0, seconds=3.0, pulses_per_sec=4.0, rate=16000):
    """A voiced-like tone: pitch + syllable-rate amplitude pulses."""
    frames = []
    for i in range(int(rate * seconds)):
        t = i / rate
        envelope = 0.25 + 0.75 * abs(math.sin(math.pi * pulses_per_sec * t))
        value = int(12000 * envelope * math.sin(2 * math.pi * freq * t))
        frames.append(struct.pack("<h", value))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"".join(frames))
    return buffer.getvalue()


# ------------------------------------------------------------------ edge TTS
def test_speak_egyptian_without_any_voice_key(client, monkeypatch):
    _no_voice_key(monkeypatch)
    calls = _fake_edge(monkeypatch)
    response = client.post("/api/voice/speak",
                           json={"text": "أهلًا بيك، إزيك النهارده؟"})
    assert response.status_code == 200, response.text
    assert response.headers["x-voice-provider"] == "edge-tts"
    assert response.headers["x-voice-name"] == "ar-EG-ShakirNeural"
    assert calls[0]["voice"] == "ar-EG-ShakirNeural"
    # Shakir by alias, and by full name.
    for name in ("shakir", "راجل", "ar-EG-ShakirNeural"):
        response = client.post("/api/voice/speak",
                               json={"text": "سلام", "voice": name})
        assert response.headers["x-voice-name"] == "ar-EG-ShakirNeural"
    with pytest.raises(ValueError):
        voice.speak("سلام", "alloy")  # unknown + no configured provider


def test_edge_failure_falls_to_other_egyptian_then_configured(client, monkeypatch):
    _no_voice_key(monkeypatch)
    calls = _fake_edge(monkeypatch, fail_voices={"ar-EG-ShakirNeural"})
    info = voice.speak_with_info("سلام", "shakir")
    assert info["provider"] == "edge-tts"
    assert info["voice"] == "ar-EG-SalmaNeural"  # other Egyptian voice
    assert [c["voice"] for c in calls] == [
        "ar-EG-ShakirNeural", "ar-EG-SalmaNeural"]
    # Both Egyptian voices down + configured provider -> provider answers.
    _fake_edge(monkeypatch, fail_voices=set(voice.EGYPTIAN_VOICES))
    monkeypatch.setattr(config, "VOICE_PROVIDER", "test")
    monkeypatch.setattr(config, "VOICE_BASE_URL", "http://voice.test/v1")
    monkeypatch.setattr(config, "VOICE_API_KEY", "test-key")
    monkeypatch.setattr(voice, "_configured_speak",
                        lambda text, v: b"provider-mp3")
    info = voice.speak_with_info("سلام")
    assert info["provider"] == "test" and info["audio"] == b"provider-mp3"
    # Both down + nothing configured -> honest refusal, no Google, no fake.
    _no_voice_key(monkeypatch)
    with pytest.raises(voice.VoiceUnavailable) as exc:
        voice.speak("سلام")
    assert "edge-tts" in str(exc.value) and "جوجل" in str(exc.value)


def test_voice_status_honest_tts_free_stt_needs_key(client, monkeypatch):
    _no_voice_key(monkeypatch)
    monkeypatch.setattr(voice, "_edge_enabled", lambda: True)
    status = client.get("/api/voice/status").json()
    assert status["google_used"] is False
    assert status["tts"]["available"] is True
    assert status["tts"]["provider"] == "edge-tts"
    assert status["tts"]["requires_key"] is False
    assert status["tts"]["egyptian_voices"] == [
        "ar-EG-SalmaNeural", "ar-EG-ShakirNeural"]
    assert status["tts"]["voices"][:2] == [
        "ar-EG-SalmaNeural", "ar-EG-ShakirNeural"]
    assert len(status["tts"]["voices"]) >= 20  # Arabic catalog
    assert status["stt"]["available"] is False
    assert status["stt"]["free_server_without_key"] is False
    assert "Groq" in status["stt"]["reason"]
    assert "مفيش STT سيرفر مجاني موثوق" in status["stt"]["reason"]
    assert status["personal_voice"]["cloning"] == "approximation_only"
    assert status["owner_voice"]["owner_only"] is True
    # STT refuses honestly instead of fabricating a transcript.
    response = client.post(
        "/api/voice/transcribe",
        files={"file": ("voice.webm", b"fake-audio", "audio/webm")})
    assert response.status_code == 503
    assert "Groq" in response.text


def test_edge_communicate_wiring_rate_pitch_no_google(monkeypatch):
    seen = {}

    class FakeCommunicate:
        def __init__(self, text, voice_name, **kwargs):
            seen.update(text=text, voice=voice_name, **kwargs)

        async def stream(self):
            yield {"type": "audio", "data": b"\xff\xf3mp3"}
            yield {"type": "SentenceBoundary", "offset": 0, "duration": 1}

    class FakeModule:
        Communicate = FakeCommunicate

    monkeypatch.setattr(voice, "_load_edge_tts", lambda: FakeModule)
    audio = voice._edge_synthesize("أهلًا", "ar-EG-ShakirNeural", "+10%", "-5Hz")
    assert audio == b"\xff\xf3mp3"
    assert seen["voice"] == "ar-EG-ShakirNeural"
    assert seen["rate"] == "+10%" and seen["pitch"] == "-5Hz"
    source = Path(voice.__file__).read_text(encoding="utf-8").lower()
    for banned in ("gtts", "googleapis", "translate.google",
                   "texttospeech", "speech.googleapis"):
        assert banned not in source


# ------------------------------------------------------------- personal voice
def test_sample_analysis_pitch_and_rate():
    low = voice.analyze_sample(_wav(freq=140))
    assert 110 <= low["f0_hz"] <= 175, low
    assert low["duration_s"] == pytest.approx(3.0, abs=0.1)
    assert voice._tts_from_analysis(low)["base_voice"] == "ar-EG-ShakirNeural"
    high = voice.analyze_sample(_wav(freq=220))
    assert 185 <= high["f0_hz"] <= 260, high
    assert voice._tts_from_analysis(high)["base_voice"] == "ar-EG-SalmaNeural"
    with pytest.raises(ValueError):
        voice.analyze_sample(_wav(seconds=0.5))  # too short
    with pytest.raises(ValueError):
        voice.analyze_sample(b"not audio at all" * 100)


def test_regular_user_cannot_record_or_change_global_voice(client, monkeypatch):
    """The recorded voice is the owner's, global, and owner-only.

    A regular/guest account gets 403 for sample upload, enable/disable
    and delete, and nothing is saved. (Owner upload -> global default,
    options/preview/settings: tests/test_xai_v3_agent.py.)
    """
    _no_voice_key(monkeypatch)
    calls = _fake_edge(monkeypatch)
    _user, headers = _guest(client, monkeypatch)
    sample = _wav(freq=140)
    assert client.post(
        "/api/voice/sample", headers=headers,
        files={"file": ("me.wav", sample, "audio/wav")},
        data={"consent": "true"}).status_code == 403
    assert client.post("/api/voice/profile/use", headers=headers,
                       json={"enabled": False}).status_code == 403
    assert client.delete("/api/voice/profile",
                         headers=headers).status_code == 403
    profile = client.get("/api/voice/profile", headers=headers).json()
    assert profile["exists"] is False and profile["can_manage"] is False
    # Owner-tone Egyptian default still speaks for the regular user.
    spoken = client.post("/api/voice/speak", headers=headers,
                         json={"text": "سلام"})
    assert spoken.headers["x-voice-name"] == "ar-EG-ShakirNeural"
    assert calls[-1]["pitch"] == "+28Hz" and calls[-1]["rate"] == "+24%"
