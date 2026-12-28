# Virtual runtime: real computer, probed Android, unified agent, eFootball

Free, stdlib-only backend. No paid service, no new Python dependency.
`GET /api/devices/capabilities` is the honest probe: it reports what
this host actually has and names every blocker.

## Virtual computer (viewable + interactive)

- `POST /api/devices/virtual/computer/runtime/start` — per-user
  session (max 4 concurrent server-wide, 30-min idle TTL).
- `GET .../runtime/{id}/frame.png` — a **real RGB framebuffer**
  rendered from live session state (terminal scrollback, fetched
  browser page, workspace files, mouse, clock), PNG-encoded on the
  server. ASCII glyphs in-frame; full Unicode via the JSON channels.
- `POST .../runtime/{id}/input` — mouse move/click (taskbar switches
  Terminal/Browser/Files), text, keys. Typing goes to the terminal
  PTY or the browser address bar (Enter navigates).
- **Terminal**: a real PTY (`/bin/sh -i`) in the user's isolated
  workspace, scrubbed environment, rlimits. Double-gated:
  `VIRTUAL_TERMINAL_ENABLED=1` **and** owner-or-local. A regular
  public account gets the framebuffer/browser, never a shell.
  `POST .../terminal/input`, `GET .../terminal/output`.
- **Browser**: `POST .../browser/navigate` really fetches through
  the SSRF-safe web tool when `WEB_ACCESS_ENABLED=1`; title/text/
  status become the browser view. No Chromium layout rendering
  unless a browser binary exists (probe reports it).
- **X11 frame**: with `VIRTUAL_X11_ENABLED=1` and Xvfb+ffmpeg
  present (the Docker image installs `xvfb`), a real X server runs
  per session; `frame.png?source=x11` is its actual captured screen
  (ffmpeg x11grab), and the terminal exports `DISPLAY` so GUI apps
  the owner launches appear there. No XTEST mouse/key injection —
  input goes through the terminal/framebuffer, and the probe says so.

## Virtual phone: Android only if the host can really run it

`GET /api/devices/virtual/phone/android/probe` checks KVM, adb,
emulator, Java, SDK/system images, AVDs, RAM and disk. On free
hosting (no `/dev/kvm`, no SDK, far under the ~3GB RAM + ~6GB disk
an emulator needs) `possible` is `false` with each missing piece
named — that is the answer, not a fake phone. If a host does have
everything and `VIRTUAL_ANDROID_ENABLED=1` (owner-or-local),
`android/start|stop`, `android/screenshot.png` (adb screencap) and
`android/input` (adb tap/swipe/key/open_app) drive the real
emulator. Partial value without it: the persisted virtual-phone
state model, screen understanding on supplied screenshots, and the
paired physical phone.

eFootball note: it is an ARM/Play-services game; an x86 emulator is
not a guarantee it runs, and automating online play risks a ban.

## Unified agent

`POST /api/agent/unified` with a structured `action`/`target`/`args`
or a simple Arabic/English `intent` ("افتح موقع …", "روح eFootball
Division", "وريني الشاشة"). Deterministic routing across physical
phone (companion queue), virtual phone (state model), virtual
computer (framebuffer/terminal/browser) and eFootball. Every run is
persisted (`GET /api/agent/unified/runs`) with plan, per-step status
and proof (command id, HTTP status, framebuffer sha256) — or
`blocked` with the exact reason. Nothing is reported done without
evidence.

## eFootball screen understanding + Division, safely

- `POST /api/efootball/analyze` — labels/elements (with optional
  bbox/confidence) → screen state (home/division/lobby/in-match/
  shop/unknown), Division target + normalised centre, recommended
  action. In-match and purchase screens are **hard stops**.
- `POST /api/efootball/analyze-screenshot` — PNG decoded with the
  stdlib: size, mean colour, green-pitch heuristic (labelled a
  heuristic), OCR only if `tesseract` is installed.
- The Division workflow now runs this analysis on every observation:
  an in-match/purchase observation blocks the workflow with no tap
  queued. Otherwise the existing gates stand: stored control +
  screen-vision permission, label actually observed, tap separately
  confirmed, stop before match.
- **No independent play, no anti-detection, no bypass, and no
  "no ban" promise** — nobody can promise that. Automated online
  match play is not implemented because it risks the account.
  "Self-play study" is offline coaching from supplied
  screenshots/labels plus a manual training plan; the human plays.
