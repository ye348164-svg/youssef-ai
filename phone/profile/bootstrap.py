"""Start the real backend inside the phone's own process.

This file is the phone's `run.py`. It does three things the desktop launcher does
not have to do:

* it points Python at the interpreter's stdlib, the bundled pure-Python
  dependencies and the app's own tree, all unpacked in the app's private files;
* it gives the provider layer an httpx transport backed by the on-device model,
  so app/providers.py runs unchanged and the model is in this process;
* it serves on loopback for the WebView, and exposes one extra read-only route
  the phone UI uses to show the model name and the measured speed.

Nothing here edits the application. app/ is imported exactly as the desktop
imports it.
"""

import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.environ.get("PHONE_PYTHON_ROOT") or os.path.dirname(HERE)
DATA = os.environ.get("PHONE_DATA") or os.path.join(ROOT, "data")
PORT = int(os.environ.get("PHONE_PORT", "8731"))
MODELS_DIR = os.path.join(DATA, "models")


def _path_setup() -> None:
    """Put the stdlib, the shims, the dependencies and the app on sys.path."""
    for entry in (
        ROOT,
        os.path.join(ROOT, "lib", "python3.13"),
        os.path.join(ROOT, "lib", "python3.13", "lib-dynload"),
        os.path.join(HERE, "shims"),
        os.path.join(ROOT, "lib", "python3.13", "site-packages"),
    ):
        if entry and entry not in sys.path:
            sys.path.append(entry)


def _env_defaults() -> None:
    """The phone's settings, set before app.config is imported.

    The app has no account, no key and no paid service on the phone: the model
    is the file in this app's own storage, reached through the transport below
    rather than through a network address.
    """
    os.makedirs(DATA, exist_ok=True)
    os.makedirs(os.path.join(DATA, "workspace"), exist_ok=True)
    defaults = {
        "DATABASE_PATH": os.path.join(DATA, "youssef_ai.db"),
        "WORKSPACE_DIR": os.path.join(DATA, "workspace"),
        "AUDIT_ANCHOR_PATH": os.path.join(DATA, "audit_anchor.jsonl"),
        "AUDIT_KEY_DB_PATH": os.path.join(DATA, "audit_keys.db"),
        "ANCHOR_PROVIDER": "file",
        "AI_PROVIDER": "ollama",
        # A name, not an address: the transport answers it and no socket is opened.
        "OLLAMA_BASE_URL": "http://on-device.invalid",
        "OLLAMA_MODEL": os.environ.get("PHONE_MODEL", "on-device"),
        "OLLAMA_ENABLED": "1",
        "AGENT_PLANNER": "basic",
        # Android has no `python` executable to re-exec, so a state-changing tool
        # cannot be isolated in its own process on the phone. It still runs under
        # the tool timeout, and the approval gate is unchanged.
        "ISOLATE_STATE_CHANGING_TOOLS": "0",
        "WORKER_ENABLED": "1",
        "STREAM_TOKEN_DELAY_MS": "0",
    }
    for key, value in defaults.items():
        os.environ.setdefault(key, value)


def find_model() -> str:
    """The GGUF in the app's own storage, newest name first."""
    try:
        names = sorted(name for name in os.listdir(MODELS_DIR) if name.lower().endswith(".gguf"))
    except OSError:
        return ""
    if not names:
        return ""
    # The importer always writes model.gguf, so that is the model he chose last.
    if "model.gguf" in names:
        return os.path.join(MODELS_DIR, "model.gguf")
    preferred = [name for name in names if "qwen2.5-3b" in name.lower()]
    return os.path.join(MODELS_DIR, (preferred or names)[0])


def main() -> int:
    _path_setup()
    _env_defaults()

    import models
    import youssef_llama
    from local_transport import LocalEngine, OnDeviceTransport

    engine = LocalEngine(
        find_model,
        models.record_for,
        n_threads=int(os.environ.get("PHONE_THREADS", "4")),
        max_tokens=int(os.environ.get("PHONE_MAX_TOKENS", "256")),
    )

    model_path = find_model()

    from app import providers

    providers.TRANSPORT = OnDeviceTransport(engine)

    from app.main import app

    state = {
        "ready": False,
        "model": os.path.basename(model_path) or "",
        "model_path": model_path,
        "llama": youssef_llama.version(),
        "describe": "",
        "tokens_per_second": 0.0,
        "error": "" if model_path else "no .gguf model in " + MODELS_DIR,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

    def warm_up() -> None:
        """Load the weights before the first question, and record what loaded."""
        if not model_path:
            return
        try:
            state["describe"] = engine.describe()
            state["ready"] = bool(state["describe"])
        except Exception as exc:  # noqa: BLE001 - the UI shows the reason
            state["error"] = f"{type(exc).__name__}: {exc}"

    threading.Thread(target=warm_up, name="phone-warmup", daemon=True).start()

    async def phone_status():
        """What the phone UI shows: the model, whether it loaded, and its speed."""
        stats = engine.last_stats or {}
        if stats.get("tokens_per_second"):
            state["tokens_per_second"] = round(float(stats["tokens_per_second"]), 2)
        current = engine.path()
        state["model"] = os.path.basename(current) if current else ""
        state["model_path"] = current
        state["installed"] = bool(current)
        state["loaded"] = engine._session is not None and bool(current)
        state["model_name"] = engine.name or (os.path.basename(current) if current else "")
        state["error"] = "" if current else "no .gguf model is installed in this app yet"
        record = models.record_for(current) if current else models.record_for("")
        state["model_record"] = record
        state["ctx"] = record.get("ctx")
        state["think"] = record.get("think")
        return dict(state)

    async def phone_models():
        """What the app can run, what is installed, and what each one is bad at."""
        installed = []
        try:
            for name in sorted(os.listdir(MODELS_DIR)):
                if name.lower().endswith(".gguf"):
                    full = os.path.join(MODELS_DIR, name)
                    installed.append({
                        "file": name,
                        "bytes": os.path.getsize(full),
                        "active": full == find_model(),
                        "record": models.record_for(full),
                    })
        except OSError:
            pass
        return {"models": models.catalogue(), "installed": installed,
                "ctx_default": models.DEFAULT_CTX}

    app.router.add_api_route("/phone/status", phone_status, methods=["GET"], include_in_schema=False)
    app.router.add_api_route("/phone/models", phone_models, methods=["GET"], include_in_schema=False)

    import uvicorn

    print(f"YOUSSEF AI phone backend on http://127.0.0.1:{PORT} (model: {state['model'] or 'none'})", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
