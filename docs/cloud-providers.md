# Cloud providers: GPT, Claude and Gemini

Three providers sit behind the same interface the project already had, and the
on-device model stays one of the choices. Nothing here changes how a request is
routed; it changes who can answer it.

## What each provider needs

| provider | address | key header | wire |
|---|---|---|---|
| `openai` | `https://api.openai.com/v1` | `Authorization: Bearer` | `/chat/completions`, `choices[].message.content` |
| `anthropic` | `https://api.anthropic.com/v1` | `x-api-key` + `anthropic-version` | `/messages`, system prompt outside the list, `content[].text` |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta` | `x-goog-api-key` | `models/{model}:generateContent`, `candidates[].content.parts[].text` |

A key never travels in a URL: a URL is a log line, a proxy entry and an error
message waiting to happen.

## Where a key lives

* **Phone:** encrypted with an AES-GCM key that never leaves the Android
  keystore, in the app's private preferences (`SecureKeys.java`). The WebView
  hands the values to the Python process at start-up over a bridge, and the
  Python side keeps them in memory only: `PROVIDER_KEYS_PATH` is empty there.
* **Computer:** `data/provider_keys.json`, mode `0600`, written only by the
  account running the app. `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` /
  `GEMINI_API_KEY` / `CLOUD_API_KEY` in the environment still work and are read
  when no key was saved through the interface.
* **Never:** the repository, the APK, a log line, an error message or a status
  payload. `keys.describe` returns whether a key exists, where it came from and
  its last four characters, and that is all the interface ever sees.

## Who answers

`provider_settings` holds one choice:

* `auto` - every cloud provider that has a key, then the on-device model;
* `local` - the on-device model first, a cloud provider only if it cannot answer;
* a provider's name - that provider first, then the on-device model.

A provider with no key is never called, never probed and never used as a
fallback. When a cloud provider was tried and failed and the local model
answered, the reply carries a sentence saying both things.

## The one thing that had to change on the phone

The phone build used to ship a fake `ssl` module that raised on every TLS call,
so no https request could leave the app at all. Real https needs two pieces that
did not exist for `aarch64-linux-android`: OpenSSL and CPython's `_ssl`. Both are
built by `phone/tools/build_openssl_ssl.sh` (OpenSSL static, linked into a single
`_ssl.so`), and `phone/build_phone.sh` now ships the real `ssl.py`, the `_ssl`
module and a CA bundle, with `SSL_CERT_FILE` pointing at it in `bootstrap.py`.

Until that script has been run and the resulting `_ssl.so` is in
`lib/arm64-v8a`, a cloud provider on the phone fails at the TLS handshake, and
the failure reads like a network problem.

## What was proven, and how

* 23 tests in `tests/test_cloud_providers.py`: each provider's request shape, the
  three streaming formats, a wrong key, a finished balance, a busy provider, an
  unknown model, a missing network, the fallback to the local model and the
  notice that says so, and the key hygiene (masked in status, refused when it has
  a space in it, file mode 0600, one bad key does not discard the others).
* The three providers were probed against their real servers with deliberately
  fake keys: OpenAI 401 `invalid_api_key`, Anthropic 401 `authentication_error`,
  Gemini 400 `API key not valid`. Each became one Arabic sentence, and the key
  appeared in none of them. That also proves DNS and TLS work from here.
* Not proven: a real answer from a real key (there is none), and the `_ssl`
  module on arm64 (no device, no emulator, and the OpenSSL build did not finish
  in the time available).
