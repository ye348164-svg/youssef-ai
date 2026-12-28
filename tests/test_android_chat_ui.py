"""Static checks for the X AI chat UI (bubbles/markdown/streaming/theme).

No SDK or server needed: these pin the interface contract so a later
edit cannot silently drop streaming, actions, or conversation
rename/delete.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "android-app/app/src/main/java/com/youssefai/app"
MAIN = (APP / "MainActivity.java").read_text(encoding="utf-8")
API = (APP / "Api.java").read_text(encoding="utf-8")
MD = (APP / "Markdown.java").read_text(encoding="utf-8")
CACHE = (APP / "OfflineCache.java").read_text(encoding="utf-8")
BACKEND = (ROOT / "app/main.py").read_text(encoding="utf-8")


def test_streaming_client_and_stop():
    assert "streamChat" in API and "text/event-stream" in API
    assert "class StreamHandle" in API and "disconnect()" in API
    assert "/api/chat/stream" in MAIN
    assert "stopSending()" in MAIN and "activeStream" in MAIN
    # token paints are throttled for mid-range phones
    assert "lastPaintAt" in MAIN


def test_tool_routing_stays_on_chat_endpoint():
    # Phone/build/agent/attachment requests must not lose tool routing
    # by being forced down the plain streaming path.
    assert "needsToolRouting" in MAIN
    assert '"/api/chat"' in MAIN
    assert "[مرفق مرفوع:" in MAIN


def test_bubbles_markdown_and_actions():
    assert "class ChatMsg" in MAIN
    assert "Markdown.render" in MAIN
    assert "إعادة توليد" in MAIN and "تعديل وإعادة إرسال" in MAIN
    assert "نسخ الكود" in MAIN
    for feature in ("```", "QuoteSpan", "StrikethroughSpan",
                    "firstCodeBlock", "MAX_RENDER_CHARS"):
        assert feature in MD


def test_conversation_rename_delete_end_to_end():
    assert '@app.patch("/api/conversations/{conversation_id}")' in BACKEND
    assert '@app.delete("/api/conversations/{conversation_id}")' in BACKEND
    assert "_owned_conversation_or_404" in BACKEND
    assert "Api.patch" in MAIN and "Api.delete" in MAIN
    assert "renameConversation" in CACHE
    assert "deleteConversation" in CACHE
    assert "إعادة تسمية" in MAIN and "حذف المحادثة" in MAIN


def test_theme_dark_light_system():
    assert "applyThemePalette" in MAIN
    assert "theme_mode" in MAIN
    assert "onConfigurationChanged" in MAIN
    assert "cycleTheme" in MAIN


def test_composer_tools_and_honest_status():
    for label in ("بحث ويب", "تفكير أعمق", "رفع وتحليل", "الوكيل",
                  "بيفكر", "بيكتب", "last_model"):
        assert label in MAIN
    assert "toolsChipsRow" in MAIN
    assert "scrollDownButton" in MAIN
    assert "chatNearBottom" in MAIN


def test_realme_performance_caps():
    assert "rows.length() - 40" in MAIN
    assert "chatMsgs.size() - 4" in MAIN
