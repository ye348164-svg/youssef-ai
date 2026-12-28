"""Cycle 4: Render Free hosting (no card), ephemeral FS, snapshot."""
import io
import os
import sqlite3
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_render_yaml_free_plan_no_secrets():
    text = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert "plan: free" in text
    assert "healthCheckPath: /api/health" in text
    assert "$PORT" in text
    assert "AUTH_MODE" in text and "public" in text
    assert "SUPABASE_SECRET_KEY" in text and "sync: false" in text
    assert "sb_secret_" not in text and "service_role" not in text.split("SUPABASE_SECRET_KEY")[1][:80]
    assert "PYTHON_VERSION" in text


def test_waking_message_arabic_honest():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "السيرفر بيصحى" in html
    assert "حوالي دقيقة" in html
    assert "استضافة مجانية" in html


def test_snapshot_roundtrip(tmp_path, monkeypatch):
    from app import config, snapshot

    db = tmp_path / "y.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.execute("INSERT INTO t VALUES ('hello')")
    conn.commit(); conn.close()
    ws = tmp_path / "workspace"; ws.mkdir()
    (ws / "note.txt").write_text("keep me", encoding="utf-8")
    monkeypatch.setattr(config, "DATABASE_PATH", str(db))
    monkeypatch.setattr(config, "WORKSPACE_DIR", str(ws))
    monkeypatch.setattr(config, "AUDIT_ANCHOR_PATH", str(tmp_path / "anchor.jsonl"))
    monkeypatch.setattr(config, "PROVIDER_SETTINGS_PATH", str(tmp_path / "ps.json"))
    data = snapshot.build_snapshot()
    # wipe and restore
    db.unlink(); (ws / "note.txt").unlink()
    assert snapshot.restore_snapshot(data) is True
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT v FROM t").fetchone()[0] == "hello"
    conn.close()
    assert (ws / "note.txt").read_text(encoding="utf-8") == "keep me"


def test_snapshot_refuses_traversal(tmp_path, monkeypatch):
    from app import config, snapshot

    monkeypatch.setattr(config, "DATABASE_PATH", str(tmp_path / "y.db"))
    monkeypatch.setattr(config, "WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(config, "AUDIT_ANCHOR_PATH", str(tmp_path / "a.jsonl"))
    monkeypatch.setattr(config, "PROVIDER_SETTINGS_PATH", str(tmp_path / "ps.json"))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        payload = b"evil"
        info = tarfile.TarInfo("workspace/../evil.txt")
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    snapshot.restore_snapshot(buf.getvalue())
    assert not (tmp_path / "evil.txt").exists()


def test_snapshot_disabled_by_default(monkeypatch):
    from app import snapshot

    monkeypatch.delenv("SUPABASE_SNAPSHOT_ENABLED", raising=False)
    assert snapshot.enabled() is False
    assert snapshot.upload_now() is False
    assert snapshot.restore_on_boot() is False
    assert snapshot.status()["snapshot_enabled"] is False


def test_server_storage_uses_secret_key():
    import httpx
    from app.supabase_client import SupabaseClient, SupabaseConfig

    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        seen["path"] = request.url.path
        return httpx.Response(200, content=b"data")

    client = SupabaseClient(
        SupabaseConfig(url="https://x.supabase.co", publishable_key="pub",
                       secret_key="sec", bucket="user-files", enabled=True),
        transport=httpx.MockTransport(handler))
    assert client.server_download("_server/snap.tar.gz") == b"data"
    assert seen["auth"] == "Bearer sec"
    assert "_server" in seen["path"]
