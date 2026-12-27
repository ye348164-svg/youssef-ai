"""Run the acceptance harness: the real app, the real engine, one row per claim.

    python3 acceptance/run_acceptance.py
    python3 acceptance/run_acceptance.py --model qwen2.5:0.5b --only R01,R02
    python3 acceptance/run_acceptance.py --out acceptance/results

What it does: starts Ollama on its own port with its own model directory, starts
a recording proxy in front of it, starts the application under uvicorn against a
throwaway database and workspace, then walks every capability the app claims and
records what should happen, the exact request, the exact response, the verdict
and how long it took. It writes RESULTS.md and results.json and prints the
summary.

It needs a real engine. Without one it does not pretend: every row is recorded as
SKIP with the reason.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):  # run as a file, not as a module
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from acceptance import rows_chat, rows_runtime, rows_tasks
    from acceptance.harness import REPO, Row, Stack, fresh_workdir, git, write_results
else:  # pragma: no cover - imported as a package
    from . import rows_chat, rows_runtime, rows_tasks
    from .harness import REPO, Row, Stack, fresh_workdir, git, write_results

ALL_ROWS = rows_chat.ROWS + rows_tasks.ROWS + rows_runtime.ROWS
MODEL_ROWS = rows_runtime.MODEL_ROWS


def find_ollama() -> str | None:
    for candidate in (
        os.environ.get("OLLAMA_BIN"),
        "/tmp/ollama/bin/ollama",
        str(Path.home() / "ollama" / "bin" / "ollama"),
        shutil.which("ollama"),
    ):
        if candidate and Path(candidate).exists():
            return candidate
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="YOUSSEF AI acceptance harness")
    parser.add_argument("--model", default=os.environ.get("ACCEPTANCE_MODEL", "qwen2.5:0.5b"))
    parser.add_argument("--ollama-bin", default=None)
    parser.add_argument("--out", default=str(REPO / "acceptance" / "results"))
    parser.add_argument("--workdir", default=None, help="reuse a directory instead of a fresh one")
    parser.add_argument("--only", default="", help="comma-separated row ids, e.g. R01,R02")
    parser.add_argument("--keep", action="store_true", help="leave the processes running")
    args = parser.parse_args(argv)

    started = datetime.now()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    workdir = Path(args.workdir) if args.workdir else fresh_workdir()

    wanted = {item.strip().upper() for item in args.only.split(",") if item.strip()}
    selected = [item for item in ALL_ROWS if not wanted or item[0] in wanted]

    rows = [Row(id=rid, capability=cap, expects=EXPECT.get(rid, cap), owner="model" if rid in MODEL_ROWS else "app")
            for rid, cap, _fn in selected]

    binary = args.ollama_bin or find_ollama()
    stack = Stack(workdir, model=args.model, ollama_bin=binary or "ollama", keep=args.keep)
    engine_note = ""
    try:
        if binary is None:
            raise RuntimeError("no Ollama binary found (set OLLAMA_BIN or install it under /tmp/ollama)")
        print(f"[harness] engine: {binary}", flush=True)
        stack.start_ollama()
        print(f"[harness] Ollama {stack.ollama_version} on {stack.ollama_url}", flush=True)
        print(f"[harness] model: {stack.ensure_model()}", flush=True)
        stack.start_proxy()
        stack.start_app()
        print(f"[harness] app on {stack.app_url}, database {workdir / 'acceptance.db'}", flush=True)
    except Exception as exc:  # noqa: BLE001 - the whole run cannot start
        engine_note = f"{type(exc).__name__}: {exc}"
        print(f"[harness] cannot run: {engine_note}", flush=True)
        for row in rows:
            row.notes.append(f"not tested: {engine_note}")
            row.verdict = "SKIP"

    if not engine_note:
        for row, (_rid, _cap, fn) in zip(rows, selected):
            print(f"[harness] {row.id} {row.capability} …", flush=True)
            began = time.monotonic()
            try:
                fn(stack, row)
            except Exception as exc:  # noqa: BLE001 - one broken row must not stop the rest
                row.error = f"{type(exc).__name__}: {exc}"
                row.notes.append("harness error: " + row.error)
                row.notes.append(traceback.format_exc(limit=3))
                row.verdict = "FAIL"
            row.duration_ms = round((time.monotonic() - began) * 1000, 1)
            print(f"[harness] {row.id} -> {row.verdict} ({row.duration_ms / 1000:.1f}s)", flush=True)

    meta = {
        "started_at": started.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_s": (datetime.now() - started).total_seconds(),
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "commit": git("rev-parse", "HEAD"),
        "model": args.model,
        "ollama_version": stack.ollama_version or "unknown",
        "app_port": stack.app_port,
        "proxy": stack.proxy_url,
        "db": str(workdir / "acceptance.db"),
        "engine_note": engine_note,
    }
    summary = write_results(rows, out_dir / "RESULTS.md", out_dir / "results.json", meta)
    stack.close()

    print("")
    print(f"[harness] {summary['rows']} rows: {summary['pass']} pass, {summary['fail']} fail, {summary['skip']} skip")
    for row in rows:
        if row.verdict != "PASS":
            reason = next((n for n in row.notes if n.startswith("FAIL REASON:")), "; ".join(row.notes[:1]))
            print(f"[harness]   {row.id} {row.verdict}: {reason}")
    print(f"[harness] results: {out_dir / 'RESULTS.md'}")
    return 0 if summary["app_fail"] == 0 else 1


EXPECT = {
    "R01": "A plain message gets an answer from the real model, and the reply names that model.",
    "R02": "The reply arrives as several token events, ends with one end event, and the text adds up.",
    "R03": "Reloading the conversation shows the whole reply, still attributed to the provider.",
    "R04": "The follow-up request carries the earlier turns to the model.",
    "R05": "The model's answer uses the earlier turn.",
    "R06": "A written fact is still there and still found after the app restarts.",
    "R07": "A stored fact is retrieved and put in front of the model.",
    "R08": "A task goes queued -> awaiting approval -> approved -> completed and the file really appears.",
    "R09": "A state-changing tool does not run before a person approves it.",
    "R10": "After approval the same tool runs once and the file really appears.",
    "R11": "A rejected approval produces no effect anywhere.",
    "R12": "A failed task can be retried as a new attempt that reaches a final state.",
    "R13": "Cancelling stops the task, its approvals, and any write it planned.",
    "R14": "With the engine down the app says so and invents nothing.",
    "R15": "With the engine back the app answers again.",
    "R16": "The status endpoint is truthful when up, down and recovered.",
    "R17": "Two conversations at the same time stay separate.",
    "R18": "A stream in flight does not stop a normal chat from being answered.",
    "R19": "The audit log verifies and answers what the app actually did.",
    "R20": "An Egyptian-Arabic prompt goes in unchanged and an Arabic answer comes back.",
    "R21": "Whether the 0.5B model's Arabic is usable, graded honestly.",
    "R22": "The tool list is exactly what the app ships, and an unknown tool is refused.",
    "R23": "The same fact is stored once.",
    "R24": "Only a memory that is relevant to the question reaches the prompt.",
    "R25": "Only a lesson that is relevant to the message reaches the prompt.",
}


if __name__ == "__main__":
    raise SystemExit(main())
