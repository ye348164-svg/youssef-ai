"""Devices layer honesty, and a real local video assembled from images."""

import shutil
import struct
import zlib

import pytest


def _png(path, rgb):
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes(rgb) * 64 for _ in range(64))
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def test_environment_status_probes_instead_of_claiming(client):
    status = client.get("/api/devices/status").json()
    assert status["computer"]["available"] is True
    assert status["video"]["available"] is bool(shutil.which("ffmpeg"))
    # No phone/emulator is claimed without adb actually answering.
    if not shutil.which("adb"):
        assert status["phone"]["available"] is False
        assert status["emulator"]["available"] is False
    check = client.get("/api/devices/check", params={"need": "phone"}).json()
    assert check["available"] is status["phone"]["available"]
    if not check["available"]:
        assert check["reason"]
    bogus = client.get("/api/devices/check", params={"need": "spaceship"}).json()
    assert bogus["available"] is False


def test_device_status_tool_through_agent(client, settle):
    task = settle(client.post("/api/agent/run", json={"goal": "عندك تليفون؟"}))
    assert task["status"] == "completed", task
    assert "phone" in (task["result"] or "")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not in this runtime")
def test_video_slideshow_through_agent_with_approval(client, settle, workspace_dir):
    workspace_dir.mkdir(parents=True, exist_ok=True)
    _png(workspace_dir / "frame-a.png", (200, 40, 40))
    _png(workspace_dir / "frame-b.png", (40, 80, 200))
    run = client.post("/api/agent/run",
                      json={"goal": "اعمل فيديو من frame-a.png و frame-b.png"})
    task = settle(run)
    assert task["status"] == "awaiting_approval"
    approval = [a for a in task["approvals"] if a["status"] == "pending"][0]
    client.post(f"/api/approvals/{approval['id']}/approve", json={})
    task = settle(task)
    assert task["status"] == "completed", task
    videos = sorted(workspace_dir.glob("video-*.mp4"),
                    key=lambda p: p.stat().st_mtime)
    assert videos and videos[-1].stat().st_size > 1000
    info = client.post("/api/tools/media_info/run",
                       json={"args": {"path": videos[-1].name}}).json()["output"]
    assert info["kind"] == "video"
    assert info["duration_seconds"] >= 3
