"""Cancelling a task, and retrying one that ended badly.

What is proven here:
* a cancel stops the task, its unfinished steps and its open approvals;
* a cancelled task cannot be resumed, and its effect cannot be applied, not even
  by an approval that was already approved before the cancel;
* a worker that was mid-flight loses the right to write, because cancelling
  moves the lease's fencing token forward;
* a retry is a new attempt: a new row, new steps and new approvals, so an
  approval the old attempt spent is never reused;
* only a task that ended without finishing can be retried.
"""

import uuid

import pytest

from app.agent import approvals as approvals_store
from app.agent import leases
from app.agent.orchestrator import CANCELED, COMPLETED, FAILED, Orchestrator, TaskStateError
from app.agent.planner import PlanStep
from app.db import connect
from app.tools.base import RISK_SAFE, Tool, ToolError
from app.tools.executor import ExecutionRequest, ToolExecutor
from app.tools.registry import build_default_registry


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _write_goal(name: str) -> str:
    return f'اكتب ملف {name} فيه "hello"'


def _awaiting_task(client, name: str) -> dict:
    """A task paused at the approval gate. `name` is the file it would write."""
    if not name.endswith(".txt"):
        name = name + ".txt"
    created = client.post("/api/agent/run", json={"goal": _write_goal(name)})
    assert created.status_code == 200, created.text
    task = _settle(client, created.json())
    assert task["status"] == "awaiting_approval", task
    return task


def _settle(client, task: dict, timeout: float = 30.0) -> dict:
    """Wait for the worker to bring the task to rest, then return it."""
    import time

    deadline = time.time() + timeout
    while True:
        current = client.get(f"/api/agent/tasks/{task['id']}").json()
        if current.get("status") not in ("queued", "running"):
            return current
        if time.time() > deadline:
            raise AssertionError(f"task {task['id']} was still {current.get('status')}")
        time.sleep(0.02)


def _cancel(client, task_id: int, reason: str = ""):
    return client.post(f"/api/agent/tasks/{task_id}/cancel", json={"reason": reason})


class _ScriptedPlanner:
    def __init__(self, steps):
        self.steps = steps

    def plan(self, goal, max_steps=None):
        return list(self.steps)


class _FlakyPlanner:
    """Fails once, then plans a real step: the shape of a retry that can work."""

    def __init__(self):
        self.calls = 0

    def plan(self, goal, max_steps=None):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("the model is down")
        return [PlanStep(index=0, action="tool", description="احسب", tool="calculator", args={"expression": "6*7"})]


def _failing_tool() -> Tool:
    def boom():
        raise ToolError("this tool always fails")

    return Tool(name="boom", description="يفشل دايماً", params={}, func=boom, risk=RISK_SAFE)


# --------------------------------------------------------------- cancelling
def test_cancel_stops_the_task_its_steps_and_its_approval(client):
    task = _awaiting_task(client, _unique("cancel"))
    approval_id = task["approvals"][0]["id"]

    response = _cancel(client, task["id"], "غيّرت رأيي")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == CANCELED
    assert body["canceled_at"], "the cancel time is recorded"
    assert body["steps"] and all(step["status"] == "canceled" for step in body["steps"])

    approval = approvals_store.get(approval_id)
    assert approval["status"] == "canceled", "an approval of a cancelled task is withdrawn"
    assert approval["note"] == "غيّرت رأيي"


def test_a_cancelled_task_cannot_be_resumed(client):
    task = _awaiting_task(client, _unique("resume"))
    _cancel(client, task["id"])

    response = client.post(f"/api/agent/tasks/{task['id']}/resume")
    assert response.status_code == 409
    assert CANCELED in response.json()["detail"]

    # Not only the endpoint: the orchestrator itself refuses to advance it.
    assert Orchestrator().resume(task["id"])["status"] == CANCELED


def test_a_cancelled_task_cannot_have_its_effect_applied(client, workspace_dir):
    name = _unique("never-written") + ".txt"
    task = _awaiting_task(client, name)
    approval_id = task["approvals"][0]["id"]
    _cancel(client, task["id"])

    response = client.post(f"/api/approvals/{approval_id}/approve", json={})
    assert response.status_code == 409, response.text
    assert not (workspace_dir / name).exists()


def test_an_approval_approved_before_the_cancel_cannot_be_spent_after_it(client, workspace_dir):
    """The decision may land before the cancel reaches the executor. It still loses."""
    name = _unique("raced") + ".txt"
    task = _awaiting_task(client, name)
    approval = task["approvals"][0]
    approvals_store.decide(approval["id"], "approved", "test", "")

    _cancel(client, task["id"])

    executor = ToolExecutor(build_default_registry())
    result = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": name, "content": "hello"},
            approval_id=approval["id"],
            task_id=task["id"],
            step_id=approval["step_id"],
            actor="test",
        )
    )
    assert result.ok is False
    assert "canceled" in (result.error or "")
    assert not (workspace_dir / name).exists(), "a cancelled task must not write its file"


def test_cancel_moves_the_fencing_token_forward(client):
    task = _awaiting_task(client, _unique("fence"))
    before = leases.current(task["id"]) or {}
    _cancel(client, task["id"])
    after = leases.current(task["id"])
    assert after is not None
    assert int(after["fencing_token"]) > int(before.get("fencing_token") or 0)


def test_a_worker_holding_the_old_lease_cannot_write_after_a_cancel(client):
    task = _awaiting_task(client, _unique("stale"))
    worker = Orchestrator()
    stale = leases.acquire(task["id"], worker.owner)
    assert stale
    worker._lease = stale
    try:
        _cancel(client, task["id"])
        worker._set_status(task["id"], COMPLETED)
    finally:
        worker._lease = None

    with connect() as c:
        stored = c.execute("SELECT status FROM tasks WHERE id=?", (task["id"],)).fetchone()
    assert stored["status"] == CANCELED, "a cancelled task must not be turned into a success"


def test_a_running_task_stops_before_its_next_step(client):
    """A tool cancels its own task mid-run; the rest of the plan must not run."""
    holder: dict = {}

    def trip():
        holder["canceled"] = holder["orchestrator"].cancel(holder["task_id"], actor="test")
        return "stopped"

    registry = build_default_registry()
    registry.register(Tool(name="trip_cancel", description="يلغي المهمة", params={}, func=trip, risk=RISK_SAFE))
    planner = _ScriptedPlanner(
        [
            PlanStep(index=0, action="tool", description="ألغي", tool="trip_cancel", args={}),
            PlanStep(index=1, action="tool", description="احسب", tool="calculator", args={"expression": "1+1"}),
        ]
    )
    orchestrator = Orchestrator(registry=registry, planner=planner)
    holder["orchestrator"] = orchestrator
    holder["task_id"] = _next_task_id()

    task = orchestrator.run("اعمل حاجة")
    assert task["status"] == CANCELED
    assert [step["status"] for step in task["steps"]] == ["canceled", "canceled"]
    assert not any(step["output"] for step in task["steps"]), "no result is recorded after a cancel"


def _next_task_id() -> int:
    """The id the next task will get, so a tool can cancel its own task."""
    with connect() as c:
        row = c.execute("SELECT COALESCE(MAX(id), 0) + 1 AS next FROM tasks").fetchone()
    return int(row["next"])


def test_cancel_is_refused_for_a_task_that_already_finished(client):
    done = _settle(client, client.post("/api/agent/run", json={"goal": "احسب 2+2"}).json())
    assert done["status"] == COMPLETED
    response = _cancel(client, done["id"])
    assert response.status_code == 409


def test_cancel_of_an_unknown_task_is_not_found(client):
    assert _cancel(client, 987654).status_code == 404


def test_the_cancel_is_written_to_the_audit_log(client):
    task = _awaiting_task(client, _unique("audited"))
    _cancel(client, task["id"])
    with connect() as c:
        row = c.execute(
            "SELECT action, decision, outcome FROM audit_log WHERE task_id=? AND action='task.cancel'",
            (task["id"],),
        ).fetchone()
    assert row is not None
    assert row["decision"] == CANCELED and row["outcome"] == "canceled"


# ------------------------------------------------------------------- retry
def test_retry_starts_a_new_attempt_that_can_finish(client):
    orchestrator = Orchestrator(planner=_FlakyPlanner())
    first = orchestrator.run("احسب 6*7")
    assert first["status"] == FAILED

    second = orchestrator.retry(first["id"])
    assert second["id"] != first["id"]
    assert second["retry_of"] == first["id"]
    assert second["attempt"] == 2
    assert second["status"] == COMPLETED
    assert "42" in str(second["result"])


def test_retry_keeps_the_old_task_untouched(client):
    orchestrator = Orchestrator(planner=_FlakyPlanner())
    first = orchestrator.run("احسب 5*5")
    orchestrator.retry(first["id"])
    stored = orchestrator.get_task(first["id"])
    assert stored["status"] == FAILED, "the failed attempt keeps its own history"


def test_retry_of_a_completed_task_is_refused(client):
    done = _settle(client, client.post("/api/agent/run", json={"goal": "احسب 3+4"}).json())
    assert done["status"] == COMPLETED
    response = client.post(f"/api/agent/tasks/{done['id']}/retry")
    assert response.status_code == 409, "retrying a finished task would run its effects twice"


def test_retry_of_a_cancelled_task_is_a_fresh_task_with_its_own_approval(client, settle):
    task = _awaiting_task(client, _unique("retried"))
    old_approval = task["approvals"][0]["id"]
    _cancel(client, task["id"])

    response = client.post(f"/api/agent/tasks/{task['id']}/retry")
    assert response.status_code == 200, response.text
    # The retry is queued now and run by the worker; the wait is new and every
    # assertion below is the one it always made.
    fresh = settle(response)
    assert fresh["id"] != task["id"]
    assert fresh["retry_of"] == task["id"]
    assert fresh["attempt"] == 2
    assert fresh["status"] == "awaiting_approval"
    new_approval = fresh["approvals"][0]["id"]
    assert new_approval != old_approval
    assert approvals_store.get(old_approval)["status"] == "canceled"


def test_a_consumed_approval_is_never_reused_by_a_retry(client, workspace_dir):
    """The first attempt spends its approval and then fails; the retry must not inherit it."""
    name = _unique("consumed") + ".txt"
    registry = build_default_registry()
    registry.register(_failing_tool())
    planner = _ScriptedPlanner(
        [
            PlanStep(
                index=0,
                action="tool",
                description="اكتب الملف",
                tool="workspace_write",
                args={"path": name, "content": "{{prev}}"},
            ),
            PlanStep(index=1, action="tool", description="أفشل", tool="boom", args={}),
        ]
    )
    orchestrator = Orchestrator(registry=registry, planner=planner)

    first = orchestrator.run(_write_goal(name))
    assert first["status"] == "awaiting_approval"
    approval = first["approvals"][0]
    approvals_store.decide(approval["id"], "approved", "test", "")
    first = orchestrator.resume(first["id"])
    assert first["status"] == FAILED
    spent = approvals_store.get(approval["id"])
    assert spent["status"] == "consumed", "the first attempt really spent its approval"

    second = orchestrator.retry(first["id"])
    assert second["status"] == "awaiting_approval"
    fresh_approval = second["approvals"][0]["id"]
    assert fresh_approval != approval["id"]
    assert approvals_store.get(approval["id"])["status"] == "consumed", "the spent approval stays spent"

    # And the old approval cannot be spent a second time for the new step.
    executor = ToolExecutor(registry)
    result = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": name, "content": "hello"},
            approval_id=approval["id"],
            task_id=second["id"],
            step_id=second["steps"][0]["id"],
            actor="test",
        )
    )
    assert result.ok is False


def test_retry_of_an_unknown_task_is_not_found(client):
    assert client.post("/api/agent/tasks/987655/retry").status_code == 404


def test_the_task_list_shows_the_attempt_chain(client):
    task = _awaiting_task(client, _unique("listed"))
    _cancel(client, task["id"])
    fresh = client.post(f"/api/agent/tasks/{task['id']}/retry").json()
    listing = client.get("/api/agent/tasks").json()["tasks"]
    row = next(item for item in listing if item["id"] == fresh["id"])
    assert row["retry_of"] == task["id"] and row["attempt"] == 2
