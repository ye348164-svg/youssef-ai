# X AI Android app — 7.2 (versionCode 26)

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

- Android 15: builds with targetSdk 35 when that SDK is installed
  (`XAI_TARGET_SDK` overrides), otherwise targetSdk 34; every screen
  pads by system-bar + keyboard insets (edge-to-edge safe either way).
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
  `XAI_KEY_PASSWORD`. Without them `build-apk.sh` signs with the local
  debug key and prints a warning. `OUT_APK=/path/app.apk` picks output.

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
