"""Multi-device state: a virtual computer and a virtual phone per user.

Honest scope, by design:

* **Virtual computer** = the user's existing isolated workspace on this
  server (files, code sessions, browser-session state), persisted in
  SQLite so it survives restarts/snapshot restore. It is not a VM and
  has no graphical desktop/browser rendering on the free server; web
  fetching still goes through the explicitly-activated web tools, and
  code execution still goes through the approval-gated shell tool.
* **Virtual phone** = a persisted *state model* (installed-app list,
  current app, permission flags, command queue with follow-up status).
  It is NOT Android UI emulation: no screen is rendered, no tap/type/
  send is performed inside a real app, and commands that would need
  that end ``blocked`` with the reason instead of pretending.
* **Physical phone** stays ``app.phone_control`` (paired companion).
  Commands may target either; the registry lists both kinds apart.

eFootball: opening the app and *planning* Division navigation is a
screen-vision workflow gated on explicit control + screen-vision
permission. No tap is queued until a screen observation actually
contains the target label, every tap still needs its own confirmation,
and match play itself is never automated or claimed.
"""

from __future__ import annotations

import json
import time
import uuid
from urllib.parse import urlparse

from . import config, phone_control
from .db import connect

COMMAND_TTL_SECONDS = 600
SESSION_KINDS = ("browser", "code", "workspace")
MAX_STATE_BYTES = 16_384

DEFAULT_INSTALLED_APPS = [
    "eFootball", "TikTok", "WhatsApp", "YouTube", "Telegram",
    "Instagram", "Facebook", "Chrome", "Gmail", "Settings",
]

BLOCKERS = {
    "virtual_computer": [
        "no graphical desktop or rendered browser on the free server; "
        "browser sessions persist URL/history state only",
        "web fetching requires explicit WEB_ACCESS_ENABLED=1 (or "
        "EXTERNAL_PROVIDERS web) and uses the SSRF-safe web tools",
        "code execution requires human approval of the exact command "
        "(owner-only on the public server)",
    ],
    "virtual_phone": [
        "state model only: no Android UI emulation, no rendered screen",
        "tap/type/send inside a real app are blocked, never simulated "
        "as done",
        "screen capture/vision needs the paired physical companion; "
        "the virtual phone has no screen source",
    ],
}


class VirtualDeviceError(Exception):
    pass


class PermissionRequired(VirtualDeviceError):
    def __init__(self, missing):
        self.missing = list(missing)
        super().__init__(
            "permission required: " + ", ".join(self.missing))


def _now() -> float:
    return time.time()


def _ensure() -> None:
    with connect() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS virtual_devices(
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                kind TEXT NOT NULL, name TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT '{}',
                permissions TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL, updated_at REAL NOT NULL,
                last_seen REAL, revoked INTEGER NOT NULL DEFAULT 0);
            CREATE UNIQUE INDEX IF NOT EXISTS virtual_devices_one_per_kind
                ON virtual_devices(user_id, kind) WHERE revoked=0;
            CREATE TABLE IF NOT EXISTS virtual_sessions(
                id TEXT PRIMARY KEY, device_id TEXT NOT NULL,
                user_id TEXT NOT NULL, kind TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'active',
                created_at REAL NOT NULL, updated_at REAL NOT NULL,
                last_seen REAL);
            CREATE INDEX IF NOT EXISTS virtual_sessions_user
                ON virtual_sessions(user_id, status, updated_at);
            CREATE TABLE IF NOT EXISTS virtual_commands(
                id TEXT PRIMARY KEY, device_id TEXT NOT NULL,
                user_id TEXT NOT NULL, type TEXT NOT NULL,
                payload TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL, result TEXT,
                created_at REAL NOT NULL, expires_at REAL NOT NULL,
                updated_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS virtual_commands_user
                ON virtual_commands(user_id, created_at);
            """
        )


def _loads(raw, default):
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, type(default)) else default
    except (TypeError, ValueError):
        return default


def _check_state_size(state) -> dict:
    if not isinstance(state, dict):
        raise VirtualDeviceError("state must be an object")
    if len(json.dumps(state, ensure_ascii=False).encode()) > MAX_STATE_BYTES:
        raise VirtualDeviceError("state is too large (16KB max)")
    return state


def _device_view(row) -> dict:
    device = dict(row)
    device["state"] = _loads(device.pop("state"), {})
    device["permissions"] = _loads(device.pop("permissions"), {})
    device["virtual"] = True
    device["emulation"] = False
    device["blockers"] = BLOCKERS.get("virtual_" + device["kind"], [])
    return device


def ensure_devices(user_id: str) -> dict:
    """The user's virtual computer + virtual phone, created once."""
    _ensure()
    defaults = {
        "computer": ("Virtual Computer", {
            "workspace": "isolated per-user workspace on this server",
            "graphical_desktop": False,
        }, {}),
        "phone": ("Virtual Phone", {
            "installed_apps": list(DEFAULT_INSTALLED_APPS),
            "current_app": None,
            "screen": None,
            "ui_emulation": False,
        }, {"control_enabled": False, "screen_vision_enabled": False}),
    }
    out = {}
    with connect() as c:
        for kind, (name, state, permissions) in defaults.items():
            row = c.execute(
                "SELECT * FROM virtual_devices WHERE user_id=? AND kind=? "
                "AND revoked=0", (user_id, kind)).fetchone()
            if row is None:
                device_id = f"v{kind}-{uuid.uuid4().hex[:16]}"
                try:
                    c.execute(
                        "INSERT INTO virtual_devices(id,user_id,kind,name,"
                        "state,permissions,created_at,updated_at,last_seen) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (device_id, user_id, kind, name,
                         json.dumps(state, ensure_ascii=False),
                         json.dumps(permissions), _now(), _now(), _now()))
                except Exception:
                    pass  # concurrent create; re-read below
                row = c.execute(
                    "SELECT * FROM virtual_devices WHERE user_id=? "
                    "AND kind=? AND revoked=0", (user_id, kind)).fetchone()
            out[kind] = _device_view(row)
    return out


def registry(user_id: str) -> dict:
    devices = ensure_devices(user_id)
    physical = [d for d in phone_control.list_devices(user_id)
                if not d.get("revoked")]
    return {
        "virtual_computer": devices["computer"],
        "virtual_phone": devices["phone"],
        "physical_phones": physical,
        "note": ("virtual devices are persisted state on this server; "
                 "the virtual phone is not Android UI emulation and "
                 "the virtual computer has no graphical desktop"),
    }


def get_device(user_id: str, kind: str) -> dict:
    if kind not in ("computer", "phone"):
        raise VirtualDeviceError("unknown virtual device kind")
    return ensure_devices(user_id)[kind]


def _save_device(user_id: str, kind: str, *, state=None,
                 permissions=None) -> dict:
    device = get_device(user_id, kind)
    new_state = _check_state_size(state) if state is not None \
        else device["state"]
    new_permissions = permissions if permissions is not None \
        else device["permissions"]
    with connect() as c:
        c.execute(
            "UPDATE virtual_devices SET state=?, permissions=?, "
            "updated_at=?, last_seen=? WHERE id=? AND user_id=?",
            (json.dumps(new_state, ensure_ascii=False),
             json.dumps(new_permissions), _now(), _now(),
             device["id"], user_id))
    return get_device(user_id, kind)


def update_phone(user_id: str, *, control_enabled=None,
                 screen_vision_enabled=None, installed_apps=None) -> dict:
    """Explicit permission flags + installed-app state for the vphone."""
    device = get_device(user_id, "phone")
    permissions = dict(device["permissions"])
    if control_enabled is not None:
        permissions["control_enabled"] = bool(control_enabled)
    if screen_vision_enabled is not None:
        permissions["screen_vision_enabled"] = bool(screen_vision_enabled)
    state = dict(device["state"])
    if installed_apps is not None:
        if not isinstance(installed_apps, list) or len(installed_apps) > 100:
            raise VirtualDeviceError("installed_apps must be a list (<=100)")
        state["installed_apps"] = [
            str(app).strip()[:80] for app in installed_apps
            if str(app).strip()]
    return _save_device(user_id, "phone", state=state,
                        permissions=permissions)


def _require_permissions(user_id: str, *names: str) -> dict:
    device = get_device(user_id, "phone")
    missing = [name for name in names
               if not device["permissions"].get(name)]
    if missing:
        raise PermissionRequired(missing)
    return device


# ------------------------------------------------------- computer sessions
def _validate_session_state(kind: str, state: dict) -> dict:
    state = _check_state_size(dict(state or {}))
    if kind == "browser":
        url = str(state.get("current_url") or "").strip()
        if url:
            state["current_url"] = _validate_url(url)
        history = state.get("history") or []
        if not isinstance(history, list) or len(history) > 100:
            raise VirtualDeviceError("browser history must be a list (<=100)")
        state["history"] = [_validate_url(str(u)) for u in history if u]
    if kind in ("code", "workspace"):
        path = str(state.get("cwd") or state.get("path") or "").strip()
        if path:
            from .tools.sandbox import resolve_path
            from .tools.base import ToolError

            try:
                resolve_path(path)
            except ToolError as exc:
                raise VirtualDeviceError(str(exc))
            state["cwd"] = path
    return state


def _validate_url(url: str) -> str:
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname \
            or parsed.username or parsed.password:
        raise VirtualDeviceError(
            "url must be http(s) without embedded credentials")
    return parsed.geturl()[:2048]


def create_session(user_id: str, kind: str, title: str = "",
                   state: dict | None = None) -> dict:
    if kind not in SESSION_KINDS:
        raise VirtualDeviceError(
            f"session kind must be one of {SESSION_KINDS}")
    computer = get_device(user_id, "computer")
    clean = _validate_session_state(kind, state or {})
    session_id = uuid.uuid4().hex
    with connect() as c:
        c.execute(
            "INSERT INTO virtual_sessions(id,device_id,user_id,kind,title,"
            "state,status,created_at,updated_at,last_seen) "
            "VALUES(?,?,?,?,?,?,'active',?,?,?)",
            (session_id, computer["id"], user_id, kind,
             (title or "")[:120], json.dumps(clean, ensure_ascii=False),
             _now(), _now(), _now()))
    return get_session(user_id, session_id)


def _session_view(row) -> dict:
    session = dict(row)
    session["state"] = _loads(session.pop("state"), {})
    return session


def list_sessions(user_id: str, kind: str | None = None) -> list[dict]:
    _ensure()
    query = ("SELECT * FROM virtual_sessions WHERE user_id=? "
             "AND status='active'")
    params: list = [user_id]
    if kind:
        query += " AND kind=?"
        params.append(kind)
    query += " ORDER BY updated_at DESC LIMIT 100"
    with connect() as c:
        rows = c.execute(query, params).fetchall()
    return [_session_view(r) for r in rows]


def get_session(user_id: str, session_id: str) -> dict | None:
    _ensure()
    with connect() as c:
        row = c.execute(
            "SELECT * FROM virtual_sessions WHERE id=? AND user_id=?",
            (session_id, user_id)).fetchone()
    return _session_view(row) if row else None


def update_session(user_id: str, session_id: str, *,
                   title=None, state=None, heartbeat=False) -> dict | None:
    session = get_session(user_id, session_id)
    if session is None or session["status"] != "active":
        return None
    new_state = session["state"]
    if state is not None:
        merged = {**session["state"], **(state or {})}
        new_state = _validate_session_state(session["kind"], merged)
    with connect() as c:
        c.execute(
            "UPDATE virtual_sessions SET title=?, state=?, updated_at=?, "
            "last_seen=? WHERE id=? AND user_id=? AND status='active'",
            ((title[:120] if title is not None else session["title"]),
             json.dumps(new_state, ensure_ascii=False),
             _now(), _now(), session_id, user_id))
    return get_session(user_id, session_id)


def close_session(user_id: str, session_id: str) -> bool:
    _ensure()
    with connect() as c:
        cur = c.execute(
            "UPDATE virtual_sessions SET status='closed', updated_at=? "
            "WHERE id=? AND user_id=? AND status='active'",
            (_now(), session_id, user_id))
    return cur.rowcount == 1


def navigate_browser(user_id: str, session_id: str, url: str) -> dict:
    """Record a browser navigation intent in the persisted session.

    No page is rendered or fetched here: fetching is the explicitly
    activated, SSRF-safe web tool's job. The response says which.
    """
    session = get_session(user_id, session_id)
    if session is None or session["kind"] != "browser" \
            or session["status"] != "active":
        raise VirtualDeviceError("browser session not found")
    clean_url = _validate_url(url)
    state = dict(session["state"])
    history = list(state.get("history") or [])
    if state.get("current_url"):
        history.append(state["current_url"])
    state["history"] = history[-100:]
    state["current_url"] = clean_url
    web_enabled = bool(config.WEB_ACCESS_ENABLED
                       or config.external_service_enabled("web"))
    state["last_navigation"] = {
        "url": clean_url, "at": _now(),
        "fetched": False,
        "status": "ready_for_web_tool" if web_enabled
        else "blocked_explicit_activation",
    }
    updated = update_session(user_id, session_id, state=state)
    return {
        "session": updated,
        "fetched": False,
        "rendered": False,
        "web_access_enabled": web_enabled,
        "blocker": None if web_enabled else
        "WEB_ACCESS_ENABLED=1 (or EXTERNAL_PROVIDERS=web) is required "
        "before any page is fetched; nothing was fetched or rendered",
    }


# ---------------------------------------------------------- computer files
def computer_files(user_id: str, path: str = "") -> dict:
    """List the caller's virtual-computer workspace (sandbox rules)."""
    from .tools.sandbox import resolve_path, workspace_root
    from .tools.base import ToolError

    get_device(user_id, "computer")
    root = workspace_root()
    try:
        target = root if not (path or "").strip() else resolve_path(path)
    except ToolError as exc:
        raise VirtualDeviceError(str(exc))
    if not target.is_dir():
        raise VirtualDeviceError("not a directory")
    entries = []
    for child in sorted(target.iterdir(), key=lambda p: p.name)[:200]:
        if child.is_symlink():
            continue
        entries.append({
            "name": child.name,
            "path": child.relative_to(root).as_posix(),
            "kind": "directory" if child.is_dir() else "file",
            "bytes": child.stat().st_size if child.is_file() else None,
        })
    return {"path": target.relative_to(root).as_posix()
            if target != root else "", "entries": entries}


def computer_read_file(user_id: str, path: str,
                       limit: int = 65536) -> dict:
    import os as _os

    from .tools.sandbox import open_file, resolve_path, workspace_root
    from .tools.base import ToolError

    get_device(user_id, "computer")
    root = workspace_root()
    try:
        target = resolve_path(path)
        relative = target.relative_to(root).as_posix()
        fd = open_file(root, relative, _os.O_RDONLY)
    except Exception:
        raise VirtualDeviceError("file not found")
    try:
        data = _os.read(fd, max(1, min(int(limit), 262144)) + 1)
    finally:
        _os.close(fd)
    truncated = len(data) > max(1, min(int(limit), 262144))
    return {"path": relative,
            "content": data[:max(1, min(int(limit), 262144))]
            .decode("utf-8", "replace"),
            "truncated": truncated}


# ------------------------------------------------------------ phone commands
def _command_view(row) -> dict:
    command = dict(row)
    command["payload"] = _loads(command.pop("payload"), {})
    command["command_id"] = command["id"]
    return command


def _insert_command(user_id, device_id, command_type, payload, status,
                    result=None) -> dict:
    _ensure()
    command_id = uuid.uuid4().hex
    with connect() as c:
        c.execute(
            "INSERT INTO virtual_commands(id,device_id,user_id,type,payload,"
            "status,result,created_at,expires_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (command_id, device_id, user_id, command_type,
             json.dumps(payload or {}, ensure_ascii=False), status, result,
             _now(), _now() + COMMAND_TTL_SECONDS, _now()))
    return get_command(user_id, command_id)


def get_command(user_id: str, command_id: str) -> dict | None:
    _ensure()
    with connect() as c:
        c.execute(
            "UPDATE virtual_commands SET status='expired', updated_at=? "
            "WHERE id=? AND user_id=? AND status IN "
            "('pending','awaiting_confirmation','awaiting_screen') "
            "AND expires_at<?", (_now(), command_id, user_id, _now()))
        row = c.execute(
            "SELECT * FROM virtual_commands WHERE id=? AND user_id=?",
            (command_id, user_id)).fetchone()
    return _command_view(row) if row else None


def list_commands(user_id: str, limit: int = 50) -> list[dict]:
    _ensure()
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM virtual_commands WHERE user_id=? "
            "ORDER BY created_at DESC LIMIT ?",
            (user_id, max(1, min(int(limit), 200)))).fetchall()
    return [_command_view(r) for r in rows]


def enqueue_virtual_phone(user_id: str, command_type: str,
                          payload: dict | None = None) -> dict:
    """Queue/apply a command on the virtual phone (state only)."""
    if command_type not in phone_control.COMMAND_TYPES:
        raise VirtualDeviceError(f"unknown command: {command_type}")
    device = _require_permissions(user_id, "control_enabled")
    payload = dict(payload or {})
    if len(json.dumps(payload, ensure_ascii=False).encode()) > 8192:
        raise VirtualDeviceError("command payload too large (8KB)")
    if command_type in phone_control.SENSITIVE:
        return _insert_command(
            user_id, device["id"], command_type, payload,
            "awaiting_confirmation",
            "sensitive action: explicit confirmation required; the "
            "virtual phone still cannot perform it inside a real app")
    state = dict(device["state"])
    if command_type == "open_app":
        resolved = phone_control.resolve_app(str(payload.get("app") or ""))
        installed = [a.lower() for a in state.get("installed_apps") or []]
        if resolved["app"].lower() not in installed \
                and resolved["package"] not in installed:
            return _insert_command(
                user_id, device["id"], command_type,
                {**payload, **resolved}, "failed",
                f"{resolved['app']} is not in the virtual phone's "
                "installed-app list")
        state["current_app"] = resolved["app"]
        state["screen"] = None  # no rendered screen exists to show
        _save_device(user_id, "phone", state=state)
        return _insert_command(
            user_id, device["id"], command_type, {**payload, **resolved},
            "done",
            "virtual state updated (current_app); no Android UI was "
            "emulated or opened")
    if command_type == "home":
        state["current_app"] = None
        _save_device(user_id, "phone", state=state)
    return _insert_command(
        user_id, device["id"], command_type, payload, "done",
        "virtual state updated; no Android UI was emulated")


def confirm_virtual_command(user_id: str, command_id: str,
                            approve: bool) -> dict:
    command = get_command(user_id, command_id)
    if command is None:
        raise VirtualDeviceError("command not found")
    if command["status"] != "awaiting_confirmation":
        raise VirtualDeviceError("command is not awaiting confirmation")
    if not approve:
        status, result = "cancelled", "rejected by the user"
    elif command["type"] == "workflow_efootball_division":
        status, result = (
            "blocked",
            "no screen source: the virtual phone renders no screen, so "
            "Division cannot be located or tapped; pair the physical "
            "phone and supply a screen observation instead")
    else:
        status, result = (
            "blocked",
            "confirmed, but the virtual phone has no Android UI "
            "emulation, so this was not performed inside any real app")
    with connect() as c:
        claimed = c.execute(
            "UPDATE virtual_commands SET status=?, result=?, updated_at=? "
            "WHERE id=? AND user_id=? AND status='awaiting_confirmation' "
            "AND expires_at>=?",
            (status, result, _now(), command_id, user_id, _now())).rowcount
    if claimed != 1:
        raise VirtualDeviceError("command is not awaiting confirmation")
    return get_command(user_id, command_id)


# --------------------------------------------------------- eFootball workflow
def efootball_division_workflow(user_id: str, *,
                                target_device_id: str | None = None,
                                target_label: str = "Division") -> dict:
    """Plan open-eFootball -> Division navigation. Executes no tap.

    Requires explicit stored control + screen-vision permission. On the
    virtual phone the open step updates state and the workflow then
    waits for confirmation/screen proof it cannot obtain itself. On a
    paired physical phone the open command is queued and the workflow
    waits for a screen observation; only an observation containing the
    target label may queue a (separately confirmed) tap.
    """
    device = _require_permissions(
        user_id, "control_enabled", "screen_vision_enabled")
    label = (target_label or "Division").strip()[:80] or "Division"
    steps = [
        {"step": "open_app", "app": "eFootball", "status": "planned"},
        {"step": "capture_screen", "status": "awaiting_screen",
         "note": "screenshot/OCR labels must come from the paired "
                 "physical companion; no protection bypass, no "
                 "automation detection evasion"},
        {"step": "locate_label", "label": label, "status": "pending",
         "note": "tap is queued only if the observation contains it"},
        {"step": "tap_label", "label": label,
         "status": "awaiting_confirmation",
         "note": "sensitive: separate explicit confirmation"},
        {"step": "verify_screen", "status": "pending"},
        {"step": "stop_before_match", "status": "planned",
         "note": "navigation only; match play is not automated and "
                 "independent play is not claimed"},
    ]
    physical = None
    if target_device_id and target_device_id != device["id"]:
        physical = next(
            (d for d in phone_control.list_devices(user_id)
             if d["id"] == target_device_id and not d.get("revoked")),
            None)
        if physical is None:
            raise VirtualDeviceError(
                "target device is not your virtual or paired phone")
    if physical is not None:
        opened = phone_control.enqueue(
            user_id, physical["id"], "open_app", {"app": "eFootball"})
        steps[0]["status"] = opened["status"]
        steps[0]["command_id"] = opened["command_id"]
        command = _insert_command(
            user_id, physical["id"], "workflow_efootball_division",
            {"target_label": label, "steps": steps,
             "target_kind": "physical_phone"},
            "awaiting_screen",
            "eFootball open queued on the paired phone; waiting for a "
            "screen observation before any tap is queued")
    else:
        opened = enqueue_virtual_phone(
            user_id, "open_app", {"app": "eFootball"})
        steps[0]["status"] = opened["status"]
        steps[0]["command_id"] = opened["command_id"]
        command = _insert_command(
            user_id, device["id"], "workflow_efootball_division",
            {"target_label": label, "steps": steps,
             "target_kind": "virtual_phone"},
            "awaiting_confirmation",
            "virtual state opened eFootball; confirming cannot locate "
            "or tap Division without a real screen source")
    command["independent_play"] = False
    command["proof_required"] = (
        "a screen observation containing the target label, then a "
        "separately confirmed tap, then a verifying observation")
    return command


def submit_screen_observation(user_id: str, workflow_id: str,
                              labels: list) -> dict:
    """Accept observed screen labels; queue a confirmed tap only on proof.

    Labels are supplied by the companion/user (OCR/vision output). This
    server does not claim it captured or recognised the screen itself.
    """
    _require_permissions(user_id, "control_enabled",
                         "screen_vision_enabled")
    workflow = get_command(user_id, workflow_id)
    if workflow is None or workflow["type"] != "workflow_efootball_division":
        raise VirtualDeviceError("workflow not found")
    if workflow["status"] not in ("awaiting_screen",
                                  "awaiting_confirmation"):
        raise VirtualDeviceError(
            f"workflow is {workflow['status']}, not awaiting a screen")
    clean = [str(label).strip()[:120] for label in (labels or [])
             if str(label).strip()][:200]
    target = str(workflow["payload"].get("target_label") or "Division")
    # Screen understanding gates the workflow: an in-match or purchase
    # screen hard-stops it (no tap, no match automation, ban risk),
    # whatever label was being looked for.
    from . import efootball_vision

    analysis = efootball_vision.analyze_observation(
        labels=clean, target_label=target)
    found = analysis["target_found"]
    payload = dict(workflow["payload"])
    payload["last_observation_labels"] = clean
    payload["screen_analysis"] = {
        k: analysis[k] for k in ("screen_state", "recommended_action",
                                 "reason", "forbidden_elements",
                                 "independent_play")}
    if analysis["recommended_action"] == "stop":
        with connect() as c:
            c.execute(
                "UPDATE virtual_commands SET payload=?, status='blocked', "
                "result=?, updated_at=? WHERE id=? AND user_id=?",
                (json.dumps(payload, ensure_ascii=False),
                 "stopped by screen understanding: " + analysis["reason"],
                 _now(), workflow_id, user_id))
        return {"workflow": get_command(user_id, workflow_id),
                "target_found": found, "tap_command": None,
                "analysis": analysis}
    if not found:
        with connect() as c:
            c.execute(
                "UPDATE virtual_commands SET payload=?, result=?, "
                "updated_at=? WHERE id=? AND user_id=?",
                (json.dumps(payload, ensure_ascii=False),
                 f"target label {target!r} not in the observed screen; "
                 "no tap queued", _now(), workflow_id, user_id))
        return {"workflow": get_command(user_id, workflow_id),
                "target_found": False, "tap_command": None}
    if payload.get("target_kind") != "physical_phone":
        with connect() as c:
            c.execute(
                "UPDATE virtual_commands SET payload=?, status='blocked', "
                "result=?, updated_at=? WHERE id=? AND user_id=?",
                (json.dumps(payload, ensure_ascii=False),
                 "label observed, but the virtual phone has no UI to "
                 "tap; use the paired physical phone", _now(),
                 workflow_id, user_id))
        return {"workflow": get_command(user_id, workflow_id),
                "target_found": True, "tap_command": None}
    tap = phone_control.enqueue(
        user_id, workflow["device_id"], "tap_text", {"text": target})
    payload["tap_command_id"] = tap["command_id"]
    with connect() as c:
        c.execute(
            "UPDATE virtual_commands SET payload=?, "
            "status='awaiting_confirmation', result=?, updated_at=? "
            "WHERE id=? AND user_id=?",
            (json.dumps(payload, ensure_ascii=False),
             "target label observed; tap queued and awaiting its own "
             "explicit confirmation on the phone command",
             _now(), workflow_id, user_id))
    return {"workflow": get_command(user_id, workflow_id),
            "target_found": True, "tap_command": tap}
