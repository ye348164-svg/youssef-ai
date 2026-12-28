"""Cycle 18: Egyptian Arabic, live voice screen, auto-saved history."""
from pathlib import Path

from app import config, providers

ROOT = Path(__file__).resolve().parents[1]


def test_egyptian_arabic_prompt_and_cleanup():
    assert "عامي مصري" in providers.SYSTEM_PROMPT
    assert "إزاي" in providers.SYSTEM_PROMPT and "دلوقتي" in providers.SYSTEM_PROMPT
    text = ("مرحباً، ماذا تريد الآن؟ يمكنك أن تفعل ذلك أيضاً، "
            "وهذا جيد جداً لأن الوقت مناسب للكلام مع أصدقائك في البيت")
    out = providers.clean_reply(text)
    for word in ("إيه", "دلوقتي", "تقدر", "كمان", "أوي", "عشان"):
        assert word in out
    for word in ("ماذا", "الآن", "يمكنك", "أيضاً", "جداً", "لأن"):
        assert word not in out


def test_conversation_auto_saved_listed_and_resumable(client, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "public")
    guest = client.post("/api/users/guest", json={"name": "history", "age": 20})
    headers = {"Authorization": f"Bearer {guest.json()['token']}"}
    first = client.post("/api/chat", headers=headers,
                        json={"message": "افتكر إن لوني المفضل أخضر"})
    assert first.status_code == 200, first.text
    cid = first.json()["conversation_id"]
    # No save call: leaving and listing must already show it.
    rows = client.get("/api/conversations", headers=headers).json()
    assert rows and rows[0]["id"] == cid
    msgs = client.get(f"/api/conversations/{cid}", headers=headers).json()
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    second = client.post("/api/chat", headers=headers, json={
        "message": "لوني المفضل إيه؟", "conversation_id": cid})
    assert second.status_code == 200, second.text
    assert second.json()["conversation_id"] == cid
    msgs = client.get(f"/api/conversations/{cid}", headers=headers).json()
    assert len(msgs) == 4


def test_android_live_circle_states_and_history_ui():
    java = (ROOT / "android-app/app/src/main/java/com/youssefai/app/"
            "MainActivity.java").read_text(encoding="utf-8")
    for needle in ("X AI لايف", "pulseVoiceCircle", "ScaleAnimation",
                   "بيسمع", "بيفكر", "بيتكلم", 'secondaryButton("إنهاء والرجوع للشات")',
                   "المحادثات السابقة", '"/api/conversations"',
                   "loadConversationMessages", "بتتحفظ تلقائيًا",
                   "spokenArabic", '"ar-EG"'):
        assert needle in java
    assert "زر حفظ" not in java.replace("مفيش زر حفظ", "").replace("من غير زر حفظ", "")


def test_android_design_inspired_clean_xai_identity():
    java = (ROOT / "android-app/app/src/main/java/com/youssefai/app/"
            "MainActivity.java").read_text(encoding="utf-8")
    for needle in ("dp(999), dp(1), BORDER", "animateScreen",
                   "AlphaAnimation", "TranslateAnimation", "pulseVoiceCircle",
                   'roundButton("＋"', "Color.TRANSPARENT"):
        assert needle in java
    for forbidden in ("ChatGPT",):
        assert forbidden not in java
