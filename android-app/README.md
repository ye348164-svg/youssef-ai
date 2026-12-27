# YOUSSEF AI Android app

Native Java app (no WebView, no external libraries), Arabic RTL, YE icon.

- First launch: name + age -> guest account on the server -> straight into chat.
- Chat is the whole home screen. Phone-control pairing/permission lives in
  Settings and is only prompted when a chat request needs phone control.
- Server: https://youssef-ai-production.up.railway.app (`/api/users/guest`, `/api/chat`).
- Session token is encrypted with AndroidKeyStore; name/age/conversation id
  are kept locally so reopening goes straight to chat.

Build a debug APK without Gradle:

```bash
bash android-app/build-apk.sh   # needs ~/workspace/tools JDK17 + Android SDK 34
```
