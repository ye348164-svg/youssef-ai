"""Start the real backend inside the phone's own process.

This file is the phone's `run.py`. It does three things the desktop launcher does
not have to do:

* it points Python at the interpreter's stdlib, the bundled pure-Python
  dependencies and the app's own tree, all unpacked in the app's private files;
* it gives the provider layer an httpx transport backed by the on-device model,
  so app/providers.py runs unchanged and the model is in this process. That
  transport is registered for ``ollama`` only: a cloud provider configured on
  the same phone still goes to the real network, which is the whole point of
  having one;
* it points TLS at the CA bundle shipped in the APK, because Android has no
  /etc/ssl for OpenSSL to read and every https request would otherwise fail
  verification with no explanation;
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
        # HERE first: on the phone this file is executed by the interpreter
        # directly (PyRun_FileExFlags), which does not put the script's own
        # directory on sys.path the way running `python bootstrap.py` does. Without
        # this line `import models` and `import local_transport` fail on the phone
        # and succeed on a desktop command line.
        HERE,
        ROOT,
        os.path.join(ROOT, "lib", "python3.13"),
        os.path.join(ROOT, "lib", "python3.13", "lib-dynload"),
        os.path.join(HERE, "shims"),
        os.path.join(ROOT, "lib", "python3.13", "site-packages"),
    ):
        if entry and entry not in sys.path:
            sys.path.append(entry)


def _install_native_finder() -> None:
    """Extension modules come from the APK's lib directory, not the data dir.

    On Android 10+ the linker refuses to load a library from the app's writable
    data directory for an app targeting API 29+. The native library directory is
    the place it does allow, and the files there are named lib<module>.so.
    """
    directory = os.environ.get("PHONE_NATIVE_LIBS", "")
    _log(f"native libraries: {directory or '(not set)'}")
    if not directory:
        return
    if not os.path.isdir(directory):
        _log(f"native libraries: {directory} does not exist")
        return
    import native_finder

    native_finder.install(directory)
    sample = [name for name in sorted(os.listdir(directory)) if name.startswith("lib_")]
    _log(f"native libraries: {len(os.listdir(directory))} files, "
         f"for example {sample[:3]}")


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
        # A key lives in the Android keystore, not in a file this process can
        # read: the WebView hands it over at start-up and it stays in memory.
        "PROVIDER_KEYS_PATH": "",
        # Which provider answers is not a secret, so it is kept next to the
        # database and survives a restart.
        "PROVIDER_SETTINGS_PATH": os.path.join(DATA, "provider_settings.json"),
        # Android ships no CA store that OpenSSL can read, so the bundle in the
        # APK is the one TLS trusts. Without it every https call fails
        # verification and the error looks like a network problem.
        "SSL_CERT_FILE": os.path.join(ROOT, "cacert.pem"),
        "SSL_CERT_DIR": "",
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


def _log(message: str) -> None:
    """Startup steps go to stderr, which the app captures into python.log."""
    print(f"bootstrap: {message}", file=sys.stderr, flush=True)


def _selfcheck() -> None:
    """Prove the pieces are importable, one at a time, before the server starts.

    A single failing import at this point used to be a server that never answered
    and a banner with no detail. Now it is a line that names the module.
    """
    _log(f"python {sys.version.split()[0]} at {sys.executable}")
    _log(f"home={os.environ.get('PYTHONHOME', '')} root={ROOT}")
    _log(f"sys.path={sys.path}")
    steps = [
        ("os", lambda: os.getcwd()),
        ("sqlite3", lambda: __import__("sqlite3").sqlite_version),
        # A real ssl, or the number is missing and https cannot work at all.
        ("ssl", lambda: getattr(__import__("ssl"), "OPENSSL_VERSION", "MISSING")),
        ("_ssl", lambda: __import__("_ssl").OPENSSL_VERSION_NUMBER),
        ("fastapi", lambda: __import__("fastapi").__version__),
        ("pydantic", lambda: __import__("pydantic").VERSION),
        ("httpx", lambda: __import__("httpx").__version__),
        ("uvicorn", lambda: __import__("uvicorn").__version__),
        ("youssef_llama", lambda: __import__("youssef_llama").version()),
        ("models", lambda: len(__import__("models").MODELS)),
        ("local_transport", lambda: __import__("local_transport").__name__),
    ]
    for name, probe in steps:
        try:
            value = probe()
        except Exception as exc:  # noqa: BLE001 - the point is to report it
            _log(f"selfcheck FAILED at {name}: {type(exc).__name__}: {exc}")
            raise
        _log(f"selfcheck ok {name}: {value}")


def _tls_check() -> None:
    """A real handshake, after SSL_CERT_FILE points at the bundle in the app.

    The bridge's self-test used to do this before bootstrap set the path, and it
    failed with "unable to get local issuer certificate" on a phone whose bundle
    was fine. The check belongs here, where the path is already set.
    """
    import socket
    import ssl

    bundle = os.environ.get("SSL_CERT_FILE", "")
    _log(f"tls: CA bundle {bundle or '(unset)'} exists={os.path.exists(bundle)}")
    try:
        # cafile is passed explicitly: SSL_CERT_FILE alone left the phone with
        # "unable to get local issuer certificate" while the bundle was fine.
        context = ssl.create_default_context(cafile=bundle or None)
        with socket.create_connection(("generativelanguage.googleapis.com", 443), timeout=12) as raw:
            with context.wrap_socket(raw, server_hostname="generativelanguage.googleapis.com") as tls:
                _log(f"tls: handshake ok {tls.version()} {tls.cipher()[0]}")
                print(f"self-test: TLS handshake ok {tls.version()} {tls.cipher()[0]}", flush=True)
    except Exception as exc:  # noqa: BLE001 - the log is the only witness
        _log(f"tls: handshake failed {type(exc).__name__}: {exc}")
        print(f"self-test: TLS handshake FAILED {type(exc).__name__}: {exc}", flush=True)


def main() -> int:
    _path_setup()
    _env_defaults()
    _install_native_finder()
    _selfcheck()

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

    # Only the local provider is answered in this process. Anything else that is
    # configured - GPT, Claude, Gemini - leaves over the real network, which is
    # why the build now carries a real ``_ssl`` and a CA bundle.
    providers.TRANSPORTS = {providers.OLLAMA: OnDeviceTransport(engine)}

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

    # The port is fixed, not chosen: a random port makes every log line and every
    # test unreproducible, and turns a failure into a mystery. If it is taken, say
    # so instead of quietly listening somewhere else.
    import socket

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # Without this a socket left in TIME_WAIT by a previous run makes the check
    # fail and the app refuse to start after a crash, which is the moment it most
    # needs to start.
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        probe.bind(("127.0.0.1", PORT))
    except OSError as exc:
        _log(f"port {PORT} is already in use: {exc}")
        raise SystemExit(
            f"المنفذ {PORT} مشغول ({exc}). فيه نسخة تانية من التطبيق شغالة، "
            f"أو تطبيق تاني واخد المنفذ. اقفلها وأعد المحاولة."
        ) from None
    finally:
        probe.close()

    import uvicorn

    # A handshake can wait on the network; it must never delay the server, so it
    # runs on its own thread and only writes to the log.
    threading.Thread(target=_tls_check, name="phone-tls", daemon=True).start()

    _log(f"serving on http://127.0.0.1:{PORT} with model {state['model'] or 'none'}")
    print(f"YOUSSEF AI phone backend on http://127.0.0.1:{PORT} (model: {state['model'] or 'none'})", flush=True)

    # The server runs on its own thread and this function returns. It used to call
    # uvicorn.run() directly, which never returns while serving: the JNI call back
    # into Java never came back, so the app sat on "بشغّل الوكيل…" forever with a
    # server that was in fact answering on loopback. The thread is not a daemon,
    # so the process stays alive after this returns.
    import traceback

    # loop and http are named explicitly: "auto" picks uvloop and httptools when
    # they happen to be importable, and a failure inside either one would look
    # like a server that never starts.
    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="info",
                            loop="asyncio", http="h11", lifespan="on")
    server = uvicorn.Server(config)
    server_error = {"text": ""}

    def _serve() -> None:
        try:
            server.run()
        except BaseException as exc:  # noqa: BLE001 - the log is the only witness
            server_error["text"] = f"{type(exc).__name__}: {exc}"
            _log(f"server thread died: {server_error['text']}")
            traceback.print_exc()
        finally:
            _log(f"server thread finished (started={getattr(server, 'started', False)})")

    server_thread = threading.Thread(target=_serve, name="phone-server", daemon=False)
    server_thread.start()

    deadline = time.time() + 30
    while time.time() < deadline and not getattr(server, "started", False):
        time.sleep(0.05)

    if getattr(server, "started", False):
        # A server that says it started is still only a claim until something
        # connects to it, so the port is opened here once, from Python.
        import socket as _socket

        try:
            with _socket.create_connection(("127.0.0.1", PORT), timeout=5) as probe_conn:
                # A Host header is not optional: the loopback guard refuses a request
                # without one, and the first version of this probe sent none and
                # logged "403 Forbidden" on a server that was answering perfectly.
                request = (
                    f"GET /api/health HTTP/1.0\r\nHost: 127.0.0.1:{PORT}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode()
                probe_conn.sendall(request)
                reply = b""
                while len(reply) < 4096:
                    chunk = probe_conn.recv(4096)
                    if not chunk:
                        break
                    reply += chunk
            status_line = reply.split(b"\r\n", 1)[0].decode("latin-1") if reply else "no reply"
            body = reply.split(b"\r\n\r\n", 1)[1].decode("utf-8", "replace") if b"\r\n\r\n" in reply else ""
            _log(f"loopback check: {status_line} body={body[:200]}")
        except OSError as exc:
            _log(f"loopback check failed: {exc}")
            raise SystemExit(
                f"السيرفر قال إنه قام، لكن البورت {PORT} مش بيرد ({exc})."
            ) from None
        _log("server thread is listening; handing control back to the app")
        return 0

    reason = server_error["text"] or "السبب مش معروف"
    _log(f"server never started: {reason}")
    raise SystemExit(
        f"السيرفر ما قامش على 127.0.0.1:{PORT}. {reason} — التفاصيل في اللوج."
    )


if __name__ == "__main__":
    raise SystemExit(main())
