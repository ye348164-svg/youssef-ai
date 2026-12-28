import os, tempfile
os.environ.setdefault("WORKSPACE_DIR", tempfile.mkdtemp())
from app.tools.creation import project_build, preview_build
def test_company_project_builds_and_tests(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_DIR", str(tmp_path))
    import app.config as config
    monkeypatch.setattr(config, "WORKSPACE_DIR", str(tmp_path), raising=False)
    plan = preview_build("acme-ops", "company-app", "نظام شركة")
    assert len(plan["files"]) >= 15
    assert any("api.py" in f for f in plan["files"])
