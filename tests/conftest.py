"""Test setup: a throwaway database and workspace for the whole session."""

import os
import tempfile
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="youssef-ai-tests-"))
os.environ["AI_PROVIDER"] = "mock"
os.environ["DATABASE_PATH"] = str(_TMP / "test.db")
os.environ["WORKSPACE_DIR"] = str(_TMP / "workspace")
os.environ["AUDIT_ANCHOR_PATH"] = str(_TMP / "audit_anchor.jsonl")


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient

    from app.db import init_db
    from app.main import app

    init_db()
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def workspace_dir():
    return Path(os.environ["WORKSPACE_DIR"])


@pytest.fixture(scope="session")
def settle(client):
    """Wait for the background worker to bring a task to rest, and return it.

    A task is queued by the request and run by the worker, so a test that wants
    to look at what the task became asks for it here instead of reading the
    response of the request that only queued it. Every assertion that follows
    is exactly the one the test made before: only the wait is new.
    """
    import time

    def _settle(task_or_response, timeout: float = 30.0) -> dict:
        task = task_or_response
        if hasattr(task, "json"):
            task = task.json()
        task_id = task["id"]
        deadline = time.time() + timeout
        while True:
            current = client.get(f"/api/agent/tasks/{task_id}").json()
            if current.get("status") not in ("queued", "running"):
                return current
            if time.time() > deadline:
                raise AssertionError(
                    f"task {task_id} was still {current.get('status')} after {timeout}s"
                )
            time.sleep(0.02)

    return _settle
