"""The on-device model, as an httpx transport inside the backend's own process.

The provider layer in app/providers.py talks to Ollama over HTTP, and that layer
is the part that knows about health, retries, fallbacks, streaming and reporting
which provider answered. None of that should be re-written for the phone. So the
phone does not run an HTTP server for the model: it gives httpx a transport that
answers the two Ollama endpoints from youssef_llama, in this process, without
opening a socket and without a second copy of the weights.

Nothing about the request leaves the machine, because there is no machine to
leave to: the transport is called in the same process that generated the token.
"""

import asyncio
import json
import os
import queue
import threading

import httpx

import youssef_llama


class LocalEngine:
    """One loaded model, shared by every request, loaded on first use."""

    def __init__(self, resolve, record_for, n_threads: int = 4,
                 max_tokens: int = 256, temperature: float = 0.3):
        # The model is resolved on every use, not at start: the app must open and
        # explain itself on a phone that has no weights yet, and a model imported
        # (or replaced) while the backend is running has to be picked up without
        # restarting anything.
        self._resolve = resolve
        self._record_for = record_for
        self.model_path = ""
        self.name = ""
        self.record = record_for("")
        self.n_threads = n_threads
        self.max_tokens = max_tokens
        self.temperature = temperature
        self._session = None
        self._lock = threading.Lock()
        self.last_stats = {}
        self.load_error = ""

    def path(self) -> str:
        return self._resolve() or ""

    def session(self):
        path = self.path()
        if not path:
            raise FileNotFoundError("no .gguf model is installed in this app yet")
        with self._lock:
            if self._session is None or self.model_path != path:
                self.record = self._record_for(path)
                self._session = youssef_llama.Session(
                    path, n_ctx=int(self.record.get("ctx") or 4096), n_threads=self.n_threads
                )
                self.model_path = path
                self.name = os.path.basename(path)
            return self._session

    def describe(self) -> str:
        try:
            return self.session().describe()
        except Exception as exc:  # noqa: BLE001 - the UI shows what went wrong
            self.load_error = str(exc)
            return ""

    def _options(self, grammar=None) -> dict:
        options = {
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "think": bool(self.record.get("think", False)),
        }
        if grammar:
            # A grammar the caller supplied is carried to llama.cpp, where it
            # actually constrains the tokens. Nothing else enforces it.
            options["grammar"] = grammar
        return options

    def complete(self, messages, grammar=None) -> str:
        pieces = []
        stats = self.session().generate(_pairs(messages), on_token=pieces.append,
                                        **self._options(grammar))
        self.last_stats = stats
        return "".join(pieces)

    def stream(self, messages):
        """Yield one NDJSON line per token, exactly as Ollama's stream does."""
        for line in _stream_lines(self, messages):
            yield line

    def cancel(self):
        if self._session is not None:
            self._session.cancel()


def _pairs(messages):
    pairs = []
    for item in messages or []:
        if isinstance(item, dict):
            pairs.append((str(item.get("role") or "user"), str(item.get("content") or "")))
    return pairs


def _stream_lines(engine, messages):
    """Run the generation in a thread and hand back lines as they are produced."""
    lines: "queue.Queue" = queue.Queue()

    def worker():
        try:
            def on_token(piece):
                lines.put(_line({"message": {"role": "assistant", "content": piece}, "done": False}))
                return True

            stats = engine.session().generate(_pairs(messages), on_token=on_token,
                                              **engine._options())
            engine.last_stats = stats
            lines.put(_line({"message": {"role": "assistant", "content": ""}, "done": True,
                             "model": engine.name, "stats": stats}))
        except Exception as exc:  # noqa: BLE001 - the client is told, not left hanging
            lines.put(_line({"error": f"{type(exc).__name__}: {exc}", "done": True}))
        finally:
            lines.put(None)

    thread = threading.Thread(target=worker, name="phone-model", daemon=True)
    thread.start()
    while True:
        item = lines.get()
        if item is None:
            return
        yield item


def _line(payload: dict) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


class _AsyncLines(httpx.AsyncByteStream):
    """Turns the blocking token stream into an async byte stream for httpx."""

    def __init__(self, engine, messages):
        self._engine = engine
        self._messages = messages

    async def __aiter__(self):
        loop = asyncio.get_running_loop()
        lines = _stream_lines(self._engine, self._messages)
        while True:
            line = await loop.run_in_executor(None, next, lines, None)
            if line is None:
                return
            yield line


class OnDeviceTransport(httpx.BaseTransport, httpx.AsyncBaseTransport):
    """Answers /api/tags and /api/chat from the model in this process."""

    def __init__(self, engine: LocalEngine):
        self.engine = engine

    # -- routing ---------------------------------------------------------
    @staticmethod
    def _kind(request) -> str:
        path = request.url.path.rstrip("/")
        if path.endswith("/api/tags"):
            return "tags"
        if path.endswith("/api/chat"):
            return "chat"
        return ""

    def _tags(self) -> httpx.Response:
        return httpx.Response(
            200,
            json={"models": [{"name": self.engine.name, "model": self.engine.name,
                              "size": 0, "details": {"format": "gguf"}}]},
        )

    def _chat_body(self, request) -> dict:
        raw = request.content or b"{}"
        try:
            return json.loads(raw)
        except ValueError:
            return {}

    def _answer(self, body: dict) -> httpx.Response:
        try:
            text = self.engine.complete(body.get("messages") or [], body.get("grammar"))
        except Exception as exc:  # noqa: BLE001 - reported as a provider failure
            return httpx.Response(500, json={"error": f"{type(exc).__name__}: {exc}"})
        return httpx.Response(
            200,
            json={
                "model": self.engine.name,
                "message": {"role": "assistant", "content": text},
                "done": True,
                "stats": self.engine.last_stats,
            },
        )

    # -- httpx sync transport --------------------------------------------
    def handle_request(self, request) -> httpx.Response:
        kind = self._kind(request)
        if kind == "tags":
            return self._tags()
        if kind == "chat":
            body = self._chat_body(request)
            if body.get("stream"):
                # The sync streaming path is not used by the app, but answering it
                # with one complete chunk keeps a caller from hanging.
                return self._answer(body)
            return self._answer(body)
        return httpx.Response(404, json={"error": "this endpoint does not exist on the phone"})

    # -- httpx async transport -------------------------------------------
    async def handle_async_request(self, request) -> httpx.Response:
        kind = self._kind(request)
        if kind == "tags":
            return self._tags()
        if kind == "chat":
            body = self._chat_body(request)
            if not body.get("stream"):
                text_response = await asyncio.to_thread(self._answer, body)
                return text_response
            return httpx.Response(
                200,
                headers={"content-type": "application/x-ndjson"},
                stream=_AsyncLines(self.engine, body.get("messages") or []),
            )
        return httpx.Response(404, json={"error": "this endpoint does not exist on the phone"})
