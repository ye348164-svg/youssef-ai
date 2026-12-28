X AI Android app — 7.4 (versionCode 28)

Native Java app (no WebView, no external libraries), Arabic RTL.
Visible identity is X AI (X. mark); YE stays as the small owner mark.
The package (`com.youssefai.app`), stored session/pairing keys and the
server URL are unchanged, so upgrading keeps the account and pairing.

- First launch: name + age -> guest account on the server -> straight into chat.
- Chat is the whole home screen: attachments + microphone + writing box +
  round white send arrow. Phone-control pairing/permission lives in
  Settings and is only prompted when a chat request needs phone control.
- Microphone opens a simple voice screen: live Egyptian-Arabic conversation
  (Android SpeechRecognizer `ar-EG` + Arabic TextToSpeech, mute/stop/back),
  or record a voice note and send it to `/api/voice/transcribe`. Microphone
  permission is asked only when a voice button is tapped.
- Attachments use the Android document picker (image/video/audio/PDF/text/
  office/zip), show a preview/name/size before sending, upload to
  `/api/files/upload` (25 MB cap, caller's isolated workspace), and state
  plainly that visual/video content analysis is not enabled yet.
- Settings has an optional Groq key field: saved over HTTPS to the
  caller's own account, encrypted at rest on the server, effective at once;
  the app only ever shows saved/not-saved, never the value.
- Server: https://youssef-ai-production.up.railway.app (`/api/users/guest`, `/api/chat`).
- Session token is encrypted with AndroidKeyStore; name/age/conversation id
  are kept locally so reopening goes straight to chat.

Build a debug APK without Gradle:

```bash
bash android-app/build-apk.sh   # needs ~/workspace/tools JDK17 + Android SDK 34
```

- Android 15: targetSdk 35 by default (SDK 35 + build-tools 35.0.0
  installed officially from dl.google.com in `~/workspace/tools`);
  `XAI_TARGET_SDK=34` is the explicit fallback. Every screen pads by
  system-bar + cutout + gesture + keyboard insets (edge-to-edge),
  and predictive back is registered via `OnBackInvokedCallback`
  (target 35 no longer calls `onBackPressed`).
- Logout ends the server session (`/api/users/logout`), stops phone
  control, unpairs, stops the wake word and clears the conversation,
  draft and offline cache. Local logout always works offline.
- Back walks back through screens; the composer draft, current screen
  and deep-thinking toggle survive rotation/process death.
- Offline: conversation list + messages are cached on the phone and
  shown with no connection; text messages written offline are queued
  and sent automatically when the network returns.
- Links in chat are tappable; download links (apk/zip/pdf/media/…)
  download via DownloadManager into Downloads, others open a browser.
- Camera menu item opens the real system camera (full photo via a
  private file provider, no CAMERA permission) and attaches the shot.
- Release signing is environment-only, never in the repo:
  `XAI_KEYSTORE_PATH`, `XAI_KEYSTORE_PASSWORD`, `XAI_KEY_ALIAS`,
  `XAI_KEY_PASSWORD`. A partial set fails the build (never a silent
  debug APK); passwords reach apksigner via `env:` so they never
  appear in the process list. Without any of them `build-apk.sh`
  signs with the local debug key and prints a warning.
  `OUT_APK=/path/app.apk` picks output.

## 7.2 notes

- Android 15 / Realme C67: dark splash + window theme (no white flash),
  edge-to-edge with system-bar, cutout, mandatory-gesture and IME
  insets, responsive side padding/orb, 48dp targets, reduced motion on
  low-RAM/battery-saver/animation-off devices.
- Weak network: gzip, bounded IO thread pool, honest connection
  subtitle (offline / weak-metered / connected), upload progress,
  large JPEG photos downscaled to 2560px before upload, voice prewarm
  only on unmetered connections, adaptive phone-control polling.
- Login: autofill hints, show/hide password, IME done actions, busy
  guards, one quiet session check (401/403 -> login; offline stays in
  chat with cached conversations).
- Chat/conversations: search + refresh, current-conversation marker,
  newest-80 rendering with older-on-tap, message long-press
  (copy/listen/resend), retry button, cancel-waiting, pending-queue
  tap-to-retry, debounced draft, attachment draft survives process
  death.
- Agent/approvals/owner: in-flight guards against double decisions,
  approval expiry + pretty args + copy preview, gentle auto-refresh
  while the agent screen is open, stale-result guards, lighter pages.
- Control: persisted executed-command ids (no replay after restart),
  exact-match tapping, focused-field typing, bounded accessibility
  tree walks, cached installed-app list.

## Quality pass after 7.2 (unreleased, version still 7.2/26)

- Lifecycle: predictive back on Android 15; picker/camera/permission
  screens no longer stop live voice or resume the wake microphone
  behind the camera; recording auto-stop/timers are generation-guarded
  (an old timer cannot stop a new recording); recognizer callbacks
  are generation-guarded and start failures are reported, not crashes;
  `onDestroy` cancels handlers/recognizer/recorders, `onTrimMemory`
  drops speech caches.
- Account safety: every async action snapshots its session and
  re-checks it before acting/painting/caching, so logout or account
  switch mid-flight (chat, attachment, voice note, agent approval,
  owner action, key save, pairing, voice profile) cannot leak into
  or act under the next account; switching account clears the
  previous account's offline cache/queue/draft/attachment.
- Voice: speech cache is concurrent, synthesis inputs are snapshotted
  before IO, playback uses `prepareAsync`, and audio-focus loss
  (call/other media) stops speech instead of talking over it.
- Attachments: thumbnails decode off the UI thread with EXIF
  rotation; downscale caps decoded size and applies EXIF; persisted
  URI grants are released and camera temp files deleted, so grants
  and cache cannot accumulate forever.
- Performance: HTTP keep-alive is preserved on success (disconnect
  only on failure), redirects are refused instead of followed with
  auth, offline-queue count is cached, agent signature is computed
  off the UI thread, credentials/wake flag use `commit()`.
- Services: wake-word foreground-start failures stop cleanly
  (Android 15 FGS restrictions) with an `onTimeout` handler;
  phone-control never runs two poll workers and bounds tree walks
  by depth as well as count.
- Verified by compiling (aapt2 + javac, no APK) against SDK 35 and
  SDK 34. On-device Realme C67 / Android 15 testing is still the
  acceptance step before the final APK.

## Chat UI pass (after 7.2, unreleased)

- X AI chat surface: conversation drawer/list with search, recent
  conversations, rename/delete (server `PATCH`/`DELETE
  /api/conversations/{id}`, owner-checked; cache updated too),
  user bubbles + open X AI replies with Markdown/code rendering
  (`Markdown.java`: headings, bold/italic, inline + fenced code with
  copy-code, lists, quotes, tables, links), copy/listen/regenerate
  and edit-and-resend actions (edit posts a new turn; history is
  never silently rewritten), fixed composer with send/stop morph,
  tools chips (deep thinking, web search with sources, upload +
  analysis, camera, live voice, agent, theme), scroll-to-bottom
  button, smooth scrolling that only auto-follows near the bottom.
- Streaming: plain conversation streams token-by-token from
  `POST /api/chat/stream` (SSE, throttled paints, real stop via
  socket disconnect so the server stops generating and keeps the
  partial). Tool/phone/build/agent/attachment requests stay on
  `/api/chat` so tool routing and approvals are never bypassed.
  Honest status: thinking/writing phases with elapsed seconds, and
  the real provider/model under each reply and in the header.
- Dark / Light / System themes in the X AI palette, persisted,
  switchable from header, drawer, plus-menu and Settings.
- Realme C67 performance guards: newest 40 messages first, action
  rows only on the newest few messages (long-press elsewhere),
  Markdown render cap, 80ms streaming paint throttle, bounded SSE
  parsing. Verified by aapt2+javac+d8 against SDK 35 and 34;
  on-device Realme testing remains the acceptance step (no device
  or emulator was available in this environment).
