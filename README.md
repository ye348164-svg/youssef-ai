# YOUSSEF AI — Phase 1

A local, runnable foundation for a personal AI agent: a chat web UI, a small FastAPI backend, SQLite storage for conversations and memory, and a pluggable LLM provider (local Ollama, any OpenAI-compatible cloud endpoint, or an offline mock mode).

This is Phase 1. It is a working chat + memory core, not the full agent described in the project vision. See [What this version does not do](#what-this-version-does-not-do).

## Requirements

- Python 3.10 or newer (the code uses `X | None` type syntax).
- Internet only to install packages or to reach a cloud model provider.
- Optional: [Ollama](https://ollama.com) for a fully local model.

## Quick start (Windows)

1. Extract the project folder.
2. Double-click `START_WINDOWS.bat`.
3. The script creates `.venv`, installs `requirements.txt`, copies `.env.example` to `.env` on first run, and opens the server on <http://127.0.0.1:8000>.

If the BAT file does not work, run it by hand:

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## Quick start (Linux / macOS)

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>.

## Configuration

All settings live in `.env` (copy it from `.env.example`). `.env` is git-ignored and must never be committed.

| Variable | Meaning |
| --- | --- |
| `AI_PROVIDER` | `ollama`, `openai_compatible`, or `mock`. Default `ollama`. |
| `OLLAMA_BASE_URL` | Ollama endpoint, default `http://127.0.0.1:11434`. |
| `OLLAMA_MODEL` | Local model name, default `llama3.2`. |
| `CLOUD_BASE_URL` | Base URL of an OpenAI-compatible API (no trailing slash needed). |
| `CLOUD_API_KEY` | Key for that API. Never put it in code. |
| `CLOUD_MODEL` | Model name to request from the cloud provider. |
| `DATABASE_PATH` | SQLite file, default `data/youssef_ai.db` (created automatically). |

### Model options

- **Local (Ollama):** install Ollama, pull a model (`ollama pull llama3.2`), keep `AI_PROVIDER=ollama`.
- **Cloud (OpenAI-compatible):** set `AI_PROVIDER=openai_compatible` and fill the three `CLOUD_*` values. Free tiers can change or disappear; nothing here guarantees a free plan.
- **Mock:** `AI_PROVIDER=mock` answers with a fixed message. Use it to check the app works without any model. This is the mode the tests below use.

## Project layout

```
youssef-ai/
├─ app/
│  ├─ __init__.py
│  ├─ main.py        FastAPI app, routes, request models
│  ├─ config.py      Reads .env into module-level settings
│  ├─ db.py          SQLite connection + schema (conversations, messages, memories)
│  ├─ llm.py         Provider switch: ollama / openai_compatible / mock
│  └─ memory.py      Save and keyword-retrieve memory snippets
├─ static/index.html Chat UI (Arabic, RTL, dark)
├─ requirements.txt
├─ .env.example
├─ .gitignore
├─ START_WINDOWS.bat
└─ README_AR.md      The original Arabic README
```

## HTTP API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/` | Chat UI |
| GET | `/api/health` | Status, active provider, whether a cloud key is set (never the key itself) |
| GET | `/api/conversations` | Last 30 conversations |
| GET | `/api/conversations/{id}` | Messages in one conversation |
| POST | `/api/chat` | `{"message": "...", "conversation_id": null}` → answer |
| GET | `/api/memories` | Last 100 memories |
| POST | `/api/memories` | `{"content": "..."}` → save a memory |
| DELETE | `/api/memories/{id}` | Delete one memory |

Interactive API docs are at `/docs` while the server runs.

## How a chat turn works

1. The message is stored against a conversation (created on the first message, titled with its first 45 characters).
2. Up to 12 previous messages are loaded as history.
3. Memory snippets matching the message are retrieved and added as context, clearly labelled as context rather than instructions.
4. The configured provider is called with a system prompt that tells the model to state its limits and not claim work it did not do.
5. The answer is stored and returned.

## What this version does

- Chat with a real model once a provider is configured.
- Conversations and messages persisted in SQLite.
- Simple memory store with keyword retrieval.
- Health endpoint that reports configuration without leaking the key.
- Runs bound to `127.0.0.1` only.

## What this version does not do

It does not control the computer, run shell commands, browse the web, publish apps, or reach any of your accounts. It has no tool calling, no planning loop, no Workspace Mode, no Android integration, no authentication, and no multi-user support. Those are later phases and need explicit, scoped tools plus an approval step for sensitive actions.

## Security notes

- The server listens on `127.0.0.1` only. Do not expose it to a public network before adding authentication.
- No credentials are stored in the repository. `.env` is git-ignored.
- `.env.example` contains empty placeholders only.
- API keys are read from the environment at startup and are never returned by an endpoint.

## Verification status

Checked on Python 3.10 with the versions resolved from `requirements.txt` (`fastapi`, `uvicorn`, `httpx`, `python-dotenv`):

- Dependencies install cleanly.
- The app imports and starts with `uvicorn app.main:app`.
- `GET /`, `GET /static/index.html`, `GET /api/health`, `GET/POST /api/memories`, `DELETE /api/memories/{id}`, `POST /api/chat` (mock provider), `GET /api/conversations`, `GET /api/conversations/{id}` all return the expected status codes.
- `POST /api/chat` with an empty message returns 422.
- With `AI_PROVIDER=ollama` and no Ollama running, `POST /api/chat` returns 503 with a clear message instead of crashing.
- Not tested: a live Ollama model, a live cloud provider (no credentials available), and the Windows BAT file (tested on Linux only).

## Notes

- `README_AR.md` is the original Arabic documentation and is kept as-is.
- The chat context string in `app/main.py` had a stray leading `n` before the newline; it was corrected. Nothing else in the code was changed.
