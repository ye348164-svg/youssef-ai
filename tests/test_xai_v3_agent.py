"""X AI v3 agent + voice.

Agent: a compound multi-part request becomes ordered steps (one per
part, in the order written) instead of the first elif/dev_handled rule
swallowing it, with approval tiers unchanged; verify.py checks the
practical tools (web_search/reminder/csv/poster/phone) against the
world they changed, not their own claim.

Voice: multiple Egyptian/Arabic male+female edge-tts voices with
speed/pitch/energy, preview before choosing, per-user saved choice;
the owner's recorded voice is global and owner-only to record,
replace, disable or delete (regular users get 403), sample unpublished.
"""

import io
import math
import struct
import uuid
import wave
from pathlib import Path

import pytest

from app import config, voice
from app.agent.planner import BasicPlanner, split_compound
from app.agent.verify import verify_result
from app.tools import practical

_REAL_EDGE_SYNTHESIZE = voice._edge_synthesize


def _tools(goal, **kwargs):
    return [s.tool for s in BasicPlanner().plan(goal, **kwargs)
            if s.action == "tool"]


# ------------------------------------------------------- compound planner
def test_compound_arabic_request_becomes_ordered_steps():
    steps = BasicPlanner().plan(
        "ابحث عن أخبار الذكاء وبعدين فكرني أشرب مية "
        "واعمل جدول: الاسم,القيمة واعمل بوستر: أهلا بيك وافتح يوتيوب")
    assert [s.tool for s in steps] == [
        "web_search", "reminder_create", "csv_create", "image_poster",
        "phone_command", None]
    assert [s.index for s in steps] == [1, 2, 3, 4, 5, 6]
    assert steps[0].args["query"] == "أخبار الذكاء"
    assert steps[1].args["title"] == "أشرب مية"
    assert steps[2].args["data"] == "الاسم,القيمة"
    assert steps[3].args["title"] == "أهلا بيك"
    assert steps[4].args == {"action": "open", "app": "YouTube"}
    # One final answer only, at the end.
    assert steps[-1].action == "answer"
    assert sum(s.action == "answer" for s in steps) == 1


def test_compound_phone_first_and_english_and_dev():
    assert _tools("افتح تيك توك وبعدين ابحث عن مصر") == [
        "phone_command", "web_search"]
    steps = BasicPlanner().plan(
        "search the web for Egypt and remind me to drink water "
        "and make a table: name,value and open youtube")
    assert [s.tool for s in steps if s.action == "tool"] == [
        "web_search", "reminder_create", "csv_create", "phone_command"]
    assert steps[0].args["query"] == "Egypt"
    assert steps[1].args["title"] == "drink water"
    # Development parts keep their own steps, in order.
    assert _tools("اعمل لعبة star: اجمع النجوم وبعدين شغل الاختبارات") == [
        "project_build", "workspace_zip", "code_test"]
    assert _tools("احسب 12*8 واعرض مهامي") == [
        "calculator", "reminder_list"]
    # «افتكر النتيجة» after a tool saves that tool's output.
    steps = BasicPlanner().plan("ابحث عن مصر وبعدين افتكر النتيجة")
    assert [s.tool for s in steps] == ["web_search", "memory_save", None]
    assert steps[1].args["content"] == "{{prev}}"


def test_single_request_is_not_split_and_quotes_are_content():
    # Spec/content conjunctions are not second requests.
    assert _tools("اعمل لعبة star-game: اجمع النجوم واهرب") == [
        "project_build", "workspace_zip"]
    steps = BasicPlanner().plan("اكتب في note.txt: مرحبا واهلا")
    assert [s.tool for s in steps] == ["workspace_write", None]
    assert steps[0].args["content"] == "مرحبا واهلا"
    # Quoted commands are file content, never executed as tools.
    steps = BasicPlanner().plan(
        'اكتب في note.txt: "ابحث عن كذا واعمل جدول"')
    assert [s.tool for s in steps] == ["workspace_write", None]
    assert steps[0].args["content"] == "ابحث عن كذا واعمل جدول"
    assert split_compound("افتح تيك توك") == ["افتح تيك توك"]


def test_compound_keeps_approvals_and_max_steps():
    from app.agent.policy import ALLOW, REQUIRE_APPROVAL, PolicyEngine
    from app.tools.registry import build_default_registry

    registry = build_default_registry()
    steps = BasicPlanner().plan(
        "ابحث عن مصر وفكرني أشرب مية واعمل جدول: أ,ب "
        "واعمل بوستر: أهلا وافتح تيك توك")
    decisions = {}
    for step in steps:
        if step.action == "tool":
            decision, _why = PolicyEngine(registry).decide(step.tool, step.args)
            decisions[step.tool] = decision
    # Splitting never bypasses the approval gate.
    assert decisions["web_search"] == ALLOW
    for tool in ("reminder_create", "csv_create", "image_poster",
                 "phone_command"):
        assert decisions[tool] == REQUIRE_APPROVAL, tool
    for step in steps:
        if step.tool in ("reminder_create", "csv_create", "image_poster"):
            assert "محتاج موافقة" in step.description
    capped = BasicPlanner().plan(
        "ابحث عن مصر وفكرني أشرب مية واعمل جدول: أ,ب وافتح تيك توك",
        max_steps=3)
    assert len(capped) == 3 and capped[-1].action == "answer"


# ------------------------------------------------------ specialized verify
def test_verify_web_search():
    args = {"query": "مصر", "limit": 5}
    ok, _ = verify_result("web_search", args, {
        "query": "مصر", "count": 1, "source": "DuckDuckGo",
        "results": [{"title": "مصر", "url": "https://example.com",
                     "snippet": "نتيجة"}]})
    assert ok
    for bad in (
            {"query": "مصر", "count": 2, "results": []},
            {"query": "غيرها", "count": 0, "results": []},
            {"query": "مصر", "count": 1, "results": [
                {"title": "x", "url": "javascript:alert(1)", "snippet": ""}]},
            {"query": "مصر", "count": 1, "results": [
                {"title": "x", "url": "https://u:p@example.com",
                 "snippet": ""}]},
            "not a dict"):
        ok, why = verify_result("web_search", args, bad)
        assert not ok and why


def test_verify_reminder_create_and_list():
    title = f"اشرب مية {uuid.uuid4().hex[:6]}"
    out = practical.reminder_create(title, due="بكره")
    ok, _ = verify_result(
        "reminder_create", {"title": title, "due": "بكره"}, out)
    assert ok
    # A fabricated id / another title is not proof.
    ok, _ = verify_result("reminder_create", {"title": title},
                          {**out, "id": out["id"] + 10 ** 9})
    assert not ok
    ok, _ = verify_result("reminder_create", {"title": "غيرها"}, out)
    assert not ok
    listed = practical.reminder_list()
    ok, _ = verify_result("reminder_list", {}, listed)
    assert ok
    ok, _ = verify_result("reminder_list", {},
                          {"count": 5, "reminders": []})
    assert not ok


def test_verify_csv_create_and_summary():
    suffix = uuid.uuid4().hex[:6]
    path = f"v3-{suffix}.csv"
    data = "الاسم,العمر\nيوسف,15\nسارة,20"
    out = practical.csv_create(path, data)
    ok, _ = verify_result("csv_create", {"path": path, "data": data}, out)
    assert ok
    ok, _ = verify_result(
        "csv_create", {"path": path, "data": "أ,ب\n1,2"}, out)
    assert not ok  # file does not match the asked-for data
    summary = practical.csv_summary(path)
    ok, _ = verify_result("csv_summary", {"path": path}, summary)
    assert ok
    ok, _ = verify_result(
        "csv_summary", {"path": path},
        {**summary, "numeric": {"العمر": {"count": 2, "sum": 999,
                                          "average": 1, "min": 15,
                                          "max": 20}}})
    assert not ok
    ok, _ = verify_result(
        "csv_create", {"path": f"missing-{suffix}.csv", "data": data},
        {"path": f"missing-{suffix}.csv", "rows": 3, "columns": 2,
         "bytes": 10})
    assert not ok


def test_verify_poster_and_text_extract():
    suffix = uuid.uuid4().hex[:6]
    path = f"v3-poster-{suffix}.svg"
    out = practical.image_poster(path, "أهلا بيك", "YE.")
    ok, _ = verify_result(
        "image_poster", {"path": path, "title": "أهلا بيك"}, out)
    assert ok
    ok, _ = verify_result(
        "image_poster", {"path": path, "title": "عنوان تاني"}, out)
    assert not ok
    ok, _ = verify_result(
        "image_poster", {"path": f"nope-{suffix}.svg", "title": "x"},
        {"path": f"nope-{suffix}.svg", "format": "svg", "width": 1,
         "height": 1, "bytes": 1})
    assert not ok
    csv_path = f"v3-extract-{suffix}.csv"
    practical.csv_create(csv_path, "أ,ب\n1,2")
    extracted = practical.text_extract(csv_path)
    ok, _ = verify_result("text_extract", {"path": csv_path}, extracted)
    assert ok


def test_verify_phone_command():
    from app import phone_control

    pairing = phone_control.create_pairing("local")
    phone_control.pair_device(pairing["code"], "تليفون اختبار v3")
    out = practical.phone_command("open", app="TikTok")
    ok, why = verify_result(
        "phone_command", {"action": "open", "app": "TikTok"}, out)
    assert ok, why
    ok, _ = verify_result(
        "phone_command", {"action": "open", "app": "WhatsApp"}, out)
    assert not ok
    ok, _ = verify_result(
        "phone_command", {"action": "open", "app": "TikTok"},
        {"command_id": "0" * 32, "status": "pending",
         "needs_confirmation": False, "expires_at": 0})
    assert not ok


# ------------------------------------------------------------------- voice
def _fake_edge(monkeypatch, fail_voices=()):
    calls = []

    def fake(text, voice_name, rate, pitch, volume="+0%"):
        calls.append({"text": text, "voice": voice_name, "rate": rate,
                      "pitch": pitch, "volume": volume})
        if voice_name in fail_voices:
            raise RuntimeError("service closed the connection")
        return b"\xff\xf3fake-mp3-" + voice_name.encode()

    monkeypatch.setattr(voice, "_edge_synthesize", fake)
    monkeypatch.setattr(voice, "_edge_enabled", lambda: True)
    monkeypatch.setattr(config, "VOICE_PROVIDER", "")
    monkeypatch.setattr(config, "VOICE_BASE_URL", "")
    monkeypatch.setattr(config, "VOICE_API_KEY", "")
    monkeypatch.setattr(voice, "_groq_key", lambda: "")
    return calls


def _register(client, monkeypatch, tag):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    email = f"{tag}-{uuid.uuid4().hex[:8]}@example.com"
    r = client.post("/api/users/register",
                    json={"username": email, "password": "password-123"})
    assert r.status_code == 200, r.text
    body = r.json()
    return email, body, {"Authorization": f"Bearer {body['token']}"}


def _wav(freq=140.0, seconds=3.0, rate=16000):
    frames = []
    for i in range(int(rate * seconds)):
        t = i / rate
        envelope = 0.25 + 0.75 * abs(math.sin(math.pi * 4.0 * t))
        value = int(12000 * envelope * math.sin(2 * math.pi * freq * t))
        frames.append(struct.pack("<h", value))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"".join(frames))
    return buffer.getvalue()


def test_voice_options_catalog_presets_and_preview(client, monkeypatch):
    calls = _fake_edge(monkeypatch)
    _email, _user, headers = _register(client, monkeypatch, "opts")
    options = client.get("/api/voice/options", headers=headers).json()
    voices = options["voices"]
    assert len(voices) >= 20
    assert [v["id"] for v in voices[:2]] == [
        "ar-EG-SalmaNeural", "ar-EG-ShakirNeural"]  # Egyptian first
    assert {v["gender"] for v in voices} == {"male", "female"}
    assert any(v["dialect"] == "مصري" and v["gender"] == "male"
               for v in voices)
    assert any(v["id"] == "ar-SA-HamedNeural" for v in voices)
    assert any(v["id"] == "ar-LB-LaylaNeural" for v in voices)
    assert all(v["provider"] == "edge-tts" and v["previewable"]
               for v in voices)
    presets = {p["id"]: p for p in options["presets"]}
    assert {"natural", "strong", "energetic", "calm", "deep",
            "clear"} <= set(presets)
    assert presets["strong"]["energy"] > presets["natural"]["energy"]
    assert options["ranges"]["energy"] == {"min": 0, "max": 100}
    assert options["settings"]["source"] == "default"

    # Preview hears exactly the candidate and saves nothing.
    preview = client.post("/api/voice/preview", headers=headers, json={
        "voice": "ar-EG-ShakirNeural", "preset": "strong"})
    assert preview.status_code == 200, preview.text
    assert preview.headers["x-voice-name"] == "ar-EG-ShakirNeural"
    assert preview.headers["x-voice-energy"] == "85"
    assert calls[-1]["voice"] == "ar-EG-ShakirNeural"
    assert calls[-1]["rate"] == "+5%" and calls[-1]["pitch"] == "+5Hz"
    assert calls[-1]["volume"] == "+35%"  # energy -> loudness
    assert voice.PREVIEW_TEXT[:10] in calls[-1]["text"]
    settings = client.get("/api/voice/settings", headers=headers).json()
    assert settings["saved"] is False  # preview did not save

    # Custom speed/pitch/energy, and validation.
    preview = client.post("/api/voice/preview", headers=headers, json={
        "voice": "حامد", "rate_percent": -20, "pitch_hz": -10,
        "energy": 100, "text": "سلام"})
    assert preview.headers["x-voice-name"] == "ar-SA-HamedNeural"
    assert calls[-1]["rate"] == "-20%" and calls[-1]["volume"] == "+50%"
    assert client.post("/api/voice/preview", headers=headers, json={
        "voice": "no-such-voice"}).status_code == 400
    assert client.post("/api/voice/preview", headers=headers, json={
        "energy": 500}).status_code == 422


def test_voice_settings_saved_per_user_and_used(client, monkeypatch):
    calls = _fake_edge(monkeypatch)
    _e, _u, headers = _register(client, monkeypatch, "saver")
    _e2, _u2, other_h = _register(client, monkeypatch, "other")

    saved = client.put("/api/voice/settings", headers=headers, json={
        "voice": "ar-EG-ShakirNeural", "preset": "energetic"})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["saved"] is True and body["voice"] == "ar-EG-ShakirNeural"
    assert body["rate_percent"] == 15 and body["energy"] == 100

    spoken = client.post("/api/voice/speak", headers=headers,
                         json={"text": "أهلًا بيك"})
    assert spoken.headers["x-voice-name"] == "ar-EG-ShakirNeural"
    assert spoken.headers["x-voice-source"] == "saved"
    assert calls[-1]["rate"] == "+15%" and calls[-1]["volume"] == "+50%"

    # The other account is untouched; explicit choice beats the saved one.
    spoken = client.post("/api/voice/speak", headers=other_h,
                         json={"text": "سلام"})
    assert spoken.headers["x-voice-name"] == "ar-EG-ShakirNeural"
    spoken = client.post("/api/voice/speak", headers=headers, json={
        "text": "سلام", "voice": "salma", "preset": "calm"})
    assert spoken.headers["x-voice-name"] == "ar-EG-SalmaNeural"
    assert spoken.headers["x-voice-source"] == "explicit"
    assert calls[-1]["rate"] == "-10%"

    # Partial update keeps the voice; reset returns to the default.
    updated = client.post("/api/voice/settings", headers=headers,
                          json={"energy": 60}).json()
    assert updated["voice"] == "ar-EG-ShakirNeural"
    assert updated["energy"] == 60 and updated["preset"] == "custom"
    reset = client.delete("/api/voice/settings", headers=headers).json()
    assert reset["reset"] is True
    assert reset["settings"]["source"] == "default"
    spoken = client.post("/api/voice/speak", headers=headers,
                         json={"text": "سلام"})
    assert spoken.headers["x-voice-name"] == "ar-EG-ShakirNeural"
    # Saving a choice needs an account in public mode.
    assert client.put("/api/voice/settings", json={
        "voice": "salma"}).status_code == 401


def test_owner_voice_global_and_regular_users_403(client, monkeypatch):
    calls = _fake_edge(monkeypatch)
    owner_email, _owner, owner_h = _register(client, monkeypatch, "boss")
    monkeypatch.setenv("OWNER_EMAILS", owner_email)
    _e, _u, regular_h = _register(client, monkeypatch, "regular")
    _e2, _u2, listener_h = _register(client, monkeypatch, "listener")
    sample = _wav(freq=140)
    try:
        # Regular user: cannot record/replace/disable/delete the global.
        for response in (
                client.post("/api/voice/sample", headers=regular_h,
                            files={"file": ("me.wav", sample, "audio/wav")},
                            data={"consent": "true"}),
                client.post("/api/voice/profile/use", headers=regular_h,
                            json={"enabled": False}),
                client.delete("/api/voice/profile", headers=regular_h)):
            assert response.status_code == 403, response.text
        # Anonymous in public mode is stopped at login (401) even earlier.
        assert client.post(
            "/api/voice/sample",
            files={"file": ("me.wav", sample, "audio/wav")},
            data={"consent": "true"}).status_code == 401
        assert client.get("/api/voice/profile",
                          headers=regular_h).json()["exists"] is False

        # Owner records (with consent); it becomes the default for all.
        refused = client.post(
            "/api/voice/sample", headers=owner_h,
            files={"file": ("me.wav", sample, "audio/wav")},
            data={"consent": ""})
        assert refused.status_code == 400
        saved = client.post(
            "/api/voice/sample", headers=owner_h,
            files={"file": ("me.wav", sample, "audio/wav")},
            data={"consent": "true"})
        assert saved.status_code == 200, saved.text
        profile = saved.json()["profile"]
        assert saved.json()["scope"] == "global"
        assert profile["enabled"] is True and profile["can_manage"] is True
        assert profile["tts"]["base_voice"] == "ar-EG-ShakirNeural"
        # The sample itself is never published in any response.
        assert "sample_file" not in str(profile)
        assert "sha256" not in str(profile)
        assert ".wav" not in str(profile)

        # Regular view is limited; regular speak uses the owner voice.
        seen = client.get("/api/voice/profile", headers=regular_h).json()
        assert seen["exists"] is True and seen["can_manage"] is False
        assert "analysis" not in seen and "tts" not in seen
        assert "sample" not in seen
        spoken = client.post("/api/voice/speak", headers=listener_h,
                             json={"text": "سلام يا جماعة"})
        assert spoken.headers["x-voice-name"] == "ar-EG-ShakirNeural"
        assert spoken.headers["x-voice-owner-applied"] == "true"
        assert spoken.headers["x-voice-source"] == "owner"
        assert calls[-1]["pitch"] == voice._format_pitch(
            profile["tts"]["pitch_hz"])

        # A regular user's own saved choice overrides playback for them
        # only; it does not replace or disable the global voice.
        client.put("/api/voice/settings", headers=listener_h,
                   json={"voice": "ar-EG-SalmaNeural", "preset": "natural"})
        spoken = client.post("/api/voice/speak", headers=listener_h,
                             json={"text": "سلام"})
        assert spoken.headers["x-voice-name"] == "ar-EG-SalmaNeural"
        assert client.get("/api/voice/profile",
                          headers=regular_h).json()["enabled"] is True
        assert client.post("/api/voice/profile/use", headers=regular_h,
                           json={"enabled": False}).status_code == 403
        assert client.delete("/api/voice/profile",
                             headers=regular_h).status_code == 403

        # Owner disable -> everyone back to the plain default; the
        # sample file lives outside every account workspace.
        folder = Path(config.WORKSPACE_DIR) / "xai_voice"
        assert (folder / "sample.wav").is_file()
        off = client.post("/api/voice/profile/use", headers=owner_h,
                          json={"enabled": False})
        assert off.json()["enabled"] is False
        spoken = client.post("/api/voice/speak", headers=regular_h,
                             json={"text": "سلام"})
        assert spoken.headers["x-voice-name"] == "ar-EG-ShakirNeural"
        assert spoken.headers["x-voice-owner-applied"] == "true"  # baked owner tone
    finally:
        # Owner cleanup so no global voice leaks into other tests.
        client.delete("/api/voice/profile", headers=owner_h)
    assert client.get("/api/voice/profile",
                      headers=owner_h).json()["exists"] is False
    assert not (Path(config.WORKSPACE_DIR) / "xai_voice").exists()


def test_voice_generation_wiring_volume_and_fallback(monkeypatch):
    calls = _fake_edge(monkeypatch, fail_voices={"ar-SA-HamedNeural"})
    info = voice.speak_with_info(
        "سلام", "ar-SA-HamedNeural", preset="strong",
        use_saved_settings=False)
    # Chosen voice failed -> Egyptian fallback, settings still applied.
    assert info["voice"] == "ar-EG-SalmaNeural"
    assert info["energy"] == 85 and info["volume"] == "+35%"
    assert [c["voice"] for c in calls] == [
        "ar-SA-HamedNeural", "ar-EG-SalmaNeural"]
    assert all(c["volume"] == "+35%" for c in calls)

    seen = {}

    class FakeCommunicate:
        def __init__(self, text, voice_name, **kwargs):
            seen.update(text=text, voice=voice_name, **kwargs)

        async def stream(self):
            yield {"type": "audio", "data": b"\xff\xf3mp3"}

    class FakeModule:
        Communicate = FakeCommunicate

    monkeypatch.setattr(voice, "_load_edge_tts", lambda: FakeModule)
    monkeypatch.setattr(voice, "_edge_synthesize", _REAL_EDGE_SYNTHESIZE)
    audio = voice._edge_synthesize(
        "أهلًا", "ar-EG-ShakirNeural", "+5%", "+5Hz", "+35%")
    assert audio == b"\xff\xf3mp3"
    assert seen["volume"] == "+35%" and seen["rate"] == "+5%"
    assert seen["pitch"] == "+5Hz"
    with pytest.raises(ValueError):
        voice.normalize_voice_settings(voice="nope")
    with pytest.raises(ValueError):
        voice.normalize_voice_settings(preset="nope")
