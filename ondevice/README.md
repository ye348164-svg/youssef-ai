# YOUSSEF AI — on-device (offline) build

A standalone Android app that runs a small language model **inside the phone**:
no server, no laptop, no account, no key, no paid service. llama.cpp is
cross-compiled for `arm64-v8a` (his phone) and `x86_64` (a normal machine), and
the app streams tokens as they are generated, can be stopped mid-answer, and
shows the real tokens/second it is getting.

```
ondevice/
  native/llama_bridge.h      C API: load / generate / cancel
  native/llama_bridge.cpp    the inference itself (shared by phone and harness)
  native/jni_entry.cpp       JNI skin (only this file knows about Java)
  native/test_harness.cpp    runs the same code on x86_64 and prints tok/s
  native/CMakeLists.txt      one build file for Linux and Android
  app/AndroidManifest.xml
  app/res/                   app name (يوسف AI) + icon
  app/java/com/youssefai/ondevice/LlamaBridge.java
  app/java/com/youssefai/ondevice/MainActivity.java
  build_android.sh           aapt2 -> javac -> d8 -> zip -> zipalign -> apksigner
  MODELS.md                  measured speed and verbatim Arabic replies per model
```

## What the app does

- Arabic (RTL) chat screen, dark theme, one screen.
- Model picker listing every `.gguf` on the device, plus a download dialog with
  four models (size + honest one-line verdict each).
- "بحمّل الموديل…" while loading, "وقف" button that cancels mid-generation,
  and a speed line: `السرعة: X توكن/ثانية · N توكن في T ث · prompt …`.
- The model is mmap'd, so a 2 GB file does not need 2 GB of anonymous RAM.
- Context 1024 tokens, history trimmed to the last ~3000 characters.

## Network

The only network use is the one-time model download you start yourself
(`INTERNET` permission, no telemetry, no analytics, no calls home). Once the
`.gguf` is in `files/models/` the app runs with airplane mode on. You can also
skip the download entirely and import a `.gguf` from the phone's storage.

## Build

```bash
export LLAMA_DIR=/path/to/llama.cpp          # tested with 69018f9
export NDK=/path/to/android-ndk-r26d
export BUILD_TOOLS=/path/to/build-tools/34.0.0
export PLATFORM_JAR=/path/to/platforms/android-35/android.jar
export JAVA_HOME=/path/to/jdk-17
./build_android.sh                            # -> out/youssef-ai-ondevice.apk
```

No Gradle, no Android Studio: `aapt2`, `javac`, `d8`, `zip`, `zipalign`,
`apksigner`, all driven from the script.

## Measure on a normal machine

```bash
cmake -S native -B build -DLLAMA_DIR=$LLAMA_DIR -DCMAKE_BUILD_TYPE=Release
cmake --build build -j1
./build/yai_harness -m qwen2.5-3b-instruct-q4_k_m.gguf -p "ازيك يا يوسف" -n 90 -t 1
```

It prints the reply and a `STATS` line with prompt tokens, generation tokens and
tokens/second. Same `llama_bridge.cpp`, same GGUF, same sampling as the phone.

## What is proven, and what is not

Proven here: llama.cpp compiles for both Android ABIs; the APK builds, aligns,
signs and verifies; the JNI symbols are exported; the model loads and generates
Arabic text through the exact code path the app uses; the speed numbers in
MODELS.md are measured.

**Not proven here: that the APK runs on the phone.** There is no Android device
and no emulator on this machine, so the first launch, the model download on
mobile data, the real tokens/second of a Snapdragon 685, and the Arabic quality
he sees are all his to test. MODELS.md says plainly what the models did with his
kind of Arabic on this CPU.
