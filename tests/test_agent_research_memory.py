"""The agent researches and remembers, end to end.

web_fetch is the browser-reading tool: approval-gated, SSRF-refusing, and
never routed through an ambient proxy. memory_search/memory_save close the
loop the chat already had but the agent did not. The network itself is
replaced at the tool's two seams (resolution and connection) so the tests
prove the validation and extraction logic without touching the internet;
everything else — planner, executor, approval gate, orchestrator, worker,
SQLite memory — is the real path.
"""

import pytest

from app.agent.planner import BasicPlanner
from app.tools import web
from app.tools.base import ToolError
from app.tools.registry import build_default_registry


class _FakeResponse:
    def __init__(self, status=200, headers=None, body=b""):
        self.status = status
        self._headers = list((headers or {}).items())
        self._body = body

    def getheaders(self):
        return self._headers

    def read(self, amount=-1):
        if amount is None or amount < 0:
            return self._body
        return self._body[:amount]


class _FakeConnection:
    def __init__(self, response):
        self._response = response
        self.requested = None

    def request(self, method, path, headers=None):
        self.requested = (method, path, headers or {})

    def getresponse(self):
        return self._response

    def close(self):
        pass


def _serve(monkeypatch, responses, addresses=None):
    """Serve queued responses; resolution answers a public address by default."""
    queue = list(responses)
    seen = []

    def fake_resolve(host):
        seen.append(host)
        return (addresses or {}).get(host, ["93.184.216.34"])

    def fake_open(scheme, address, port, host):
        return _FakeConnection(queue.pop(0))

    monkeypatch.setattr(web, "_resolve_host", fake_resolve)
    monkeypatch.setattr(web, "_open_connection", fake_open)
    # These tests pin the direct resolve-and-pin path; the operator-proxy
    # path has its own tests and must not leak in from the environment.
    monkeypatch.setattr(web, "_operator_proxy", lambda: None)
    return seen


HTML = (b"<html><head><title>Example Title</title><style>x{}</style></head>"
        b"<body><h1>Heading</h1><p>First paragraph.</p>"
        b"<script>alert(1)</script><p>Second &amp; last.</p></body></html>")


# --------------------------------------------------------------------- tools
def test_the_new_tools_are_registered_with_the_right_gates():
    registry = build_default_registry()
    assert registry.tier("web_fetch") == "destructive"
    assert registry.needs_approval("web_fetch") is True
    assert registry.tier("memory_search") == "read_only"
    assert registry.needs_approval("memory_search") is False
    assert registry.tier("memory_save") == "destructive"
    assert registry.needs_approval("memory_save") is True


def test_web_fetch_extracts_readable_text(monkeypatch):
    _serve(monkeypatch, [_FakeResponse(
        headers={"Content-Type": "text/html; charset=utf-8"}, body=HTML)])
    result = web.fetch_url("https://example.com/page")
    assert result["status"] == 200
    assert result["title"] == "Example Title"
    assert "First paragraph." in result["text"]
    assert "Second & last." in result["text"]
    assert "alert(1)" not in result["text"]


@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "ftp://example.com/x",
    "https://user:secret@example.com/",
    "https://example.com:8443/",
    "https://",
    "",
])
def test_web_fetch_refuses_bad_urls_without_network(url):
    with pytest.raises(ToolError):
        web.fetch_url(url)


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254",
    "::1", "::ffff:127.0.0.1", "0.0.0.0",
])
def test_web_fetch_refuses_non_public_addresses(monkeypatch, address):
    _serve(monkeypatch, [], addresses={"internal.example": [address]})
    with pytest.raises(ToolError, match="non-public"):
        web.fetch_url("https://internal.example/")


def test_a_redirect_to_a_private_address_is_refused(monkeypatch):
    _serve(
        monkeypatch,
        [_FakeResponse(status=302, headers={"Location": "http://169.254.169.254/latest"})],
        addresses={"example.com": ["93.184.216.34"], "169.254.169.254": ["169.254.169.254"]},
    )
    with pytest.raises(ToolError, match="non-public"):
        web.fetch_url("https://example.com/start")


def test_a_redirect_to_a_public_page_is_followed(monkeypatch):
    _serve(monkeypatch, [
        _FakeResponse(status=301, headers={"Location": "/final"}),
        _FakeResponse(headers={"Content-Type": "text/plain"}, body=b"landed"),
    ])
    result = web.fetch_url("https://example.com/start")
    assert result["url"] == "https://example.com/final"
    assert result["text"] == "landed"


def test_web_fetch_refuses_non_text_and_http_errors(monkeypatch):
    _serve(monkeypatch, [_FakeResponse(
        headers={"Content-Type": "application/octet-stream"}, body=b"\x00\x01")])
    with pytest.raises(ToolError, match="non-text"):
        web.fetch_url("https://example.com/blob")

    _serve(monkeypatch, [_FakeResponse(status=404, headers={"Content-Type": "text/html"})])
    with pytest.raises(ToolError, match="HTTP 404"):
        web.fetch_url("https://example.com/missing")


def test_the_fetch_preview_names_the_url_and_touches_no_network(monkeypatch):
    def explode(host):  # pragma: no cover - must not be called
        raise AssertionError("preview resolved a host")

    monkeypatch.setattr(web, "_resolve_host", explode)
    preview = web.preview_fetch("https://example.com/page")
    assert preview["host"] == "example.com"
    assert preview["url"] == "https://example.com/page"


# ------------------------------------------------------------------- planner
def test_the_planner_routes_a_url_to_web_fetch_not_a_file():
    steps = BasicPlanner().plan("اجلب https://example.com/news ولخصها")
    assert steps[0].tool == "web_fetch"
    assert steps[0].args == {"url": "https://example.com/news"}


def test_the_planner_can_fetch_then_write_what_it_read():
    steps = BasicPlanner().plan("اجلب https://example.com/news واحفظها في ملف news.txt")
    tools = [step.tool for step in steps if step.action == "tool"]
    assert tools == ["web_fetch", "workspace_write"]
    write = next(step for step in steps if step.tool == "workspace_write")
    assert write.args["content"] == "{{prev}}"


def test_the_planner_routes_memory_goals():
    save = BasicPlanner().plan("افتكر: موعد الطبيب يوم الثلاثاء")
    assert save[0].tool == "memory_save"
    assert save[0].args["content"] == "موعد الطبيب يوم الثلاثاء"

    search = BasicPlanner().plan("دور في الذاكرة: موعد الطبيب")
    assert search[0].tool == "memory_search"
    assert search[0].args["query"] == "موعد الطبيب"

    missing = BasicPlanner().plan("افتكر")
    assert missing[0].action == "answer"


# ------------------------------------------------------------------ end to end
def test_agent_fetches_a_page_only_after_approval(client, settle, monkeypatch):
    _serve(monkeypatch, [_FakeResponse(
        headers={"Content-Type": "text/html; charset=utf-8"}, body=HTML)])

    response = client.post("/api/agent/run", json={"goal": "اجلب https://example.com/page"})
    task = settle(response)
    assert task["status"] == "awaiting_approval"
    approval = task["approvals"][0]
    assert approval["tool"] == "web_fetch"

    approved = client.post(f"/api/approvals/{approval['id']}/approve", json={})
    assert approved.status_code == 200
    finished = settle(approved.json()["task"])
    assert finished["status"] == "completed", finished
    assert "First paragraph." in (finished["result"] or "")


def test_agent_saves_then_recalls_a_memory(client, settle):
    unique = "كلمة السر التجريبية للذاكرة هي زعفران٤٢"
    response = client.post("/api/agent/run", json={"goal": f"افتكر: {unique}"})
    task = settle(response)
    assert task["status"] == "awaiting_approval"
    approval = task["approvals"][0]
    assert approval["tool"] == "memory_save"

    approved = client.post(f"/api/approvals/{approval['id']}/approve", json={})
    finished = settle(approved.json()["task"])
    assert finished["status"] == "completed", finished

    found = client.post(
        "/api/tools/memory_search/run", json={"args": {"query": "زعفران٤٢"}}
    )
    assert found.status_code == 200
    output = found.json()["output"]
    assert output["count"] >= 1
    assert any(unique in item["content"] for item in output["results"])


def test_memory_save_without_approval_stores_nothing(client):
    marker = "علامة-بلا-موافقة-٩٩"
    pending = client.post(
        "/api/tools/memory_save/run", json={"args": {"content": marker}}
    )
    assert pending.status_code == 409
    found = client.post(
        "/api/tools/memory_search/run", json={"args": {"query": marker}}
    )
    assert found.json()["output"]["count"] == 0


def test_a_remote_client_still_cannot_read_health(client):
    """The loopback guard has no health exemption: health names providers."""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.security import is_loopback_host

    assert is_loopback_host("::ffff:127.0.0.1") is True
    assert is_loopback_host("::ffff:10.0.0.5") is False
    with TestClient(app, client=("203.0.113.9", 50000)) as remote:
        assert remote.get("/api/health").status_code == 403
