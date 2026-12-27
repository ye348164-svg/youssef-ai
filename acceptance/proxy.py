"""A recording reverse proxy that sits in front of the real Ollama engine.

The acceptance harness needs two things a plain client cannot give it:

* proof that a request really left the application for the model, and exactly
  what it carried (the conversation history, the injected memories);
* a way to make the engine unreachable without touching the application, so the
  failure rows test the application and not the test.

So the app is pointed at this proxy instead of at Ollama. Every request is
appended to a JSONL file before it is forwarded, and the answer is streamed back
unchanged (chunked, so server-sent events still arrive one piece at a time). When
the engine is down the proxy answers 502, which is what a proxy in front of a
dead upstream really does.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

# Headers that belong to one hop and must not be copied to the other side.
_HOP = {
    "host",
    "content-length",
    "connection",
    "transfer-encoding",
    "content-encoding",
    "keep-alive",
    "proxy-connection",
    "accept-encoding",
}


class Recorder:
    """Append-only record of every request the application sent to the engine."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def write(self, entry: dict) -> None:
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    def read(self) -> list[dict]:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                return [json.loads(line) for line in handle if line.strip()]
        except FileNotFoundError:
            return []


def _handler(upstream: str, recorder: Recorder):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):  # keep the harness output readable
            return

        def _forward(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(length) if length else b""
            recorder.write(
                {
                    "ts": time.time(),
                    "method": self.command,
                    "path": self.path,
                    "body": body.decode("utf-8", "replace"),
                }
            )
            headers = {k: v for k, v in self.headers.items() if k.lower() not in _HOP}
            try:
                with httpx.Client(timeout=httpx.Timeout(600.0, connect=5.0)) as client:
                    with client.stream(
                        self.command, upstream + self.path, content=body, headers=headers
                    ) as response:
                        self.send_response(response.status_code)
                        for key, value in response.headers.items():
                            if key.lower() in _HOP:
                                continue
                            self.send_header(key, value)
                        self.send_header("transfer-encoding", "chunked")
                        self.end_headers()
                        for chunk in response.iter_raw():
                            if not chunk:
                                continue
                            self.wfile.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
                            self.wfile.flush()
                        self.wfile.write(b"0\r\n\r\n")
                        self.wfile.flush()
            except httpx.HTTPError as exc:
                # The upstream is down. This is what a real proxy answers, and it
                # is what the application must survive honestly.
                payload = json.dumps(
                    {"error": f"upstream unreachable ({type(exc).__name__})"}
                ).encode("utf-8")
                try:
                    self.send_response(502)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    self.wfile.flush()
                except OSError:
                    pass

        do_GET = _forward
        do_POST = _forward

    return Handler


class _QuietServer(ThreadingHTTPServer):
    """A client that hangs up is normal here, so it must not print a traceback."""

    def handle_error(self, request, client_address):
        import sys

        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class RecordingProxy:
    def __init__(self, port: int, upstream: str, record_path: str):
        self.recorder = Recorder(record_path)
        self._server = _QuietServer(
            ("127.0.0.1", port), _handler(upstream, self.recorder)
        )
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        try:
            self._server.shutdown()
            self._server.server_close()
        except OSError:
            pass
