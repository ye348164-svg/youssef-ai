# Multi-device: virtual computer, virtual phone, physical phone

Free, server-side state only. Nothing here needs a paid service, and the
default provider architecture is unchanged (Cloudflare Workers AI /
local Ollama; external services only on explicit activation).

## What exists

- `GET /api/devices/registry` — the caller's virtual computer, virtual
  phone, and paired physical phones, listed separately.
- **Virtual computer** = the per-user isolated workspace on this server.
  - Files: `GET /api/devices/virtual/computer/files`,
    `.../files/read` (sandbox rules; existing upload/download apply).
  - Sessions: `POST/GET/PATCH/DELETE
    /api/devices/virtual/computer/sessions[/{id}]`, `.../heartbeat`.
    Kinds: `browser` (persisted URL/history), `code`, `workspace`.
    State persists in SQLite, so it survives restart/snapshot restore.
  - Browser navigate (`.../sessions/{id}/navigate`) records intent and
    history only. It does not render or fetch: fetching needs explicit
    `WEB_ACCESS_ENABLED=1` (or `EXTERNAL_PROVIDERS=web`) and then goes
    through the SSRF-safe web tools.
  - Code run (`.../sessions/{id}/code/run`) goes through the existing
    approval-gated `shell_run` tool (409 + approval; owner-only on the
    public server). Nothing executes without approval of the exact
    command.
- **Virtual phone** = a persisted state model (installed apps, current
  app, permission flags, command queue). It is **not** Android UI
  emulation and renders no screen.
  - `GET/PATCH /api/devices/virtual/phone` — explicit
    `control_enabled` / `screen_vision_enabled` permission flags and
    the installed-app list.
  - Commands target it through the normal phone API:
    `POST /api/phone/commands` with the virtual phone id, follow-up via
    `GET /api/phone/commands/{id}`, confirm via
    `POST /api/phone/commands/{id}/confirm` (also under
    `/api/devices/virtual/phone/commands...`).
  - `open_app`/`home`/`back` update virtual state and say so.
    Sensitive `tap_text`/`type_text`/`send_message` need confirmation
    and then end `blocked`: they were not performed inside any real
    app, because there is no UI to perform them in.

## eFootball Division workflow

`POST /api/devices/virtual/phone/efootball/division-workflow`
(optional `target_device_id` = paired physical phone, `target_label`).

- Requires stored `control_enabled` **and** `screen_vision_enabled`
  permission; otherwise 403 with the missing list.
- Steps: open eFootball, capture screen, locate the label, tap (own
  confirmation), verify, stop before any match.
- No tap is queued until
  `POST /api/devices/virtual/phone/workflows/{id}/observation`
  supplies screen labels (companion OCR/vision output) that actually
  contain the target label — and then only on the physical phone, as a
  separately confirmed `tap_text` command.
- No protection bypass, no automation-detection evasion, no match
  play. Independent play is not claimed: navigation beyond the open
  step is unproven until a real screen observation + confirmed tap +
  verifying observation happen on the paired phone.

## Explicit blockers (free-server reality)

- The state sessions above are complemented by a real runtime
  (docs/virtual-runtime.md): software framebuffer + interactive
  terminal PTY (owner-or-local + opt-in) + fetched browser state,
  and an X11 (Xvfb) frame when enabled. Browser *layout* rendering
  still needs a Chromium/Firefox binary, which free tiers lack.
- No Android emulator/UI emulation for the virtual phone on free
  hosting (no KVM / Android SDK, RAM/disk far below emulator
  needs); it is a state model, and
  `GET /api/devices/virtual/phone/android/probe` names exactly what
  is missing. On a host that really has KVM+SDK+AVD, the emulator
  can be started and driven over adb (owner-or-local + opt-in).
- Screen capture for the physical phone must come from the paired
  companion app; the server analyses supplied labels/screenshots
  (app.efootball_vision) but does not claim it captured a physical
  screen itself.
- Persistence is SQLite (+ existing Supabase snapshot when explicitly
  enabled); without snapshot/persistent volume, ephemeral hosting can
  still lose state between deploys.
