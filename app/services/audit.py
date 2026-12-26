"""Append-only audit log.

Every decision the executor and the approval gate make is written here. There is
no update or delete path on purpose: the log is the record of what happened.

Writes are serialised and each row is chained to the row before it, so the log is
one straight line: a reader can tell that no row was inserted, removed or edited
after the fact.
"""

import contextlib
import hashlib
import json
import threading

from .. import config
from ..db import connect, database_id
from . import envelope
from .secrets import redact

MAX_DETAIL = 500


def _aad(action, actor, tool, task_id, step_id, approval_id) -> bytes:
    """Bind a sealed value to this database and to its own row's identity."""
    return f"{database_id()}|{action}|{actor}|{tool}|{task_id}|{step_id}|{approval_id}".encode("utf-8")
GENESIS = "genesis"

# One writer at a time inside this process; BEGIN IMMEDIATE keeps other
# processes out, so two writers can never chain to the same predecessor.
_WRITE_LOCK = threading.Lock()


class AuditChainError(Exception):
    """Raised when the log is not a valid chain, so a new row is refused."""


class WritesFrozen(Exception):
    """Raised when a write arrives while a redaction is in progress."""


# A redaction is only meaningful if nothing appends to the log while it runs.
_FREEZE = threading.Lock()
_freeze_depth = 0


def _frozen() -> bool:
    with _FREEZE:
        return _freeze_depth > 0


@contextlib.contextmanager
def freeze_writes():
    """Stop new audit writes while a redaction is recorded.

    The freeze takes the write lock, so a writer already inside finishes before
    the redaction starts, and every writer that arrives during it is refused
    instead of quietly landing in the middle of it.
    """
    global _freeze_depth
    with _FREEZE:
        _freeze_depth += 1
    _WRITE_LOCK.acquire()
    try:
        yield
    finally:
        _WRITE_LOCK.release()
        with _FREEZE:
            _freeze_depth -= 1


def _check_tail(conn) -> None:
    """Refuse to append to a chain that is already broken.

    Adding a row to a broken chain would hide the break behind a new, valid link.
    """
    rows = conn.execute(
        "SELECT id, prev_hash, row_hash, actor, action, tool, task_id, step_id, "
        "approval_id, args_hash, decision, outcome, detail "
        "FROM audit_log ORDER BY id DESC LIMIT 2"
    ).fetchall()
    if not rows:
        return
    last = rows[0]
    if not last["row_hash"]:
        raise AuditChainError(f"audit row {last['id']} has no hash; refusing to append")
    expected = _row_hash(last["prev_hash"], last["actor"], last["action"], last["tool"], last["task_id"],
                         last["step_id"], last["approval_id"], last["args_hash"], last["decision"],
                         last["outcome"], last["detail"])
    if expected != last["row_hash"]:
        raise AuditChainError(f"audit row {last['id']} does not match its hash; refusing to append")
    if len(rows) > 1 and last["prev_hash"] != rows[1]["row_hash"]:
        raise AuditChainError(
            f"audit row {last['id']} does not follow row {rows[1]['id']}; refusing to append"
        )


def _row_hash(prev_hash, actor, action, tool, task_id, step_id, approval_id, args_hash, decision, outcome, detail) -> str:
    payload = json.dumps(
        [prev_hash, actor, action, tool, task_id, step_id, approval_id, args_hash, decision, outcome, detail],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def record(
    action: str,
    *,
    actor: str = "system",
    tool: str | None = None,
    task_id: int | None = None,
    step_id: int | None = None,
    approval_id: int | None = None,
    args_hash: str | None = None,
    decision: str | None = None,
    outcome: str | None = None,
    detail: str | None = None,
) -> int:
    if _frozen():
        raise WritesFrozen("audit writes are frozen while a redaction is recorded")
    text = redact((detail or "")[:MAX_DETAIL]) or None
    if text and config.AUDIT_ENCRYPTION:
        text = envelope.seal(text, _aad(action, actor, tool, task_id, step_id, approval_id))
    with _WRITE_LOCK:
        conn = connect()
        try:
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE")
            _check_tail(conn)
            last = conn.execute("SELECT row_hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
            prev_hash = (last["row_hash"] if last and last["row_hash"] else GENESIS)
            row_hash = _row_hash(
                prev_hash, actor, action, tool, task_id, step_id, approval_id, args_hash, decision, outcome, text
            )
            cur = conn.execute(
                "INSERT INTO audit_log(actor, action, tool, task_id, step_id, approval_id, args_hash, decision, outcome, detail, prev_hash, row_hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (actor, action, tool, task_id, step_id, approval_id, args_hash, decision, outcome, text, prev_hash, row_hash),
            )
            row_id = cur.lastrowid
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:  # noqa: BLE001 - a failed rollback must not hide the error
                pass
            raise
        finally:
            conn.close()
    if config.AUDIT_ANCHOR_EVERY and row_id % config.AUDIT_ANCHOR_EVERY == 0:
        try:
            from . import anchor  # local import: anchor reads this module's table

            anchor.record_checkpoint()
        except Exception as exc:  # noqa: BLE001
            if config.ANCHOR_FAIL_CLOSED:
                # A checkpoint that cannot be written means the chain is no
                # longer anchored, so the write it belongs to does not stand.
                raise AuditChainError(f"the checkpoint could not be anchored: {exc}") from None
    return row_id


def backfill() -> int:
    """Give rows written before the chain existed their place in it.

    Only a leading run of rows without a hash is filled: those are the rows that
    predate the chain. A row without a hash that sits after a hashed row is not
    history, it is a hole — filling it would re-sign whatever was edited there,
    so it is left exactly as found and reported.
    """
    with _WRITE_LOCK:
        conn = connect()
        try:
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT * FROM audit_log ORDER BY id ASC").fetchall()
            if not rows:
                conn.execute("COMMIT")
                return 0
            hashed = [row["id"] for row in rows if row["row_hash"]]
            first_hashed_id = hashed[0] if hashed else None
            if first_hashed_id is not None:
                holes = [row["id"] for row in rows if not row["row_hash"] and row["id"] > first_hashed_id]
                if holes:
                    conn.execute("ROLLBACK")
                    return -1
            filled = 0
            prev = GENESIS
            for row in rows:
                if row["row_hash"]:
                    prev = row["row_hash"]
                    continue
                expected = _row_hash(
                    prev, row["actor"], row["action"], row["tool"], row["task_id"], row["step_id"],
                    row["approval_id"], row["args_hash"], row["decision"], row["outcome"], row["detail"],
                )
                conn.execute(
                    "UPDATE audit_log SET prev_hash=?, row_hash=? WHERE id=?",
                    (prev, expected, row["id"]),
                )
                prev = expected
                filled += 1
            conn.execute("COMMIT")
            return filled
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:  # noqa: BLE001
                pass
            raise
        finally:
            conn.close()


def list_entries(limit: int = 50, tool: str | None = None, decision: str | None = None) -> list[dict]:
    query = "SELECT * FROM audit_log"
    clauses = []
    params: list = []
    if tool:
        clauses.append("tool=?")
        params.append(tool)
    if decision:
        clauses.append("decision=?")
        params.append(decision)
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    with connect() as c:
        rows = c.execute(query, params).fetchall()
    entries = []
    for row in rows:
        entry = dict(row)
        entry["erased"] = False
        if envelope.is_sealed(entry.get("detail")):
            try:
                entry["detail"] = envelope.open_sealed(
                    entry["detail"],
                    _aad(entry["action"], entry["actor"], entry["tool"], entry["task_id"],
                         entry["step_id"], entry["approval_id"]),
                )
            except Exception:  # noqa: BLE001 - a destroyed key is a normal state
                entry["detail"] = None
                entry["erased"] = True
        entries.append(entry)
    return entries


def verify_chain(limit: int | None = None):
    """Recompute the whole chain and require it to be one straight line.

    Every row must hash to its stored value and must name the hash of the row
    immediately before it. A fork, an insertion, a deletion or an edit all break
    one of those two rules.
    """
    with connect() as c:
        if limit is None:
            rows = c.execute("SELECT * FROM audit_log ORDER BY id ASC").fetchall()
        else:
            rows = c.execute("SELECT * FROM audit_log ORDER BY id ASC LIMIT ?", (int(limit),)).fetchall()
    prev = GENESIS
    previous_id = None
    for row in rows:
        if not row["row_hash"]:
            return False, f"audit row {row['id']} has no hash"
        expected = _row_hash(
            prev, row["actor"], row["action"], row["tool"], row["task_id"], row["step_id"],
            row["approval_id"], row["args_hash"], row["decision"], row["outcome"], row["detail"],
        )
        if row["row_hash"] != expected:
            return False, f"audit row {row['id']} does not match its own hash"
        if row["prev_hash"] != prev:
            return False, f"audit row {row['id']} does not follow row {previous_id}"
        prev = row["row_hash"]
        previous_id = row["id"]
    return True, f"{len(rows)} audit rows verified"


def count() -> int:
    with connect() as c:
        return c.execute("SELECT COUNT(*) AS n FROM audit_log").fetchone()["n"]
