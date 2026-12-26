"""The eight findings from the third review, one test each.

Every test here checks a mechanism, not an endpoint: the claim is that the hole
cannot be reopened without the test failing.
"""

import os
import threading
from pathlib import Path

import pytest

from app import config
from app.agent import approvals as approvals_store
from app.db import connect, init_db
from app.services import audit
from app.services.secrets import redact
from app.tools import workspace as workspace_tools
from app.tools.base import Tool, ToolError, ToolResult, RISK_CONFIRM
from app.tools.executor import ExecutionRequest, ToolExecutor
from app.tools.registry import ToolRegistry, build_default_registry


@pytest.fixture(autouse=True)
def _database():
    """Every test here needs the schema, whether or not it uses the client."""
    init_db()


@pytest.fixture(scope="module")
def executor():
    return ToolExecutor(build_default_registry())


def test_approval_requires_the_exact_task_and_step():
    approval = approvals_store.create(41, 7, "workspace_write", {"path": "bind.txt", "content": "x"}, reason="test")
    approvals_store.decide(approval["id"], "approved", "test", "")
    payload = {"path": "bind.txt", "content": "x"}

    with pytest.raises(approvals_store.ApprovalError):
        approvals_store.consume(approval["id"], "workspace_write", payload)
    with pytest.raises(approvals_store.ApprovalError):
        approvals_store.consume(approval["id"], "workspace_write", payload, task_id=42, step_id=7)
    with pytest.raises(approvals_store.ApprovalError):
        approvals_store.consume(approval["id"], "workspace_write", payload, task_id=41, step_id=8)
    approvals_store.consume(approval["id"], "workspace_write", payload, task_id=41, step_id=7)
    with pytest.raises(approvals_store.ApprovalError):
        approvals_store.consume(approval["id"], "workspace_write", payload, task_id=41, step_id=7)


def test_workspace_refuses_when_the_platform_cannot_walk_descriptors(monkeypatch, workspace_dir):
    monkeypatch.setattr(os, "supports_dir_fd", set(), raising=False)
    root = Path(workspace_dir)
    with pytest.raises(ToolError) as error:
        workspace_tools._open_file(root, "x.txt", root / "x.txt", os.O_WRONLY | os.O_CREAT)
    assert "refused" in str(error.value)


def test_audit_chain_stays_one_straight_line_under_concurrent_writes():
    before = audit.count()

    def writer(index):
        for step in range(5):
            audit.record("concurrency.probe", actor=f"t{index}", detail=f"{index}-{step}")

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert audit.count() == before + 30
    ok, message = audit.verify_chain()
    assert ok, message

    with connect() as c:
        rows = c.execute("SELECT id, prev_hash, row_hash FROM audit_log ORDER BY id ASC").fetchall()
    previous = audit.GENESIS
    for row in rows:
        assert row["prev_hash"] == previous, f"row {row['id']} does not follow the row before it"
        previous = row["row_hash"]


def test_verification_covers_every_row_not_just_the_first_page():
    ok, message = audit.verify_chain()
    assert ok, message
    assert message.startswith(str(audit.count())), message


def test_legacy_rows_are_chained_on_startup():
    with connect() as c:
        c.execute("INSERT INTO audit_log(action, actor, detail) VALUES ('legacy.row', 'old', 'before the chain')")
        legacy_id = c.execute("SELECT MAX(id) AS id FROM audit_log").fetchone()["id"]
        row = c.execute("SELECT row_hash FROM audit_log WHERE id=?", (legacy_id,)).fetchone()
        assert row["row_hash"] is None

    init_db()

    with connect() as c:
        row = c.execute("SELECT prev_hash, row_hash FROM audit_log WHERE id=?", (legacy_id,)).fetchone()
    assert row["row_hash"] and row["prev_hash"]
    ok, message = audit.verify_chain()
    assert ok, message


def test_redaction_covers_the_shapes_that_leak():
    for text in (
        "key sk-live-abcdef123456",
        "token ghp_abcdefgh12345678",
        "Authorization: Bearer abcdef1234567890",
        "api_key=supersecretvalue",
        "https://user:hunter2@example.com/x",
    ):
        assert "hunter2" not in redact(text)
        assert redact(text) != text


def test_a_provider_error_never_reaches_the_client_or_the_log(client, monkeypatch, capsys):
    import app.main as main_module

    secret = "sk-live-9f8e7d6c5b4a"

    async def boom(messages):
        raise RuntimeError(f"provider rejected key {secret} for https://api.example.com")

    monkeypatch.setattr(main_module, "chat", boom)
    response = client.post("/api/chat", json={"message": "hello"})
    captured = capsys.readouterr()

    assert response.status_code == 503
    assert secret not in response.text
    assert secret not in captured.out
    assert secret not in captured.err


def test_a_cross_origin_post_is_refused(client):
    response = client.post(
        "/api/memories",
        json={"content": "من أصل خارجي"},
        headers={"origin": "https://evil.example", "host": "127.0.0.1:8000"},
    )
    assert response.status_code == 403, response.text


def test_a_same_origin_post_is_served(client):
    response = client.post(
        "/api/memories",
        json={"content": "من نفس الأصل"},
        headers={"origin": "http://127.0.0.1:8000", "host": "127.0.0.1:8000"},
    )
    assert response.status_code == 200, response.text


def test_an_approval_cannot_run_the_tool_twice_even_without_its_audit_entry(client, executor):
    approval = approvals_store.create(None, None, "workspace_write", {"path": "once.txt", "content": "once"}, reason="test")
    approvals_store.decide(approval["id"], "approved", "test", "")
    with connect() as c:
        c.execute(
            "INSERT INTO executions(approval_id, tool, status) VALUES (?, 'workspace_write', 'started')",
            (approval["id"],),
        )
    result = executor.execute(
        ExecutionRequest(
            tool="workspace_write",
            args={"path": "once.txt", "content": "once"},
            approval_id=approval["id"],
            actor="test",
        )
    )
    assert result.ok is False
    assert "already used" in (result.error or "")


def test_the_step_cap_is_ten_and_a_request_cannot_raise_it():
    assert config.AGENT_MAX_STEPS == 10
    source = (Path(__file__).resolve().parents[1] / "app" / "agent" / "orchestrator.py").read_text(encoding="utf-8")
    assert "min(int(max_steps or config.AGENT_MAX_STEPS), config.AGENT_MAX_STEPS)" in source


def test_tool_output_is_capped(monkeypatch):
    def big():
        return ToolResult(ok=True, output="x" * 5000)

    registry = ToolRegistry()
    registry.register(Tool(name="big", description="returns a lot", params={}, func=big, risk=RISK_CONFIRM))
    monkeypatch.setattr(config, "MAX_TOOL_OUTPUT_BYTES", 500)
    executor = ToolExecutor(registry)
    approval = approvals_store.create(None, None, "big", {}, reason="test")
    approvals_store.decide(approval["id"], "approved", "test", "")
    result = executor.execute(ExecutionRequest(tool="big", args={}, approval_id=approval["id"], actor="test"))
    assert result.ok is True
    assert result.output["truncated"] is True
    assert result.output["limit_bytes"] == 500
