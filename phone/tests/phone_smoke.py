"""Prove the phone backend works, on a normal machine, with real requests.

This starts phone/profile/bootstrap.py exactly as the phone starts it: the same
process shape, the same transport, the same settings, the same real SQLite file.
Then it asks the running server the five things the phone has to do:

1. a chat that really reaches the on-device model,
2. a memory that is still there after the process is restarted,
3. a task that stops at the approval gate,
4. an approval that really writes a file in the app's own storage,
5. the lessons gate: an unrelated question carries no lesson, a question about a
   real tool failure carries the lesson that was learned from it.

    python3 phone/tests/phone_smoke.py --python /path/to/python3.13 --model /path/to/model.gguf

It exits non-zero on the first failed claim, and prints what it sent and got.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BOOTSTRAP = REPO / "phone" / "profile" / "bootstrap.py"


def call(port: int, method: str, path: str, body: dict | None = None, timeout: float = 180.0):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        method=method,
        headers={"content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw.decode("utf-8", "replace")}


class Server:
    def __init__(self, python: str, data: Path, port: int, model: Path, max_tokens: int, deps: str,
                 stage: str = ""):
        self.python = python
        self.data = data
        self.port = port
        self.model = model
        self.max_tokens = max_tokens
        self.deps = deps
        self.stage = stage
        self.proc: subprocess.Popen | None = None
        self.log = data / "server.log"

    def env(self) -> dict:
        env = dict(os.environ)
        env["PHONE_DATA"] = str(self.data)
        env["PHONE_PYTHON_ROOT"] = str(self.data / "python")
        env["PHONE_PORT"] = str(self.port)
        env["PHONE_MAX_TOKENS"] = str(self.max_tokens)
        env["PHONE_THREADS"] = "1"
        if self.stage:
            # Run against the tree the APK actually ships: the trimmed stdlib, the
            # bundled dependencies and the profile as they are unpacked on the
            # phone. A module the trim removed fails here, not on his phone.
            stage = Path(self.stage)
            env["PYTHONHOME"] = str(stage)
            # No PYTHONPATH, on purpose: the phone has none. On the phone the
            # interpreter runs bootstrap.py directly (PyRun_FileExFlags), which does
            # not put the script's directory on sys.path the way `python file.py`
            # does, so a profile import can pass here and fail there. This mode
            # reproduces the phone: home set, no path, run through runpy.
            env.pop("PYTHONPATH", None)
        else:
            parts = [str(REPO), str(REPO / "phone" / "profile"), str(REPO / "phone" / "profile" / "shims")]
            if self.deps:
                parts.append(self.deps)
            env["PYTHONPATH"] = os.pathsep.join(parts)
        env["PYTHONUNBUFFERED"] = "1"
        native = os.environ.get("PHONE_NATIVE_LIBS", "")
        if native:
            env["PHONE_NATIVE_LIBS"] = native
        return env

    def start(self) -> None:
        (self.data / "models").mkdir(parents=True, exist_ok=True)
        target = self.data / "models" / self.model.name
        if not target.exists():
            os.symlink(self.model, target)
        handle = open(self.log, "ab")
        script = Path(self.stage) / "profile" / "bootstrap.py" if self.stage else BOOTSTRAP
        if self.stage:
            command = [self.python, "-c",
                       "import runpy,sys; sys.argv=['bootstrap']; "
                       f"runpy.run_path({str(script)!r}, run_name='__main__')"]
        else:
            command = [self.python, str(script)]
        self.proc = subprocess.Popen(
            command, cwd=str(self.stage or REPO), env=self.env(),
            stdout=handle, stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 120
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise SystemExit("the phone backend exited; see " + str(self.log) + "\n" + self.log.read_text()[-4000:])
            try:
                status, _ = call(self.port, "GET", "/api/health", timeout=3)
                if status == 200:
                    return
            except Exception:  # noqa: BLE001 - not up yet
                pass
            time.sleep(0.5)
        raise SystemExit("the phone backend did not answer /api/health within 120s; see " + str(self.log))

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        # The port is fixed on purpose, so a restart has to wait for it to be free
        # instead of racing it. On the phone the server starts once, and if the port
        # is taken the app says so; here the test owns both ends.
        deadline = time.time() + 20
        while time.time() < deadline:
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", self.port))
                return
            except OSError:
                time.sleep(0.3)
            finally:
                probe.close()


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (("  -- " + detail) if detail else ""), flush=True)
    if not ok:
        raise SystemExit(1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--model", required=True)
    parser.add_argument("--port", type=int, default=8731)
    parser.add_argument("--max-tokens", type=int, default=48)
    parser.add_argument("--deps", default=os.environ.get("PHONE_DEPS", ""))
    parser.add_argument("--keep", action="store_true", help="keep the data directory")
    parser.add_argument("--phase", choices=("all", "pre", "post"), default="all",
                        help="split the run in two when a single 120s call is too short")
    parser.add_argument("--data", default="", help="reuse this data directory instead of a temp one")
    parser.add_argument("--stage", default="",
                        help="run against an unpacked copy of the shipped tree instead of the repo")
    args = parser.parse_args()

    model = Path(args.model).resolve()
    if args.data:
        data = Path(args.data)
        data.mkdir(parents=True, exist_ok=True)
    else:
        data = Path(tempfile.mkdtemp(prefix="phone-smoke-"))
    server = Server(args.python, data, args.port, model, args.max_tokens, args.deps, args.stage)
    try:
        server.start()
        if args.phase != "post":
            status, health = call(args.port, "GET", "/api/health")
            check("health", status == 200, json.dumps(health, ensure_ascii=False)[:200])

            status, phone = call(args.port, "GET", "/phone/status")
            check("status route", status == 200 and phone.get("model_name"), json.dumps(phone, ensure_ascii=False)[:300])
            check("model loaded", bool(phone.get("loaded")), phone.get("describe") or phone.get("error") or "")

            status, catalogue = call(args.port, "GET", "/phone/models")
            blob = json.dumps(catalogue, ensure_ascii=False)
            recommended = [m for m in (catalogue or {}).get("models", []) if m.get("recommended")]
            check("the model list names a recommended default",
                  status == 200 and bool(recommended), blob[:200])
            check("the default carries its own context and reasoning setting",
                  bool(recommended) and recommended[0].get("ctx") == 4096 and recommended[0].get("think") is False,
                  json.dumps(recommended[:1], ensure_ascii=False)[:200])

            status, runtime = call(args.port, "GET", "/api/runtime/status")
            text = json.dumps(runtime, ensure_ascii=False)
            check("provider sees the on-device model", "on-device" in text or model.name in text, text[:300])

            status, answer = call(args.port, "POST", "/api/chat", {"message": "قول أهلاً في كلمة واحدة"})
            reply = (answer or {}).get("answer") or (answer or {}).get("reply") or ""
            check("chat answered by the local model", status == 200 and bool(reply.strip()), str(answer)[:300])

        if args.phase == "post":
            # The database from the previous phase is already here; the only thing
            # to prove is that it survived a process that ended.
            pass
        else:
            status, memory = call(args.port, "POST", "/api/memories",
                                  {"content": "امتحان الفيزياء يوم الأحد الساعة ٩", "kind": "note", "tags": "دراسة"})
            check("memory written", status in (200, 201), json.dumps(memory, ensure_ascii=False)[:200])
        if args.phase == "pre":
            print("\nPRE PHASE PASSED", flush=True)
            return 0
        server.stop()
        server.start()
        status, listed = call(args.port, "GET", "/api/memories")
        blob = json.dumps(listed, ensure_ascii=False)
        check("memory survived a restart", status == 200 and "امتحان الفيزياء" in blob, blob[:300])

        status, task = call(args.port, "POST", "/api/agent/run", {"goal": "اكتب في phone_proof.txt: مرحبا من الفون"})
        task_id = (task or {}).get("id") or (task or {}).get("task", {}).get("id")
        state = (task or {}).get("status") or (task or {}).get("task", {}).get("status")
        # The worker runs the task outside the request, so a queued answer is not
        # an answer: wait until it settles, the way the desktop acceptance rows do.
        deadline = time.time() + 60
        while state in ("queued", "running") and time.time() < deadline:
            time.sleep(0.5)
            _, current = call(args.port, "GET", f"/api/agent/tasks/{task_id}")
            state = (current or {}).get("status") or state
            task = current or task
        check("task stopped at the approval gate", status in (200, 201) and state == "awaiting_approval",
              f"status={state} body={json.dumps(task, ensure_ascii=False)[:300]}")
        status, approvals = call(args.port, "GET", "/api/approvals?status=pending")
        mine = [a for a in (approvals or {}).get("approvals", []) if a.get("task_id") == task_id]
        check("approval is pending", bool(mine), json.dumps(approvals, ensure_ascii=False)[:300])
        target = data / "workspace" / "phone_proof.txt"
        check("file not written before approval", not target.exists(), str(target))
        status, decided = call(args.port, "POST", f"/api/approvals/{mine[0]['id']}/approve", {"note": "phone smoke"})
        time.sleep(1.0)
        check("approval approved", status in (200, 201), json.dumps(decided, ensure_ascii=False)[:300])
        check("approval really wrote the file", target.exists() and "مرحبا" in target.read_text(encoding="utf-8"),
              target.read_text(encoding="utf-8")[:200] if target.exists() else "no file")

        status, lesson = call(args.port, "POST", "/api/lessons", {
            "trigger": "workspace read failed",
            "correct": "اتأكد إن الملف موجود قبل ما تقراه",
            "wrong": "قرأت الملف من غير ما أتأكد إنه موجود",
            "source_kind": "user_correction",
            "source_ref": "conversation:phone",
            "confirmed": True,
        })
        check("lesson written", status in (200, 201), json.dumps(lesson, ensure_ascii=False)[:300])
        status, preview = call(args.port, "GET", "/api/prompt/preview?message=" + urllib.parse.quote("ايه عاصمة اليابان؟"))
        prompt = json.dumps(preview, ensure_ascii=False)
        check("an unrelated question carries no lesson", "قرأت الملف" not in prompt, prompt[:400])
        status, preview2 = call(args.port, "GET", "/api/prompt/preview?message=" + urllib.parse.quote("workspace read failed, what should I check?"))
        prompt2 = json.dumps(preview2, ensure_ascii=False)
        check("a real tool failure carries its lesson", "الملف" in prompt2, prompt2[:400])

        print("\nALL PHONE CLAIMS PASSED", flush=True)
        return 0
    finally:
        server.stop()
        if not args.keep and not args.data:
            shutil.rmtree(data, ignore_errors=True)
        else:
            print("data kept at", data)


if __name__ == "__main__":
    raise SystemExit(main())
