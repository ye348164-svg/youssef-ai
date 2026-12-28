"""Static checks for the Android quality pass after 7.2.

No SDK needed: these pin the lifecycle / Android 15 / session-safety
fixes so a later edit cannot silently regress them.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "android-app/app/src/main/java/com/youssefai/app"
MAIN = (APP / "MainActivity.java").read_text(encoding="utf-8")
API = (APP / "Api.java").read_text(encoding="utf-8")
STORE = (APP / "Store.java").read_text(encoding="utf-8")
CACHE = (APP / "OfflineCache.java").read_text(encoding="utf-8")
WAKE = (APP / "WakeWordService.java").read_text(encoding="utf-8")
CONTROL = (APP / "ControlService.java").read_text(encoding="utf-8")
MANIFEST = (ROOT / "android-app/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
GRADLE = (ROOT / "android-app/app/build.gradle").read_text(encoding="utf-8")
BUILD_SH = (ROOT / "android-app/build-apk.sh").read_text(encoding="utf-8")


def test_android15_target_and_predictive_back():
    assert 'android:enableOnBackInvokedCallback="true"' in MANIFEST
    assert "registerOnBackInvokedCallback" in MAIN
    assert "handleBack()" in MAIN
    # target 35 default in both build paths, 34 only as explicit fallback
    assert 'System.getenv("XAI_TARGET_SDK") ?: "35"' in GRADLE
    assert "android-35/android.jar" in BUILD_SH
    assert 'XAI_TARGET_SDK must be 34 or 35' in BUILD_SH


def test_release_signing_env_only_and_partial_fails():
    for name in ("XAI_KEYSTORE_PATH", "XAI_KEYSTORE_PASSWORD",
                 "XAI_KEY_ALIAS", "XAI_KEY_PASSWORD"):
        assert name in GRADLE and name in BUILD_SH
    assert "partial" in BUILD_SH.lower() or "SIGNING_SET" in BUILD_SH
    assert "signingSet" in GRADLE
    # passwords never on the apksigner command line
    assert "pass:$XAI" not in BUILD_SH and "pass:android" not in BUILD_SH
    assert "env:XAI_KEYSTORE_PASSWORD" in BUILD_SH
    assert "env:XAI_KEY_PASSWORD" in BUILD_SH


def test_session_snapshot_guards_async_actions():
    assert "private boolean sessionStill(String captured)" in MAIN
    # chat, attachment, agent, owner, keys, pairing, profile all guard
    assert MAIN.count("sessionStill(") >= 20
    # account switch wipes previous account's local data
    assert "OfflineCache.clear(this);" in MAIN
    assert "previousSession" in MAIN


def test_voice_lifecycle_guards():
    assert "recordGeneration" in MAIN
    assert "profileRecordGeneration" in MAIN
    assert "listenGeneration" in MAIN
    assert "externalActivityExpected" in MAIN
    assert "ConcurrentHashMap" in MAIN
    assert "prepareAsync()" in MAIN
    assert "setOnAudioFocusChangeListener" in MAIN
    assert "onTrimMemory" in MAIN
    assert "uiHandler.removeCallbacksAndMessages(null)" in MAIN
    # no stray handlers that survive onDestroy
    assert MAIN.count("new Handler(") == 1


def test_attachments_exif_grants_and_async_thumbnail():
    assert "ExifInterface" in MAIN
    assert "decodeSampled" in MAIN
    assert "releasePersistableUriPermission" in MAIN
    assert "deleteCameraFileFor" in MAIN


def test_api_keepalive_and_redirect_refusal():
    assert "keep-alive pool" in API
    assert "status >= 300" in API
    assert "fileSentTotal" in API


def test_store_and_cache_durability():
    assert 'putString("session", iv + ":" + body).commit()' in STORE
    assert 'putString("token", iv + ":" + body).commit()' in STORE
    assert "synchronized SecretKey key()" in STORE
    assert "cachedPendingCount" in CACHE
    assert "static synchronized boolean queuePending" in CACHE
    assert "static synchronized void removePending" in CACHE


def test_services_android15_and_bounds():
    assert "public void onTimeout(int startId, int fgsType)" in WAKE
    assert "foreground-service start restrictions" in WAKE
    assert "worker.isAlive()" in CONTROL
    assert "depth > 64" in CONTROL
