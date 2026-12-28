"""Multi-agent coordination: one parent goal, several child agents.

A multi task is a parent row (kind='multi') whose plan is the list of
sub-goals. Each sub-goal becomes its own child task (parent_id set), planned
and run by its own Orchestrator instance — its own planner, executor and
lease owner — through exactly the same tool/approval/audit path as a single
task. Nothing about a child is weaker than a task the user asked for
directly: a child that needs approval parks the whole parent at
awaiting_approval, and the remaining sub-goals do not run until that child
finishes. Sub-goals run in order, because later ones may depend on earlier
results; parallelism is not claimed.

Splitting is explicit, never guessed: sub-goals are separated by newlines
or semicolons (Arabic or Latin), optionally numbered. A goal with no
separator is one goal and belongs on /api/agent/run.
"""

import json
import re

from ..db import connect
from ..services import audit

MAX_SUBGOALS = 6
_SEPARATOR = re.compile(r"[\n؛;]+")
_NUMBERING = re.compile(r"^\s*(?:\d+|[٠-٩]+)\s*[.)\-:]\s*")


def split_subgoals(goal: str) -> list[str]:
    parts = []
    for chunk in _SEPARATOR.split(goal or ""):
        text = _NUMBERING.sub("", chunk).strip(" \t-•")
        if text:
            parts.append(text)
    return parts


def _current_user():
    from ..users import current_user_id

    return current_user_id()


def enqueue_multi(orchestrator, goal: str, max_steps: int | None = None,
                  project_id: int | None = None) -> dict:
    """Queue a parent task; the worker runs its children. Nothing runs here."""
    from .orchestrator import QUEUED

    text = (goal or "").strip()
    if not text:
        raise ValueError("goal is empty")
    subgoals = split_subgoals(text)
    if len(subgoals) > MAX_SUBGOALS:
        # Never silently drop sub-goals the user asked for.
        raise ValueError(
            f"a multi-agent goal takes at most {MAX_SUBGOALS} sub-goals; "
            f"this one has {len(subgoals)}")
    if len(subgoals) < 2:
        raise ValueError(
            "a multi-agent goal needs at least two sub-goals separated by "
            "newlines or semicolons; use /api/agent/run for a single goal"
        )
    if project_id is not None:
        from ..projects import project_exists

        if not project_exists(project_id):
            raise ValueError(f"project {project_id} does not exist")
    user_id = _current_user()
    if user_id is not None:
        # A multi goal is 1 parent + N child tasks; it must not bypass
        # the daily task ceiling the single-task path enforces.
        from .. import config
        from ..users import tasks_today

        if tasks_today(user_id) + 1 + len(subgoals) > config.USER_DAILY_TASK_LIMIT:
            raise ValueError(
                f"daily task limit reached ({config.USER_DAILY_TASK_LIMIT}); try tomorrow")
    plan = [
        {"index": index, "goal": subgoal, "child_id": None, "status": "pending"}
        for index, subgoal in enumerate(subgoals, start=1)
    ]
    with connect() as c:
        cur = c.execute(
            "INSERT INTO tasks(goal, status, plan, kind, max_steps, project_id, user_id) VALUES (?, ?, ?, 'multi', ?, ?, ?)",
            (text, QUEUED, json.dumps(plan, ensure_ascii=False), max_steps, project_id, _current_user()),
        )
        parent_id = cur.lastrowid
    audit.record(
        "task.enqueue_multi",
        actor="api",
        task_id=parent_id,
        decision=QUEUED,
        outcome="queued",
        detail=f"multi-agent goal with {len(subgoals)} sub-goal(s)",
    )
    return orchestrator.get_task(parent_id)


def _save_parent(parent_id: int, plan: list, status: str,
                 result: str | None = None, error: str | None = None) -> None:
    with connect() as c:
        c.execute(
            "UPDATE tasks SET plan=?, status=?, result=?, error=?, "
            "updated_at=CURRENT_TIMESTAMP WHERE id=? "
            "AND status NOT IN ('canceled','completed','failed','rejected')",
            (json.dumps(plan, ensure_ascii=False), status, result, error, parent_id),
        )


def advance_multi(orchestrator, parent: dict) -> dict:
    """Run the parent's children in order until one parks or all finish."""
    from .orchestrator import AWAITING, COMPLETED, FAILED, Orchestrator

    parent_id = parent["id"]
    from ..tools.sandbox import set_workspace_user
    from ..users import set_current_user

    set_current_user(parent.get("user_id"))
    set_workspace_user(parent.get("user_id"))
    plan = parent["plan"] if isinstance(parent.get("plan"), list) else []
    if not plan:
        _save_parent(parent_id, plan, FAILED, error="the multi task has no sub-goals")
        return orchestrator.get_task(parent_id)

    for entry in plan:
        child = None
        if entry.get("child_id"):
            child = orchestrator.get_task(entry["child_id"])
            if child is not None and child["status"] == AWAITING:
                granted = any(
                    approval.get("status") == "approved"
                    for approval in child.get("approvals", [])
                )
                if granted:
                    # Resume the child here rather than waiting for a queue
                    # tick that may not come. Without a granted approval the
                    # child is left exactly as parked: resuming it would only
                    # ask the gate the same question again.
                    child = Orchestrator().resume(child["id"])
        if child is None:
            child_agent = Orchestrator()
            child = child_agent.run(
                entry["goal"],
                max_steps=parent.get("max_steps"),
                parent_id=parent_id,
                project_id=parent.get("project_id"),
            )
            entry["child_id"] = child["id"]
        entry["status"] = child["status"]
        entry["result"] = child.get("result")
        entry["error"] = child.get("error")

        if child["status"] == AWAITING:
            _save_parent(parent_id, plan, AWAITING)
            audit.record(
                "task.multi_awaiting",
                actor="agent",
                task_id=parent_id,
                decision=AWAITING,
                outcome="awaiting_approval",
                detail=f"sub-goal {entry['index']} waits for approval",
            )
            return orchestrator.get_task(parent_id)
        if child["status"] != COMPLETED:
            summary = _summary(plan)
            _save_parent(
                parent_id, plan, FAILED, result=summary,
                error=f"sub-goal {entry['index']} ended as {child['status']}",
            )
            return orchestrator.get_task(parent_id)
        _save_parent(parent_id, plan, "running")

    _save_parent(parent_id, plan, COMPLETED, result=_summary(plan))
    audit.record(
        "task.multi_completed",
        actor="agent",
        task_id=parent_id,
        decision=COMPLETED,
        outcome="completed",
        detail=f"all {len(plan)} sub-goal(s) completed",
    )
    return orchestrator.get_task(parent_id)


def _summary(plan: list) -> str:
    lines = []
    for entry in plan:
        outcome = entry.get("result") or entry.get("error") or entry.get("status")
        lines.append(f"{entry['index']}. {entry['goal']}\n   -> {outcome}")
    return "\n".join(lines)
