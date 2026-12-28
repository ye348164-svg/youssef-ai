"""The human approval gate.

A tool marked "confirm" never runs on its own. The executor writes a pending
approval, and nothing happens until a person approves it. An approval:

* is bound to one tool and one exact set of arguments (their hash),
* is single use (consuming it flips the row atomically, so a replay or a race
  finds nothing to consume),
* expires after APPROVAL_TTL_HOURS.

The gate is enforced inside the executor, not in the API layer, so calling a
tool endpoint directly does not bypass it.
"""

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone

from .. import config, lessons, lessons_text
from ..db import connect
from ..services import audit

PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
EXPIRED = "expired"
CONSUMED = "consumed"
# A task that was cancelled takes its open approvals with it: an approval whose
# task no longer runs must never authorise the effect it was granted for.
CANCELED = "canceled"
_DECISIONS = (APPROVED, REJECTED)


class ApprovalError(Exception):
    """Raised when an approval cannot authorise the requested operation."""


def args_hash(tool: str, args: dict) -> str:
    """Stable fingerprint of a tool call. Changing any argument changes the hash."""
    payload = json.dumps(
        {"tool": tool or "", "args": args or {}},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# Columns added after the first version of the table. They are added on first
# use instead of in a migration step, so an existing database keeps working and
# nothing has to be rebuilt to start recording what a person actually saw.
_EXTRA_COLUMNS = (
    ("preview", "preview TEXT NOT NULL DEFAULT ''"),
    ("preview_hash", "preview_hash TEXT NOT NULL DEFAULT ''"),
    ("tier", "tier TEXT NOT NULL DEFAULT ''"),
)
_COLUMNS_READY = False
_COLUMNS_LOCK = __import__("threading").Lock()


def ensure_columns() -> None:
    """Add the preview columns once per process, idempotently."""
    global _COLUMNS_READY
    if _COLUMNS_READY:
        return
    with _COLUMNS_LOCK:
        if _COLUMNS_READY:
            return
        with connect() as c:
            existing = {row["name"] for row in c.execute("PRAGMA table_info(approvals)")}
            for name, ddl in _EXTRA_COLUMNS:
                if name not in existing:
                    c.execute(f"ALTER TABLE approvals ADD COLUMN {ddl}")
        _COLUMNS_READY = True


def _parse_time(value: str):
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _decorate(row):
    if row is None:
        return None
    data = dict(row)
    raw = data.get("args")
    try:
        data["args"] = json.loads(raw) if raw else {}
    except (TypeError, json.JSONDecodeError):
        data["args"] = {}
    created = _parse_time(data.get("created_at") or "")
    expired = False
    # An approval ages from the moment it was requested: a request approved days
    # ago is still expired, not a standing permission.
    if data.get("status") in (PENDING, APPROVED) and created is not None:
        expired = datetime.now(timezone.utc) - created > timedelta(hours=config.APPROVAL_TTL_HOURS)
    data["expired"] = expired
    data["used"] = bool(data.get("consumed_at"))
    return data


def create(
    task_id,
    step_id,
    tool,
    args,
    reason: str = "",
    requested_by: str = "agent",
    preview: str = "",
    preview_hash: str = "",
    tier: str = "",
):
    """Record a pending approval, together with the exact preview a person is shown.

    ``preview`` is the concrete description of this one call (the real path, the
    real command, the real payload) and ``preview_hash`` binds the approval to
    that preview. The executor refuses to spend the approval on a call whose
    preview no longer matches.
    """
    ensure_columns()
    from ..users import current_user_id

    fingerprint = args_hash(tool, args)
    with connect() as c:
        cur = c.execute(
            "INSERT INTO approvals(task_id, step_id, tool, args, args_hash, reason, status, preview, preview_hash, tier, user_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task_id, step_id, tool, json.dumps(args or {}, ensure_ascii=False), fingerprint,
                reason or "", PENDING, preview or "", preview_hash or "", tier or "", current_user_id(),
            ),
        )
        approval_id = cur.lastrowid
    audit.record(
        "approval.create",
        actor=requested_by,
        tool=tool,
        task_id=task_id,
        step_id=step_id,
        approval_id=approval_id,
        args_hash=fingerprint,
        decision=PENDING,
        outcome="requested",
        detail=reason,
    )
    return get(approval_id)


def get(approval_id):
    ensure_columns()
    with connect() as c:
        row = c.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
    return _decorate(row)


def for_step(step_id):
    if step_id is None:
        return None
    with connect() as c:
        row = c.execute(
            "SELECT * FROM approvals WHERE step_id=? ORDER BY id DESC LIMIT 1", (step_id,)
        ).fetchone()
    return _decorate(row)


def list_all(status: str | None = None, limit: int = 50):
    ensure_columns()
    from ..users import current_user_id

    query = "SELECT * FROM approvals WHERE user_id IS ?"
    params: list = [current_user_id()]
    if status:
        query += " AND status=?"
        params.append(status)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    with connect() as c:
        rows = c.execute(query, params).fetchall()
    return [_decorate(row) for row in rows]


def for_task(task_id):
    """Every approval of one task, whoever is asking.

    get_task used to filter the caller's newest 500 approvals, so a
    task's approval vanished from its own view once the account had
    500 newer ones (and for any caller who was not the owner).
    """
    ensure_columns()
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM approvals WHERE task_id=? ORDER BY id",
            (task_id,)).fetchall()
    return [_decorate(row) for row in rows]


def pending_for_task(task_id):
    with connect() as c:
        row = c.execute(
            "SELECT * FROM approvals WHERE task_id=? AND status=? ORDER BY id DESC LIMIT 1",
            (task_id, PENDING),
        ).fetchone()
    return _decorate(row)


def decide(approval_id, status: str, decided_by: str = "user", note: str = ""):
    """Approve or reject a pending approval. Returns the approval afterwards."""
    approval, _won = decide_once(approval_id, status, decided_by, note)
    return approval


def decide_once(approval_id, status: str, decided_by: str = "user", note: str = ""):
    """Approve or reject once, and say whether this caller is the one who did it.

    Returns ``(approval, won)``. ``won`` is True only for the caller whose update
    actually moved the row out of ``pending``. A second decision on the same
    approval returns the stored row and ``won=False``, so the endpoint that
    granted it can be the only one that hands the task to the worker: two
    approvals of one approval must not run the step twice.
    """
    if status not in _DECISIONS:
        raise ValueError(f"status must be one of {_DECISIONS}")
    current = get(approval_id)
    if current is None:
        return None, False
    if current["status"] != PENDING:
        return current, False
    if status == APPROVED and current.get("expired"):
        # The API checks this, but the chat-approval path did not: an
        # expired approval must not become "approved" (then unspendable,
        # with the task parked forever). Rejecting stays allowed.
        return current, False
    with connect() as c:
        cur = c.execute(
            "UPDATE approvals SET status=?, decided_by=?, note=?, decided_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status=?",
            (status, decided_by or "user", note or "", approval_id, PENDING),
        )
        won = cur.rowcount
    if won != 1:
        # Another decision (approve or reject) got there first, so do not log a
        # decision that did not happen.
        return get(approval_id), False
    updated = get(approval_id)
    audit.record(
        "approval.decide",
        actor=decided_by or "user",
        tool=current["tool"],
        task_id=current["task_id"],
        step_id=current["step_id"],
        approval_id=approval_id,
        args_hash=current.get("args_hash"),
        decision=status,
        outcome="recorded",
        detail=note,
    )
    if status == REJECTED:
        # A person saying no is a correction: it becomes a lesson, so the same
        # call is not proposed again as if nothing had happened. It is a hint,
        # not a rule, until it repeats or the person confirms it.
        from ..services.secrets import redact

        trigger, correct = lessons_text.approval_rejected(current["tool"])
        lessons.safe_capture(
            trigger,
            correct,
            wrong=redact(note or "")[:200],
            source_kind="approval_rejected",
            source_ref=f"approval:{approval_id}",
        )
    return updated, True


def cancel_for_task(task_id, actor: str = "user", note: str = "the task was canceled") -> int:
    """Withdraw every approval of a cancelled task that has not been spent yet.

    Both pending approvals and approvals that were approved but not yet executed
    are withdrawn: a person's yes to a step of a task that has since been
    cancelled is not a licence to run it later.
    """
    if task_id is None:
        return 0
    with connect() as c:
        rows = c.execute(
            "SELECT id, tool, step_id FROM approvals WHERE task_id=? AND status IN (?,?) "
            "AND consumed_at IS NULL",
            (task_id, PENDING, APPROVED),
        ).fetchall()
        ids = [row["id"] for row in rows]
        for row in rows:
            c.execute(
                "UPDATE approvals SET status=?, decided_by=?, note=?, decided_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status IN (?,?) AND consumed_at IS NULL",
                (CANCELED, actor, note, row["id"], PENDING, APPROVED),
            )
    for row in rows:
        audit.record(
            "approval.cancel",
            actor=actor,
            tool=row["tool"],
            task_id=task_id,
            step_id=row["step_id"],
            approval_id=row["id"],
            decision=CANCELED,
            outcome="withdrawn",
            detail=note,
        )
    return len(ids)


def _refuse(approval_id, tool, expected, approval, message: str, audit_it: bool = True):
    if audit_it:
        audit.record(
            "approval.consume",
            actor="executor",
            tool=tool,
            task_id=(approval or {}).get("task_id"),
            step_id=(approval or {}).get("step_id"),
            approval_id=approval_id,
            args_hash=expected,
            decision="deny",
            outcome="refused",
            detail=message,
        )
    raise ApprovalError(message)


def _validate(approval_id, tool: str, args: dict, task_id=None, step_id=None, audit_it: bool = True):
    """Every condition an approval must meet to authorise this exact call.

    Reading only: nothing is claimed or spent here, so a caller can ask "would
    this approval cover this call?" without burning it. consume() repeats the
    whole check inside the atomic claim, so this is a pre-flight, never the
    authority for the effect.
    """
    approval = get(approval_id)
    expected = args_hash(tool, args)

    if approval is None:
        _refuse(approval_id, tool, expected, approval, "approval not found", audit_it)
    if approval.get("used") or approval["status"] == CONSUMED:
        _refuse(approval_id, tool, expected, approval, "approval was already used", audit_it)
    if approval["status"] != APPROVED:
        _refuse(approval_id, tool, expected, approval, f"approval is {approval['status']}, not approved", audit_it)
    if approval["expired"]:
        _refuse(approval_id, tool, expected, approval, "approval expired", audit_it)
    if approval["tool"] != tool:
        _refuse(approval_id, tool, expected, approval, "approval is for a different tool", audit_it)
    if approval.get("args_hash") != expected:
        _refuse(approval_id, tool, expected, approval, "approval is for different arguments", audit_it)
    # Strict binding: the caller must name exactly the task and step the
    # approval was granted for. A caller that leaves them out does not match an
    # approval that has them, and vice versa.
    if approval.get("task_id") != task_id:
        _refuse(approval_id, tool, expected, approval, "approval belongs to a different task", audit_it)
    if approval.get("step_id") != step_id:
        _refuse(approval_id, tool, expected, approval, "approval belongs to a different step", audit_it)
    # A cancelled task cannot have its effect applied, however the approval was
    # obtained. This is checked here, at the execution boundary, so no endpoint
    # can route around it.
    if approval.get("task_id") is not None:
        with connect() as c:
            row = c.execute("SELECT status FROM tasks WHERE id=?", (approval["task_id"],)).fetchone()
        if row is not None and row["status"] == CANCELED:
            _refuse(approval_id, tool, expected, approval, "the task was canceled", audit_it)
    return approval, expected


def check(approval_id, tool: str, args: dict, task_id=None, step_id=None):
    """Would this approval cover this exact call? Raises ApprovalError if not.

    Used by the executor before it spends anything: an approval that does not
    match the call is refused, and the approval stays unspent so the call it was
    really granted for can still run.
    """
    ensure_columns()
    approval, _expected = _validate(approval_id, tool, args, task_id, step_id, audit_it=False)
    return approval


def consume(approval_id, tool: str, args: dict, task_id=None, step_id=None, claim_execution: bool = False):
    """Atomically spend an approval for exactly this tool call.

    Raises ApprovalError when the approval is missing, not approved, already
    used, expired, or was granted for a different tool or different arguments.
    Every refusal is audited, so the log shows one winner and why the others lost.
    """
    ensure_columns()
    approval, expected = _validate(approval_id, tool, args, task_id, step_id)

    def refuse(message: str):
        _refuse(approval_id, tool, expected, approval, message)

    try:
        with connect() as c:
            # Expiry is part of the claim, so an approval cannot expire between
            # the check above and this update.
            cur = c.execute(
                "UPDATE approvals SET status=?, consumed_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status=? AND consumed_at IS NULL "
                "AND created_at > datetime('now', ?) "
                # Same guard as above, repeated inside the atomic claim: a cancel
                # that lands between the check and this update still wins.
                "AND (task_id IS NULL OR (SELECT status FROM tasks WHERE tasks.id = approvals.task_id)"
                " IS NOT 'canceled')",
                (CONSUMED, approval_id, APPROVED, f"-{config.APPROVAL_TTL_HOURS} hours"),
            )
            claimed = cur.rowcount
            if claimed == 1 and claim_execution:
                # Same transaction as the claim: either the approval is spent and
                # its execution has started, or neither happened. A duplicate
                # execution row rolls the claim back instead of burning the
                # approval.
                c.execute(
                    "INSERT INTO executions(approval_id, tool, args_hash, status) VALUES (?, ?, ?, 'started')",
                    (approval_id, tool, expected),
                )
    except sqlite3.IntegrityError:
        raise ApprovalError("this approval was already used to run the tool once") from None
    except sqlite3.Error as exc:
        # A locked database under contention is a refusal, never a retry loop.
        refuse(f"approval could not be claimed: {exc}")
        return None

    if claimed != 1:
        refuse("approval was already used")

    audit.record(
        "approval.consume",
        actor="executor",
        tool=tool,
        task_id=approval["task_id"],
        step_id=approval["step_id"],
        approval_id=approval_id,
        args_hash=expected,
        decision=CONSUMED,
        outcome="consumed",
    )
    return get(approval_id)


def expire_stale():
    """Mark pending approvals older than the TTL as expired. Returns the count.

    Deliberately NOT user-scoped: list_all() filters to the current
    account, so at boot (no account) every public user's stale approval
    survived, and one user's list call never expired another's.
    """
    ensure_columns()
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM approvals WHERE status=? "
            "AND created_at <= datetime('now', ?) ORDER BY id LIMIT 500",
            (PENDING, f"-{config.APPROVAL_TTL_HOURS} hours"),
        ).fetchall()
    count = 0
    for approval in [_decorate(row) for row in rows]:
        if approval["expired"]:
            with connect() as c:
                c.execute(
                    "UPDATE approvals SET status=?, decided_at=CURRENT_TIMESTAMP WHERE id=? AND status=?",
                    (EXPIRED, approval["id"], PENDING),
                )
            audit.record(
                "approval.expire",
                actor="system",
                tool=approval["tool"],
                task_id=approval["task_id"],
                step_id=approval["step_id"],
                approval_id=approval["id"],
                decision=EXPIRED,
                outcome="expired",
            )
            count += 1
    return count
