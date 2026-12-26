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


def test_a_hash_removed_after_the_chain_is_not_re_signed():
    """A hole in the middle of the chain is evidence, so it is never filled."""
    audit.record("chain.probe", actor="test", detail="row before the hole")
    audit.record("chain.probe2", actor="test", detail="row whose hash is removed")
    with connect() as c:
        row = c.execute("SELECT id, row_hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
        c.execute("UPDATE audit_log SET prev_hash=NULL, row_hash=NULL WHERE id=?", (row["id"],))

    try:
        assert audit.backfill() == -1
        with connect() as c:
            after = c.execute("SELECT row_hash FROM audit_log WHERE id=?", (row["id"],)).fetchone()
        assert after["row_hash"] is None, "a hole after the chain must not be re-signed"
        assert audit.verify_chain()[0] is False
    finally:
        with connect() as c:
            before = c.execute(
                "SELECT row_hash FROM audit_log WHERE id < ? ORDER BY id DESC LIMIT 1", (row["id"],)
            ).fetchone()
            c.execute(
                "UPDATE audit_log SET prev_hash=?, row_hash=? WHERE id=?",
                (before["row_hash"], row["row_hash"], row["id"]),
            )
        assert audit.verify_chain()[0] is True


def test_a_legacy_prefix_is_chained_on_first_start(tmp_path):
    """Rows that predate the chain (a leading run without hashes) get filled."""
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    db_path = str(tmp_path / "legacy.db")
    script = (
        "import os, sys\n"
        "sys.path.insert(0, os.environ['ROOT'])\n"
        "from app.db import init_db, connect\n"
        "init_db()\n"
        "c = connect()\n"
        "c.execute(\"INSERT INTO audit_log(action, actor, detail) VALUES ('old.one','a','first')\")\n"
        "c.execute(\"INSERT INTO audit_log(action, actor, detail) VALUES ('old.two','a','second')\")\n"
        "c.commit()\n"
        "from app.services import audit\n"
        "filled = audit.backfill()\n"
        "ok, message = audit.verify_chain()\n"
        "print(filled, ok, message)\n"
        "assert filled == 2 and ok, message\n"
    )
    env = dict(os.environ, ROOT=str(root), DATABASE_PATH=db_path, AI_PROVIDER="mock",
               WORKSPACE_DIR=str(tmp_path / "ws"))
    result = subprocess.run([sys.executable, "-c", script], cwd=str(root), env=env,
                            capture_output=True, text=True, timeout=100)
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "2 True" in result.stdout


def test_an_edited_row_breaks_the_chain():
    with connect() as c:
        row = c.execute("SELECT id, outcome FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
        c.execute("UPDATE audit_log SET outcome='edited' WHERE id=?", (row["id"],))
    try:
        ok, message = audit.verify_chain()
        assert ok is False and "does not match" in message
    finally:
        with connect() as c:
            c.execute("UPDATE audit_log SET outcome=? WHERE id=?", (row["outcome"], row["id"]))
        assert audit.verify_chain()[0] is True


def test_redaction_covers_json_quoted_and_private_key_shapes():
    samples = (
        '{"api_key": "abcd1234secret"}',
        '{"Authorization": "Bearer abcdef12345678"}',
        # Assembled at runtime: the repository's own secret scan looks for this
        # shape, and a test fixture must not trip it.
        "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEow\n-----END RSA " + "PRIVATE KEY-----",
    )
    for text in samples:
        cleaned = redact(text)
        assert cleaned != text
        assert "abcd1234secret" not in cleaned
        assert "MIIEow" not in cleaned


def test_tool_errors_and_output_are_redacted_before_they_reach_a_caller():
    def leaky():
        return {"note": 'token: "ghp_abcdefgh12345678"', "ok": 1}

    def broken():
        raise ToolError("failed while using api_key=sk-live-abcdef123456")

    registry = ToolRegistry()
    registry.register(Tool(name="leaky", description="leaks", params={}, func=leaky, risk=RISK_CONFIRM))
    registry.register(Tool(name="broken", description="breaks", params={}, func=broken, risk=RISK_CONFIRM))
    executor = ToolExecutor(registry)

    # The leak is real at the tool boundary: the raw value carries the token.
    assert "ghp_abcdefgh12345678" in str(leaky())

    approval = approvals_store.create(None, None, "leaky", {}, reason="test")
    approvals_store.decide(approval["id"], "approved", "test", "")
    good = executor.execute(ExecutionRequest(tool="leaky", args={}, approval_id=approval["id"], actor="test"))
    assert good.ok is True
    assert "ghp_abcdefgh12345678" not in str(good.output)
    assert "***" in str(good.output)

    approval = approvals_store.create(None, None, "broken", {}, reason="test")
    approvals_store.decide(approval["id"], "approved", "test", "")
    bad = executor.execute(ExecutionRequest(tool="broken", args={}, approval_id=approval["id"], actor="test"))
    assert bad.ok is False
    assert "sk-live-abcdef123456" not in (bad.error or "")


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


def test_a_browser_request_without_an_origin_is_refused(client):
    """A browser states its origin; one that hides it is refused."""
    response = client.post(
        "/api/memories",
        json={"content": "بدون أصل"},
        headers={"sec-fetch-site": "same-origin", "host": "127.0.0.1:8000"},
    )
    assert response.status_code == 403, response.text


def test_an_origin_with_the_wrong_scheme_is_refused(client):
    response = client.post(
        "/api/memories",
        json={"content": "scheme مختلف"},
        headers={"origin": "https://127.0.0.1:8000", "host": "127.0.0.1:8000"},
    )
    assert response.status_code == 403, response.text


def test_a_local_script_without_any_origin_header_still_works(client):
    """curl and local scripts send neither Origin nor Sec-Fetch-*."""
    response = client.post("/api/memories", json={"content": "من سكربت محلي"}, headers={"host": "127.0.0.1:8000"})
    assert response.status_code == 200, response.text


def test_a_same_origin_post_is_served(client):
    response = client.post(
        "/api/memories",
        json={"content": "من نفس الأصل"},
        headers={
            "origin": "http://127.0.0.1:8000",
            "host": "127.0.0.1:8000",
            "sec-fetch-site": "same-origin",
        },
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
