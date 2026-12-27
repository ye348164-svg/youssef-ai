# Acceptance harness

This is not a unit suite. It starts the real application (`uvicorn`, a real
SQLite database, a real workspace directory), points it at a real Ollama engine,
and walks every capability the app claims — one row per claim. Each row records
what should happen, the exact request, the exact response, PASS or FAIL, and how
long it took.

The results of the last run are in [`results/RESULTS.md`](results/RESULTS.md)
(the full matrix) and [`results/results.json`](results/results.json) (the same,
machine-readable).

## Running it

```bash
python3 -m pip install -r requirements.txt -r requirements-dev.txt
python3 acceptance/run_acceptance.py
```

Options:

| flag | meaning |
|---|---|
| `--model qwen2.5:0.5b` | the model to test with (default) |
| `--ollama-bin PATH` | the engine binary; defaults to `$OLLAMA_BIN`, `/tmp/ollama/bin/ollama`, `~/ollama/bin/ollama`, then `ollama` on PATH |
| `--only R01,R02` | run some rows |
| `--out DIR` | where `RESULTS.md` and `results.json` go (default `acceptance/results`) |
| `--workdir DIR` | reuse a directory instead of a fresh throwaway one |
| `--keep` | leave the processes running afterwards |

The harness picks free ports for the engine, the proxy and the app, so it does
not collide with anything already running. It pulls the model only if this
machine does not already have it.

If there is no engine it does not pretend: every row is recorded as `SKIP` with
the reason, and the summary says so.

## How it is built

* `run_acceptance.py` — the entry point: starts the stack, runs the rows in
  order, writes the results.
* `harness.py` — processes (Ollama, the proxy, the app), HTTP helpers that record
  each request and response, the `Row` record, the report writer.
* `proxy.py` — a recording reverse proxy. The app is pointed at it instead of at
  Ollama, so every request body in the results file is the bytes the app really
  sent (this is how R04 proves the history was included and R07 proves the
  memory was injected), and stopping the engine is done without touching the app.
* `rows_chat.py` — R01–R07: the chat turn, streaming, reload, history, memory.
* `rows_tasks.py` — R08–R13: tasks, the approval gate, retry, cancel.
* `rows_runtime.py` — R14–R23: provider failure and recovery, health, two
  conversations at once, the audit trail, Arabic, the tool registry.

Every row is owned by either `app` (a failure is the application's) or `model` (a
failure is the 0.5B model's, and the app carried the request correctly). The
summary separates the two, because a weak model is not a broken app.

## What it deliberately does not do

* It does not drive the page in a browser; it calls the API the page uses.
* It does not change `app/` or `static/`. A row that fails stays failing.
* It does not run as part of `pytest`: it needs an engine and takes minutes.
