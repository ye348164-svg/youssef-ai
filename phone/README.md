# YOUSSEF AI — the agent itself, on the phone

`ondevice/` is a chat screen with a model in it. **This** is the agent: the same
`app/` that runs on a computer (tools, memory, tasks, approvals, lessons, the
relevance gate, the audit chain), running on the phone with the model in the same
process. No server, no account, no key, no network traffic, no paid service.

```
phone/
  FEASIBILITY.md          what can and cannot run on Android, with the evidence
  profile/                the phone's run.py and the pieces Android needs
    bootstrap.py          starts the real app on loopback for the WebView
    local_transport.py    the on-device model as an httpx transport (in-process)
    ed25519.py            RFC 8032, for the audit anchor signature
    aesgcm.py             AES-GCM, for sealed audit details
    shims/                the import paths httpx and keys.py expect
  native/
    youssef_llama.cpp     the CPython extension over llama_bridge.cpp
    llama_bridge.{h,cpp}  the inference itself, copied unchanged from ondevice/
  app/                    the Android app: manifest, WebView, JNI bridge
  tests/phone_smoke.py    the proof, run against a real server with real requests
  build_phone.sh          aapt2 -> javac -> d8 -> zip -> zipalign -> apksigner
```

## What runs, and what was replaced

The application code is not modified. `app/` is imported exactly as the desktop
imports it. Four things had to be replaced because Android has no build of them:

| desktop | phone | why |
|---|---|---|
| CPython from the OS | CPython 3.13 cross-compiled with the NDK, `libpython3.13.so` in the APK | no Android wheel exists |
| `pydantic` 2 | fastapi 0.116 + pydantic 1.10 (pure Python) | pydantic 2 is a Rust extension with no Android wheel; the app uses only `BaseModel` and `Field` |
| `cryptography` | `ed25519.py` + `aesgcm.py` behind the same import paths | Rust + cffi, no Android wheel |
| OpenSSL (`ssl`) | `profile/shims/ssl.py` | no OpenSSL is compiled in; nothing on the phone speaks TLS |

`sqlite3` is real: the SQLite amalgamation is compiled with the NDK, with FTS5,
because `memory.py` and `lessons.py` create FTS5 tables.

The model is not a server: `local_transport.py` gives the provider layer an httpx
transport that answers `/api/tags` and `/api/chat` from `youssef_llama` in this
process. So `app/providers.py` runs unchanged, with its health probe, retries,
streaming and "which provider answered" reporting, and there is no second copy of
the weights and no port for the model.

## The permission that cannot be avoided

The APK asks for `android.permission.INTERNET`. Android gates *every* socket on
it, including `127.0.0.1`, and the WebView talks to the backend over loopback.
No traffic leaves the phone: no account, no key, no provider configured, and the
app works on airplane mode. See FEASIBILITY.md §6.

## Build

```bash
export NDK=/path/to/android-ndk-r26d
export BUILD_TOOLS=/path/to/build-tools/34.0.0
export PLATFORM_JAR=/path/to/platforms/android-35/android.jar
export JAVA_HOME=/path/to/jdk-17          # a JDK, not a JRE: javac is needed
export ANDROID_PY=/path/to/arm64-cpython  # prefix of the cross-built CPython
export DEPS=/path/to/pure-python-deps     # fastapi 0.116, pydantic 1.10, uvicorn, httpx, ...
export LLAMA_ARM64=/path/to/llama-arm64   # cmake build of llama.cpp for arm64-v8a
export EXTRA_MODS=/path/to/arm64-modules  # _sqlite3*.so and youssef_llama*.so for arm64
./build_phone.sh                          # -> out/youssef-ai-phone.apk
```

The two steps that are not in this script, because they are long and were done
once, are documented in FEASIBILITY.md: cross-compiling CPython for
`aarch64-linux-android`, and building llama.cpp for arm64-v8a.

## Prove it

```bash
python3 phone/tests/phone_smoke.py --python /path/to/python3.13 \
    --model /path/to/qwen2.5-0.5b-instruct-q4_k_m.gguf --deps /path/to/deps
```

It starts `profile/bootstrap.py` the way the phone starts it and drives the real
HTTP API. Fifteen claims: health, the phone status route, the model loading, the
provider seeing it, a chat answered by it, a memory surviving a restart, a task
stopping at the approval gate, the file not existing before the approval, the
approval writing it, and the lessons gate keeping an unrelated question clean
while a real tool failure carries its lesson.

## What is proven here, and what only the phone can answer

Proven on this machine: the APK builds, aligns, signs and verifies; every native
library in it is AArch64; the same backend code answers real requests with the
model in-process on x86_64, including the approval gate and the lessons gate.

Not proven here: there is no Android device and no emulator on this machine. The
arm64 `libpython`, `youssef_llama` and `_sqlite3` are built and inspected but
never executed. First launch, the real tokens/second on a Snapdragon 685, and
the WebView's behaviour are his to test.
