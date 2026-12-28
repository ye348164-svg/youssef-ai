"""v7.8 Gaming Agent: Arabic parse, honest blocked, schedules, stop."""
import datetime

import pytest

from app import gaming_agent as g


def test_parse_arabic_intents():
    assert g.parse_command("افتح eFootball")["intent"] == "open_game"
    assert g.parse_command("افتح eFootball وادخل Division")["intent"] == "division"
    assert g.parse_command("افحص المهام اليومية")["intent"] == "daily_tasks"
    assert g.parse_command("اعرض تقدمي")["intent"] == "progress"
    out = g.parse_command("افتح eFootball")
    assert out["independent_play"] is False
    assert out["online_match_automation"] is False


def test_password_rejected():
    with pytest.raises(g.GamingError):
        g.parse_command("سجل دخول كلمة السر: secret123")


def test_blocked_honest_without_device():
    task = g.create_task("gamer1", "افتح eFootball وادخل Division")
    assert task["status"] in ("blocked", "awaiting_device", "completed",
                              "partial")
    if task["status"] == "blocked":
        assert task["target"] == "none"
        assert "العوائق" in task["report"]
    assert g.notifications("gamer1")
    assert g.get_task("gamer1", task["id"])["id"] == task["id"]
    with pytest.raises(g.GamingError):
        g.get_task("other", task["id"])


def test_stop_and_login_help():
    assert g.create_task("gamer2", "وقف التحكم")["status"] == "stopped"
    with pytest.raises(g.GamingError):
        g.create_task("gamer2", "افتح eFootball")
    g.set_stopped("gamer2", False)
    help_out = g.login_help("gamer2")
    assert help_out["password_stored"] is False
    assert help_out["two_factor_bypass"] is False


def test_schedule_run_due_once():
    sched = g.create_schedule("gamer3", "افحص المهام اليومية في eFootball",
                              "00:01")
    now = datetime.datetime(2026, 12, 29, 9, 0)
    first = g.run_due_schedules(now)
    assert any(r["schedule_id"] == sched["id"] for r in first["ran"])
    second = g.run_due_schedules(now)
    assert not any(r["schedule_id"] == sched["id"] for r in second["ran"])
    assert g.delete_schedule("gamer3", sched["id"])["deleted"]


def test_status_honest():
    st = g.status("gamer4")
    assert st["independent_play"] is False
    assert st["anti_cheat_bypass"] is False
    assert "blockers" in st["virtual_android"]


def test_android_gaming_ui_and_version():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    java = (root / "android-app/app/src/main/java/com/youssefai/app"
            "/MainActivity.java").read_text(encoding="utf-8")
    assert "/api/gaming/command" in java
    assert "/api/gaming/stop" in java
    assert "X AI 7.10" in java
    manifest = (root / "android-app/app/src/main/AndroidManifest.xml"
                ).read_text(encoding="utf-8")
    assert 'versionCode="34"' in manifest and 'versionName="7.10"' in manifest
