"""Acceptance rows 8-13: tasks, the approval gate, retry and cancel."""

from __future__ import annotations

import time

from .harness import Row, Stack, clip, wait_job, wait_task


def r08_task_lifecycle(st: Stack, row: Row) -> None:
    """A task is created, stops at the gate, is approved, and really writes the file."""
    goal = "اكتب في acceptance_r08.txt: مرحبا من اختبار القبول"
    status, task = st.post(row, "/api/agent/run", {"goal": goal})
    task_id = (task or {}).get("id")
    if not task_id:
        row.finish(False, "FAIL REASON: the task was not created")
        return
    row.notes.append(f"the request answered at once with status {(task or {}).get('status')}")
    at_gate, states = wait_task(st, row, task_id)
    row.notes.append("states observed: " + " -> ".join(states))
    _, approvals = st.get(row, "/api/approvals?status=pending")
    mine = [a for a in (approvals or {}).get("approvals", []) if a.get("task_id") == task_id]
    approval = mine[0] if mine else {}
    st.post(row, f"/api/approvals/{approval.get('id')}/approve", {"note": "acceptance run"})
    final, more = wait_task(st, row, task_id)
    row.notes.append("after approval: " + " -> ".join(more))
    path = st.workspace_file("acceptance_r08.txt")
    content = path.read_text(encoding="utf-8") if path.exists() else ""
    steps = final.get("steps") or []
    checks = [
        row.ok(at_gate.get("status") == "awaiting_approval",
               f"the task stopped at the gate ({at_gate.get('status')})"),
        row.ok(bool(approval), f"an approval was waiting for it: #{approval.get('id')} {approval.get('tool')}"),
        row.ok(final.get("status") == "completed", f"the task ended {final.get('status')}"),
        row.ok(all(s.get("status") == "done" for s in steps), "every step is done"),
        row.ok(content.strip() == "مرحبا من اختبار القبول", f"the file on disk holds the text: {clip(content, 120)}"),
    ]
    if not all(checks):
        row.fail(f"the task lifecycle broke (error: {clip(final.get('error') or '', 200)})")
    row.finish(all(checks))


def _ask_for_write(st: Stack, row: Row, name: str, text: str) -> dict:
    status, body = st.post(
        row, "/api/tools/workspace_write/run", {"args": {"path": name, "content": text}}
    )
    row.notes.append(f"a direct write request answered HTTP {status}")
    return (body or {}).get("approval") or {}


def r09_refused_without_approval(st: Stack, row: Row) -> None:
    """A state-changing tool does not run when nobody approved it."""
    approval = _ask_for_write(st, row, "acceptance_r09.txt", "this must not appear yet")
    exists = st.workspace_file("acceptance_r09.txt").exists()
    checks = [
        row.ok(bool(approval), f"the call was held for approval #{approval.get('id')}"),
        row.ok(approval.get("status") == "pending", f"the approval is pending ({approval.get('status')})"),
        row.ok(not exists, "the file was not created before approval"),
    ]
    st._approval_r09 = approval
    if not all(checks):
        row.fail("the destructive action ran without an approval")
    row.finish(all(checks))


def r10_allowed_with_approval(st: Stack, row: Row) -> None:
    """The same action, once approved, really happens, and only once."""
    approval = getattr(st, "_approval_r09", {})
    if not approval.get("id"):
        row.finish(False, "FAIL REASON: no pending approval from the previous row")
        return
    status, body = st.post(row, f"/api/approvals/{approval['id']}/approve", {"note": "acceptance run"})
    job = (body or {}).get("job") or {}
    done = wait_job(st, row, job["id"]) if job.get("id") else {}
    path = st.workspace_file("acceptance_r09.txt")
    content = path.read_text(encoding="utf-8") if path.exists() else ""
    again, _ = st.post(row, f"/api/approvals/{approval['id']}/approve", {"note": "second time"})
    checks = [
        row.ok(status == 200, f"the approval was accepted (HTTP {status})"),
        row.ok(bool(job.get("id")), f"the approved call was queued as job #{job.get('id')}"),
        row.ok(done.get("status") == "done", f"the worker finished it ({done.get('status')})"),
        row.ok(content == "this must not appear yet", f"the file holds the approved text: {clip(content, 120)}"),
        row.ok(again == 409, f"approving it a second time is refused (HTTP {again})"),
    ]
    if not all(checks):
        row.fail("the approved action did not happen exactly once")
    row.finish(all(checks))


def r11_rejection_blocks_effect(st: Stack, row: Row) -> None:
    """A rejected approval leaves no trace on disk."""
    approval = _ask_for_write(st, row, "acceptance_r11.txt", "rejected, so never written")
    status, body = st.post(row, f"/api/approvals/{approval.get('id')}/reject", {"note": "not this"})
    decided = (body or {}).get("approval") or {}
    time.sleep(1.0)
    _, jobs = st.get(row, "/api/tools/jobs?limit=100")
    related = [j for j in (jobs or {}).get("jobs", []) if j.get("approval_id") == approval.get("id")]
    exists = st.workspace_file("acceptance_r11.txt").exists()
    checks = [
        row.ok(status == 200 and decided.get("status") == "rejected",
               f"the approval is rejected ({decided.get('status')})"),
        row.ok(not related, f"no job was queued for it ({len(related)} found)"),
        row.ok(not exists, "the file was not created"),
    ]
    if not all(checks):
        row.fail("a rejected approval still produced an effect")
    row.finish(all(checks))


def r12_retry_after_failure(st: Stack, row: Row) -> None:
    """A failed task can be retried, and the retry is a new attempt with its own record."""
    status, task = st.post(row, "/api/agent/run", {"goal": "اقرا الملف missing_r12.txt"})
    first_id = (task or {}).get("id")
    first, states = wait_task(st, row, first_id)
    row.notes.append("first attempt: " + " -> ".join(states))
    retry_status, retried = st.post(row, f"/api/agent/tasks/{first_id}/retry")
    new_id = (retried or {}).get("id")
    second, more = wait_task(st, row, new_id) if new_id else ({}, [])
    row.notes.append("retry: " + " -> ".join(more))
    checks = [
        row.ok(first.get("status") == "failed", f"the first attempt failed ({first.get('status')})"),
        row.ok(retry_status == 200 and new_id and new_id != first_id,
               f"the retry created task #{new_id}, a new attempt"),
        row.ok((retried or {}).get("retry_of") == first_id, "the new task points at the one it retries"),
        row.ok(second.get("status") == "failed", f"the retry reached a final state ({second.get('status')})"),
    ]
    if not all(checks):
        row.fail("the retry path did not reach a correct final state")
    row.finish(all(checks))


def r13_cancel_while_open(st: Stack, row: Row) -> None:
    """Cancelling stops a task, and nothing it planned reaches the disk."""
    # (a) cancel a task that was just queued
    _, task = st.post(row, "/api/agent/run", {"goal": "اكتب في acceptance_r13a.txt: لا يجب أن يظهر"})
    task_id = (task or {}).get("id")
    seen = (task or {}).get("status")
    status, canceled = st.post(row, f"/api/agent/tasks/{task_id}/cancel", {"reason": "acceptance run"})
    time.sleep(1.5)
    _, after = st.get(row, f"/api/agent/tasks/{task_id}")
    row.notes.append(f"cancelled while {seen}; afterwards {after.get('status')}")
    row.notes.append(
        "never caught in `running`: with the rule-based planner one step finishes in milliseconds, "
        "so the cancel landed while queued and while at the gate. Cancel mid-step is covered by "
        "tests/test_task_control.py::test_a_running_task_stops_before_its_next_step."
    )
    # (b) cancel a task that is waiting at the approval gate
    _, second = st.post(row, "/api/agent/run", {"goal": "اكتب في acceptance_r13b.txt: ولا ده"})
    second_id = (second or {}).get("id")
    at_gate, _ = wait_task(st, row, second_id)
    st.post(row, f"/api/agent/tasks/{second_id}/cancel", {"reason": "acceptance run"})
    time.sleep(1.0)
    _, gate_after = st.get(row, f"/api/agent/tasks/{second_id}")
    _, approvals = st.get(row, "/api/approvals?limit=100")
    open_for_second = [
        a for a in (approvals or {}).get("approvals", [])
        if a.get("task_id") == second_id and a.get("status") == "pending"
    ]
    files = [st.workspace_file(n).exists() for n in ("acceptance_r13a.txt", "acceptance_r13b.txt")]
    checks = [
        row.ok(status == 200 and canceled.get("status") == "canceled",
               f"the queued task is canceled ({canceled.get('status')})"),
        row.ok(after.get("status") == "canceled", f"it stayed canceled ({after.get('status')})"),
        row.ok(at_gate.get("status") == "awaiting_approval", "the second task was at the gate before the cancel"),
        row.ok(gate_after.get("status") == "canceled", f"the gated task is canceled ({gate_after.get('status')})"),
        row.ok(not open_for_second, "its approval is no longer open"),
        row.ok(not any(files), f"neither file was written ({files})"),
    ]
    if not all(checks):
        row.fail("cancel did not stop the task or left an effect behind")
    row.finish(all(checks))


ROWS = [
    ("R08", "A task moves queued -> gate -> approved -> completed, and writes the file", r08_task_lifecycle),
    ("R09", "A destructive action is refused without approval", r09_refused_without_approval),
    ("R10", "The same action happens once with approval", r10_allowed_with_approval),
    ("R11", "A rejected approval produces no effect", r11_rejection_blocks_effect),
    ("R12", "Retry after a failure reaches a correct final state", r12_retry_after_failure),
    ("R13", "Cancel while open stops the task and writes nothing", r13_cancel_while_open),
]
