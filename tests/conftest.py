"""Test setup: a throwaway database and workspace for the whole session."""

import os
import tempfile
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="youssef-ai-tests-"))
os.environ["AI_PROVIDER"] = "mock"
# Tests never reach a real keyless provider unless a test opts in explicitly
# with a mock transport.
os.environ["KEYLESS_FALLBACK_ENABLED"] = "0"
# External services are OFF by default in production; the test suite
# explicitly activates the ones it exercises with mocked transports.
# Tests for the default-off behaviour monkeypatch the config flags off.
os.environ["EDGE_TTS_ENABLED"] = "1"
os.environ["WEB_ACCESS_ENABLED"] = "1"
os.environ["VIDEO_PROVIDER_ENABLED"] = "1"
os.environ["XAI_DISABLE_VOICE_PREWARM"] = "1"
# The whole suite shares one session DB/client, so production register/
# guest caps (30/hour per client) make late tests flake depending on
# order and speed. Raise them here; limit-specific tests monkeypatch
# the env var down themselves.
os.environ.setdefault("RATE_LIMIT_REGISTER", "100000")
os.environ.setdefault("RATE_LIMIT_GUEST", "100000")
os.environ["DATABASE_PATH"] = str(_TMP / "test.db")
os.environ["WORKSPACE_DIR"] = str(_TMP / "workspace")
os.environ["AUDIT_ANCHOR_PATH"] = str(_TMP / "audit_anchor.jsonl")
# Keys and the provider choice are written next to the database in real use.
# In a test run they go to the temporary directory too, so a test can never
# leave a key in the repository.
os.environ["PROVIDER_KEYS_PATH"] = str(_TMP / "provider_keys.json")
os.environ["PROVIDER_SETTINGS_PATH"] = str(_TMP / "provider_settings.json")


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


@pytest.fixture(scope="session")
def settle_job(client):
    """Wait for the worker to finish one approved tool call, and return the job.

    An approved standalone tool call is queued and run by the worker, so a test
    that wants to look at what it did asks the job for the outcome instead of
    reading it out of the response of the request that only approved it. Every
    assertion that follows is exactly the one the test made before: only the
    wait is new.
    """
    import time

    def _settle_job(response_or_job, timeout: float = 30.0) -> dict:
        job = response_or_job
        if hasattr(job, "json"):
            job = job.json()
        if isinstance(job, dict) and "job" in job:
            job = job["job"]
        if not job or job.get("id") is None:
            raise AssertionError("no job was queued for this approval")
        deadline = time.time() + timeout
        while True:
            current = client.get(f"/api/tools/jobs/{job['id']}").json()
            if current.get("status") in ("done", "failed"):
                return current
            if time.time() > deadline:
                raise AssertionError(
                    f"job {job['id']} was still {current.get('status')} after {timeout}s"
                )
            time.sleep(0.02)

    return _settle_job


@pytest.fixture(autouse=True)
def _no_key_leaks():
    """No test may leave a provider key behind for the next one.

    The key store is process-wide by design (one process, one set of keys), so a
    test that saves a key would otherwise decide what the next test's routing
    does. Clearing it before and after every test keeps each one honest, and
    keeps a real key out of a test run's leftovers.
    """
    from app import keys

    keys._keys.clear()
    yield
    keys._keys.clear()
