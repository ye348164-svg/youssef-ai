"""Infrastructure for the acceptance harness: processes, HTTP, rows, report.

This module owns everything that is not a capability check: starting the real
Ollama engine, the recording proxy, and the real application under uvicorn on a
real SQLite database; sending HTTP requests and recording the exact request and
response of each one; and writing the results file.

The capability checks themselves live in ``rows.py``, one function per row.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx

from .proxy import RecordingProxy

REPO = Path(__file__).resolve().parent.parent
MOCK_REPLY = "وضع الاختبار يعمل. اربط Ollama أو مزوداً سحابياً في ملف .env للحصول على ردود نموذج ذكاء اصطناعي."


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def clip(value, limit: int = 1200) -> str:
    """A value as text, short enough to print, with the cut made visible."""
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, indent=None)
    if len(value) <= limit:
        return value
    return value[:limit] + f"… [{len(value) - limit} more chars]"


# --------------------------------------------------------------------------- rows
@dataclass
class Step:
    request: str
    response: str
    ms: float


@dataclass
class Row:
    """One capability, what it should do, what happened, and the verdict."""

    id: str
    capability: str
    expects: str
    owner: str = "app"  # "app" or "model": a model limitation is not an app bug
    steps: list[Step] = field(default_factory=list)
    verdict: str = "SKIP"
    notes: list[str] = field(default_factory=list)
    duration_ms: float = 0.0
    error: str = ""

    def ok(self, condition: bool, note: str = "") -> bool:
        if note:
            self.notes.append(note)
        return bool(condition)

    def fail(self, note: str) -> None:
        self.notes.append("FAIL REASON: " + note)

    def finish(self, passed: bool, note: str = "") -> None:
        if note:
            self.notes.append(note)
        self.verdict = "PASS" if passed else "FAIL"


# ------------------------------------------------------------------------ stack
class Stack:
    """The real thing: Ollama, the proxy, and the app, each as a real process."""

    def __init__(self, workdir: Path, *, model: str, ollama_bin: str, keep: bool = False):
        self.dir = workdir
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "workspace").mkdir(exist_ok=True)
        self.logs = self.dir / "logs"
        self.logs.mkdir(exist_ok=True)
        self.model = model
        self.ollama_bin = ollama_bin
        self.keep = keep

        self.ollama_port = free_port()
        self.ollama_url = f"http://127.0.0.1:{self.ollama_port}"
        self.models_dir = os.environ.get("OLLAMA_MODELS_DIR", "/tmp/ollama-models")

        self.proxy_port = free_port()
        self.proxy_url = f"http://127.0.0.1:{self.proxy_port}"
        self.proxy = RecordingProxy(
            self.proxy_port, self.ollama_url, str(self.dir / "proxy-records.jsonl")
        )

        self.app_port = free_port()
        self.app_url = f"http://127.0.0.1:{self.app_port}"

        self.ollama_proc: subprocess.Popen | None = None
        self.app_proc: subprocess.Popen | None = None
        self.app_extra_env: dict[str, str] = {}
        self.ollama_version = ""

    # ------------------------------------------------------------------ ollama
    def start_ollama(self, timeout: float = 90.0) -> None:
        if self.ollama_alive():
            return
        env = dict(os.environ)
        env.update(
            {
                "OLLAMA_HOST": f"127.0.0.1:{self.ollama_port}",
                "OLLAMA_MODELS": self.models_dir,
                "OLLAMA_KEEP_ALIVE": "10m",
                "OLLAMA_NUM_PARALLEL": "1",
                "OLLAMA_MAX_LOADED_MODELS": "1",
            }
        )
        Path(self.models_dir).mkdir(parents=True, exist_ok=True)
        log = open(self.logs / "ollama.log", "ab")
        self.ollama_proc = subprocess.Popen(
            [self.ollama_bin, "serve"], env=env, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.ollama_alive():
                self.ollama_version = self._ollama_json("/api/version").get("version", "")
                return
            time.sleep(0.2)
        raise RuntimeError("Ollama did not come up; see " + str(self.logs / "ollama.log"))

    def stop_ollama(self) -> None:
        if self.ollama_proc is None:
            return
        self.ollama_proc.terminate()
        try:
            self.ollama_proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.ollama_proc.kill()
            self.ollama_proc.wait(timeout=20)
        self.ollama_proc = None

    def ollama_alive(self) -> bool:
        try:
            with httpx.Client(timeout=2.0) as client:
                return client.get(f"{self.ollama_url}/api/version").status_code == 200
        except httpx.HTTPError:
            return False

    def _ollama_json(self, path: str) -> dict:
        with httpx.Client(timeout=10.0) as client:
            response = client.get(self.ollama_url + path)
            response.raise_for_status()
            return response.json()

    def ensure_model(self) -> str:
        """Pull the model only when this machine does not already have it."""
        names = [item.get("name") for item in self._ollama_json("/api/tags").get("models", [])]
        if self.model in names:
            return "already present"
        env = dict(os.environ)
        env["OLLAMA_HOST"] = f"127.0.0.1:{self.ollama_port}"
        env["OLLAMA_MODELS"] = self.models_dir
        result = subprocess.run(
            [self.ollama_bin, "pull", self.model], env=env, capture_output=True, text=True,
            timeout=1800,
        )
        if result.returncode != 0:
            raise RuntimeError("could not pull the model: " + result.stderr[-500:])
        return "pulled now"

    # ------------------------------------------------------------------- proxy
    def start_proxy(self) -> None:
        self.proxy.start()

    def stop_proxy(self) -> None:
        self.proxy.stop()

    def proxy_records(self) -> list[dict]:
        return self.proxy.recorder.read()

    def records_since(self, index: int) -> list[dict]:
        return self.proxy_records()[index:]

    # --------------------------------------------------------------------- app
    def app_env(self, extra: dict | None = None) -> dict:
        env = dict(os.environ)
        env.update(
            {
                "AI_PROVIDER": "ollama",
                "OLLAMA_BASE_URL": self.proxy_url,
                "OLLAMA_MODEL": self.model,
                "OLLAMA_ENABLED": "1",
                "AI_FALLBACK_CHAIN": "",
                "DATABASE_PATH": str(self.dir / "acceptance.db"),
                "WORKSPACE_DIR": str(self.dir / "workspace"),
                "AUDIT_ANCHOR_PATH": str(self.dir / "audit_anchor.jsonl"),
                "AUTH_MODE": "loopback",
                "WORKER_ENABLED": "1",
                "PYTHONPATH": str(REPO),
                "PYTHONUNBUFFERED": "1",
            }
        )
        env.pop("STREAM_TOKEN_DELAY_MS", None)
        env.update(extra or {})
        return env

    def start_app(self, extra: dict | None = None, timeout: float = 90.0) -> None:
        if self.app_proc is not None and self.app_proc.poll() is None:
            return
        self.app_extra_env = dict(extra or {})
        log = open(self.logs / "app.log", "ab")
        self.app_proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
             "--port", str(self.app_port), "--log-level", "warning"],
            cwd=str(REPO), env=self.app_env(self.app_extra_env),
            stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.app_proc.poll() is not None:
                raise RuntimeError("the app exited on startup; see " + str(self.logs / "app.log"))
            try:
                with httpx.Client(timeout=2.0) as client:
                    if client.get(self.app_url + "/api/health").status_code == 200:
                        return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        raise RuntimeError("the app did not answer /api/health; see " + str(self.logs / "app.log"))

    def stop_app(self) -> None:
        if self.app_proc is None:
            return
        self.app_proc.terminate()
        try:
            self.app_proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.app_proc.kill()
            self.app_proc.wait(timeout=20)
        self.app_proc = None

    def restart_app(self, extra: dict | None = None) -> None:
        self.stop_app()
        self.start_app(extra)

    # -------------------------------------------------------------------- http
    def request(self, row: Row, method: str, path: str, body=None, *, timeout=180.0):
        """One request, recorded on the row exactly as it went and came back."""
        started = time.monotonic()
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0)) as client:
                response = client.request(method, self.app_url + path, json=body)
            elapsed = (time.monotonic() - started) * 1000
            try:
                parsed = response.json()
            except ValueError:
                parsed = response.text
            row.steps.append(
                Step(
                    request=f"{method} {path}" + (f" {json.dumps(body, ensure_ascii=False)}" if body else ""),
                    response=f"HTTP {response.status_code} {clip(parsed)}",
                    ms=round(elapsed, 1),
                )
            )
            return response.status_code, parsed
        except httpx.HTTPError as exc:
            elapsed = (time.monotonic() - started) * 1000
            row.steps.append(
                Step(
                    request=f"{method} {path}" + (f" {json.dumps(body, ensure_ascii=False)}" if body else ""),
                    response=f"transport error: {type(exc).__name__}: {exc}",
                    ms=round(elapsed, 1),
                )
            )
            return 0, {"transport_error": f"{type(exc).__name__}: {exc}"}

    def get(self, row: Row, path: str, **kw):
        return self.request(row, "GET", path, **kw)

    def post(self, row: Row, path: str, body=None, **kw):
        return self.request(row, "POST", path, body, **kw)

    def stream_post(self, row: Row, path: str, body, *, timeout=300.0) -> dict:
        """POST that reads server-sent events frame by frame and records them."""
        started = time.monotonic()
        frames: list[dict] = []
        first_token_ms = None
        status = 0
        buffer: list[str] = []
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0)) as client:
                with client.stream("POST", self.app_url + path, json=body) as response:
                    status = response.status_code
                    for line in response.iter_lines():
                        if line == "":
                            if buffer:
                                frame = _parse_frame(buffer)
                                frames.append(frame)
                                if frame.get("event") == "token" and first_token_ms is None:
                                    first_token_ms = (time.monotonic() - started) * 1000
                                buffer = []
                            continue
                        buffer.append(line)
                    if buffer:
                        frames.append(_parse_frame(buffer))
        except httpx.HTTPError as exc:
            frames.append({"event": "transport_error", "data": {"error": str(exc)}})
        elapsed = (time.monotonic() - started) * 1000
        summary = {
            "status": status,
            "frame_count": len(frames),
            "events": [f["event"] for f in frames],
            "first_token_ms": round(first_token_ms, 1) if first_token_ms is not None else None,
            "total_ms": round(elapsed, 1),
            "text": "".join(
                str(f["data"].get("text") or "") for f in frames if f["event"] == "token"
            ),
            "end": next((f["data"] for f in frames if f["event"] == "end"), None),
            "error": next((f["data"] for f in frames if f["event"] == "error"), None),
        }
        row.steps.append(
            Step(
                request=f"POST {path} {json.dumps(body, ensure_ascii=False)} (server-sent events)",
                response=clip(
                    {
                        "status": status,
                        "events": summary["events"],
                        "first_token_ms": summary["first_token_ms"],
                        "total_ms": summary["total_ms"],
                        "text": summary["text"],
                        "end": summary["end"],
                        "error": summary["error"],
                    }
                ),
                ms=round(elapsed, 1),
            )
        )
        summary["frames"] = frames
        return summary

    # --------------------------------------------------------------------- db
    def db(self, query: str, params: tuple = ()) -> list[dict]:
        conn = sqlite3.connect(str(self.dir / "acceptance.db"))
        conn.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in conn.execute(query, params).fetchall()]
        finally:
            conn.close()

    def db_one(self, query: str, params: tuple = ()) -> dict | None:
        rows = self.db(query, params)
        return rows[0] if rows else None

    def workspace_file(self, name: str) -> Path:
        return self.dir / "workspace" / name

    # ------------------------------------------------------------------ close
    def close(self) -> None:
        self.stop_app()
        self.stop_proxy()
        if not self.keep:
            self.stop_ollama()


def _parse_frame(lines: list[str]) -> dict:
    event = "message"
    data: dict = {}
    for line in lines:
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            payload = line[5:].strip()
            try:
                data = json.loads(payload)
            except ValueError:
                data = {"raw": payload}
    return {"event": event, "data": data}


def wait_task(stack: Stack, row: Row, task_id: int, *, timeout: float = 120.0) -> tuple[dict, list[str]]:
    """Follow a task until it stops moving, and keep the states it passed through."""
    seen: list[str] = []
    deadline = time.time() + timeout
    while True:
        _, task = stack.get(row, f"/api/agent/tasks/{task_id}")
        status = (task or {}).get("status", "")
        if not seen or seen[-1] != status:
            seen.append(status)
        if status not in ("queued", "planning", "running"):
            return task or {}, seen
        if time.time() > deadline:
            row.notes.append(f"task {task_id} still {status} after {timeout}s")
            return task or {}, seen
        time.sleep(0.15)


def wait_job(stack: Stack, row: Row, job_id: int, *, timeout: float = 120.0) -> dict:
    deadline = time.time() + timeout
    while True:
        _, job = stack.get(row, f"/api/tools/jobs/{job_id}")
        if (job or {}).get("status") in ("done", "failed"):
            return job or {}
        if time.time() > deadline:
            return job or {}
        time.sleep(0.1)


# --------------------------------------------------------------------- report
def write_results(rows: list[Row], path_md: Path, path_json: Path, meta: dict) -> dict:
    app_rows = [r for r in rows if r.owner == "app"]
    model_rows = [r for r in rows if r.owner == "model"]
    failed = [r for r in rows if r.verdict == "FAIL"]
    app_failed = [r for r in app_rows if r.verdict == "FAIL"]
    passed = [r for r in rows if r.verdict == "PASS"]
    skipped = [r for r in rows if r.verdict == "SKIP"]

    lines: list[str] = []
    lines.append("# YOUSSEF AI — acceptance results")
    lines.append("")
    lines.append(f"- Run: {meta['started_at']} (took {meta['elapsed_s']:.0f}s)")
    lines.append(f"- Branch: `{meta['branch']}` at `{meta['commit']}`")
    lines.append(f"- Engine: Ollama {meta['ollama_version']} on CPU, model `{meta['model']}`")
    lines.append(f"- App: uvicorn on 127.0.0.1:{meta['app_port']}, real SQLite at `{meta['db']}`")
    lines.append(f"- Every model call went through a recording proxy at `{meta['proxy']}` "
                 "so the request bodies in this file are the bytes the app actually sent.")
    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append(f"**{len(rows)} rows: {len(passed)} PASS, {len(failed)} FAIL, {len(skipped)} SKIP.**")
    lines.append("")
    lines.append(f"- Application rows: {len(app_rows)} ({len(app_rows) - len(app_failed)} pass, {len(app_failed)} fail)")
    lines.append(f"- Model-quality rows: {len(model_rows)} "
                 f"({len([r for r in model_rows if r.verdict == 'PASS'])} pass, "
                 f"{len([r for r in model_rows if r.verdict == 'FAIL'])} fail)")
    lines.append("")
    if failed:
        lines.append("### Failures")
        lines.append("")
        for row in failed:
            reason = next((n for n in row.notes if n.startswith("FAIL REASON:")), "no reason recorded")
            lines.append(f"- **{row.id} {row.capability}** ({row.owner}) — {reason.replace('FAIL REASON: ', '')}")
        lines.append("")
    else:
        lines.append("No failures.")
        lines.append("")
    if skipped:
        lines.append("### Skipped")
        lines.append("")
        for row in skipped:
            lines.append(f"- {row.id} {row.capability} — {'; '.join(row.notes) or 'not run'}")
        lines.append("")
    lines.append("### Matrix")
    lines.append("")
    lines.append("| # | Capability | Owner | Verdict | Time | Note |")
    lines.append("|---|---|---|---|---|---|")
    for row in rows:
        note = " ".join(n for n in row.notes if not n.startswith("FAIL REASON:"))
        lines.append(
            f"| {row.id} | {row.capability} | {row.owner} | {row.verdict} | "
            f"{row.duration_ms/1000:.1f}s | {_cell(note)} |"
        )
    lines.append("")
    lines.append("## Full matrix")
    for row in rows:
        lines.append("")
        lines.append(f"### {row.id} — {row.capability}  ·  **{row.verdict}**  ·  {row.duration_ms/1000:.1f}s")
        lines.append("")
        lines.append(f"- **Should do:** {row.expects}")
        if row.error:
            lines.append(f"- **Harness error:** `{row.error}`")
        for note in row.notes:
            lines.append(f"- {note}")
        for index, step in enumerate(row.steps, start=1):
            lines.append("")
            lines.append(f"{index}. **Request:** `{step.request}`  ")
            lines.append(f"   **Response:** `{step.response}`  ")
            lines.append(f"   **Took:** {step.ms} ms")
    lines.append("")
    lines.append("## What this run does not cover")
    lines.append("")
    lines.append("- The page itself (`static/index.html`) is not driven by a browser here: every row calls "
                 "the API the page uses. A visual regression in the UI would not show up in this file.")
    lines.append("- One engine on one CPU: the timings are this machine's, not a performance claim.")
    lines.append("- Cancelling a task mid-step is covered by the unit suite "
                 "(`tests/test_task_control.py`), not by a row: a rule-based step finishes too fast to catch.")
    lines.append("- A reply shorter than the 32-character hold window in `app/streams.py` arrives as one "
                 "token event, so streaming for very short replies is one lump by design (see R02).")
    lines.append("")

    path_md.write_text("\n".join(lines), encoding="utf-8")
    payload = {
        "meta": meta,
        "summary": {
            "rows": len(rows),
            "pass": len(passed),
            "fail": len(failed),
            "skip": len(skipped),
            "app_rows": len(app_rows),
            "app_fail": len(app_failed),
            "model_rows": len(model_rows),
            "failures": [r.id for r in failed],
        },
        "rows": [asdict(row) for row in rows],
    }
    path_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload["summary"]


def _cell(text: str, limit: int = 160) -> str:
    flat = " ".join(text.split())
    flat = flat.replace("|", "/")
    return flat[:limit] + ("…" if len(flat) > limit else "")


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=str(REPO), capture_output=True, text=True
    ).stdout.strip()


def fresh_workdir(prefix: str = "acceptance-") -> Path:
    path = Path(tempfile.mkdtemp(prefix=prefix))
    return path
