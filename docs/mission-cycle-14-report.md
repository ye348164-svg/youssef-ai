# Mission cycle 14 — Groq key inside the app

- Android Settings: optional «مفتاح Groq (اختياري)» password field + save
  button + saved/not-saved status. No Muse link, no Google Play, no chat.
- Server: `GET/POST /api/settings/groq-key`. Public mode requires an
  authenticated registered user; the key is scoped to that account only and
  used immediately (health cache cleared, provider chain reads it per user).
  Local single-owner mode saves the owner's global key.
- At rest: provider keys are AES-GCM encrypted (`enc:v1:`) in
  `PROVIDER_KEYS_PATH` (`/data/provider_keys.json` on Railway), file mode
  0600. Encryption secret from `PROVIDER_KEYS_ENCRYPTION_KEY` or
  `AUTH_SESSION_SECRET` if set, otherwise a generated 0600 master-key file
  beside it on the persistent volume. Legacy plaintext files still load and
  are rewritten encrypted on the next save.
- The key value is never returned by any endpoint and never logged; status
  is only saved/source.
- Tests: `tests/test_groq_key_in_app.py` (anonymous 401, per-user isolation,
  encrypted-at-rest, no value in responses, Android field present).
