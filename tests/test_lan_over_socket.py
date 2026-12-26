"""LAN mode over a real socket, from a peer that is not loopback.

The in-process test client always looks local, which is why the suite could not
see this: the loopback guard refused every request from another machine, even in
LAN mode with a pairing token, so the phone could never reach the server that
run.py was willing to expose. These tests start the real server on 0.0.0.0 and
talk to it over the machine's own network address, so the peer really is
non-loopback. Before the fix the first test fails with 403 on /api/health and on
/pair; after it, the pairing gate is what answers, and the default mode still
refuses everything.
"""

import contextlib
import http.client
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "socket-pair-token-123"


def _non_loopback_ipv4() -> str | None:
    candidates = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            candidates.append(info[4][0])
    except OSError:
        pass
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        candidates.append(probe.getsockname()[0])
    except OSError:
        pass
    finally:
        probe.close()
    for address in candidates:
        if address and not address.startswith("127.") and address != "0.0.0.0":
            return address
    return None


def _free_port() -> int:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("0.0.0.0", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def _request(ip, port, path, method="GET", headers=None, body=None, timeout=10):
    connection = http.client.HTTPConnection(ip, port, timeout=timeout)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        payload = response.read()
        return response.status, dict(response.getheaders()), payload
    finally:
        connection.close()


@contextlib.contextmanager
def _server(tmp_path: Path, mode: str, token: str | None):
    port = _free_port()
    env = os.environ.copy()
    env.update(
        {
            "DATABASE_PATH": str(tmp_path / "socket.db"),
            "AUDIT_ANCHOR_PATH": str(tmp_path / "socket-anchor.jsonl"),
            "WORKSPACE_DIR": str(tmp_path / "socket-workspace"),
            "AI_PROVIDER": "mock",
            "AUTH_MODE": mode,
        }
    )
    for name in ("AUTH_TOKEN", "AUTH_SESSION_SECRET", "AUTH_COOKIE_SECURE"):
        env.pop(name, None)
    if token:
        env["AUTH_TOKEN"] = token
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", str(port),
         "--log-level", "warning"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.time() + 40
        ready = False
        while time.time() < deadline:
            if process.poll() is not None:
                output = process.stdout.read().decode("utf-8", "replace")[-3000:]
                pytest.fail(f"the server exited before it served: {output}")
            try:
                status, _, _ = _request("127.0.0.1", port, "/api/health", timeout=2)
                if status in (200, 403):
                    ready = True
                    break
            except OSError:
                time.sleep(0.2)
        if not ready:
            pytest.fail("the server did not start in time")
        yield port
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


@pytest.fixture(scope="module")
def remote_ip():
    address = _non_loopback_ipv4()
    if not address:
        pytest.skip("this machine has no non-loopback IPv4 address to connect from")
    return address


def test_lan_mode_with_a_token_serves_the_pairing_gate_to_another_machine(remote_ip, tmp_path):
    with _server(tmp_path, "lan", TOKEN) as port:
        status, _, body = _request(remote_ip, port, "/api/health")
        assert status == 200, body

        status, _, body = _request(remote_ip, port, "/api/conversations")
        assert status == 401, f"the pairing gate must answer, not the loopback guard: {body}"

        status, _, body = _request(remote_ip, port, "/pair?t=wrong-token")
        assert status == 401, body

        status, headers, body = _request(remote_ip, port, f"/pair?t={TOKEN}&device=socket-test")
        assert status == 200, body
        cookie = headers.get("set-cookie", "").split(";")[0]
        assert cookie.startswith("yai_session=")

        status, _, body = _request(remote_ip, port, "/api/conversations", headers={"Cookie": cookie})
        assert status == 200, body


def test_a_cross_origin_post_is_still_refused_over_the_socket(remote_ip, tmp_path):
    """Opening the network door must not open the browser door."""
    with _server(tmp_path, "lan", TOKEN) as port:
        status, headers, _ = _request(remote_ip, port, f"/pair?t={TOKEN}&device=socket-test")
        assert status == 200
        cookie = headers.get("set-cookie", "").split(";")[0]

        payload = json.dumps({"content": "من موقع تاني"})
        headers = {"Cookie": cookie, "Content-Type": "application/json", "Origin": "http://evil.example"}
        status, _, body = _request(remote_ip, port, "/api/memories", method="POST", headers=headers, body=payload)
        assert status == 403, body

        headers["Origin"] = f"http://{remote_ip}:{port}"
        status, _, body = _request(remote_ip, port, "/api/memories", method="POST", headers=headers, body=payload)
        assert status == 200, body


def test_loopback_mode_still_refuses_another_machine(remote_ip, tmp_path):
    with _server(tmp_path, "loopback", None) as port:
        status, _, body = _request(remote_ip, port, "/api/health")
        assert status == 403, body
        assert "غير محلية" in body.decode("utf-8")

        status, _, _ = _request(remote_ip, port, "/pair?t=x")
        assert status == 403


def test_lan_mode_without_a_token_still_refuses_another_machine(remote_ip, tmp_path):
    with _server(tmp_path, "lan", None) as port:
        status, _, body = _request(remote_ip, port, "/api/health")
        assert status == 403, body
        assert "غير محلية" in body.decode("utf-8")
