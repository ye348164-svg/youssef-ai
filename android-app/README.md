# X AI Android app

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
