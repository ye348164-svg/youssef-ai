"""The tool audit log: what this thing actually did, for any past day.

Every call the executor sees is written here exactly once, whether it ran, was
refused, timed out, or is still waiting for a human. A row carries the tool, its
permission tier, a hash of the arguments next to a readable copy of them, the
decision, who made it, how long the call took, its exit status, and a hash of the
result. The row is what makes "what did this do on Tuesday" a query instead of an
act of faith.

Two properties are deliberate:

* it survives a restart, because it is a table in the same SQLite database the
  rest of the application already trusts;
* it is chained, like the main audit log: each row hashes the row before it, so a
  deleted or edited row breaks verification instead of quietly disappearing.
"""

import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone

from ..db import connect
from ..services.secrets import redact

TABLE = "tool_calls"
MAX_ARGS_TEXT = 4000
MAX_ERROR_TEXT = 1000

# Decisions, in the words the log uses.
RAN = "ran"
REFUSED = "refused"
AWAITING_APPROVAL = "awaiting_approval"
DRY_RUN = "dry_run"
FAILED = "failed"

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    call_id TEXT NOT NULL UNIQUE,
    tool TEXT NOT NULL,
    tier TEXT NOT NULL DEFAULT '',
    args_hash TEXT NOT NULL DEFAULT '',
    args TEXT NOT NULL DEFAULT '',
    decision TEXT NOT NULL,
    decided_by TEXT,
    reason TEXT,
    approval_id INTEGER,
    task_id INTEGER,
    step_id INTEGER,
    actor TEXT,
    duration_ms INTEGER,
    exit_status TEXT,
    result_hash TEXT,
    result_bytes INTEGER,
    error TEXT,
    prev_hash TEXT,
    row_hash TEXT
);
CREATE INDEX IF NOT EXISTS tool_calls_day ON {TABLE}(day);
CREATE INDEX IF NOT EXISTS tool_calls_tool ON {TABLE}(tool, day);
CREATE INDEX IF NOT EXISTS tool_calls_decision ON {TABLE}(decision, day);
"""

_READY = False
_LOCK = threading.Lock()
_WRITE_LOCK = threading.Lock()
GENESIS = "genesis"


def ensure_table() -> None:
    global _READY
    if _READY:
        return
    with _LOCK:
        if _READY:
            return
        with connect() as c:
            c.executescript(_SCHEMA)
        _READY = True


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def _canonical(value) -> str:
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return str(value)


def _digest(value) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _row_hash(prev_hash, ts, call_id, tool, tier, args_hash, args, decision, decided_by,
              reason, approval_id, task_id, step_id, actor, duration_ms, exit_status,
              result_hash, result_bytes, error) -> str:
    payload = json.dumps(
        [prev_hash, ts, call_id, tool, tier, args_hash, args, decision, decided_by, reason,
         approval_id, task_id, step_id, actor, duration_ms, exit_status, result_hash,
         result_bytes, error],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def new_call_id() -> str:
    return uuid.uuid4().hex


def record(
    *,
    tool: str,
    tier: str = "",
    args: dict | None = None,
    args_hash: str = "",
    decision: str,
    exit_status: str | None = None,
    actor: str = "api",
    decided_by: str | None = None,
    reason: str | None = None,
    approval_id: int | None = None,
    task_id: int | None = None,
    step_id: int | None = None,
    duration_ms: int | None = None,
    result=None,
    error: str | None = None,
    call_id: str | None = None,
) -> dict:
    """Append one row. Returns the row as it was written."""
    ensure_table()
    moment = _now()
    ts = _stamp(moment)
    day = moment.strftime("%Y-%m-%d")
    call_id = call_id or new_call_id()
    readable = redact(_canonical(args if isinstance(args, dict) else {"args": args}))[:MAX_ARGS_TEXT]
    err = redact((error or "")[:MAX_ERROR_TEXT]) or None
    result_hash = None if result is None else _digest(result)
    try:
        result_bytes = len(_canonical(result).encode("utf-8")) if result is not None else None
    except Exception:  # noqa: BLE001 - a result that cannot be measured is still a result
        result_bytes = None
    values = {
        "ts": ts,
        "day": day,
        "call_id": call_id,
        "tool": tool or "",
        "tier": tier or "",
        "args_hash": args_hash or "",
        "args": readable,
        "decision": decision,
        "decided_by": decided_by,
        "reason": (reason or "")[:MAX_ERROR_TEXT] or None,
        "approval_id": approval_id,
        "task_id": task_id,
        "step_id": step_id,
        "actor": actor,
        "duration_ms": duration_ms,
        "exit_status": exit_status,
        "result_hash": result_hash,
        "result_bytes": result_bytes,
        "error": err,
    }
    with _WRITE_LOCK:
        conn = connect()
        try:
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE")
            last = conn.execute(f"SELECT row_hash FROM {TABLE} ORDER BY id DESC LIMIT 1").fetchone()
            prev_hash = (last["row_hash"] if last and last["row_hash"] else GENESIS)
            row_hash = _row_hash(
                prev_hash, ts, call_id, values["tool"], values["tier"], values["args_hash"],
                values["args"], values["decision"], values["decided_by"], values["reason"],
                values["approval_id"], values["task_id"], values["step_id"], values["actor"],
                values["duration_ms"], values["exit_status"], values["result_hash"],
                values["result_bytes"], values["error"],
            )
            cur = conn.execute(
                f"INSERT INTO {TABLE}(ts, day, call_id, tool, tier, args_hash, args, decision, "
                "decided_by, reason, approval_id, task_id, step_id, actor, duration_ms, "
                "exit_status, result_hash, result_bytes, error, prev_hash, row_hash) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (ts, day, call_id, values["tool"], values["tier"], values["args_hash"],
                 values["args"], values["decision"], values["decided_by"], values["reason"],
                 values["approval_id"], values["task_id"], values["step_id"], values["actor"],
                 values["duration_ms"], values["exit_status"], values["result_hash"],
                 values["result_bytes"], values["error"], prev_hash, row_hash),
            )
            values["id"] = cur.lastrowid
            conn.execute("COMMIT")
        except sqlite3.Error:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()
    values["prev_hash"] = prev_hash
    values["row_hash"] = row_hash
    return values


def entries(day: str | None = None, tool: str | None = None, decision: str | None = None,
            call_id: str | None = None, approval_id: int | None = None,
            limit: int = 100) -> list[dict]:
    """Read the log, newest first. A day is a UTC date, ``YYYY-MM-DD``."""
    ensure_table()
    query = f"SELECT * FROM {TABLE}"
    clauses: list[str] = []
    params: list = []
    if day:
        clauses.append("day=?")
        params.append(str(day))
    if tool:
        clauses.append("tool=?")
        params.append(tool)
    if decision:
        clauses.append("decision=?")
        params.append(decision)
    if call_id:
        clauses.append("call_id=?")
        params.append(call_id)
    if approval_id is not None:
        clauses.append("approval_id=?")
        params.append(int(approval_id))
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 1000)))
    with connect() as c:
        rows = c.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def summary(day: str | None = None) -> dict:
    """Counts per decision and per tool, for one day or for everything."""
    ensure_table()
    clause = " WHERE day=?" if day else ""
    params = (str(day),) if day else ()
    with connect() as c:
        by_decision = c.execute(
            f"SELECT decision, COUNT(*) AS n FROM {TABLE}{clause} GROUP BY decision ORDER BY decision",
            params,
        ).fetchall()
        by_tool = c.execute(
            f"SELECT tool, decision, COUNT(*) AS n FROM {TABLE}{clause} GROUP BY tool, decision "
            "ORDER BY tool, decision",
            params,
        ).fetchall()
        total = c.execute(f"SELECT COUNT(*) AS n FROM {TABLE}{clause}", params).fetchone()["n"]
    return {
        "day": day,
        "total": total,
        "by_decision": {row["decision"]: row["n"] for row in by_decision},
        "by_tool": [dict(row) for row in by_tool],
    }


def verify_chain(limit: int | None = None) -> tuple[bool, str]:
    """Recompute the chain. A deleted or edited row breaks it."""
    ensure_table()
    with connect() as c:
        if limit is None:
            rows = c.execute(f"SELECT * FROM {TABLE} ORDER BY id ASC").fetchall()
        else:
            rows = c.execute(f"SELECT * FROM {TABLE} ORDER BY id ASC LIMIT ?", (int(limit),)).fetchall()
    prev = GENESIS
    previous_id = None
    for row in rows:
        if not row["row_hash"]:
            return False, f"tool call {row['id']} has no hash"
        expected = _row_hash(
            prev, row["ts"], row["call_id"], row["tool"], row["tier"], row["args_hash"],
            row["args"], row["decision"], row["decided_by"], row["reason"], row["approval_id"],
            row["task_id"], row["step_id"], row["actor"], row["duration_ms"],
            row["exit_status"], row["result_hash"], row["result_bytes"], row["error"],
        )
        if row["row_hash"] != expected:
            return False, f"tool call {row['id']} does not match its own hash"
        if row["prev_hash"] != prev:
            return False, f"tool call {row['id']} does not follow call {previous_id}"
        prev = row["row_hash"]
        previous_id = row["id"]
    return True, f"{len(rows)} tool calls verified"


def count() -> int:
    ensure_table()
    with connect() as c:
        return c.execute(f"SELECT COUNT(*) AS n FROM {TABLE}").fetchone()["n"]
