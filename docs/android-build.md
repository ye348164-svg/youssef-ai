# Building the Android app (APK) — exact steps

Status: **the APK was not built in the mission environment** (no Java, no
Android SDK/NDK there). The code was reviewed and the XML/shell syntax
checked; building and on-device verification need the toolchain below.
Nothing here claims a built or tested APK.

The app is `phone/`: a native Java Android app (`com.youssefai.phone`)
embedding CPython and the real `app/` backend, with the on-device model in
the same process. It is **not** the `android/shell-apk` WebView shell,
which is not merged and not presented as the final app. The WebView inside
`phone/` only renders the local UI served by the embedded backend on
loopback; navigation away from loopback is handed to the browser, and
cleartext traffic is permitted for `127.0.0.1`/`localhost` only
(`phone/app/res/xml/network_security_config.xml`).

## Prerequisites (versions the build script was written against)

- JDK 17 (a JDK, not a JRE — `javac` is required), `JAVA_HOME` set.
- Android SDK build-tools 34.0.0 (`BUILD_TOOLS`), platform android-35
  `android.jar` (`PLATFORM_JAR`).
- Android NDK r26d (`NDK`).
- CPython 3.13 cross-compiled for `aarch64-linux-android` (`ANDROID_PY`
  prefix), including `_ssl` (see `phone/tools/build_openssl_ssl.sh`).
- Pure-Python dependencies directory (`DEPS`): fastapi 0.116,
  pydantic 1.10, uvicorn, httpx, python-dotenv.
- llama.cpp built for arm64-v8a with CMake (`LLAMA_ARM64`).
- arm64 `_sqlite3*.so` (SQLite amalgamation with FTS5) and
  `youssef_llama*.so` (`EXTRA_MODS`).
- A persistent signing key, created **once** and kept:
  `phone/tools/make_signing_key.sh`. Defaults expected by the script:
  `SIGNING_KEY=/workspace/keys/youssef-ai-release.jks`,
  `SIGNING_KEY_ALIAS=youssef-ai`,
  `SIGNING_KEYSTORE_PASS_FILE=/workspace/keys/pass.txt`
  (or `SIGNING_KEYSTORE_PASS` in the environment). A new key per build
  makes updates over an existing install impossible without wiping data.

The two long one-time steps — cross-compiling CPython and building
llama.cpp for arm64 — are documented in `phone/FEASIBILITY.md`.

## Build

```bash
export NDK=/path/to/android-ndk-r26d
export BUILD_TOOLS=/path/to/build-tools/34.0.0
export PLATFORM_JAR=/path/to/platforms/android-35/android.jar
export JAVA_HOME=/path/to/jdk-17
export ANDROID_PY=/path/to/arm64-cpython
export DEPS=/path/to/pure-python-deps
export LLAMA_ARM64=/path/to/llama-arm64
export EXTRA_MODS=/path/to/arm64-modules
cd phone && ./build_phone.sh   # -> phone/out/youssef-ai-phone.apk
```

The script runs aapt2 → javac → d8 → zip → zipalign → apksigner and fails
loudly when a required variable or the signing key is missing.

## Verify before calling it done

1. `apksigner verify --verbose phone/out/youssef-ai-phone.apk`
2. Install on a real arm64 device (`adb install -r ...`), first launch,
   model import (`.gguf`), a chat reply, an agent task stopping at the
   approval gate, memory surviving a restart.
3. `python3 phone/tests/phone_smoke.py --python ... --model ... --deps ...`
   against the desktop build of the same backend.

Until those run on a device, Android is **Implemented, not Verified**.
