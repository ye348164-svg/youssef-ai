"""Autonomous Gaming Agent (X AI 7.7).

Arabic commands -> persisted tasks executed on, in order:
1. a real Android device/emulator reachable over adb (virtual phone when
   the host supports it), or
2. the user's paired physical phone (signed commands, confirmations), or
3. an honest ``blocked`` report with the exact infrastructure blockers.

Never: online-match automation, anti-cheat bypass, password handling.
Login is always done by the user on the device itself; this module
rejects any credential field outright and stores no secrets.
Tasks, schedules and notifications persist in SQLite, so work survives
the phone app closing and server restarts.
"""
from __future__ import annotations

import json
import re
import time
import uuid

from . import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS gaming_tasks(
 id TEXT PRIMARY KEY, user_id TEXT NOT NULL, command TEXT NOT NULL,
 intent TEXT NOT NULL, game TEXT NOT NULL DEFAULT 'efootball',
 status TEXT NOT NULL DEFAULT 'pending', target TEXT NOT NULL DEFAULT '',
 steps TEXT NOT NULL DEFAULT '[]', report TEXT NOT NULL DEFAULT '',
 created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS gaming_schedules(
 id TEXT PRIMARY KEY, user_id TEXT NOT NULL, command TEXT NOT NULL,
 time_hhmm TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
 last_run_day TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS gaming_notifications(
 id TEXT PRIMARY KEY, user_id TEXT NOT NULL, kind TEXT NOT NULL,
 message TEXT NOT NULL, task_id TEXT NOT NULL DEFAULT '',
 is_read INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS gaming_state(
 user_id TEXT PRIMARY KEY, stopped INTEGER NOT NULL DEFAULT 0,
 login_state TEXT NOT NULL DEFAULT 'unknown', updated_at REAL NOT NULL);
"""

_INTENTS = [
    ("stop", r"وقف|إيقاف|ايقاف|stop"),
    ("login", r"تسجيل دخول|سجل دخول|login|ادخل حسابي"),
    ("division", r"division|ديفيجن|ديفيشن"),
    ("daily_tasks", r"مهام|مهمة|daily|يومية|يوميه"),
    ("progress", r"تقدم|نتائج|نتيج|progress|عرض.*لعب"),
    ("open_game", r"افتح|شغل|العب|open|play"),
]
_GAMES = {"efootball": r"efootball|اي فوتبول|إي فوتبول|بيس|pes",
          "generic": r"لعبة|لعبه|game"}


class GamingError(ValueError):
    pass


def _ensure():
    with db.connect() as c:
        c.executescript(_SCHEMA)


def parse_command(command: str) -> dict:
    text = (command or "").strip()
    if not text:
        raise GamingError("الأمر فاضي")
    if re.search(r"كلمة السر|الباسورد|password\s*[:=]", text, re.I):
        raise GamingError("ممنوع تبعت كلمة سر في المحادثة؛ سجل دخول بنفسك "
                          "على الجهاز")
    intent = "open_game"
    for name, pat in _INTENTS:
        if re.search(pat, text, re.I):
            intent = name
            break
    game = "efootball" if re.search(_GAMES["efootball"], text, re.I) \
        else "generic"
    return {"intent": intent, "game": game, "command": text,
            "independent_play": False,
            "online_match_automation": False}


def _notify(user_id, kind, message, task_id=""):
    _ensure()
    with db.connect() as c:
        c.execute("INSERT INTO gaming_notifications VALUES (?,?,?,?,?,0,?)",
                  (uuid.uuid4().hex, user_id, kind, message, task_id,
                   time.time()))


def notifications(user_id, unread_only=False, limit=50):
    _ensure()
    q = "SELECT * FROM gaming_notifications WHERE user_id=?"
    if unread_only:
        q += " AND is_read=0"
    q += " ORDER BY created_at DESC LIMIT ?"
    with db.connect() as c:
        return [dict(r) for r in c.execute(q, (user_id, int(limit)))]


def mark_notifications_read(user_id):
    _ensure()
    with db.connect() as c:
        cur = c.execute("UPDATE gaming_notifications SET is_read=1 "
                        "WHERE user_id=? AND is_read=0", (user_id,))
        return {"marked": cur.rowcount}


def set_stopped(user_id, stopped: bool):
    _ensure()
    with db.connect() as c:
        c.execute("INSERT INTO gaming_state VALUES (?,?, 'unknown', ?) "
                  "ON CONFLICT(user_id) DO UPDATE SET stopped=?, "
                  "updated_at=?",
                  (user_id, int(stopped), time.time(), int(stopped),
                   time.time()))
        if stopped:
            c.execute("UPDATE gaming_tasks SET status='stopped', "
                      "updated_at=? WHERE user_id=? AND status IN "
                      "('pending','running','awaiting_confirmation')",
                      (time.time(), user_id))
    # Also stop paired-phone control immediately.
    try:
        from . import phone_control
        phone_control.set_killswitch(user_id, stopped)
    except Exception:
        pass
    return {"stopped": bool(stopped)}


def _is_stopped(user_id):
    _ensure()
    with db.connect() as c:
        row = c.execute("SELECT stopped FROM gaming_state WHERE user_id=?",
                        (user_id,)).fetchone()
    return bool(row and row["stopped"])


def login_help(user_id):
    """Secure login: user signs in on the device; we store no secret."""
    _ensure()
    with db.connect() as c:
        c.execute("INSERT INTO gaming_state VALUES (?,0,'user_action',?) "
                  "ON CONFLICT(user_id) DO UPDATE SET "
                  "login_state='user_action', updated_at=?",
                  (user_id, time.time(), time.time()))
    return {"login_state": "user_action",
            "instructions_ar": "افتح اللعبة على الجهاز وسجل دخول بنفسك "
                               "(ومع المصادقة الثنائية لو مفعلة). X AI "
                               "مش هيطلب ولا يحفظ كلمة السر أبدًا، وبعد "
                               "الدخول الجلسة بتفضل على الجهاز نفسه.",
            "password_stored": False, "two_factor_bypass": False}


def _execute(user_id, parsed):
    """Return (status, target, steps, report). Real execution or blocked."""
    from . import virtual_runtime as vr
    steps = []
    status = vr.android_status()
    ready = [d for d in status.get("devices", []) if d["state"] == "device"]
    if ready:
        try:
            out = vr.android_input("open_app", app=parsed["game"])
            steps.append({"action": "open_app", "target": "virtual_android",
                          "ok": out.get("returncode") == 0})
            shot_ok = False
            try:
                png = vr.android_screenshot_png()
                from . import efootball_vision
                analysis = efootball_vision.analyze_screenshot(png)
                shot_ok = True
                steps.append({"action": "screenshot_analysis", "ok": True,
                              "screen": analysis.get("label_analysis", {})
                              .get("screen")})
            except Exception as exc:
                steps.append({"action": "screenshot_analysis", "ok": False,
                              "error": str(exc)[:200]})
            nxt = {"division": "التنقل لـDivision بيتم بخطوات مؤكدة من "
                                "الشاشة، والوقوف قبل أي مباراة أونلاين.",
                   "daily_tasks": "راجع المهام الظاهرة؛ التنفيذ داخل "
                                  "القوائم المسموحة فقط.",
                   "progress": "التقدم بيظهر من شاشة اللعبة نفسها."}.get(
                       parsed["intent"], "اللعبة اتفتحت على الجهاز "
                                         "الافتراضي.")
            return ("completed" if shot_ok else "partial",
                    "virtual_android", steps, nxt)
        except Exception as exc:
            steps.append({"action": "open_app", "ok": False,
                          "error": str(exc)[:200]})
    # Paired physical phone fallback (real, signed, confirmable).
    from . import phone_control
    devices = phone_control.list_devices(user_id)
    active = [d for d in devices if not d.get("revoked")]
    if active:
        cmd = phone_control.enqueue(
            user_id, active[0]["id"], "open_app",
            {"app": "efootball" if parsed["game"] == "efootball"
             else parsed["command"]})
        steps.append({"action": "open_app", "target": "paired_phone",
                      "command_id": cmd.get("id"),
                      "status": cmd.get("status")})
        obs = phone_control.enqueue(user_id, active[0]["id"],
                                    "observe_screen", {})
        steps.append({"action": "observe_screen",
                      "command_id": obs.get("id"),
                      "status": obs.get("status")})
        return ("awaiting_device", "paired_phone", steps,
                "الأوامر اتبعتت لهاتفك المقترن بتوقيع؛ التنقل في "
                "Division بيكمل بعد ملاحظة الشاشة وتأكيدك، والوقوف "
                "قبل المباراة الأونلاين دائمًا.")
    blockers = status.get("blockers") or ["no Android device available"]
    return ("blocked", "none", steps,
            "مفيش جهاز Android افتراضي جاهز ولا هاتف مقترن. العوائق: "
            + "؛ ".join(blockers[:4]))


def create_task(user_id, command):
    parsed = parse_command(command)
    if parsed["intent"] == "stop":
        set_stopped(user_id, True)
        return {"status": "stopped", "report": "تم إيقاف التحكم فورًا.",
                **parsed}
    if parsed["intent"] == "login":
        return {"status": "user_action", **login_help(user_id), **parsed}
    if _is_stopped(user_id):
        raise GamingError("التحكم موقوف؛ شغّله من زر الإيقاف الأول")
    _ensure()
    task_id = uuid.uuid4().hex
    now = time.time()
    with db.connect() as c:
        c.execute("INSERT INTO gaming_tasks VALUES (?,?,?,?,?,'running',"
                  "'','[]','',?,?)",
                  (task_id, user_id, parsed["command"], parsed["intent"],
                   parsed["game"], now, now))
    last = None
    for attempt in range(2):  # one safe retry on transient failure
        try:
            status, target, steps, report = _execute(user_id, parsed)
            break
        except Exception as exc:  # pragma: no cover - defensive
            last = exc
            status, target, steps, report = (
                "failed", "none", [], f"فشل التنفيذ: {exc}")
    with db.connect() as c:
        c.execute("UPDATE gaming_tasks SET status=?, target=?, steps=?, "
                  "report=?, updated_at=? WHERE id=?",
                  (status, target, json.dumps(steps, ensure_ascii=False),
                   report, time.time(), task_id))
    _notify(user_id, "task_" + status,
            f"مهمة «{parsed['command'][:60]}»: {status}", task_id)
    return get_task(user_id, task_id)


def get_task(user_id, task_id):
    _ensure()
    with db.connect() as c:
        row = c.execute("SELECT * FROM gaming_tasks WHERE id=? AND "
                        "user_id=?", (task_id, user_id)).fetchone()
    if not row:
        raise GamingError("المهمة مش موجودة")
    out = dict(row)
    out["steps"] = json.loads(out["steps"] or "[]")
    out["independent_play"] = False
    return out


def list_tasks(user_id, limit=30):
    _ensure()
    with db.connect() as c:
        rows = c.execute("SELECT id FROM gaming_tasks WHERE user_id=? "
                         "ORDER BY created_at DESC LIMIT ?",
                         (user_id, int(limit))).fetchall()
    return [get_task(user_id, r["id"]) for r in rows]


def create_schedule(user_id, command, time_hhmm):
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", time_hhmm or ""):
        raise GamingError("الوقت لازم HH:MM")
    parse_command(command)  # validate (incl. no passwords)
    _ensure()
    sid = uuid.uuid4().hex
    with db.connect() as c:
        c.execute("INSERT INTO gaming_schedules VALUES (?,?,?,?,1,'',?)",
                  (sid, user_id, command, time_hhmm, time.time()))
    return {"id": sid, "command": command, "time_hhmm": time_hhmm,
            "enabled": True}


def list_schedules(user_id):
    _ensure()
    with db.connect() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM gaming_schedules WHERE user_id=? "
            "ORDER BY created_at", (user_id,))]


def delete_schedule(user_id, schedule_id):
    _ensure()
    with db.connect() as c:
        cur = c.execute("DELETE FROM gaming_schedules WHERE id=? AND "
                        "user_id=?", (schedule_id, user_id))
    if not cur.rowcount:
        raise GamingError("الجدولة مش موجودة")
    return {"deleted": True}


def run_due_schedules(now=None):
    """Run today's due schedules once. Called by API/cron; persisted."""
    import datetime
    now = now or datetime.datetime.now()
    day = now.strftime("%Y-%m-%d")
    hhmm = now.strftime("%H:%M")
    _ensure()
    with db.connect() as c:
        due = [dict(r) for r in c.execute(
            "SELECT * FROM gaming_schedules WHERE enabled=1 AND "
            "time_hhmm<=? AND last_run_day<>?", (hhmm, day))]
    ran = []
    for sched in due:
        with db.connect() as c:
            cur = c.execute("UPDATE gaming_schedules SET last_run_day=? "
                            "WHERE id=? AND last_run_day<>?",
                            (day, sched["id"], day))
            if not cur.rowcount:
                continue
        try:
            task = create_task(sched["user_id"], sched["command"])
            ran.append({"schedule_id": sched["id"], "task": task})
        except GamingError as exc:
            _notify(sched["user_id"], "schedule_failed", str(exc))
            ran.append({"schedule_id": sched["id"], "error": str(exc)})
    return {"ran": ran, "day": day}


def status(user_id):
    from . import virtual_runtime as vr
    android = vr.android_status()
    from . import phone_control
    devices = [d for d in phone_control.list_devices(user_id)
               if not d.get("revoked")]
    return {
        "virtual_android": {
            "possible": android.get("possible"),
            "running": android.get("emulator_running"),
            "devices": android.get("devices", []),
            "blockers": android.get("blockers", []),
            "stream": "screenshot polling via "
                      "/api/devices/virtual/phone/android/screenshot.png"
                      if android.get("devices") else None},
        "paired_phone": {"devices": len(devices)},
        "stopped": _is_stopped(user_id),
        "independent_play": False, "online_match_automation": False,
        "anti_cheat_bypass": False}
