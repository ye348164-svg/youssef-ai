# Why a shell, and why not the other thing

## Chosen: a native Kotlin shell with a WebView over the Python backend

The FastAPI app is 21 endpoints, SQLite, an audit chain, a tool runner that forks
processes, and 224 tests. None of that becomes an Android app by renaming it. So
the app is a native Android program that owns the things only Android can do
(address storage, notifications, the file picker, the microphone, network state)
and shows the existing UI from the server for everything else. The Python process
stays Python; it runs in Termux on the same phone and is reached over loopback.

## Rejected: CPython inside the APK (Chaquopy)

Checked on 27 Dec 2026:

* `https://chaquo.com/pypi-13.1/pydantic/` → 404. Same for `pydantic-core`,
  `uvloop`, `httptools`. Chaquopy's wheel repository does not carry them.
* PyPI itself publishes **no** Android wheels for `pydantic-core` (its 2.50.5 file
  list contains manylinux, macOS and Windows wheels only). `pydantic-core` is a
  Rust extension, so it would have to be cross-compiled for
  `aarch64-linux-android`, plus the same for `cryptography==46.0.3` (Chaquopy has
  that one) and for `uvloop`/`httptools` (which `uvicorn[standard]` requires).
* The tool runner uses `multiprocessing` with `fork`/`spawn` to isolate
  state-changing tools; that has to be proven on Android before anyone promises
  it works there.

Verdict: embedding CPython is not impossible, it is a multi-day port with a Rust
toolchain for Android and no way to test it here. It also buys nothing the user
would feel: the same Python process still has to run, just in a harder place.

## The LAN path is blocked by the server as it stands

`app/security.py` adds `LoopbackOnlyMiddleware` unconditionally. It rejects any
request whose TCP peer is not a loopback address:

```python
class LoopbackOnlyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if not client_is_loopback(request):
            return JSONResponse({"detail": "..."}, status_code=403)
```

`run.py` allows a `0.0.0.0` bind in LAN mode with a pairing token, and
`PairingAuthMiddleware` handles the token, but the loopback guard still runs
first and the phone's address is never loopback. `tests/test_lan_auth.py` does not
catch this because the in-process test client is loopback.

Consequence: pointing this app at a laptop on the Wi-Fi gets a 403. The app shows
a native explanation for that case instead of a blank page. Fixing it is a change
to the Python app (one `auth.lan_mode()` check in that middleware), which this
branch is not allowed to make.
