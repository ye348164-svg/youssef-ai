"""Static checks for the 7.4 Android chat/accessibility/lifecycle pass.

No SDK or device needed: these pin the fixes so a later edit cannot
silently regress touch targets, TalkBack announcements, streaming
reattach, wake-word safeguards, or the eFootball open-only guard.
Device behaviour (Realme C67 / Android 15) still needs on-device proof.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "android-app/app/src/main/java/com/youssefai/app"
MAIN = (APP / "MainActivity.java").read_text(encoding="utf-8")
MD = (APP / "Markdown.java").read_text(encoding="utf-8")
WAKE = (APP / "WakeWordService.java").read_text(encoding="utf-8")
CONTROL = (APP / "ControlService.java").read_text(encoding="utf-8")
MANIFEST = (ROOT / "android-app/app/src/main/AndroidManifest.xml").read_text(
    encoding="utf-8")


def test_touch_targets_at_least_48dp():
    # message action chips / tool chips were 40/44dp
    assert "chip.setMinHeight(dp(40))" not in MAIN
    assert "chip.setMinHeight(dp(44))" not in MAIN
    assert MAIN.count("chip.setMinHeight(dp(48))") >= 2
    assert "view.setMinWidth(dp(48))" in MAIN  # round icon buttons
    assert "view.setMinHeight(dp(48))" in MAIN  # segment buttons
    # dp() rounds instead of truncating fractional densities
    assert "Math.round(px)" in MAIN


def test_talkback_labels_headings_and_selected_state():
    assert "setAccessibilityHeading(true)" in MAIN
    assert "IMPORTANT_FOR_ACCESSIBILITY_NO" in MAIN
    assert "الصفحة الحالية" in MAIN  # bottom nav current tab
    assert "view.setSelected(selected)" in MAIN  # styleSegment
    # streaming paints keep the bubble label in sync
    assert MAIN.count('msg.mine ? "رسالتك: "') >= 1
    assert "renderBubbleText" in MAIN
    # long-press actions reachable by focus, not touch only
    assert "bubble.setFocusable(true)" in MAIN
    assert "voiceCircle.setFocusable(true)" in MAIN


def test_no_per_second_talkback_spam():
    # typing/voice status announce phase changes only (digits stripped)
    assert 'replaceAll("[0-9]+", "#")' in MAIN
    assert "announceForAccessibility" in MAIN
    assert "ACCESSIBILITY_LIVE_REGION_NONE" in MAIN
    # validation errors are live regions
    assert MAIN.count("ACCESSIBILITY_LIVE_REGION_POLITE") >= 3


def test_font_scale_and_density_rebuild():
    assert "lastFontScale" in MAIN and "lastDensityDpi" in MAIN
    assert "metricsChanged" in MAIN
    assert "fontScale" in MANIFEST  # configChanges handled in code


def test_navigation_roots_and_switch_guard():
    assert "canSwitchConversation()" in MAIN
    assert MAIN.count("canSwitchConversation()") >= 6
    assert "backStack.clear()" in MAIN


def test_streaming_reattach_and_scroll_respect():
    assert "streamMsg[0].wrap.getParent()" in MAIN
    assert "pendingUserText" in MAIN
    assert "wasNearBottom" in MAIN
    assert "nearBottomBefore" in MAIN
    # older-messages chain re-arms for every slice
    assert "addOlderButton(rows, olderFrom)" in MAIN
    # action rows bounded to newest four, removed not just hidden
    assert "other.actions = null" in MAIN


def test_attachment_stop_actually_stops():
    assert "uploadGeneration" in MAIN
    assert "uploadGeneration != chatGeneration" in MAIN


def test_voice_lifecycle_guards():
    assert "MEDIA_RECORDER_INFO_MAX_DURATION_REACHED" in MAIN
    assert "listenGen != listenGeneration" in MAIN
    assert "lastVoiceState" in MAIN  # no per-second pulse restart
    # onDestroy cancels a live stream
    destroy = MAIN[MAIN.index("protected void onDestroy()"):]
    assert "activeStream.cancel()" in destroy[:600]


def test_markdown_perf_and_api26_safety():
    assert "MAX_INLINE_DEPTH" in MD
    assert "m.region(i, text.length())" in MD
    assert "text.substring(i)" not in MD
    assert "Pattern.compile" in MD
    assert MD.count("Pattern.compile(") == 6  # static only, not per line
    assert "Build.VERSION.SDK_INT >= 28" in MD  # QuoteSpan(int)


def test_wake_word_explicit_permission_and_visible_stop():
    # mic + notifications both required for outside-app listening
    assert "wakeNotificationsGranted()" in MAIN
    assert "POST_NOTIFICATIONS" in WAKE
    assert "RECORD_AUDIO" in WAKE
    # persistent notification with a visible stop action
    assert "setOngoing(true)" in WAKE
    assert "إيقاف كلمة التنبيه" in WAKE
    assert "stopPending" in WAKE
    assert "VISIBILITY_PRIVATE" in WAKE
    # paused state is honest in the notification
    assert "موقوفة مؤقتًا" in WAKE
    # background-launch fallback carries the heard command
    assert "wakeCommand" in WAKE


def test_efootball_open_only_no_automated_play():
    assert "foregroundIsProtectedGame()" in CONTROL
    assert "targetsProtectedGame(payload)" in CONTROL
    assert "مش لعب مستقل" in CONTROL
    assert "حماية حسابك من الحظر" in CONTROL
    # no gesture/dispatch automation API was introduced
    assert "dispatchGesture" not in CONTROL
    assert "GestureDescription" not in CONTROL
