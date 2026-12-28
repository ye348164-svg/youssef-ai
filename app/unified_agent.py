"""Unified agent: one entry point across physical phone, virtual
phone and virtual computer.

Deterministic routing (no LLM claim): a structured action — or a
simple Arabic/English intent — is planned into device steps, each
step dispatched to the real backend that owns it:

* physical phone  -> ``app.phone_control`` (paired companion queue;
  sensitive steps wait for their own confirmation),
* virtual phone   -> ``app.virtual_devices`` (state model; sensitive
  steps end honestly ``blocked`` — no Android UI is emulated),
* virtual computer-> ``app.virtual_runtime`` (real framebuffer /
  terminal PTY / fetched browser state),
* eFootball       -> Division workflow + ``app.efootball_vision``
  screen understanding; stop-before-match, never independent play.

Every run is persisted (``unified_agent_runs``) with its plan, step
outcomes and proof fields, so "done" always points at evidence: a
command id + status, a framebuffer hash, fetched-page status, or an
explicit blocker. A step that cannot run is ``blocked`` with the
reason — never reported as done.
"""

from __future__ import annotations

import json
import re
import time
import uuid

from . import efootball_vision, phone_control, virtual_devices as vd
from . import virtual_runtime as vr
from .db import connect

ACTIONS = ("status", "open_app", "send_message", "browser_navigate",
           "terminal_input", "screenshot", "efootball_division",
           "efootball_analyze")
TARGETS = ("auto", "physical_phone", "virtual_phone", "virtual_computer")


class UnifiedError(Exception):
    pass


def _ensure():
    with connect() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS unified_agent_runs(
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                action TEXT NOT NULL, target TEXT NOT NULL,
                intent TEXT NOT NULL DEFAULT '',
                plan TEXT NOT NULL DEFAULT '[]',
                result TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL,
                created_at REAL NOT NULL, updated_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS unified_agent_runs_user
                ON unified_agent_runs(user_id, created_at);
            """)


def parse_intent(intent: str) -> dict:
    """Small deterministic Arabic/English intent parser.

    Returns {action, args, target_hint}. Unknown intents map to
    ``status`` with the reason, instead of guessing an action.
    """
    text = (intent or "").strip()
    low = text.lower()
    if any(k in low for k in ("division", "ديفيجن", "الدوري")) and \
            any(k in low for k in ("efootball", "اي فوتبول", "إي فوتبول",
                                   "division", "ديفيجن")):
        return {"action": "efootball_division", "args": {},
                "target_hint": "auto"}
    url = re.search(r"https?://\S+", text)
    if url or any(k in low for k in ("افتح موقع", "open site",
                                    "تصفح", "browse")):
        return {"action": "browser_navigate",
                "args": {"url": url.group(0) if url else ""},
                "target_hint": "virtual_computer"}
    if any(k in low for k in ("سكرين شوت", "screenshot", "صورة الشاشة",
                              "وريني الشاشة", "show screen")):
        return {"action": "screenshot", "args": {},
                "target_hint": "virtual_computer"}
    m = re.search(r"(?:افتح|شغّل|شغل|open|launch)\s+(.+)", text,
                  re.IGNORECASE)
    if m:
        app = m.group(1).strip(" .!؟?")[:80]
        target = "virtual_phone" if "افتراضي" in low or \
            "virtual" in low else "auto"
        return {"action": "open_app", "args": {"app": app},
                "target_hint": target}
    if any(k in low for k in ("الأجهزة", "الاجهزة", "devices", "status",
                              "الحالة")):
        return {"action": "status", "args": {}, "target_hint": "auto"}
    return {"action": "status", "args": {}, "target_hint": "auto",
            "parse_note": "intent not recognised; returning device "
                          "status instead of guessing an action"}


def _pick_phone_target(user_id, target):
    if target == "virtual_phone":
        return "virtual_phone", vd.get_device(user_id, "phone")["id"]
    physical = [d for d in phone_control.list_devices(user_id)
                if not d.get("revoked")]
    if target == "physical_phone":
        if not physical:
            raise UnifiedError(
                "no paired physical phone; pair the companion first "
                "or target the virtual phone explicitly")
        return "physical_phone", physical[0]["id"]
    # auto: a real paired phone beats the state model, and we say which.
    if physical:
        return "physical_phone", physical[0]["id"]
    return "virtual_phone", vd.get_device(user_id, "phone")["id"]


def run(user_id, *, action=None, intent="", target="auto", args=None,
        owner_or_local=False) -> dict:
    args = dict(args or {})
    parse_note = None
    if not action:
        parsed = parse_intent(intent)
        action, parse_note = parsed["action"], parsed.get("parse_note")
        args = {**parsed["args"], **args}
        if target == "auto":
            target = parsed["target_hint"]
    if action not in ACTIONS:
        raise UnifiedError(f"action must be one of {ACTIONS}")
    if target not in TARGETS:
        raise UnifiedError(f"target must be one of {TARGETS}")

    plan, steps, status = [], [], "done"
    try:
        if action == "status":
            plan = [{"device": "all", "step": "registry+probe"}]
            result = {"registry": vd.registry(user_id),
                      "capabilities": vr.probe()}
            steps.append({"step": "registry+probe", "status": "done",
                          "proof": "live registry + capability probe"})
        elif action in ("open_app", "send_message"):
            kind, device_id = _pick_phone_target(user_id, target)
            payload = {"app": str(args.get("app") or "")}
            if action == "send_message":
                payload.update(contact=str(args.get("contact") or ""),
                               text=str(args.get("text") or ""))
            plan = [{"device": kind, "step": action, "payload": payload}]
            if kind == "virtual_phone":
                cmd = vd.enqueue_virtual_phone(user_id, action, payload)
                result = {"command": cmd, "target_kind": kind}
                steps.append({"step": action, "status": cmd["status"],
                              "proof": cmd.get("result")})
                status = cmd["status"]
            else:
                cmd = phone_control.enqueue(user_id, device_id, action,
                                            payload)
                result = {"command": cmd, "target_kind": kind}
                steps.append({"step": action, "status": cmd["status"],
                              "proof": "queued on paired companion; "
                                       "follow up by command id"})
                status = cmd["status"]
        elif action == "browser_navigate":
            url = str(args.get("url") or "")
            if not url:
                raise UnifiedError("browser_navigate needs args.url")
            plan = [{"device": "virtual_computer",
                     "step": "start_session+navigate", "url": url}]
            session = vr.start_session(
                user_id, terminal_allowed=owner_or_local,
                x11_allowed=owner_or_local,
                browser_allowed=owner_or_local)
            live = vr.get_session(user_id, session["id"])
            browser = live.navigate(url)
            result = {"session_id": session["id"], "browser": {
                k: v for k, v in browser.items() if k != "text"} | {
                    "text_excerpt": browser["text"][:500]}}
            steps.append({
                "step": "navigate",
                "status": "done" if (browser["fetched"]
                                     or browser.get("gui_running"))
                          else "blocked",
                "proof": (f"HTTP {browser['status']}, "
                          f"{len(browser['text'])} chars fetched"
                          if browser["fetched"] else
                          browser["error"] or "recorded, not fetched")})
            status = steps[-1]["status"]
        elif action == "terminal_input":
            plan = [{"device": "virtual_computer",
                     "step": "terminal_input"}]
            session = vr.start_session(
                user_id, terminal_allowed=owner_or_local,
                x11_allowed=owner_or_local,
                browser_allowed=owner_or_local)
            live = vr.get_session(user_id, session["id"])
            live.terminal_write(str(args.get("text") or ""))
            time.sleep(0.3)
            result = {"session_id": session["id"],
                      "terminal_tail": live.terminal_text(30)}
            steps.append({"step": "terminal_input", "status": "done",
                          "proof": "written to the real PTY; tail "
                                   "is live scrollback"})
        elif action == "screenshot":
            plan = [{"device": "virtual_computer", "step": "frame"}]
            session = vr.start_session(
                user_id, terminal_allowed=owner_or_local,
                x11_allowed=owner_or_local,
                browser_allowed=owner_or_local)
            live = vr.get_session(user_id, session["id"])
            frame = live.render()
            result = {"session_id": session["id"],
                      "frame_url": "/api/devices/virtual/computer/"
                                   f"runtime/{session['id']}/frame.png",
                      "frame_sha256": frame.sha256(),
                      "width": frame.width, "height": frame.height,
                      "view": live.view}
            steps.append({"step": "frame", "status": "done",
                          "proof": "sha256 of the actual pixel buffer"})
        elif action == "efootball_division":
            kind, device_id = _pick_phone_target(user_id, target)
            plan = [{"device": kind, "step": "open eFootball"},
                    {"device": kind, "step": "await screen observation"},
                    {"device": kind,
                     "step": "tap Division only after observation + "
                             "confirmation"},
                    {"device": kind, "step": "stop before match"}]
            workflow = vd.efootball_division_workflow(
                user_id,
                target_device_id=device_id if kind == "physical_phone"
                else None)
            result = {"workflow": workflow, "target_kind": kind,
                      "independent_play": False}
            steps.append({"step": "workflow", "status": workflow["status"],
                          "proof": workflow.get("result")})
            status = workflow["status"]
        elif action == "efootball_analyze":
            plan = [{"device": "vision", "step": "analyze_observation"}]
            analysis = efootball_vision.analyze_observation(
                labels=args.get("labels") or [],
                elements=args.get("elements") or [],
                screen=args.get("screen"))
            result = {"analysis": analysis,
                      "study": efootball_vision.study(analysis)}
            steps.append({"step": "analyze", "status": "done",
                          "proof": analysis["screen_state"]})
    except vd.PermissionRequired as exc:
        status = "blocked"
        result = {"error": str(exc), "missing_permissions": exc.missing}
        steps.append({"step": action, "status": "blocked",
                      "proof": str(exc)})
    except (vd.VirtualDeviceError, phone_control.PhoneControlError,
            vr.Blocked, vr.RuntimeError_, UnifiedError) as exc:
        status = "blocked"
        result = {"error": str(exc),
                  "blockers": getattr(exc, "blockers", [str(exc)])}
        steps.append({"step": action, "status": "blocked",
                      "proof": str(exc)})

    run_id = uuid.uuid4().hex
    record = {"id": run_id, "action": action, "target": target,
              "intent": (intent or "")[:500], "plan": plan,
              "steps": steps, "status": status, "result": result,
              "parse_note": parse_note, "created_at": time.time()}
    _ensure()
    with connect() as c:
        c.execute(
            "INSERT INTO unified_agent_runs(id,user_id,action,target,"
            "intent,plan,result,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (run_id, str(user_id), action, target, record["intent"],
             json.dumps(plan, ensure_ascii=False),
             json.dumps({"steps": steps, "result": result},
                        ensure_ascii=False, default=str),
             status, record["created_at"], record["created_at"]))
    return record


def list_runs(user_id, limit=20) -> list[dict]:
    _ensure()
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM unified_agent_runs WHERE user_id=? "
            "ORDER BY created_at DESC LIMIT ?",
            (str(user_id), max(1, min(int(limit), 100)))).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["plan"] = json.loads(item["plan"] or "[]")
        item["result"] = json.loads(item["result"] or "{}")
        out.append(item)
    return out
