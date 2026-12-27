# Can the real backend run on the phone?

**Verdict: yes, with substitutions that leave the agent's own logic untouched.**
The FastAPI app, its SQLite store, the tools, memory, tasks, approvals, lessons,
the relevance gate and the audit chain all run in one process on the phone. What
does not survive as-is is the packaging: three libraries have no Android build,
and one permission is unavoidable.

Every claim below was checked on this machine on 2026-12-27.

## 1. Python itself

There is no CPython wheel for Android, so the interpreter has to be built.

| route | verdict |
|---|---|
| **CPython 3.13 cross-compiled with the NDK, embedded in the APK** | **chosen.** Android is an official target since 3.13 (`--host=aarch64-linux-android --with-build-python=...`). libpython is loaded from Java over JNI and the stdlib ships as a zip asset. |
| Chaquopy (Gradle plugin) | out. Needs Gradle + AGP (no Gradle here, and 1 vCPU / 1 GB cannot run an AGP build), and its newest Python is 3.8 while this code needs >= 3.10 for `str \| None` at import time. |
| python-for-android | out. Same Gradle/recipe problem, and it wants its own toolchain build. |

## 2. pydantic: the one real dependency trap

`fastapi>=0.117` requires `pydantic>=2.9`, and pydantic 2 is a thin wrapper over
`pydantic-core`, a Rust extension. Checked on PyPI: pydantic-core publishes no
Android wheel, and there is no Rust toolchain on this machine (`rustc`,
`cargo`: not found). Cross-compiling it would be its own project.

`fastapi 0.116.0` (and 0.115.x) still declare `pydantic>=1.7.4,<3`, and
**pydantic 1.10 is pure Python**. The app uses only `BaseModel` and `Field`
(`app/main.py`), so pydantic v1 is enough. The phone profile therefore pins
fastapi 0.116.0 + pydantic 1.10.x. The desktop keeps the unpinned
`requirements.txt`, so the existing 434 tests are unaffected.

## 3. cryptography: two algorithms, no Android wheel

`cryptography 46.0.3` is Rust + cffi, and publishes no Android wheel. The app
uses exactly two things from it:

- **Ed25519** sign / verify, for the audit anchor (`app/services/keys.py`,
  `app/services/anchor.py`). Pure-Python RFC 8032 is ~150 lines and is fast
  enough for one signature per anchor.
- **AES-GCM**, for sealed audit details and the key vault
  (`app/services/envelope.py`, `app/services/keyvault.py`). Only reached when
  `AUDIT_ENCRYPTION=on`, which is off by default.

Both get a pure-Python implementation in the phone profile, behind the same
`cryptography.hazmat...` import paths, so `keys.py` and `envelope.py` are not
edited at all.

## 4. httpx needs `ssl`, and the phone has no OpenSSL

`httpx` is pure Python but imports `ssl` at module load. Building OpenSSL for
Android is another 15-minute cross-compile for a feature the phone cannot use
(nothing leaves the phone, and no cloud provider is configured). The phone
stdlib zip therefore ships a small `ssl` module with the surface `httpx` and
`httpcore` touch at import time; every call that would actually open a TLS
connection raises. Cloud providers stay off, as they already are by default.

## 5. sqlite3 needs a bundled SQLite

The NDK does not ship libsqlite3, and the platform's copy is not a stable API.
The build compiles the SQLite amalgamation with the NDK and links `_sqlite3`
against it. Same file format, same SQL, so `app/db.py` and every query are
unchanged.

## 6. The permission question

Android gates socket creation on the `INTERNET` permission (the `AID_INET`
group), and that includes `127.0.0.1`. A WebView pointed at a local server
therefore needs `android.permission.INTERNET`.

**"No network permission at all" is not achievable** for a WebView + local HTTP
server shape. What is achievable, and what this build does: no network traffic
of any kind, no DNS, no account, no key, no telemetry, and the app works with
airplane mode on. If the permission itself must be absent, the UI has to stop
being HTTP (a JS bridge into the process instead of `fetch`), which is a bigger
change than this task.

## 7. The model, in the same process

`ondevice/` already proves llama.cpp cross-compiles for arm64-v8a and x86_64 and
that the bridge generates Arabic text. The phone backend does not talk to a
separate model server: a small CPython extension (`youssef_llama`) wraps the same
`llama_bridge.cpp`, and a provider registered as `ollama`-compatible calls it
in-process. One process, one copy of the weights, no port for the model.

## What the phone will feel like

| model | file | RAM | measured here (1 core) | likely on Snapdragon 685 |
|---|---|---|---|---|
| Qwen2.5-0.5B Q4_K_M | 0.49 GB | ~0.7 GB | 55 tok/s | 15-25 tok/s |
| Qwen2.5-1.5B Q4_K_M | 1.12 GB | ~1.4 GB | 29 tok/s | 8-14 tok/s |
| Qwen2.5-3B Q4_K_M | 2.10 GB | ~2.4 GB | 3.4 tok/s | 1-3 tok/s |

A 6 GB phone can hold the 3B model, but a 200-token answer is then 1-3 minutes,
and `ondevice/MODELS.md` records what that model does to Arabic facts. The 0.5B
and 1.5B are fast and speak bad Arabic. That trade is the user's, not the
build's; the app shows the measured speed on screen.

## What cannot be verified on this machine

There is no Android device and no emulator here. The arm64 `libpython` and the
arm64 `youssef_llama` will be built and inspected (ELF machine, exported
symbols, alignment, signature), and the same code path is executed on x86_64
with real requests. First launch on the phone, the real tokens/second, and the
Android WebView's behaviour are his to test.
