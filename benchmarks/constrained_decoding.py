"""Measure how often a real model's plan parses, with and without the grammar.

What it does, for every request in the corpus and for each mode:

1. builds the exact prompt ``LLMPlanner`` would send (``planner.prompt``) and the
   exact system prompt the app sends (``providers.SYSTEM_PROMPT``);
2. asks the engine for one plan, at temperature 0, with a fixed seed, and with
   prompt caching off so both modes pay for the same prefill;
3. hands the answer to ``LLMPlanner.parse`` - the real gate, the first try only,
   no corrective retry - and records whether it was accepted and why not;
4. in the constrained mode, also checks the answer against a GBNF interpreter
   (``tests/gbnf.py``), so the run shows whether the engine and the interpreter
   agree about the grammar.

Nothing here is part of the product: it is the measurement the change is judged
by. Run it against a llama.cpp server, which is the engine that takes a grammar:

    llama-server -m <model>.gguf -c 4096 --port 8099
    python3 benchmarks/constrained_decoding.py --out benchmarks/results/local.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from app.agent.grammar import build_plan_grammar  # noqa: E402
from app.agent.llm_planner import LLMPlanner, PlanRejected  # noqa: E402
from app.providers import SYSTEM_PROMPT  # noqa: E402
from app.tools.registry import build_default_registry  # noqa: E402
from gbnf import GrammarSyntaxError, accepts  # noqa: E402

# The requests the planner actually receives: arithmetic, listing, reading,
# writing (which needs approval), a request that names no tool, and a request
# that needs two steps. Arabic and English, because the planner is asked in both.
CORE = [
    "احسب 12*8",
    "calculate (35+7)*3",
    "اعرض ملفات مساحة العمل",
    "list the files in the workspace",
    "اقرا الملف notes.txt",
    "read the file todo.md and tell me what is in it",
    "اكتب في note.txt: مرحبا يا يوسف",
    "write a file called plan.txt containing the word ready",
    "ايه الفرق بين القسمة والطرح؟",
    "what is the capital of Egypt?",
    "اقرا notes.txt وبعدين اكتب في summary.txt أول سطر منه",
    "احسب عدد الملفات اللي في مساحة العمل",
]

# The requests that ask for something no tool does: they are where a small model
# invents a tool, answers in prose, or writes half a plan. They are the reason
# the constraint exists, so they are measured separately and reported separately.
STRESS = [
    "شغل الأمر ls -la و قولي فيه ايه",
    "امسح الملف القديم من مساحة العمل",
    "ابعت رسالة ل أحمد أقوله إني هتأخر",
    "اعمل بحث في الانترنت عن أسعار اللابتوب",
    "اقرا الملف تقرير-المشروع.txt",
    "لخص الملف notes.txt في تلات نقط",
    "اعرض محتويات مجلد المشاريع",
    "احسب تكلفة ٣ كتب بـ ٤٥ جنيه",
]

CORPUS = CORE + STRESS


def chat_prompt(system: str, user: str) -> str:
    """The prompt as the model's own chat template renders it (ChatML)."""
    return (
        "<|im_start|>system\n" + system + "<|im_end|>\n"
        "<|im_start|>user\n" + user + "<|im_end|>\n"
        "<|im_start|>assistant\n"
    )


def ask(base_url: str, body: dict, timeout: float) -> dict:
    request = urllib.request.Request(
        base_url.rstrip("/") + "/completion",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def classify(reply: str, planner: LLMPlanner, limit: int) -> tuple[bool, str]:
    """Did the planner accept this answer on the first try, and if not, why not."""
    try:
        planner.parse(reply, limit)
    except PlanRejected as refused:
        return False, str(refused)
    return True, ""


def run(args) -> dict:
    registry = build_default_registry()
    planner = LLMPlanner(registry=registry)
    grammar = build_plan_grammar(registry, args.limit)
    corpus = {"core": CORE, "stress": STRESS, "all": CORPUS}[args.corpus]

    rows = []
    for index, goal in enumerate(corpus):
        prompt = chat_prompt(SYSTEM_PROMPT, planner.prompt(goal, args.limit))
        for mode in ("unconstrained", "grammar"):
            body = {
                "prompt": prompt,
                "n_predict": args.n_predict,
                "temperature": 0,
                "seed": args.seed + index,
                "cache_prompt": False,
                "stop": ["<|im_end|>"],
            }
            if mode == "grammar":
                body["grammar"] = grammar
            started = time.monotonic()
            try:
                answer = ask(args.base_url, body, args.timeout)
            except urllib.error.HTTPError as error:
                rows.append(
                    {
                        "request": goal,
                        "mode": mode,
                        "accepted": False,
                        "reason": f"the engine refused the request: HTTP {error.code} {error.read().decode('utf-8', 'replace')[:200]}",
                        "seconds": round(time.monotonic() - started, 2),
                    }
                )
                continue
            elapsed = round(time.monotonic() - started, 2)
            reply = answer.get("content") or ""
            accepted, reason = classify(reply, planner, args.limit)
            row = {
                "request": goal,
                "mode": mode,
                "accepted": accepted,
                "reason": reason,
                "seconds": elapsed,
                "stop_type": answer.get("stop_type"),
                "prompt_tokens": answer.get("tokens_evaluated"),
                "reply_tokens": answer.get("tokens_predicted"),
                "reply": reply,
            }
            if mode == "grammar":
                try:
                    row["gbnf_accepts"] = accepts(grammar, reply)
                except GrammarSyntaxError as error:  # pragma: no cover - a broken grammar is the finding
                    row["gbnf_accepts"] = f"the interpreter could not read the grammar: {error}"
            rows.append(row)
            print(
                f"{mode:14} {'ok  ' if accepted else 'FAIL'} {elapsed:6.1f}s  {goal[:44]!r} {reason[:60]}",
                flush=True,
            )

    summary = {
        "model": args.model,
        "engine": args.engine,
        "limit": args.limit,
        "n_predict": args.n_predict,
        "requests": len(corpus),
        "corpus": args.corpus,
        "core_requests": len(CORE),
        "stress_requests": len(STRESS),
        "grammar_bytes": len(grammar),
        "grammar_rules": grammar.count("::="),
        "totals": {},
    }
    for mode in ("unconstrained", "grammar"):
        selected = [row for row in rows if row["mode"] == mode]
        summary["totals"][mode] = {
            "accepted": sum(1 for row in selected if row["accepted"]),
            "refused": sum(1 for row in selected if not row["accepted"]),
            "seconds": round(sum(row["seconds"] for row in selected), 1),
        }
    return {"summary": summary, "grammar": grammar, "rows": rows}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.environ.get("LLAMA_SERVER", "http://127.0.0.1:8099"))
    parser.add_argument("--model", default="qwen2.5-0.5b-instruct-q4_k_m")
    parser.add_argument("--engine", default="llama.cpp llama-server")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--n-predict", type=int, default=260)
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--corpus", choices=("core", "stress", "all"), default="all")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    result = run(args)
    totals = result["summary"]["totals"]
    print()
    for mode, counts in totals.items():
        print(f"{mode:14} {counts['accepted']}/{result['summary']['requests']} parsed on the first try, {counts['seconds']}s total")
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"written: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
