# Cycle 22 — Wake word «يوسف ايه آي» + open any installed app

User request: open all apps, and say «YOUSSEF AI» from anywhere so it
shows up, answers «أهلًا عايز إيه؟», then hears and executes the request —
without opening the app first.

## Implemented

- **Optional wake-word foreground service** (`WakeWordService`), off by
  default. Settings section «كلمة التنبيه — يوسف ايه آي» with an explicit
  start/stop button; microphone (and notification) permission is requested
  only when the user turns it on. A persistent notification is shown while
  it listens, with a stop action.
- Settings warn up front: continuous listening uses battery/data,
  Android's speech service may process audio under its own rules, and
  Android may stop the service for battery or when another app needs the
  microphone.
- Phrase variants: «يوسف ايه اي», «يوسف اي اي», «يوسف اياي»,
  "YOUSSEF AI", "Yousef AI", mixed Arabic/English. A request said in the
  same breath («يوسف ايه آي افتح تيكتوك») is carried into live and run.
- On wake: opens the live screen, speaks «أهلًا عايز إيه؟», then listens
  for the request and executes it through the normal chat/tool path.
  The wake listener pauses while live/record uses the microphone and
  resumes when the user leaves the app, so it can hear from other apps.
- **Open any installed app by name**: server planner aliases expanded
  (Settings, Google Play, ChatGPT, Gemini, InstaPay, Talabat, …) and
  unknown names pass through; on-device `InstalledApps` resolves against
  launchable apps actually installed on the phone — Arabic/English,
  with/without «ال», transliterations, partial names, token overlap and
  small spelling differences. Ambiguous near-ties ask for the full name
  instead of opening the wrong app.

## Tests

- `tests/test_cycle22_wake_word_all_apps.py` + cycle21/17/phone/voice:
  **47 passed**.
- APK 1.8 (versionCode 9) built and signature-verified v2/v3;
  `WakeWordService`/`InstalledApps` and the Arabic wake/greeting strings
  verified inside `classes.dex`.
- Not device-tested here: wake-word reliability depends on the phone's
  Android speech service, battery settings, and microphone contention.
  Server planner changes need the usual push/merge/Railway redeploy
  before «افتح …» for newly aliased apps works live; the APK alone
  carries the wake word and on-device app resolution.
