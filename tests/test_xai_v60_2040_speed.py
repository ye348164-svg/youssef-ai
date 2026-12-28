import time
from pathlib import Path

from app import fast_path, providers

ROOT = Path(__file__).resolve().parents[1]


def test_capabilities_instant():
    start = time.perf_counter()
    ans = fast_path.fast_answer("تقدر تعمل ايه؟")
    elapsed = time.perf_counter() - start
    assert ans and "لايف" in ans["answer"] and "APK" in ans["answer"]
    assert elapsed < 0.05


def test_multi_calc_instant():
    ans = fast_path.fast_answer("احسب 12 × 3، واحسب 100 ÷ 4، وكام 15% من 200")
    assert ans and "36" in ans["answer"] and "25" in ans["answer"]
    assert "30" in ans["answer"]


def test_hedge_faster():
    assert providers.KEYLESS_HEDGE_SECONDS <= 0.35


def test_2040_ui_present():
    java = (ROOT / "android-app/app/src/main/java/com/youssefai/app"
            "/MainActivity.java").read_text(encoding="utf-8")
    web = (ROOT / "static/index.html").read_text(encoding="utf-8")
    assert "2040" in java and "RADIAL_GRADIENT" in java
    assert "xai-v60-2040" in web
    assert 'versionName "7.10"' in (
        ROOT / "android-app/app/build.gradle").read_text(encoding="utf-8")
