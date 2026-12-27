"""The integration guarantee: the permission layer and the lesson layer together.

feature/tools-permissions rewrote the executor; feature/lessons added capture-only
lesson hooks to it. These tests are the seam between the two, and they only exist
on the integration branch:

* a real tool failure still writes exactly one lesson, on the in-process path and
  inside the isolated child process;
* a refusal that never reached the tool (unknown tool, bad arguments, missing or
  bogus approval) writes no lesson at all;
* the capture is passive: it never changes the result the caller sees.
* a policy that allows a name the registry does not hold cannot reach an
  attribute read on a missing tool;
* an abandoned timeout (the thread may still be running) writes no lesson;
* a broken lessons table cannot break the tool call that failed.

Nothing here weakens a test from either side; every test is new ground.
"""

import threading
import uuid
from contextlib import contextmanager

import pytest

from app import lessons
from app.agent import approvals as approvals_store
from app.tools.base import TIER_READ_ONLY, Tool, ToolError
from app.tools.executor import ExecutionRequest, ToolExecutor
from app.tools.registry import ToolRegistry, build_default_registry


@pytest.fixture(scope="module", autouse=True)
def database():
    from app.db import init_db

    init_db()


def _lessons_for(tool: str) -> list[dict]:
    return [
        item
        for item in lessons.list_lessons(limit=200)
        if (item.get("source_ref") or "").startswith(f"tool:{tool}:")
    ]


def _failing_registry(tool_name: str, error: str) -> ToolRegistry:
    def fail(path: str):
        raise ToolError(error)

    registry = ToolRegistry()
    registry.register(
        Tool(
            name=tool_name,
            description="Read a probe file.",
            params={"path": "the path"},
            func=fail,
            tier=TIER_READ_ONLY,
        )
    )
    return registry


def test_a_real_tool_failure_writes_one_lesson():
    marker = uuid.uuid4().hex[:8]
    tool_name = f"probe_fail_{marker}"
    executor = ToolExecutor(_failing_registry(tool_name, f"marker-CAPTURE-{marker} the file is unreadable"))

    result = executor.execute(
        ExecutionRequest(
            tool=tool_name,
            args={"path": f"marker-{marker}.txt"},
            actor="test",
            task_id=7,
            step_id=2,
        )
    )

    assert result.ok is False
    assert result.exit_status == "failed"
    assert f"marker-CAPTURE-{marker}" in (result.error or "")

    found = _lessons_for(tool_name)
    assert len(found) == 1, found
    lesson = found[0]
    assert lesson["source_kind"] == "tool_failure"
    assert lesson["source_ref"] == f"tool:{tool_name}:task:7:step:2"
    assert f"marker-CAPTURE-{marker}" in lesson["trigger"]
    assert marker in lesson["wrong"]
    assert tool_name in lesson["correct"]


def test_the_capture_is_passive_and_repeats_raise_confidence_instead_of_duplicating():
    marker = uuid.uuid4().hex[:8]
    tool_name = f"probe_repeat_{marker}"
    executor = ToolExecutor(_failing_registry(tool_name, f"marker-REPEAT-{marker} unreadable"))

    first = executor.execute(ExecutionRequest(tool=tool_name, args={"path": "same.txt"}, actor="test"))
    second = executor.execute(ExecutionRequest(tool=tool_name, args={"path": "same.txt"}, actor="test"))

    # Same outcome both times: the capture changed nothing the caller sees.
    assert (first.ok, first.decision, first.exit_status) == (second.ok, second.decision, second.exit_status)
    assert first.error == second.error

    found = _lessons_for(tool_name)
    assert len(found) == 1
    assert found[0]["seen_count"] == 2
    assert found[0]["confidence"] > 0.4


def test_a_failure_inside_the_isolated_run_writes_a_lesson(workspace_dir):
    # workspace_write is destructive, so it runs in its own process once approved.
    # Writing onto a directory fails inside that child; the parent must still learn.
    blocker = workspace_dir / f"blocked-{uuid.uuid4().hex[:8]}.txt"
    blocker.mkdir(parents=True, exist_ok=True)

    executor = ToolExecutor(build_default_registry())
    args = {"path": blocker.name, "content": "x"}
    pending = executor.execute(ExecutionRequest(tool="workspace_write", args=args, actor="test"))
    assert pending.decision == "require_approval"
    approvals_store.decide(pending.approval["id"], "approved", "test", "")

    before = len(_lessons_for("workspace_write"))
    done = executor.execute(
        ExecutionRequest(tool="workspace_write", args=args, actor="test", approval_id=pending.approval["id"])
    )

    assert done.ok is False
    assert done.exit_status == "failed"
    assert "Is a directory" in (done.error or "")

    found = _lessons_for("workspace_write")
    assert len(found) == before + 1
    newest = max(found, key=lambda item: item["id"])
    assert newest["source_kind"] == "tool_failure"
    assert newest["trigger"].startswith("فشل نداء أداة workspace_write")
    assert blocker.name in newest["wrong"]


def test_a_refusal_that_never_reached_the_tool_writes_no_lesson():
    executor = ToolExecutor(build_default_registry())
    before = len(lessons.list_lessons(limit=200))

    # No approval: the gate stops it.
    no_approval = executor.execute(
        ExecutionRequest(tool="workspace_write", args={"path": "refused.txt", "content": "y"}, actor="test")
    )
    assert no_approval.ok is False
    assert no_approval.decision == "require_approval"

    # An approval that does not exist.
    bogus = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": "refused.txt", "content": "y"},
            actor="test",
            approval_id=999999,
        )
    )
    assert bogus.ok is False
    assert bogus.decision == "deny"

    # A tool that is not registered at all.
    unknown = executor.execute(ExecutionRequest(tool="no_such_tool", args={}, actor="test"))
    assert unknown.ok is False
    assert unknown.decision == "deny"

    # Arguments the tool itself refuses before running.
    bad_args = executor.execute(
        ExecutionRequest(tool="workspace_write", args={"not_an_argument": 1}, actor="test")
    )
    assert bad_args.ok is False
    assert bad_args.decision == "deny"

    after = len(lessons.list_lessons(limit=200))
    assert after == before, [item for item in lessons.list_lessons(limit=200)[: after - before]]


def test_a_refused_approval_is_recorded_but_not_as_a_tool_failure():
    marker = uuid.uuid4().hex[:8]
    executor = ToolExecutor(build_default_registry())
    pending = executor.execute(
        ExecutionRequest(tool="workspace_write", args={"path": f"marker-{marker}.txt", "content": "z"}, actor="test")
    )
    assert pending.decision == "require_approval"
    approvals_store.decide(pending.approval["id"], "rejected", "test", f"marker-REJECT-{marker}")

    spent = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": f"marker-{marker}.txt", "content": "z"},
            actor="test",
            approval_id=pending.approval["id"],
        )
    )
    assert spent.ok is False
    assert spent.decision == "deny"

    assert _lessons_for("workspace_write") == [] or all(
        f"marker-REJECT-{marker}" not in (item.get("trigger") or "")
        for item in _lessons_for("workspace_write")
    )
    rejection = [
        item
        for item in lessons.list_lessons(limit=200)
        if item["source_ref"] == f"approval:{pending.approval['id']}"
    ]
    assert len(rejection) == 1
    assert rejection[0]["source_kind"] == "approval_rejected"


def test_a_policy_that_allows_an_unknown_tool_cannot_reach_a_missing_tool():
    """The executor does not trust a policy object to know what the registry holds."""

    class AllowEverything:
        """A policy that says yes to every name, including names it made up."""

        def decide(self, tool_name, args):
            return "allow", "this policy trusts every name it is given"

    executor = ToolExecutor(ToolRegistry(), policy=AllowEverything())
    result = executor.execute(ExecutionRequest(tool="ghost_tool", args={}, actor="test"))

    assert result.ok is False
    assert result.decision == "deny"
    assert "unknown tool" in (result.error or "")
    assert result.exit_status == "refused"


def test_an_abandoned_timeout_writes_no_lesson():
    """A thread cannot be stopped, so a timed-out call is unconfirmed: no lesson."""
    marker = uuid.uuid4().hex[:8]
    tool_name = f"probe_slow_{marker}"
    release = threading.Event()

    def slow(path: str):
        release.wait(10)
        return "finished too late to matter"

    registry = ToolRegistry()
    registry.register(
        Tool(
            name=tool_name,
            description="Sleep past its budget.",
            params={"path": "the path"},
            func=slow,
            tier=TIER_READ_ONLY,
            timeout=1,
        )
    )

    result = ToolExecutor(registry).execute(
        ExecutionRequest(tool=tool_name, args={"path": "marker-SLOW.txt"}, actor="test")
    )
    release.set()  # let the abandoned thread end so it stops holding a slot

    assert result.ok is False
    assert result.exit_status == "timeout"
    assert "time budget" in (result.error or "")
    assert "may still be running" in (result.error or "")
    assert "was stopped" not in (result.error or "")
    assert _lessons_for(tool_name) == [], _lessons_for(tool_name)


def test_a_failing_tool_call_survives_an_unwritable_lessons_table(monkeypatch):
    """A lesson write that hits a read-only database must not break the call."""
    marker = uuid.uuid4().hex[:8]
    tool_name = f"probe_broken_db_{marker}"
    registry = _failing_registry(tool_name, f"marker-BROKENDB-{marker} unreadable")
    request = ExecutionRequest(tool=tool_name, args={"path": "p.txt"}, actor="test")

    baseline = ToolExecutor(registry).execute(request)
    assert baseline.ok is False
    assert baseline.exit_status == "failed"
    assert len(_lessons_for(tool_name)) == 1  # the lesson really is written normally

    real_connect = lessons.connect
    opened = []

    @contextmanager
    def read_only_connect():
        opened.append(1)
        connection = real_connect()
        try:
            # Exactly what a read-only or locked database does to a write.
            connection.execute("PRAGMA query_only=ON")
            yield connection
        finally:
            connection.close()

    monkeypatch.setattr(lessons, "connect", read_only_connect)

    broken = ToolExecutor(registry).execute(request)  # must not raise

    # The capture really was attempted against the broken database, and a write
    # to it really does fail and really is swallowed.
    assert opened, "the executor never tried to reach the lessons database"
    assert lessons.safe_capture(f"marker-DIRECT-{marker} failed", "do it differently") is None

    assert broken.ok == baseline.ok is False
    assert broken.decision == baseline.decision
    assert broken.exit_status == baseline.exit_status
    assert broken.error == baseline.error
