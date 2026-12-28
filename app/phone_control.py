"""Phone control protocol: server -> the owner's own Android companion app.

The user asked X AI to drive *his* phone with his permission: open
TikTok, open eFootball, open WhatsApp, go to a person and send a message.
That needs a companion Android app with an Accessibility Service the owner
enables explicitly and can revoke at any moment. This module is the server
half of that protocol; the companion app itself is NOT built or verified
here (no Android toolchain in this environment) and nothing here claims
otherwise. See docs/phone-control.md.

Safety rules baked into the protocol:

* Pairing is by a short-lived code the signed-in owner generates; the
  device gets its own token, stored only as a hash, revocable per device.
* Every command is signed (HMAC) and expires in two minutes; a replayed or
  stale command is worthless.
* Sensitive actions (sending a message, typing into another app) wait in
  ``awaiting_confirmation`` until the owner confirms that exact action.
  Opening an app or pressing back/home is not sensitive.
* A kill switch (``stop_all``) cancels every pending command and blocks new
  ones until the owner turns control back on.
* Every step is written to an audit list the owner can read.
* No game automation: opening a game and navigating its menus is allowed;
  playing a competitive match for the user is not implemented, on purpose.
"""

import hashlib
import hmac
import json
import secrets
import time
import uuid

from . import config
from .db import connect

PAIRING_TTL_SECONDS = 600
COMMAND_TTL_SECONDS = 120

# Friendly names the owner actually says, to Android packages. An unknown
# name is passed through as a label for the companion to resolve on-device;
# a package-looking string is used as-is.
KNOWN_APPS = {
    "tiktok": "com.zhiliaoapp.musically",
    "تيك توك": "com.zhiliaoapp.musically",
    "تيكتوك": "com.zhiliaoapp.musically",
    "whatsapp": "com.whatsapp",
    "واتساب": "com.whatsapp",
    "efootball": "jp.konami.pesam",
    "اي فوتبول": "jp.konami.pesam",
    "youtube": "com.google.android.youtube",
    "يوتيوب": "com.google.android.youtube",
    "telegram": "org.telegram.messenger",
    "تليجرام": "org.telegram.messenger",
    "instagram": "com.instagram.android",
    "انستجرام": "com.instagram.android",
    "facebook": "com.facebook.katana",
    "فيسبوك": "com.facebook.katana",
    "messenger": "com.facebook.orca",
    "ماسنجر": "com.facebook.orca",
    "chrome": "com.android.chrome",
    "كروم": "com.android.chrome",
    "gmail": "com.google.android.gm",
    "maps": "com.google.android.apps.maps",
    "spotify": "com.spotify.music",
    "netflix": "com.netflix.mediaclient",
    "x": "com.twitter.android",
    "snapchat": "com.snapchat.android",
    "capcut": "com.lemon.lvoverseas",
    "roblox": "com.roblox.client",
    "pubg": "com.tencent.ig",
    "free fire": "com.dts.freefireth",
    "minecraft": "com.mojang.minecraftpe",
    "الإعدادات": "com.android.settings",
}

COMMAND_TYPES = ("open_app", "tap_text", "type_text", "back", "home", "send_message", "observe_screen", "scroll")
# Actions that change something in another app in the owner's name.
# tap_text belongs here: tapping a labelled control can confirm a
# purchase, send, delete or grant a permission, so it waits for the
# owner's confirmation of that exact tap like typing/sending do.
SENSITIVE = ("send_message", "type_text", "tap_text", "observe_screen", "scroll")


class PhoneControlError(Exception):
    pass


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _now() -> float:
    return time.time()


def _ensure() -> None:
    with connect() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS phone_pairings(
                code_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                expires_at REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS phone_devices(
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL,
                token_hash TEXT NOT NULL, created_at REAL NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0, last_seen REAL);
            CREATE TABLE IF NOT EXISTS phone_commands(
                id TEXT PRIMARY KEY, device_id TEXT NOT NULL, user_id TEXT NOT NULL,
                type TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
                created_at REAL NOT NULL, expires_at REAL NOT NULL,
                result TEXT);
            CREATE TABLE IF NOT EXISTS phone_audit(
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
                event TEXT NOT NULL, detail TEXT NOT NULL, at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS phone_killswitch(
                user_id TEXT PRIMARY KEY, stopped INTEGER NOT NULL DEFAULT 0);
            """
        )


def _audit(user_id: str, event: str, detail: str) -> None:
    with connect() as c:
        c.execute(
            "INSERT INTO phone_audit(user_id,event,detail,at) VALUES(?,?,?,?)",
            (user_id, event, detail[:300], _now()),
        )


def _sign(command_id: str, payload: dict, expires_at: float,
          device_token_hash: str = "") -> str:
    # Keyed by the device's own token hash (the companion knows its
    # token, so it can verify), plus the server session secret when set.
    # The old known-constant fallback made signatures forgeable by
    # anyone who read the source.
    secret = ((config.AUTH_SESSION_SECRET or "") + "\0"
              + (device_token_hash or "")).encode()
    if secret == b"\0":
        raise PhoneControlError("command signing is not configured")
    body = json.dumps(
        {"id": command_id, "payload": payload, "expires_at": expires_at},
        ensure_ascii=False, sort_keys=True,
    ).encode()
    return hmac.new(secret, body, hashlib.sha256).hexdigest()


def verify_signature(command_id: str, payload: dict, expires_at: float,
                     signature: str, device_token: str = "") -> bool:
    token_hash = _hash(device_token) if device_token else ""
    try:
        expected = _sign(command_id, payload, expires_at, token_hash)
    except PhoneControlError:
        return False
    return hmac.compare_digest(expected, signature or "")


def create_pairing(user_id: str) -> dict:
    """A 6-digit code, valid ten minutes, shown once to the owner."""
    _ensure()
    with connect() as c:
        # One live code per user: minting a new one kills the old ones,
        # so guessing surface never multiplies.
        c.execute(
            "UPDATE phone_pairings SET used=1 WHERE user_id=? AND used=0",
            (user_id,))
        # code_hash is the primary key and pairing looks a code up by
        # hash alone: INSERT OR REPLACE (the old code) let one user's
        # freshly minted code silently steal another user's identical
        # live code, pairing the second phone to the first account.
        # Mint until the code is unique among live pairings instead.
        for _attempt in range(20):
            code = f"{secrets.randbelow(1_000_000):06d}"
            clash = c.execute(
                "SELECT user_id FROM phone_pairings WHERE code_hash=? "
                "AND used=0 AND expires_at>=?",
                (_hash(code), _now())).fetchone()
            if clash is not None:
                continue
            c.execute(
                "INSERT OR REPLACE INTO phone_pairings(code_hash,user_id,expires_at,used) VALUES(?,?,?,0)",
                (_hash(code), user_id, _now() + PAIRING_TTL_SECONDS),
            )
            break
        else:
            raise PhoneControlError("معرفتش أعمل رمز إقران دلوقتي. حاول تاني.")
    _audit(user_id, "pairing_created", "رمز إقران جديد")
    return {"code": code, "expires_in_seconds": PAIRING_TTL_SECONDS}


def pair_device(code: str, name: str) -> dict:
    """The companion app trades the pairing code for its own device token."""
    _ensure()
    with connect() as c:
        row = c.execute(
            "SELECT * FROM phone_pairings WHERE code_hash=?", (_hash((code or "").strip()),)
        ).fetchone()
        if row is None or row["used"] or row["expires_at"] < _now():
            raise PhoneControlError("رمز الإقران غلط أو خلصت صلاحيته. اعمل رمز جديد.")
        # Atomic single use: a parallel request with the same code loses.
        claimed = c.execute(
            "UPDATE phone_pairings SET used=1 WHERE code_hash=? AND used=0 "
            "AND expires_at>=?", (row["code_hash"], _now())).rowcount
        if claimed != 1:
            raise PhoneControlError("رمز الإقران غلط أو خلصت صلاحيته. اعمل رمز جديد.")
        device_id = uuid.uuid4().hex
        token = secrets.token_urlsafe(32)
        c.execute(
            "INSERT INTO phone_devices(id,user_id,name,token_hash,created_at) VALUES(?,?,?,?,?)",
            (device_id, row["user_id"], (name or "تليفوني")[:80], _hash(token), _now()),
        )
    _audit(row["user_id"], "device_paired", name or "تليفوني")
    return {"device_id": device_id, "device_token": token}


def _device_by_token(token: str):
    _ensure()
    if not token:
        raise PhoneControlError("مفيش توكن جهاز.")
    with connect() as c:
        row = c.execute(
            "SELECT * FROM phone_devices WHERE token_hash=? AND revoked=0", (_hash(token),)
        ).fetchone()
    if row is None:
        raise PhoneControlError("الجهاز ده مش مقترن أو اتلغى.")
    return row


def list_devices(user_id: str) -> list[dict]:
    _ensure()
    with connect() as c:
        rows = c.execute(
            "SELECT id,name,created_at,revoked,last_seen FROM phone_devices WHERE user_id=?",
            (user_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def revoke_device(user_id: str, device_id: str) -> None:
    _ensure()
    with connect() as c:
        c.execute(
            "UPDATE phone_devices SET revoked=1 WHERE id=? AND user_id=?", (device_id, user_id)
        )
        c.execute(
            "UPDATE phone_commands SET status='cancelled' WHERE device_id=? AND status IN ('pending','awaiting_confirmation')",
            (device_id,),
        )
    _audit(user_id, "device_revoked", device_id)


def set_killswitch(user_id: str, stopped: bool) -> dict:
    """The big red button: cancel everything pending, block anything new."""
    _ensure()
    with connect() as c:
        c.execute(
            "INSERT INTO phone_killswitch(user_id,stopped) VALUES(?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET stopped=excluded.stopped",
            (user_id, 1 if stopped else 0),
        )
        if stopped:
            c.execute(
                "UPDATE phone_commands SET status='cancelled' WHERE user_id=? "
                "AND status IN ('pending','awaiting_confirmation')",
                (user_id,),
            )
    _audit(user_id, "killswitch_on" if stopped else "killswitch_off", "")
    return {"stopped": bool(stopped)}


def _stopped(user_id: str) -> bool:
    with connect() as c:
        row = c.execute(
            "SELECT stopped FROM phone_killswitch WHERE user_id=?", (user_id,)
        ).fetchone()
    return bool(row and row["stopped"])


def resolve_app(name: str) -> dict:
    raw = (name or "").strip()
    package = KNOWN_APPS.get(raw.lower()) or KNOWN_APPS.get(raw)
    if package:
        return {"app": raw, "package": package}
    if "." in raw and " " not in raw:
        return {"app": raw, "package": raw}
    return {"app": raw, "package": ""}  # companion resolves the label on-device


def enqueue(user_id: str, device_id: str, command_type: str, payload: dict) -> dict:
    _ensure()
    if command_type not in COMMAND_TYPES:
        raise PhoneControlError(f"أمر مش معروف: {command_type}")
    if _stopped(user_id):
        raise PhoneControlError("التحكم في التليفون موقوف بزر الإيقاف. شغّله الأول.")
    payload = dict(payload or {})
    if len(payload) > 20:
        raise PhoneControlError("بيانات الأمر كبيرة زيادة.")
    try:
        encoded = json.dumps(payload, ensure_ascii=False)
    except (TypeError, ValueError):
        raise PhoneControlError("بيانات الأمر مش صالحة.")
    if len(encoded.encode("utf-8")) > 8192:
        raise PhoneControlError("بيانات الأمر كبيرة زيادة (الحد 8KB).")
    if command_type in ("open_app", "send_message"):
        payload.update(resolve_app(str(payload.get("app") or "")))
    if command_type == "send_message" and not (payload.get("contact") and payload.get("text")):
        raise PhoneControlError("إرسال رسالة محتاج اسم الشخص ونص الرسالة.")
    with connect() as c:
        device = c.execute(
            "SELECT id FROM phone_devices WHERE id=? AND user_id=? AND revoked=0",
            (device_id, user_id),
        ).fetchone()
        if device is None:
            raise PhoneControlError("الجهاز ده مش مقترن بحسابك.")
        pending = c.execute(
            "SELECT COUNT(*) n FROM phone_commands WHERE device_id=? "
            "AND status IN ('pending','awaiting_confirmation','delivered') "
            "AND expires_at>=?", (device_id, _now())).fetchone()["n"]
        if pending >= 20:
            raise PhoneControlError(
                "فيه أوامر معلقة كتير للجهاز ده؛ استنى لما تخلص أو تلغي.")
        command_id = uuid.uuid4().hex
        expires = _now() + COMMAND_TTL_SECONDS
        status = "awaiting_confirmation" if command_type in SENSITIVE else "pending"
        c.execute(
            "INSERT INTO phone_commands(id,device_id,user_id,type,payload,status,created_at,expires_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (command_id, device_id, user_id, command_type,
             json.dumps(payload, ensure_ascii=False), status, _now(), expires),
        )
    _audit(user_id, "command_enqueued", f"{command_type} ({status})")
    return {"command_id": command_id, "status": status,
            "needs_confirmation": status == "awaiting_confirmation",
            "expires_at": expires}


def confirm(user_id: str, command_id: str, approve: bool) -> dict:
    _ensure()
    with connect() as c:
        row = c.execute(
            "SELECT * FROM phone_commands WHERE id=? AND user_id=?", (command_id, user_id)
        ).fetchone()
        if row is None:
            raise PhoneControlError("الأمر ده مش موجود.")
        if row["status"] != "awaiting_confirmation":
            raise PhoneControlError("الأمر ده مش مستني تأكيد.")
        if row["expires_at"] < _now():
            c.execute("UPDATE phone_commands SET status='expired' WHERE id=?", (command_id,))
            raise PhoneControlError("الأمر خلصت صلاحيته. ابعته تاني.")
        status = "pending" if approve else "cancelled"
        # Confirmation restarts the delivery window: confirming at
        # second 119 of 120 used to expire before the phone's next poll.
        claimed = c.execute(
            "UPDATE phone_commands SET status=?, expires_at=? WHERE id=? "
            "AND user_id=? AND status='awaiting_confirmation' "
            "AND expires_at>=?",
            (status,
             _now() + COMMAND_TTL_SECONDS if approve else row["expires_at"],
             command_id, user_id, _now())).rowcount
        if claimed != 1:
            raise PhoneControlError("الأمر ده مش مستني تأكيد.")
    _audit(user_id, "command_confirmed" if approve else "command_rejected", row["type"])
    return {"command_id": command_id, "status": status}


def command_status(user_id: str, command_id: str) -> dict | None:
    """Status/result of one of the user's commands, for a truthful reply."""
    _ensure()
    with connect() as c:
        c.execute(
            "UPDATE phone_commands SET status='expired' WHERE id=? "
            "AND user_id=? AND status IN "
            "('pending','awaiting_confirmation','delivered') "
            "AND expires_at<?", (command_id, user_id, _now()))
        row = c.execute(
            "SELECT status,result FROM phone_commands WHERE id=? AND user_id=?",
            (command_id, user_id),
        ).fetchone()
    return dict(row) if row else None


def poll(token: str) -> dict:
    """The companion asks for work. Only confirmed, unexpired commands go out."""
    device = _device_by_token(token)
    _ensure()
    with connect() as c:
        c.execute("UPDATE phone_devices SET last_seen=? WHERE id=?", (_now(), device["id"]))
        # Delivered-but-unacked commands expire too: a phone that died
        # after polling must not leave a command 'delivered' forever.
        c.execute(
            "UPDATE phone_commands SET status='expired' WHERE device_id=? "
            "AND status IN ('pending','awaiting_confirmation','delivered') "
            "AND expires_at<?",
            (device["id"], _now()),
        )
        rows = c.execute(
            "SELECT * FROM phone_commands WHERE device_id=? AND status='pending' "
            "ORDER BY created_at", (device["id"],),
        ).fetchall()
        commands = []
        for row in rows:
            # Atomic claim: two concurrent polls must not both deliver
            # (and the phone must not execute) the same command twice.
            claimed = c.execute(
                "UPDATE phone_commands SET status='delivered' WHERE id=? "
                "AND status='pending' AND expires_at>=?",
                (row["id"], _now())).rowcount
            if claimed != 1:
                continue
            payload = json.loads(row["payload"])
            commands.append({
                "id": row["id"], "type": row["type"], "payload": payload,
                "expires_at": row["expires_at"],
                "signature": _sign(row["id"], payload, row["expires_at"],
                                   device["token_hash"]),
            })
    return {"commands": commands, "stopped": _stopped(device["user_id"])}


def ack(token: str, command_id: str, ok: bool, detail: str = "") -> dict:
    device = _device_by_token(token)
    _ensure()
    with connect() as c:
        # Only a delivered command can be acked, exactly once: a replayed
        # or forged ack cannot rewrite done/failed/cancelled history.
        claimed = c.execute(
            "UPDATE phone_commands SET status=?, result=? WHERE id=? "
            "AND device_id=? AND status='delivered' AND expires_at>=?",
            ("done" if ok else "failed", (detail or "")[:300],
             command_id, device["id"], _now()),
        ).rowcount
    if claimed != 1:
        raise PhoneControlError("الأمر ده مش في حالة تسمح بالتأكيد.")
    _audit(device["user_id"], "command_done" if ok else "command_failed", command_id)
    return {"ok": True}


def audit_list(user_id: str, limit: int = 50) -> list[dict]:
    _ensure()
    with connect() as c:
        rows = c.execute(
            "SELECT event,detail,at FROM phone_audit WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user_id, max(1, min(limit, 200))),
        ).fetchall()
    return [dict(r) for r in rows]
