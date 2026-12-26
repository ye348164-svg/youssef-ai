"""Try to break the tool layer: tiers, the sandbox, the gate and the log.

Every test here attacks a specific claim the layer makes, and the claim is only
worth anything if the attack fails. Nothing in this file weakens an existing
test: it is all new ground.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.agent import approvals as approvals_store
from app.db import connect
from app.tools import audit_log
from app.tools.base import (
    RISK_CONFIRM,
    SANDBOX_NONE,
    SANDBOX_WORKSPACE,
    TIER_DESTRUCTIVE,
    TIER_READ_ONLY,
    TIER_WRITE,
    Tool,
    ToolError,
)
from app.tools.executor import ExecutionRequest, ToolExecutor
from app.tools.registry import ToolRegistry, build_default_registry


@pytest.fixture(scope="module", autouse=True)
def database():
    """The database this module's direct executor calls write their log into."""
    from app.db import init_db

    init_db()


@pytest.fixture(scope="module")
def executor():
    return ToolExecutor(build_default_registry())


def _registry(*tools):
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool)
    return registry


def _approved(executor, tool, args, task_id=None, step_id=None):
    """Request an approval through the executor, have a person approve it, return it."""
    pending = executor.execute(ExecutionRequest(tool=tool, args=args, task_id=task_id, step_id=step_id, actor="test"))
    assert pending.decision == "require_approval", pending.error
    approval = pending.approval
    approvals_store.decide(approval["id"], "approved", "test", "")
    return approval


# --------------------------------------------------------------- the registry
def test_every_registered_tool_declares_what_the_layer_needs(executor):
    for described in build_default_registry().describe():
        assert described["tier"] in {"read_only", "write", "destructive"}, described
        assert described["description"].strip(), described["name"]
        assert "\n" not in described["description"], described["name"]
        assert described["schema"]["type"] == "object", described["name"]
        assert set(described["schema"]["properties"]) == set(described["params"]), described["name"]
        assert described["sandbox"] in {"none", "workspace", "process"}, described["name"]
        assert described["needs_approval"] == (described["tier"] == "destructive")
        assert "supports_dry_run" in described


def test_a_tool_with_a_vague_declaration_is_refused():
    with pytest.raises(ValueError) as excinfo:
        _registry(Tool(name="bad", description="one line\nand another", params={}, func=lambda: 1))
    assert "one sentence" in str(excinfo.value)

    with pytest.raises(ValueError) as excinfo:
        _registry(
            Tool(
                name="leaky_write",
                description="Write something somewhere.",
                params={},
                func=lambda: 1,
                tier=TIER_WRITE,
            )
        )
    assert "sandbox" in str(excinfo.value)

    with pytest.raises(ValueError) as excinfo:
        _registry(
            Tool(
                name="mismatch",
                description="Declare the wrong arguments.",
                params={"other": "not the real one"},
                func=lambda value: value,
            )
        )
    assert "arguments" in str(excinfo.value)

    with pytest.raises(ValueError) as excinfo:
        _registry(Tool(name="Bad Name", description="Bad name.", params={}, func=lambda: 1))
    assert "lower_snake_case" in str(excinfo.value)


def test_a_tool_that_is_not_registered_cannot_be_called(executor):
    result = executor.execute(ExecutionRequest(tool="not_a_tool", args={}, actor="test"))
    assert result.ok is False
    assert result.decision == "deny"
    assert "unknown tool" in result.error
    assert "registered tools are" in result.error


def test_an_unknown_tool_from_the_api_is_a_clear_404_not_a_crash(client):
    response = client.post("/api/tools/definitely_not_here/run", json={"args": {}})
    assert response.status_code == 404
    assert "unknown tool" in response.json()["detail"]


# ------------------------------------------------------------------ the tiers
def test_a_read_only_tool_runs_without_an_approval(executor):
    result = executor.execute(ExecutionRequest(tool="calculator", args={"expression": "6*7"}, actor="test"))
    assert result.ok is True
    assert result.decision == "allow"
    assert result.output == 42
    assert result.tier == TIER_READ_ONLY


def test_a_write_tool_runs_inside_its_sandbox_without_an_approval():
    seen = []

    def record(note: str):
        seen.append(note)
        return {"recorded": note}

    registry = _registry(
        Tool(
            name="note_write",
            description="Record a note inside the sandbox.",
            params={"note": "the note"},
            func=record,
            tier=TIER_WRITE,
            sandbox=SANDBOX_WORKSPACE,
        )
    )
    result = ToolExecutor(registry).execute(ExecutionRequest(tool="note_write", args={"note": "hi"}, actor="test"))
    assert result.ok is True, result.error
    assert result.decision == "allow"
    assert seen == ["hi"]


def test_a_write_tier_tool_with_no_sandbox_is_denied_even_if_it_is_registered_by_hand():
    def write_somewhere(note: str):
        raise AssertionError("this must never run")

    tool = Tool(
        name="unsandboxed_write",
        description="Claim to be a write tool with no sandbox.",
        params={"note": "the note"},
        func=write_somewhere,
        tier=TIER_WRITE,
        sandbox=SANDBOX_NONE,
    )
    # Registration refuses it; the executor refuses it again if a caller builds a
    # registry object by hand and stuffs the tool in.
    registry = ToolRegistry()
    with pytest.raises(ValueError):
        registry.register(tool)
    registry._tools[tool.name] = tool
    result = ToolExecutor(registry).execute(
        ExecutionRequest(tool="unsandboxed_write", args={"note": "x"}, actor="test")
    )
    assert result.ok is False
    assert result.decision == "deny"
    assert "sandbox" in (result.error or "")


def test_a_destructive_call_with_no_approval_does_not_happen(executor, workspace_dir):
    target = Path(workspace_dir) / "never-written-by-an-unapproved-call.txt"
    result = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": target.name, "content": "no"},
            actor="test",
        )
    )
    assert result.ok is False
    assert result.decision == "require_approval"
    assert result.approval["status"] == "pending"
    assert not target.exists(), "an unapproved destructive call must leave nothing behind"


def test_the_preview_is_the_real_path_and_the_real_bytes(executor, workspace_dir):
    preview = executor.preview(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": "nested/preview.txt", "content": "the real text"},
            actor="test",
        )
    )
    assert preview["ok"] is True
    assert preview["requires_approval"] is True
    effect = preview["preview"]["effect"]
    assert effect["path"] == str(Path(workspace_dir) / "nested" / "preview.txt")
    assert effect["action"] == "create"
    assert effect["bytes"] == len("the real text".encode("utf-8"))
    assert effect["creates_folders"] == ["nested"]
    assert not (Path(workspace_dir) / "nested").exists(), "a dry run must create nothing"


def test_the_shell_preview_is_the_exact_command_and_a_scrubbed_environment(executor):
    preview = executor.preview(
        ExecutionRequest(tool="shell_run", args={"command": "echo hello"}, actor="test")
    )
    effect = preview["preview"]["effect"]
    assert effect["command"] == "echo hello"
    assert effect["cwd"] == str(Path(os.environ["WORKSPACE_DIR"]).resolve())
    assert "SECRET_TOKEN" not in json.dumps(effect), "the preview must not print a secret"


# ---------------------------------------------------------------- the sandbox
@pytest.mark.parametrize(
    "path",
    [
        "../outside.txt",
        "a/../../outside.txt",
        "/etc/passwd",
        "..",
        "C:/windows/system32/config",
    ],
)
def test_a_traversal_is_refused_and_nothing_is_written(executor, workspace_dir, path):
    result = executor.preview(ExecutionRequest(tool="workspace_write", args={"path": path, "content": "x"}, actor="test"))
    assert result["ok"] is False
    assert "not allowed" in result["error"] or "escapes" in result["error"] or "empty" in result["error"]
    assert not (Path(workspace_dir).parent / "outside.txt").exists()


def test_a_traversal_through_the_api_is_refused_too(client):
    response = client.post("/api/tools/workspace_read/run", json={"args": {"path": "../../etc/passwd"}})
    assert response.status_code == 400
    assert "not allowed" in response.json()["detail"]


def test_a_symlink_that_points_out_of_the_workspace_is_refused(executor, workspace_dir, tmp_path):
    root = Path(workspace_dir)
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("do not read me", encoding="utf-8")
    link = root / "escape-link"
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to(outside)

    read = executor.execute(ExecutionRequest(tool="workspace_read", args={"path": "escape-link"}, actor="test"))
    assert read.ok is False
    assert "symbolic links" in (read.error or "")

    # A write through the link is refused as well. It still becomes a pending
    # approval, because that is what every refused-but-approvable write does, and
    # the approval's own preview carries the refusal; spending it fails and the
    # file outside the workspace is untouched.
    write = executor.execute(
        ExecutionRequest(tool="workspace_write", args={"path": "escape-link", "content": "overwritten"}, actor="test")
    )
    assert write.decision == "require_approval"
    assert "symbolic links" in write.approval["preview"]
    approvals_store.decide(write.approval["id"], "approved", "test", "")
    spent = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": "escape-link", "content": "overwritten"},
            approval_id=write.approval["id"],
            actor="test",
        )
    )
    assert spent.ok is False
    assert "symbolic links" in (spent.error or "")
    assert outside.read_text(encoding="utf-8") == "do not read me"
    link.unlink()


def test_a_symlinked_directory_is_refused_as_well(executor, workspace_dir, tmp_path):
    root = Path(workspace_dir)
    outside = tmp_path / "outside-dir"
    outside.mkdir(exist_ok=True)
    link = root / "escape-dir"
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to(outside, target_is_directory=True)
    result = executor.preview(
        ExecutionRequest(tool="workspace_write", args={"path": "escape-dir/file.txt", "content": "x"}, actor="test")
    )
    assert result["ok"] is False
    assert "symbolic links" in result["error"]
    assert not (outside / "file.txt").exists()
    link.unlink()


# ------------------------------------------------------- the approval is bound
def test_an_approval_for_one_call_cannot_run_a_different_call(executor, workspace_dir):
    """The confused deputy: a yes to one write must not authorise another."""
    approval = _approved(executor, "workspace_write", {"path": "deputy-a.txt", "content": "the approved text"})

    result = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": "deputy-b.txt", "content": "the approved text"},
            approval_id=approval["id"],
            actor="attacker",
        )
    )
    assert result.ok is False
    assert "different arguments" in (result.error or "")
    assert not (Path(workspace_dir) / "deputy-b.txt").exists()
    # The approval was not burned by the attempt: the call it was granted for
    # still runs.
    stored = approvals_store.get(approval["id"])
    assert stored["status"] == "approved" and stored["used"] is False

    real = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": "deputy-a.txt", "content": "the approved text"},
            approval_id=approval["id"],
            actor="owner",
        )
    )
    assert real.ok is True, real.error
    assert (Path(workspace_dir) / "deputy-a.txt").read_text(encoding="utf-8") == "the approved text"


def test_an_approval_for_one_tool_cannot_run_another_tool(executor):
    approval = _approved(executor, "workspace_write", {"path": "cross-tool.txt", "content": "x"})
    result = executor.execute(
        ExecutionRequest(tool="shell_run", args={"command": "echo pwned"}, approval_id=approval["id"], actor="attacker")
    )
    assert result.ok is False
    assert "different tool" in (result.error or "")


def test_an_old_approval_cannot_be_replayed(executor, workspace_dir):
    approval = _approved(executor, "workspace_write", {"path": "replay.txt", "content": "first"})
    first = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": "replay.txt", "content": "first"},
            approval_id=approval["id"],
            actor="owner",
        )
    )
    assert first.ok is True, first.error

    (Path(workspace_dir) / "replay.txt").unlink()
    replay = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": "replay.txt", "content": "first"},
            approval_id=approval["id"],
            actor="attacker",
        )
    )
    assert replay.ok is False
    assert "already used" in (replay.error or "")
    assert not (Path(workspace_dir) / "replay.txt").exists(), "a replayed approval must not write again"


def test_an_approval_cannot_be_used_on_a_different_task(executor):
    approval = _approved(executor, "workspace_write", {"path": "task-scope.txt", "content": "x"}, task_id=None)
    result = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": "task-scope.txt", "content": "x"},
            approval_id=approval["id"],
            task_id=41,
            actor="attacker",
        )
    )
    assert result.ok is False
    assert "different task" in (result.error or "")


def test_the_preview_is_recomputed_and_a_changed_world_refuses_the_call(executor, workspace_dir):
    """What a person approved is what runs, or nothing runs."""
    target = Path(workspace_dir) / "drift.txt"
    target.write_text("original", encoding="utf-8")
    approval = _approved(executor, "workspace_write", {"path": "drift.txt", "content": "new content"})
    import hashlib

    assert "overwrite" in approval["preview"]
    assert hashlib.sha256(b"original").hexdigest() in approval["preview"]

    # The file changes after the human read the preview.
    target.write_text("something else entirely", encoding="utf-8")

    result = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": "drift.txt", "content": "new content"},
            approval_id=approval["id"],
            actor="owner",
        )
    )
    assert result.ok is False
    assert "no longer matches" in (result.error or "")
    assert target.read_text(encoding="utf-8") == "something else entirely"
    assert approvals_store.get(approval["id"])["status"] == "approved", "the approval must stay unspent"


# ------------------------------------------------------------- the process box
def test_a_command_reports_its_exit_code_and_its_working_directory(executor):
    result = executor.execute(
        ExecutionRequest(tool="shell_run", args={"command": "pwd; exit 3"}, approval_id=None, actor="test")
    )
    assert result.decision == "require_approval"
    approval = result.approval
    approvals_store.decide(approval["id"], "approved", "test", "")
    ran = executor.execute(
        ExecutionRequest(
            tool="shell_run", args={"command": "pwd; exit 3"}, approval_id=approval["id"], actor="test"
        )
    )
    assert ran.ok is True, ran.error
    assert ran.output["exit_code"] == 3
    assert ran.output["cwd"] == str(Path(os.environ["WORKSPACE_DIR"]).resolve())
    assert ran.output["stdout"].strip() == ran.output["cwd"]


def test_a_command_does_not_inherit_the_server_environment(executor, monkeypatch):
    monkeypatch.setenv("PROVIDER_API_KEY", "sk-live-must-not-leak")
    approval = _approved(executor, "shell_run", {"command": "env"})
    ran = executor.execute(
        ExecutionRequest(tool="shell_run", args={"command": "env"}, approval_id=approval["id"], actor="test")
    )
    assert ran.ok is True, ran.error
    assert "PROVIDER_API_KEY" not in ran.output["stdout"]
    assert "sk-live-must-not-leak" not in ran.output["stdout"]
    assert "PATH=" in ran.output["stdout"]


def test_a_command_that_overruns_its_budget_is_killed(executor):
    args = {"command": "sleep 5", "timeout_seconds": 1}
    approval = _approved(executor, "shell_run", args)
    started = time.monotonic()
    ran = executor.execute(
        ExecutionRequest(tool="shell_run", args=args, approval_id=approval["id"], actor="test")
    )
    elapsed = time.monotonic() - started
    assert ran.ok is False
    assert "did not finish" in (ran.error or "")
    assert elapsed < 4, f"the command was allowed to run for {elapsed:.1f}s"


def test_a_huge_output_is_capped_and_the_cap_is_recorded(executor):
    command = "head -c 200000 /dev/zero | tr '\\0' 'a'"
    approval = _approved(executor, "shell_run", {"command": command})
    ran = executor.execute(
        ExecutionRequest(tool="shell_run", args={"command": command}, approval_id=approval["id"], actor="test")
    )
    assert ran.ok is True, ran.error
    assert ran.output["truncated"] is True
    assert len(ran.output["stdout"]) <= 64_000
    row = audit_log.entries(tool="shell_run", limit=1)[0]
    assert row["exit_status"] == "ok"
    assert row["result_hash"], "the result of a capped run is still hashed"


# ------------------------------------------------------------------ the log
def test_every_call_is_recorded_whether_it_ran_was_refused_or_is_waiting(executor, workspace_dir):
    ran = executor.execute(ExecutionRequest(tool="calculator", args={"expression": "2+2"}, actor="log-test"))
    refused = executor.execute(ExecutionRequest(tool="nope", args={}, actor="log-test"))
    waiting = executor.execute(
        ExecutionRequest(tool="workspace_write", args={"path": "log-wait.txt", "content": "x"}, actor="log-test")
    )
    assert ran.ok and not refused.ok and waiting.decision == "require_approval"

    rows = audit_log.entries(limit=50)
    mine = [row for row in rows if row["actor"] == "log-test"]
    decisions = {row["decision"] for row in mine}
    assert {"ran", "refused", "awaiting_approval"} <= decisions, decisions
    states = {row["exit_status"] for row in mine}
    assert {"ok", "refused", "not_run"} <= states, states
    for row in mine:
        assert row["tool"] and row["tier"] is not None
        assert row["args_hash"], row
        assert row["exit_status"], row
        assert row["duration_ms"] is not None, row


def test_a_row_carries_the_readable_arguments_next_to_their_hash_and_the_result_hash(executor):
    result = executor.execute(
        ExecutionRequest(tool="calculator", args={"expression": "10*10"}, actor="log-detail")
    )
    assert result.ok is True
    row = audit_log.entries(call_id=result.call_id, limit=1)[0]
    assert row["tool"] == "calculator"
    assert row["tier"] == TIER_READ_ONLY
    assert row["decision"] == "ran"
    assert "10*10" in row["args"], "the readable arguments must be in the row"
    assert row["args_hash"] == approvals_store.args_hash("calculator", {"expression": "10*10"})
    assert row["result_hash"], "the result must be hashed"
    assert row["result_bytes"] > 0
    assert row["decided_by"] in (None, "", "policy")


def test_a_secret_in_the_arguments_is_redacted_in_the_readable_copy(executor):
    result = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": "secret-args.txt", "content": "api_key=sk-live-abcdef123456"},
            actor="log-redact",
        )
    )
    row = audit_log.entries(approval_id=result.approval["id"], limit=1)[0]
    assert "sk-live-abcdef123456" not in row["args"]
    assert "***" in row["args"]


def test_the_log_answers_what_happened_on_a_past_day(executor):
    executor.execute(ExecutionRequest(tool="calculator", args={"expression": "1+1"}, actor="day-query"))
    today = time.strftime("%Y-%m-%d", time.gmtime())
    rows = audit_log.entries(day=today, tool="calculator", limit=100)
    assert rows, "today's calculator calls must be queryable by day and tool"
    assert all(row["tool"] == "calculator" for row in rows)
    assert all(row["day"] == today for row in rows)
    summary = audit_log.summary(today)
    assert summary["total"] >= len(rows)
    assert summary["by_decision"].get("ran", 0) >= 1


def test_the_log_survives_a_restart(executor):
    """A new process, a new connection: the record is still there."""
    result = executor.execute(ExecutionRequest(tool="calculator", args={"expression": "3+4"}, actor="restart"))
    script = (
        "import json, os\n"
        "from app.tools import audit_log\n"
        "rows = audit_log.entries(call_id=os.environ['CALL_ID'], limit=1)\n"
        "print(json.dumps(rows[0]['decision'] if rows else 'missing'))\n"
    )
    env = dict(os.environ, CALL_ID=result.call_id)
    root = Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [sys.executable, "-c", script], cwd=str(root), env=env, capture_output=True, text=True, timeout=60
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout.strip()) == "ran"


def test_an_edited_row_breaks_the_chain(executor):
    executor.execute(ExecutionRequest(tool="calculator", args={"expression": "5+5"}, actor="chain"))
    ok, message = audit_log.verify_chain()
    assert ok is True, message
    with connect() as c:
        row = c.execute("SELECT id, decision FROM tool_calls ORDER BY id DESC LIMIT 1").fetchone()
        c.execute("UPDATE tool_calls SET decision='refused' WHERE id=?", (row["id"],))
    try:
        ok, message = audit_log.verify_chain()
        assert ok is False
        assert "does not match" in message
    finally:
        with connect() as c:
            c.execute("UPDATE tool_calls SET decision=? WHERE id=?", (row["decision"], row["id"]))
    assert audit_log.verify_chain()[0] is True


def test_the_audit_endpoint_reports_the_day_and_the_chain(client):
    client.post("/api/tools/calculator/run", json={"args": {"expression": "9*9"}})
    body = client.get("/api/tools/audit?limit=200").json()
    assert body["count"] >= 1
    assert body["chain"]["ok"] is True, body["chain"]
    assert any(entry["tool"] == "calculator" for entry in body["entries"])
    assert "by_decision" in body["summary"]


def test_the_dry_run_endpoint_changes_nothing_and_needs_no_approval(client, workspace_dir):
    response = client.post(
        "/api/tools/workspace_write/dry-run",
        json={"args": {"path": "dry-run-only.txt", "content": "nothing yet"}},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["requires_approval"] is True
    assert body["preview"]["effect"]["path"].endswith("dry-run-only.txt")
    assert not (Path(workspace_dir) / "dry-run-only.txt").exists()
    pending = client.get("/api/approvals?status=pending&limit=200").json()["approvals"]
    assert not [item for item in pending if (item.get("args") or {}).get("path") == "dry-run-only.txt"]
