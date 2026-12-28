# X Ai creation agent

From chat, one request now runs a real creation pipeline instead of a
one-file stub:

1. **Plan** — `project_build` decides the file list first; the approval
   preview shows the plan, the files and the stages before anything runs.
2. **Write** — a complete multi-file project:
   - `python-app`: package (`models`/`storage`/`service`/`cli`), entry
     point, `pyproject.toml`, config and its own unittest suite;
   - `web-app`: RTL Arabic HTML + CSS + storage layer + app JS, PWA
     manifest and icon, no external dependencies;
   - `game`: playable canvas game (levels, lives, score, best score,
     pause/restart, keyboard + touch/mouse, sound) split into
     HTML/CSS/JS with manifest and icon;
   - `android-game`: the native Android template project (APK building
     still needs an Android SDK/Gradle host — the server does not fake it).
3. **Test** — Python projects run their own tests in a subprocess with a
   scrubbed environment; JS is syntax-checked with `node --check` when
   node exists (structural check otherwise); HTML references must resolve
   locally and games must expose loop/input/score/start hooks.
4. **Fix** — a failed check triggers up to two repair rounds (restore the
   canonical generated file, create missing package markers) and the
   checks run again. Still failing = honest failure, no ZIP.
5. **Deliver** — `workspace_zip` packages the project into a deterministic
   ZIP with SHA-256; chat answers carry download links for the ZIP, the
   entry file, and (for video) the MP4 + SRT captions.

`project_verify` re-runs the same checks on an existing folder. Every
creation tool is approval-gated and refuses to overwrite.

## Video

- With a Magic Hour key configured (Settings → Keys, adult account
  holder), anime/cinematic/cartoon/explainer/social requests use
  `video_generate` — capped free credits, possible watermark, personal
  use; see `docs/video-services.md`.
- Without a key, the same request becomes a local animated MP4
  (`text_video`): gradient motion scenes in the requested style, rendered
  Arabic text, scene counter, progress bar, generated music bed and an
  `.srt` caption file. Chat says plainly that this is local motion
  graphics, not generated footage.
- Explicitly asking for the provider («بمفتاح المزود») forces the
  generation path and fails honestly when no key is set.

## Honest limits

- The deterministic planner builds from the request spec into proven
  project shapes; it is not a free-form model writing arbitrary code.
  With a configured model, the LLM planner can compose the same tools
  (build → verify → zip) in longer plans.
- Generated apps are complete and runnable, but they are starter-grade
  products (task manager / star-collector shapes), not a clone of any
  existing product's identity or assets.
- Local video is motion graphics with text; photorealistic/anime
  generation needs the provider key and its free-tier caps.
- Android APKs are not built on the free server (no SDK); the delivered
  ZIP is the full Android project.
