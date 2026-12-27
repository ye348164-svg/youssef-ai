"""What the reasoning switch and a grammar actually do, measured.

The parent's bake-off says Zill-Core-2B thinks by default and will loop for a
hundred tokens before answering, and that constrained decoding makes a plan parse
first time. Both claims are about this machine and this llama.cpp build, so both
are measured here rather than assumed: same GGUF, one thread, the same sampling
the app uses.

    python3 phone/tests/measure_zill.py --model /path/to/Zill-Core-2B-v2-Q4_K_M.gguf
"""

from __future__ import annotations

import argparse
import json
import sys
import time

import youssef_llama

QUESTION = [("system", "أجب بإيجاز بالعربية المصرية."),
            ("user", "عندي ٣ تفاحات وأخدت منهم ٢. فاضل كام تفاحة؟")]

PLAN_GRAMMAR = r'''
root ::= "{" space "\"tool\"" space ":" space tool space "," space "\"args\"" space ":" space "{" space "\"path\"" space ":" space string space "}" space "}"
tool ::= "\"workspace_write\"" | "\"workspace_read\"" | "\"calculator\""
string ::= "\"" [a-zA-Z0-9_.-]* "\""
space ::= [ \t\n]*
'''


def run(session, messages, **kwargs):
    started = time.time()
    pieces = []
    stats = session.generate(messages, on_token=pieces.append, **kwargs)
    text = "".join(pieces)
    return text, stats, time.time() - started


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--ctx", type=int, default=4096)
    parser.add_argument("--max-tokens", type=int, default=180)
    parser.add_argument("--only", default="", help="think_off, think_on or grammar")
    args = parser.parse_args()

    session = youssef_llama.Session(args.model, n_ctx=args.ctx, n_threads=1)
    print("describe:", session.describe(), flush=True)

    wanted = {True: "think_on", False: "think_off"}
    for think in (True, False):
        if args.only and args.only != wanted[think]:
            continue
        text, stats, wall = run(session, QUESTION, max_tokens=args.max_tokens, temperature=0.3, think=think)
        print(f"\n=== think={think}  wall={wall:.1f}s  n_gen={stats['n_gen']}  "
              f"tok/s={stats['tokens_per_second']:.1f}", flush=True)
        print(repr(text[:400]), flush=True)

    if args.only and args.only != "grammar":
        return 0
    text, stats, wall = run(session, [("user", "اكتب في notes.txt: تم")], max_tokens=80,
                            temperature=0.0, grammar=PLAN_GRAMMAR, think=False)
    print(f"\n=== grammar  wall={wall:.1f}s  tok/s={stats['tokens_per_second']:.1f}", flush=True)
    print(repr(text), flush=True)
    try:
        parsed = json.loads(text)
        print("grammar output parsed:", sorted(parsed.keys()), flush=True)
    except ValueError as exc:
        print("grammar output did NOT parse:", exc, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
