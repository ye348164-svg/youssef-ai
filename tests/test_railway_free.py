"""Cycle 7: Railway Free hosting (no card), volume data, healthcheck."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_railway_toml_dockerfile_healthcheck_no_secrets():
    text = (ROOT / "railway.toml").read_text(encoding="utf-8")
    assert 'builder = "DOCKERFILE"' in text
    assert 'dockerfilePath = "Dockerfile"' in text
    assert "$PORT" in text
    assert 'healthcheckPath = "/api/health"' in text
    assert "numReplicas = 1" in text
    assert "sb_secret_" not in text and "gsk_" not in text
    assert "API_KEY" not in text and "SECRET" not in text


def test_dockerfile_volume_paths_and_light_limits():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "DATABASE_PATH=/data/youssef_ai.db" in text
    assert "WORKSPACE_DIR=/data/workspace" in text
    assert "AUDIT_ANCHOR_PATH=/data/audit_anchor.jsonl" in text
    assert "MAX_CONCURRENT_TOOL_RUNS=1" in text
    assert "USER_DAILY_TASK_LIMIT=20" in text
    assert "${PORT:-8000}" in text
    assert "/api/health" in text


def test_railway_doc_honest_limits_and_env():
    text = (ROOT / "docs" / "railway-deploy.md").read_text(encoding="utf-8")
    for needle in ("من غير بطاقة", "5 دولار", "0.5GB", "بينام",
                   "/data", "SUPABASE_SECRET_KEY", "OWNER_EMAILS",
                   "GROQ_API_KEY", "/api/health"):
        assert needle in text, needle
    assert "sb_secret_" not in text
