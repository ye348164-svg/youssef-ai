from app.agent.planner import BasicPlanner
from app.fast_path import fast_answer, utility_answer
from app.voice import _clean_for_speech

def test_utility_fast():
    assert "أهلًا" in utility_answer("اهلا")
    assert "متر" in utility_answer("حول 2 كم لمتر")
    assert "القاهرة" in utility_answer("الساعة كام؟")

def test_compound_fast():
    r=fast_answer("انت مين واحسب 2+3؟")
    assert r and "X AI" in r["answer"] and "5" in r["answer"]

def test_planner_android_app_and_video_create():
    p=BasicPlanner()
    steps=p.plan("اعملي تطبيق أندرويد للمهام")
    assert any(s.tool=="project_build" and s.args.get("kind")=="android-app" for s in steps)
    steps=p.plan("اعملي فيديو أنمي محلي 6 ثواني عن مدينة")
    assert any(s.tool in ("video_create","video_generate") for s in steps)

def test_speech_egyptian_clean():
    s=_clean_for_speech("**X AI** جاهز + APK https://example.com 😀")
    assert "إكس إيه آي" in s and "http" not in s and "😀" not in s

def test_version_5():
    from pathlib import Path
    assert 'versionName "7.10"' in Path("android-app/app/build.gradle").read_text()
