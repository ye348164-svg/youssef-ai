"""The agent orchestrator: plan, run tools, stop at the approval gate.

A task moves through these states:
    running -> completed | failed | awaiting_approval | rejected | canceled

Only a sensitive step (destructive tier: sending/writing on the phone,
shell/code execution, paid/key video generation, deletion/overwriting)
stops at "awaiting_approval". Creating new files in the isolated workspace
runs directly. In a compound plan a failed non-sensitive step is reported
and the remaining independent steps still run; a step that depends on the
failed output is skipped, never fed a stale value. The final result is a
clean Arabic step report, never raw JSON.

A task can also be cancelled while it runs, and a task that ended badly can be
retried as a fresh attempt. Cancelling moves the task lease's fencing token
forward first, so a worker that is in the middle of a step loses the right to
write; the steps and the open approvals are marked cancelled in the same breath.
A retry never continues the old task: it creates a new one that points at it,
with its own steps and its own approvals, so a consumed approval is not reused.
"""

import json
import os
import re
import time
import uuid

from .. import config, lessons
from ..db import connect
from ..memory import add_memory
from ..services import audit
from ..tools.executor import ExecutionRequest, ToolExecutor
from ..tools.registry import build_default_registry
from . import approvals as approvals_store
from . import leases
from .planner import BasicPlanner
from .verify import verify_result
from .policy import DENY, REQUIRE_APPROVAL

MAX_LIST_NAMES = 20
TOKEN_RE = re.compile(r"\{\{\s*(?:prev|steps?\.(\d+)\.output)\s*\}\}")
MAX_TOKEN_OUTPUT = 20_000

QUEUED = "queued"
RUNNING = "running"
AWAITING = "awaiting_approval"
COMPLETED = "completed"
FAILED = "failed"
REJECTED = "rejected"
CANCELED = "canceled"
# Only a task that ended without finishing its work can be retried. Retrying a
# completed task would run its effects a second time, so it is refused.
RETRYABLE = (FAILED, REJECTED, CANCELED)
# A queued task is open: it can be cancelled before a worker ever picks it up.
OPEN_STATUSES = (QUEUED, RUNNING, AWAITING)


def _current_user():
    from ..users import current_user_id

    return current_user_id()


class TaskStateError(ValueError):
    """The task is not in a state where this action is allowed."""


class Orchestrator:
    def __init__(self, registry=None, planner=None, executor=None):
        self.registry = registry if registry is not None else build_default_registry()
        self.planner = planner if planner is not None else self._build_planner()
        # The orchestrator never runs a tool itself: every call goes through the
        # executor, which enforces policy and the approval gate.
        self.executor = executor if executor is not None else ToolExecutor(self.registry)
        # The name this process is known by while it holds a task lease.
        self.owner = f"worker-{os.getpid()}-{uuid.uuid4().hex[:8]}"

    @staticmethod
    def _build_planner():
        """The planner chosen by configuration, never one that silently downgrades."""
        if (config.AGENT_PLANNER or "basic") == "llm":
            from .llm_planner import LLMPlanner

            return LLMPlanner()
        return BasicPlanner()

    # ------------------------------------------------------------------ tasks
    def run(self, goal: str, max_steps: int | None = None, retry_of: int | None = None,
            attempt: int | None = None, parent_id: int | None = None,
            project_id: int | None = None) -> dict:
        text = (goal or "").strip()
        if not text:
            raise ValueError("goal is empty")
        limit = max(1, min(int(max_steps or config.AGENT_MAX_STEPS), config.AGENT_MAX_STEPS))
        try:
            steps = self.planner.plan(text, max_steps=limit)[:limit]
        except Exception as exc:  # noqa: BLE001 - a planner that cannot plan fails the task
            # Fail closed: no silent fallback to another planner, because a task
            # that looks planned but was not is worse than a task that stops.
            reason = f"the planner could not produce a valid plan ({type(exc).__name__})"
            with connect() as c:
                cur = c.execute(
                    "INSERT INTO tasks(goal, status, plan, error, retry_of, attempt, parent_id, project_id, user_id) "
                    "VALUES (?, ?, '[]', ?, ?, ?, ?, ?, ?)",
                    (text, FAILED, reason, retry_of, int(attempt or 1), parent_id, project_id, _current_user()),
                )
                task_id = cur.lastrowid
            audit.record(
                "plan.rejected",
                actor="agent",
                task_id=task_id,
                decision="deny",
                outcome="failed",
                detail=reason,
            )
            return self.get_task(task_id)
        with connect() as c:
            cur = c.execute(
                "INSERT INTO tasks(goal, status, plan, retry_of, attempt, parent_id, project_id, user_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    text,
                    RUNNING,
                    json.dumps([s.to_dict() for s in steps], ensure_ascii=False),
                    retry_of,
                    int(attempt or 1),
                    parent_id,
                    project_id,
                    _current_user(),
                ),
            )
            task_id = cur.lastrowid
            for step in steps:
                c.execute(
                    "INSERT INTO task_steps(task_id, step_index, action, tool, args, description, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'pending')",
                    (
                        task_id,
                        step.index,
                        step.action,
                        step.tool,
                        json.dumps(step.args, ensure_ascii=False),
                        step.description,
                    ),
                )
        return self._advance(task_id)

    def enqueue(self, goal: str, max_steps: int | None = None, retry_of: int | None = None,
                attempt: int | None = None, project_id: int | None = None) -> dict:
        """Write the task as queued and return at once.

        Nothing is planned and nothing runs here: the request that asks for the
        work is not the thing that does the work. The row is the queue, so a
        task that was queued when the process stopped is still queued when it
        starts again, and the worker picks it up then.
        """
        text = (goal or "").strip()
        if not text:
            raise ValueError("goal is empty")
        if project_id is not None:
            from ..projects import project_exists

            if not project_exists(project_id):
                raise ValueError(f"project {project_id} does not exist")
        user_id = _current_user()
        if user_id is not None:
            from ..users import tasks_today

            if tasks_today(user_id) >= config.USER_DAILY_TASK_LIMIT:
                raise ValueError(
                    f"daily task limit reached ({config.USER_DAILY_TASK_LIMIT}); try tomorrow"
                )
        limit = max(1, min(int(max_steps or config.AGENT_MAX_STEPS), config.AGENT_MAX_STEPS))
        with connect() as c:
            cur = c.execute(
                "INSERT INTO tasks(goal, status, plan, retry_of, attempt, max_steps, project_id, user_id) "
                "VALUES (?, ?, '[]', ?, ?, ?, ?, ?)",
                (text, QUEUED, retry_of, int(attempt or 1), limit, project_id, user_id),
            )
            task_id = cur.lastrowid
        audit.record(
            "task.enqueue",
            actor="api",
            task_id=task_id,
            decision=QUEUED,
            outcome="queued",
            detail=f"queued with a ceiling of {limit} step(s)",
        )
        return self.get_task(task_id)

    def _wake_parent(self, task):
        """A finished child hands its multi parent back to the queue."""
        if not task or not task.get("parent_id"):
            return task
        if task["status"] in (QUEUED, RUNNING):
            return task
        with connect() as c:
            c.execute(
                "UPDATE tasks SET status=?, updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND kind='multi' AND status IN ('awaiting_approval','running')",
                (QUEUED, task["parent_id"]),
            )
        return task

    def claim(self, task_id: int) -> bool:
        """Take a queued task into running, atomically. One worker wins."""
        with connect() as c:
            cur = c.execute(
                "UPDATE tasks SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status=?",
                (RUNNING, task_id, QUEUED),
            )
            return cur.rowcount == 1

    def advance_queued(self, task_id: int):
        """Plan a queued task if it has no plan, then run it as far as it goes.

        Returns the task, or None when this caller did not win the task (another
        worker claimed it first, or it is no longer queued).
        """
        task = self.get_task(task_id)
        if task is None:
            return None
        from ..tools.sandbox import set_workspace_user
        from ..users import set_current_user

        set_current_user(task.get("user_id"))
        set_workspace_user(task.get("user_id"))
        if task["status"] == QUEUED:
            if not self.claim(task_id):
                return None
            task = self.get_task(task_id)
        if task["status"] not in (RUNNING, AWAITING):
            return task
        if task.get("kind") == "multi":
            from .multi import advance_multi

            return advance_multi(self, task)
        if not task["steps"]:
            task = self._plan_into(task_id, task)
        if task["status"] not in (RUNNING, AWAITING):
            return self._wake_parent(task)
        return self._wake_parent(self._advance(task_id))

    def _plan_into(self, task_id: int, task: dict) -> dict:
        """Plan a task that is already in the queue, and store its steps once.

        A planner that cannot plan fails the task here, exactly as it does on the
        synchronous path: no silent fallback to another planner.
        """
        limit = max(1, min(int(task.get("max_steps") or config.AGENT_MAX_STEPS), config.AGENT_MAX_STEPS))
        try:
            steps = self.planner.plan(task["goal"], max_steps=limit)[:limit]
        except Exception as exc:  # noqa: BLE001 - a planner that cannot plan fails the task
            reason = f"the planner could not produce a valid plan ({type(exc).__name__})"
            with connect() as c:
                c.execute(
                    "UPDATE tasks SET status=?, error=?, updated_at=CURRENT_TIMESTAMP "
                    "WHERE id=? AND status IN ('queued','running')",
                    (FAILED, reason, task_id),
                )
            audit.record(
                "plan.rejected",
                actor="agent",
                task_id=task_id,
                decision="deny",
                outcome="failed",
                detail=reason,
            )
            return self.get_task(task_id)
        with connect() as c:
            # Store the plan once, and only if the task is still open:
            # a cancel (or a second planner) landing while planning must
            # not leave duplicate/orphan pending steps behind.
            existing = c.execute(
                "SELECT COUNT(*) AS n FROM task_steps WHERE task_id=?",
                (task_id,)).fetchone()["n"]
            if existing:
                return self.get_task(task_id)
            cur = c.execute(
                "UPDATE tasks SET plan=?, updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status IN ('queued','running','awaiting_approval')",
                (json.dumps([s.to_dict() for s in steps], ensure_ascii=False), task_id),
            )
            if cur.rowcount != 1:
                return self.get_task(task_id)
            for step in steps:
                c.execute(
                    "INSERT INTO task_steps(task_id, step_index, action, tool, args, description, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'pending')",
                    (
                        task_id,
                        step.index,
                        step.action,
                        step.tool,
                        json.dumps(step.args, ensure_ascii=False),
                        step.description,
                    ),
                )
        return self.get_task(task_id)

    def resume(self, task_id: int) -> dict:
        return self._advance(task_id)

    def requeue(self, task_id: int, actor: str = "api", reason: str = "") -> dict | None:
        """Hand a task back to the queue instead of running it in the caller.

        This is what the resume endpoint does. The task goes to `queued` and the
        worker continues it, so a request never waits for the plan to advance.

        Two states are refused, and both refusals are honest rather than
        cosmetic. A task that is not open has nothing to continue. A task a live
        worker still owns is already being run by somebody: queueing it again
        would be interference, not a resume.
        """
        task = self.get_task(task_id)
        if task is None:
            return None
        if task["status"] not in OPEN_STATUSES:
            raise TaskStateError(f"حالة المهمة {task['status']} ومش ممكن تكمل")
        if task_id in leases.live_task_ids():
            raise TaskStateError("العامل شغال على المهمة دي دلوقتي، فمش محتاجة استئناف")
        with connect() as c:
            cur = c.execute(
                "UPDATE tasks SET status=?, updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status IN ('running','awaiting_approval')",
                (QUEUED, task_id),
            )
            won = cur.rowcount == 1
        audit.record(
            "task.requeue",
            actor=actor,
            task_id=task_id,
            decision=QUEUED if won else "raced",
            outcome="queued" if won else "raced",
            detail=(reason or "resume requested")[:1000],
        )
        if not won:
            # The status moved between the read and this update (a cancel, a
            # worker finishing it). Report the task as it now is.
            return self.get_task(task_id)
        return self.get_task(task_id)

    def cancel(self, task_id: int, actor: str = "user", reason: str = "") -> dict | None:
        """Stop a running or paused task, safely, under the lease rules.

        The lease is revoked first: the fencing token goes up and the lease is
        left expired, so a worker that is mid-step fails its next ownership
        check instead of writing a result over a cancelled task. Then the task,
        its unfinished steps and its unspent approvals are marked cancelled.
        """
        task = self.get_task(task_id)
        if task is None:
            return None
        if task["status"] == CANCELED:
            # Stopping is idempotent: a double-tap, or a cancel request
            # retried after a network drop, gets the stopped task back
            # instead of an error about a state it asked for.
            return task
        if task["status"] not in OPEN_STATUSES:
            raise TaskStateError(f"حالة المهمة {task['status']} ومش ممكن تتلغي")

        token = leases.revoke(task_id, owner=f"cancel:{actor}")
        note = (reason or "canceled by the user").strip()[:1000]
        with connect() as c:
            cur = c.execute(
                "UPDATE tasks SET status=?, error=?, canceled_at=CURRENT_TIMESTAMP, "
                "updated_at=CURRENT_TIMESTAMP WHERE id=? AND status IN ('queued','running','awaiting_approval')",
                (CANCELED, note, task_id),
            )
            won = cur.rowcount == 1
            if won:
                c.execute(
                    "UPDATE task_steps SET status='canceled', updated_at=CURRENT_TIMESTAMP "
                    "WHERE task_id=? AND status IN ('pending','running','awaiting_approval')",
                    (task_id,),
                )
        withdrawn = approvals_store.cancel_for_task(task_id, actor=actor, note=note) if won else 0
        audit.record(
            "task.cancel",
            actor=actor,
            task_id=task_id,
            decision=CANCELED,
            outcome="canceled" if won else "raced",
            detail=f"{note} (fence {token}, {withdrawn} approval(s) withdrawn)",
        )
        return self.get_task(task_id)

    def _open_retry(self, task_id: int):
        """The still-open retry of this task, if one was already queued.

        A retry request repeated by a double-tap or a client retrying
        after a timeout must not queue a second copy of the same work:
        two attempts running the same goal can both apply its effects.
        """
        with connect() as c:
            row = c.execute(
                "SELECT id FROM tasks WHERE retry_of=? "
                "AND status IN ('queued','running','awaiting_approval') "
                "ORDER BY id DESC LIMIT 1",
                (task_id,),
            ).fetchone()
        return self.get_task(row["id"]) if row else None

    def _next_attempt(self, original: dict) -> int:
        with connect() as c:
            row = c.execute(
                "SELECT COALESCE(MAX(attempt), 0) AS top FROM tasks "
                "WHERE retry_of=?",
                (original["id"],),
            ).fetchone()
        return max(int(original.get("attempt") or 1), int(row["top"] or 0)) + 1

    def retry(self, task_id: int, actor: str = "user", max_steps: int | None = None) -> dict:
        """Start a fresh attempt at a task that failed, was rejected or was cancelled.

        The new task has its own row, its own steps and therefore its own
        approvals: an approval consumed by the old attempt cannot match a step
        of this one, because approvals are bound to an exact task and step.
        If a retry of this task is already open, that attempt is returned
        instead of starting a duplicate.
        """
        original = self.get_task(task_id)
        if original is None:
            raise LookupError("the task does not exist")
        if original["status"] not in RETRYABLE:
            raise TaskStateError(f"حالة المهمة {original['status']} ومش ممكن تتعاد")
        existing = self._open_retry(task_id)
        if existing is not None:
            return existing
        attempt = self._next_attempt(original)
        # The retry belongs to the original owner, whoever asked for it.
        from ..tools.sandbox import set_workspace_user
        from ..users import set_current_user

        previous_user = _current_user()
        token = set_current_user(original.get("user_id"))
        set_workspace_user(original.get("user_id"))
        try:
            fresh = self.run(original["goal"], max_steps=max_steps,
                             retry_of=task_id, attempt=attempt,
                             project_id=original.get("project_id"))
        finally:
            from ..users import _CURRENT_USER

            _CURRENT_USER.reset(token)
            set_workspace_user(previous_user)
        audit.record(
            "task.retry",
            actor=actor,
            task_id=fresh["id"] if fresh else None,
            decision="retry",
            outcome="created" if fresh else "failed",
            detail=f"retry of task {task_id} as attempt {attempt}",
        )
        return fresh

    def enqueue_retry(self, task_id: int, actor: str = "user", max_steps: int | None = None) -> dict:
        """Queue a fresh attempt at a task that failed, was rejected or was cancelled.

        This is what the API calls. It writes the row and returns: the planning
        and the steps happen in the worker, so a retry that takes a minute does
        not hold an HTTP request open. The new task has its own row, its own
        steps and therefore its own approvals, so an approval spent by the old
        attempt cannot match a step of this one.

        The open-retry check and the insert run in one immediate
        transaction, so two retry requests racing each other queue one
        attempt, not two; the second caller gets that same attempt back.
        """
        original = self.get_task(task_id)
        if original is None:
            raise LookupError("the task does not exist")
        if original["status"] not in RETRYABLE:
            raise TaskStateError(f"حالة المهمة {original['status']} ومش ممكن تتعاد")
        user_id = original.get("user_id")
        if user_id is not None:
            from ..users import tasks_today

            if tasks_today(user_id) >= config.USER_DAILY_TASK_LIMIT:
                raise ValueError(
                    f"daily task limit reached ({config.USER_DAILY_TASK_LIMIT}); try tomorrow"
                )
        project_id = original.get("project_id")
        if project_id is not None:
            from ..projects import project_exists

            if not project_exists(project_id):
                project_id = None  # the goal still retries; the dead link does not block it
        limit = max(1, min(int(max_steps or config.AGENT_MAX_STEPS),
                           config.AGENT_MAX_STEPS))
        conn = connect()
        try:
            conn.isolation_level = None
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id FROM tasks WHERE retry_of=? "
                "AND status IN ('queued','running','awaiting_approval') "
                "ORDER BY id DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            if row is not None:
                conn.execute("COMMIT")
                return self.get_task(row["id"])
            top = conn.execute(
                "SELECT COALESCE(MAX(attempt), 0) AS top FROM tasks "
                "WHERE retry_of=?",
                (task_id,),
            ).fetchone()["top"]
            attempt = max(int(original.get("attempt") or 1), int(top or 0)) + 1
            cur = conn.execute(
                "INSERT INTO tasks(goal, status, plan, retry_of, attempt, "
                "max_steps, project_id, user_id) "
                "VALUES (?, ?, '[]', ?, ?, ?, ?, ?)",
                (original["goal"], QUEUED, task_id, attempt, limit,
                 project_id, user_id),
            )
            fresh_id = cur.lastrowid
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:  # noqa: BLE001 - keep the original error
                pass
            raise
        finally:
            conn.close()
        fresh = self.get_task(fresh_id)
        audit.record(
            "task.retry",
            actor=actor,
            task_id=fresh_id,
            decision="retry",
            outcome="queued",
            detail=f"retry of task {task_id} as attempt {attempt}, queued for the worker",
        )
        return fresh

    def hand_off_after_approval(self, task_id: int, wait_seconds: float = 1.0,
                                reason: str = "approval granted") -> dict | None:
        """Give an approved task back to the queue, so the worker runs it.

        The approval endpoint must not run the plan: a post-approval step can be
        slow, and a request that waits for it is a request that times out. What
        this does is move the task from ``awaiting_approval`` to ``queued``,
        which is the only thing the worker picks up.

        The wait is bounded and covers one narrow window: an approval can be
        granted in the instant between the worker writing the approval row and
        the task being marked as waiting. Until the task is actually waiting,
        there is nothing to hand off, so this waits for it to arrive there and
        then hands it off. It never waits for the step to run.

        A task that was cancelled keeps its status: the conditional update does
        nothing, and the worker's claim will not match it either.
        """
        deadline = time.monotonic() + max(0.0, float(wait_seconds))
        while True:
            task = self.get_task(task_id)
            if task is None:
                return None
            if task["status"] == QUEUED:
                # Already handed off (or another approval of this task was).
                return task
            if task["status"] == AWAITING:
                with connect() as c:
                    cur = c.execute(
                        "UPDATE tasks SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=? AND status=?",
                        (QUEUED, task_id, AWAITING),
                    )
                    won = cur.rowcount == 1
                if won:
                    audit.record(
                        "task.requeue",
                        actor="api",
                        task_id=task_id,
                        decision=QUEUED,
                        outcome="queued",
                        detail=f"{reason}; the worker resumes the task",
                    )
                return self.get_task(task_id)
            if task["status"] != RUNNING:
                # Finished, failed, rejected or cancelled: nothing to run.
                return task
            if time.monotonic() >= deadline:
                # Still running: the worker that owns it reaches the approval
                # gate itself and continues from there.
                return task
            time.sleep(0.02)

    def get_task(self, task_id: int):
        with connect() as c:
            row = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                return None
            steps = c.execute(
                "SELECT * FROM task_steps WHERE task_id=? ORDER BY step_index", (task_id,)
            ).fetchall()
        task = dict(row)
        task["plan"] = self._load_json(task.get("plan"), [])
        task["steps"] = []
        for step in steps:
            item = dict(step)
            item["args"] = self._load_json(item.get("args"), {})
            task["steps"].append(item)
        task["approvals"] = approvals_store.for_task(task_id)
        if task.get("kind") == "multi":
            with connect() as c:
                rows = c.execute(
                    "SELECT id, goal, status, result, error FROM tasks "
                    "WHERE parent_id=? ORDER BY id",
                    (task_id,),
                ).fetchall()
            task["children"] = [dict(row) for row in rows]
            for row in rows:
                task["approvals"] += approvals_store.for_task(row["id"])
        return task

    def list_tasks(self, limit: int = 20) -> list[dict]:
        with connect() as c:
            rows = c.execute(
                "SELECT id, goal, status, result, error, created_at, updated_at, retry_of, attempt, parent_id, kind, project_id, user_id "
                "FROM tasks WHERE user_id IS ? ORDER BY id DESC LIMIT ?",
                (_current_user(), max(1, min(int(limit), 200))),
            ).fetchall()
        return [dict(row) for row in rows]

    # -------------------------------------------------------------- internals
    def _advance(self, task_id: int):
        task = self.get_task(task_id)
        if task is not None:
            from ..tools.sandbox import set_workspace_user
            from ..users import set_current_user

            set_current_user(task.get("user_id"))
            set_workspace_user(task.get("user_id"))
        if task is None:
            return None
        if task["status"] not in (RUNNING, AWAITING):
            return task

        lease = leases.acquire(task_id, self.owner)
        if lease is None:
            # Another worker owns this task right now; leave it entirely alone.
            return task
        try:
            self._lease = lease
            return self._advance_owned(task_id, lease)
        finally:
            self._lease = None
            leases.release(task_id, self.owner, lease["token"])

    def _advance_owned(self, task_id: int, lease: dict):
        task = self.get_task(task_id)

        outputs: dict[int, object] = {}
        outcomes: list[dict] = []
        for step in task["steps"]:
            if step["status"] == "done" and step["output"] is not None:
                outputs[step["step_index"]] = step["output"]
            if step["action"] == "tool" and step["status"] in ("done", "failed"):
                outcomes.append({
                    "index": step["step_index"], "tool": step["tool"],
                    "description": step["description"],
                    "ok": step["status"] == "done",
                    "detail": (self._render(step["output"])
                               if step["status"] == "done"
                               else str(step["error"] or "وقعت"))})
        last_tool_failed = bool(outcomes and not outcomes[-1]["ok"]
                                and task["steps"] and
                                max((st["step_index"] for st in task["steps"]
                                     if st["status"] in ("done", "failed")),
                                    default=0) == outcomes[-1]["index"])

        for step in task["steps"]:
            if step["status"] in ("done", "failed", "rejected"):
                continue

            approved_args = None
            approval_id = None
            if step["status"] == "awaiting_approval":
                approval = approvals_store.for_step(step["id"])
                if approval is None or approval["status"] == approvals_store.PENDING:
                    # Still waiting for a person. The task is parked at the gate,
                    # not running: a resumed task must come back to this state
                    # instead of staying `running` with nobody working on it.
                    self._set_status(task_id, AWAITING)
                    return self.get_task(task_id)
                if approval["status"] != approvals_store.APPROVED:
                    reason = f"approval {approval['status']}"
                    self._set_step(step["id"], "rejected", error=reason)
                    self._finish(task_id, REJECTED, error=reason)
                    return self.get_task(task_id)
                approval_id = approval["id"]
                if isinstance(approval.get("args"), dict):
                    approved_args = approval["args"]

            if step["action"] == "answer":
                description = str(step["description"] or "")
                if description.startswith("خلصت كل الخطوات"):
                    text = self._step_report(outcomes)
                else:
                    text = self._fill(description, outputs)
                self._set_step(step["id"], "done", output=text)
                outputs[step["step_index"]] = text
                continue

            # The fencing token is checked before every step: a worker whose
            # lease was taken over, or whose task was cancelled, cannot keep
            # writing.
            if not self._still_owner():
                self._settle_stopped_step(task_id, step["id"])
                return self.get_task(task_id)
            # Claim the step before doing any work: two runs that arrive at the
            # same step at the same moment cannot both execute it.
            if not self._claim_step(step["id"]):
                return self.get_task(task_id)

            tool_name = step["tool"] or ""
            raw_args = approved_args if approved_args is not None else (step["args"] or {})
            args = {
                key: (self._fill(value, outputs) if isinstance(value, str) else value)
                for key, value in raw_args.items()
            }

            # One last ownership check immediately before the effect, so a
            # cancel that landed while the step was being prepared still wins.
            if not self._still_owner():
                self._settle_stopped_step(task_id, step["id"])
                return self.get_task(task_id)

            # A step fed by a failed step's output is skipped, not run on a
            # stale value: «ابحث وبعدين افتكر النتيجة» must not save garbage.
            # Inspect the raw args: _fill already substituted {{prev}}.
            token_refs = [m for value in raw_args.values()
                          if isinstance(value, str)
                          for m in TOKEN_RE.findall(value)]
            needs_prev = any(isinstance(v, str)
                             and "{{prev}}" in v.replace(" ", "")
                             for v in raw_args.values())
            missing_ref = any(ref and int(ref) not in outputs
                              for ref in token_refs)
            if missing_ref or (needs_prev and last_tool_failed):
                message = "اتخطيتها لأن الخطوة اللي نتيجتها محتاجاها وقعت"
                self._set_step(step["id"], "failed", error=message)
                outcomes.append({"index": step["step_index"], "tool": tool_name,
                                 "description": step["description"],
                                 "ok": False, "detail": message})
                last_tool_failed = True
                continue

            result = self.executor.execute(
                ExecutionRequest(
                    tool=tool_name,
                    args=args,
                    approval_id=approval_id,
                    task_id=task_id,
                    step_id=step["id"],
                    actor="agent",
                    user_id=task.get("user_id"),
                )
            )

            if result.decision == REQUIRE_APPROVAL and result.approval is not None:
                self._set_step(step["id"], "awaiting_approval")
                self._set_status(task_id, AWAITING)
                return self.get_task(task_id)

            if not result.ok:
                message = result.error or "tool failed"
                self._set_step(step["id"], "failed", error=message)
                outcomes.append({"index": step["step_index"], "tool": tool_name,
                                 "description": step["description"],
                                 "ok": False, "detail": message})
                last_tool_failed = True
                if self._is_sensitive(tool_name):
                    # Sensitive failure stops the plan: nothing after a
                    # failed send/shell/paid step runs unexamined.
                    self._finish(task_id, FAILED, error=message,
                                 result=self._step_report(outcomes))
                    return self.get_task(task_id)
                # Non-sensitive (local creation/read): report and continue
                # with the remaining independent steps.
                continue

            # A tool that returned without raising is not proof it worked.
            verified, why = verify_result(tool_name, args, result.output)
            if not verified:
                self._set_step(step["id"], "failed", error=why)
                audit.record(
                    "tool.unverified",
                    actor="agent",
                    tool=tool_name,
                    task_id=task_id,
                    step_id=step["id"],
                    decision="deny",
                    outcome="failed",
                    detail=why,
                )
                outcomes.append({"index": step["step_index"], "tool": tool_name,
                                 "description": step["description"],
                                 "ok": False, "detail": why})
                last_tool_failed = True
                if self._is_sensitive(tool_name):
                    self._finish(task_id, FAILED, error=why,
                                 result=self._step_report(outcomes))
                    return self.get_task(task_id)
                continue

            self._set_step(step["id"], "done", output=result.output)
            outputs[step["step_index"]] = result.output
            outcomes.append({"index": step["step_index"], "tool": tool_name,
                             "description": step["description"], "ok": True,
                             "detail": self._render(result.output)})
            last_tool_failed = False

        finished = self.get_task(task_id)
        result_value = None
        for step in finished["steps"]:
            if step["status"] == "done" and step["output"] not in (None, ""):
                result_value = step["output"]
        tool_outcomes = [o for o in outcomes if o.get("tool")]
        failed = [o for o in tool_outcomes if not o["ok"]]
        succeeded = [o for o in tool_outcomes if o["ok"]]
        if failed and not succeeded:
            self._finish(task_id, FAILED, error=failed[0]["detail"],
                         result=self._step_report(outcomes))
            return self.get_task(task_id)
        if failed:
            result_value = self._step_report(outcomes)
        self._finish(task_id, COMPLETED, result=result_value)
        if result_value is not None and not failed:
            add_memory(f"مهمة الوكيل: {finished['goal']} → "
                       f"{str(result_value)[:500]}", kind="task")
        return self.get_task(task_id)

    def _still_owner(self) -> bool:
        """Every write checks this first: a worker that lost its lease stops.

        Without it a slow worker could finish a tool and then write the result
        over a task another worker has already taken over. A task that is no
        longer open (cancelled, finished, interrupted) is also a stop: there is
        nothing left for this worker to write.
        """
        lease = getattr(self, "_lease", None)
        if lease is None:
            return True
        if not leases.owns(lease["task_id"], self.owner, lease["token"]):
            return False
        return self._task_status(lease["task_id"]) in OPEN_STATUSES

    @staticmethod
    def _task_status(task_id: int):
        with connect() as c:
            row = c.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
        return row["status"] if row else None

    def _settle_stopped_step(self, task_id: int, step_id: int) -> None:
        """If the task was cancelled, leave the step cancelled, not running.

        This writes no result: it only keeps the record honest about a step that
        was claimed and then abandoned because the task stopped.
        """
        if self._task_status(task_id) != CANCELED:
            return
        with connect() as c:
            c.execute(
                "UPDATE task_steps SET status='canceled', updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status='running'",
                (step_id,),
            )

    @staticmethod
    def _claim_step(step_id: int) -> bool:
        with connect() as c:
            cur = c.execute(
                "UPDATE task_steps SET status='running', updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status IN ('pending','awaiting_approval')",
                (step_id,),
            )
            return cur.rowcount == 1

    def _is_sensitive(self, tool_name: str) -> bool:
        """Destructive tier = approval territory; unknown tools fail closed."""
        try:
            from ..tools.base import TIER_DESTRUCTIVE

            return self.registry.get(tool_name).tier == TIER_DESTRUCTIVE
        except Exception:
            return True

    @classmethod
    def _step_report(cls, outcomes: list[dict]) -> str:
        """Clean Arabic step report. Never JSON, never a raw preview."""
        rows = [o for o in outcomes if o.get("tool")]
        if not rows:
            return "خلصت من غير خطوات أدوات."
        done = sum(1 for o in rows if o["ok"])
        if done == len(rows):
            head = "تمام، نفذت كل الخطوات ✅" if len(rows) > 1 else "تمام، نفذت ✅"
        elif done:
            head = (f"خلصت {done} من {len(rows)} خطوات ✅ "
                    "وكملت بعد اللي وقع لأنه مش حساس:")
        else:
            head = "معرفتش أنفذ الخطوات دي:"
        lines = [head]
        for position, outcome in enumerate(rows, start=1):
            mark = "✅" if outcome["ok"] else "❌"
            description = str(outcome.get("description") or outcome.get("tool") or "")
            description = description.replace(" (محتاج موافقة)", "").strip()
            detail = " ".join(str(outcome.get("detail") or "").split())[:300]
            line = f"{position}) {mark} {description}"
            if detail and detail not in description:
                line += f" — {detail}"
            lines.append(line)
        return "\n".join(lines)

    @staticmethod
    def _render(value) -> str:
        """Turn a step output into a short readable line — never raw JSON."""
        if value is None:
            return ""
        if isinstance(value, bool):
            return "نعم" if value else "لا"
        if isinstance(value, (int, float)):
            return str(value)
        if isinstance(value, str):
            text = value.strip()
            if text[:1] in "{[":
                try:
                    return Orchestrator._render(json.loads(text))
                except (ValueError, TypeError):
                    pass
            return text[:MAX_TOKEN_OUTPUT]
        if isinstance(value, list):
            items = [Orchestrator._render(item) for item in value[:10]]
            return "، ".join(item for item in items if item)
        if isinstance(value, dict):
            if isinstance(value.get("matches"), list):
                rows = [f"{m.get('path')}:{m.get('line')}"
                        for m in value["matches"][:8] if isinstance(m, dict)]
                return (f"بحث الكود عن {value.get('query')}: "
                        f"{value.get('count', len(rows))} نتيجة"
                        + (" — " + "، ".join(rows) if rows else ""))
            if isinstance(value.get("results"), list):
                rows = [f"{r.get('title')} ({r.get('url')})"
                        for r in value["results"][:5] if isinstance(r, dict)]
                return "نتائج البحث: " + ("؛ ".join(rows) or "مفيش نتائج")
            if isinstance(value.get("reminders"), list):
                titles = [str(r.get("title")) for r in value["reminders"][:10]
                          if isinstance(r, dict)]
                return "التذكيرات: " + ("، ".join(titles) or "مفيش")
            if isinstance(value.get("entries"), list):
                names = [str(e.get("name")) for e in value["entries"]
                         if isinstance(e, dict) and e.get("name")][:MAX_LIST_NAMES]
                if not names:
                    return "المجلد فارغ"
                rest = len(value["entries"]) - len(names)
                return (f"{value.get('count', len(names))} عنصر: "
                        + "، ".join(names)
                        + (f" و{rest} غيرها" if rest > 0 else ""))
            if value.get("folder") and value.get("files"):
                checks = (value.get("tests") or {}).get("checks") or value.get("checks") or []
                passed = sum(1 for c in checks if isinstance(c, dict) and c.get("ok"))
                text = (f"المشروع {value['folder']} "
                        f"({len(value['files'])} ملف")
                if checks:
                    text += f"، فحوص {passed}/{len(checks)} عدّت"
                text += ")"
                if value.get("zip"):
                    text += f"، ZIP جاهز: {value['zip']}"
                if value.get("entry"):
                    text += f"، البداية: {value['entry']}"
                return text
            if value.get("zip"):
                return (f"ZIP جاهز للتنزيل: {value['zip']} "
                        f"({value.get('zip_count', '?')} ملف)")
            if value.get("output") and str(value["output"]).endswith(".mp4"):
                return (f"الفيديو جاهز: {value['output']} "
                        f"({value.get('duration_seconds') or '?'} ثانية)")
            if value.get("saved") and value.get("title"):
                return f"اتحفظ التذكير: {value['title']}"
            if isinstance(value.get("checks"), list) and value.get("path"):
                checks = value["checks"]
                passed = sum(1 for c in checks if isinstance(c, dict) and c.get("ok"))
                return f"فحص {value['path']}: {passed}/{len(checks)} عدّى"
            if value.get("path") and value.get("bytes") is not None:
                return f"{value['path']} ({value['bytes']} بايت)"
            if value.get("path"):
                return str(value["path"])
            if value.get("text"):
                return str(value["text"])[:MAX_TOKEN_OUTPUT]
            if value.get("expression") is not None:
                return str(value["expression"])
            labels = {"count": "العدد", "rows": "الصفوف", "columns": "الأعمدة",
                      "title": "العنوان", "kind": "النوع", "format": "الصيغة",
                      "width": "العرض", "height": "الارتفاع",
                      "duration_seconds": "المدة بالثواني", "bytes": "بايت",
                      "query": "البحث", "note": "ملحوظة", "status": "الحالة"}
            parts = []
            for key, item in value.items():
                if key in ("ok", "package_zip", "verified", "saved") or item in (None, "", False, [], {}):
                    continue
                if isinstance(item, (str, int, float)) and not isinstance(item, bool):
                    parts.append(f"{labels.get(key, key)}: {item}")
                if len(parts) >= 6:
                    break
            return "، ".join(parts) or "تم التنفيذ"
        return str(value)[:MAX_TOKEN_OUTPUT]

    def _fill(self, value: str, outputs: dict[int, object]) -> str:
        def replace(match):
            index = int(match.group(1)) if match.group(1) else (max(outputs) if outputs else None)
            if index is None or index not in outputs:
                return ""
            return self._render(outputs[index])

        return TOKEN_RE.sub(replace, value)

    @staticmethod
    def _load_json(raw, default):
        try:
            return json.loads(raw) if raw else default
        except (TypeError, json.JSONDecodeError):
            return default

    def _set_step(self, step_id: int, status: str, output=None, error: str | None = None) -> None:
        if not self._still_owner():
            return
        with connect() as c:
            if output is not None:
                value = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
                if config.AUDIT_ENCRYPTION and value:
                    from ..services import envelope

                    value = envelope.seal(value, f"step:{step_id}".encode("utf-8"))
                c.execute(
                    "UPDATE task_steps SET status=?, output=?, error=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                    (status, value, error, step_id),
                )
            else:
                c.execute(
                    "UPDATE task_steps SET status=?, error=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                    (status, error, step_id),
                )

    def _set_status(self, task_id: int, status: str) -> None:
        if not self._still_owner():
            return
        with connect() as c:
            c.execute(
                "UPDATE tasks SET status=?, updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status NOT IN ('canceled')",
                (status, task_id),
            )

    def _finish(self, task_id: int, status: str, result=None, error: str | None = None) -> None:
        if not self._still_owner():
            return
        value = None
        if result is not None:
            value = self._render(result)
        with connect() as c:
            # A cancelled task keeps its status: finishing a step after a cancel
            # must not turn it into a success.
            c.execute(
                "UPDATE tasks SET status=?, result=?, error=?, updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status NOT IN ('canceled')",
                (status, value, error, task_id),
            )
        if status == FAILED and error:
            # A task that ended badly is a lesson: what was attempted, what it
            # said, and that it failed. Capture only; it changes no decision.
            from ..services.secrets import redact

            from .. import lessons_text

            trigger, correct = lessons_text.task_error(redact(str(error)))
            lessons.safe_capture(
                trigger,
                correct,
                wrong="",
                source_kind="task_error",
                source_ref=f"task:{task_id}",
            )
