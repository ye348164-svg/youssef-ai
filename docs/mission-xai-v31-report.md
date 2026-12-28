# X AI 3.1 — blue simple UI + owner-measured voice

- Owner supplied a 9.01s voice sample on 2026-12-28 and authorised using
  it as the owner-only X AI voice. It was analysed locally only:
  median pitch about 148.1 Hz, speaking rate about 5.2 syllables/sec,
  RMS about -16.5 dBFS, voiced ratio about 0.705.
- The audio sample is **not** in this repository and was not published.
  Only the measurements are baked in as the default tone: Egyptian
  Shakir, pitch +28 Hz, rate +24%, energy 70.
- This is a tone approximation, **not voice cloning**. Users can still
  choose their own voice/settings; only the owner can record, replace,
  disable or delete an uploaded global owner voice.
- UI: ChatGPT-inspired simplicity with original X AI identity and a
  blue primary accent in Android and web (no copied assets/logos).
- Speed: server TTS results are cached in memory (64 entries) so
  repeated greetings/previews/replies return immediately.
- Real Egyptian synthesis verified locally with the owner tone:
  ar-EG-ShakirNeural, +24%, +28Hz, energy 70, MP3 24,912 bytes,
  about 4.15s for the test sentence. First network attempt timed out;
  retry succeeded. Device/live confirmation remains the user's test.
