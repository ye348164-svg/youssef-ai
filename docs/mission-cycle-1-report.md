# Mission cycle 1 report — YOUSSEF AI agent, end to end

Date: 2026-12-27. Branch: `feature/mission-cycle-1` (local only, not pushed).
Base: `origin/feature/agent-on-phone` (`97ee062`), the most complete branch.
This is **not** a final or complete version. It is one verified cycle toward
the mission: a working agent, with the same specifications as the mission
prompt, and an honest list of what is still missing.

## What was inspected first

- The default branch `docs/section-14-reconstructed` (`f1b0bda`) is an
  ancestor of every other branch. Working from it would have discarded the
  newest work, so this cycle is based on the most advanced branch instead.
  The default branch was not changed.
- Branch state versus the default branch (commits ahead, none behind):
  `feature/agent-on-phone` +63, `feature/cloud-providers` +55,
  `feature/constrained-decoding` +48, `feature/integration` +42,
  `feature/ui-complete` +41, `feature/lesson-relevance` +28,
  `feature/memory-relevance` +25, `feature/lessons` +23,
  `feature/tools-permissions` +20, `feature/acceptance` +19,
  `feature/providers-real` +18, `feature/on-device-model` +17,
  `feature/model-routing` +14, `feature/streaming-and-scheduling` +10,
  `feature/mvp-complete` +6, `android/shell-apk` +3.
- `feature/agent-on-phone` already contains most branches. Unique work not
  in it, **not merged in this cycle** and needing its own verification:
  `feature/constrained-decoding` (9 commits: grammar-constrained planning),
  `feature/integration`/`feature/ui-complete` (the four missing screens,
  Arabic lessons), `feature/on-device-model` (3: llama.cpp bridge, offline
  Arabic chat APK), `feature/acceptance` (1: real-model acceptance harness),
  `android/shell-apk` (3: a Kotlin WebView shell — superseded in intent by
  the phone app, which embeds the real backend and model; a WebView shell
  is not presented as the final Android app).

## Test numbers (Python 3.12.3, isolated venv, requirements + requirements-dev)

| Tree | Passed | Failed | Skipped |
| --- | ---: | ---: | ---: |
| Default branch `docs/section-14-reconstructed` | 223 | 1 | 1 |
| Base `feature/agent-on-phone` before this cycle | 447 | 10 | 5 |
| This cycle, after changes | **483** | **4** | 5 |

- The 1 failure on the default branch and 1 of the 10 on the base were the
  same bug: model HTTP clients inherited an ambient `HTTP(S)_PROXY`, which
  broke loopback model calls (and could route a key header through a proxy).
  Fixed with `trust_env=False` in `app/llm.py` and `app/providers.py`.
- 2 base failures were a real security regression: `/api/health` was exempt
  from the loopback guard, so a remote client could read the configured
  provider and which cloud providers hold keys. The exemption is removed;
  the phone's own health check still works because the IPv4-mapped peer
  address (`::ffff:127.0.0.1`) is unwrapped before the loopback decision.
- 2 base failures (cloud key masking, approval binding) passed on re-run
  and pass in the full suite now; they were order/environment flakes, not
  hidden — no test was deleted or weakened.
- The 4 remaining failures are all `tests/test_lan_over_socket.py`. They
  need a real non-loopback TCP connection, which this execution
  environment intercepts (`Other TCP connections is turned off`). They are
  environment-blocked here, not passing, and must be re-run where LAN
  sockets are allowed. They were failing the same way before this cycle.
- 30 new tests were added (`tests/test_agent_research_memory.py`,
  `tests/test_multi_agent.py`). Byte-compilation of `app` and `tests`
  passes. A CI-style secret-pattern scan matches only a pre-existing fake
  key fixture in `tests/test_cloud_providers.py` (from the base branch);
  no real secret is in this cycle's changes.

## Implemented and tested in this cycle

1. **Browser reading tool `web_fetch`** (`app/tools/web.py`): fetches one
   public http/https page the user linked and returns readable text
   (title + extracted text, script/style removed, size-capped).
   Destructive-tier, so the exact URL needs human approval. SSRF defences:
   http/https only, no embedded credentials, standard ports only, every
   resolved address must be public (loopback/private/link-local/metadata
   refused), redirects re-validated per hop (max 3), connection made to
   the validated address with the original host for Host/SNI, non-text
   content refused, no cookies, no ambient proxy.
2. **Memory tools** (`app/tools/memory_tools.py`): `memory_search`
   (read-only, ranked FTS5/substring) and `memory_save` (approval-gated on
   the exact text, near-duplicates reported not stored twice). The agent
   can now deliberately remember and recall, not only chat.
3. **Planner routing** (rule planner and LLM planner prompt): a linked URL
   plans a `web_fetch` (and fetch-then-write chains the page text into the
   file via `{{prev}}`); «افتكر: …» / "remember this" plans `memory_save`;
   «دور في الذاكرة: …» / "search memory" plans `memory_search`. The LLM
   planner treats `url`/`query` as semantically required and is told never
   to invent a URL.
4. **Result verification** for the three new tools: a fetch must return a
   successful status, the page URL and text; a memory search must be
   internally consistent; a memory save must be stored or a known
   duplicate.
5. **Multi-agent coordination** (`app/agent/multi.py`,
   `POST /api/agent/multi-run`): sub-goals separated by newlines/semicolons
   become child tasks (`tasks.parent_id`, parent `kind='multi'`), each run
   by its own agent (own planner, executor, lease owner) through the same
   approval gate, in order. A child awaiting approval parks the parent and
   later sub-goals wait; a finished child wakes the parent through the
   queue; the parent aggregates every child's result. Splitting is
   explicit — a single goal is refused by multi-run with the reason.
6. **Security fixes** above: health endpoint back behind the loopback
   guard; model/provider HTTP clients ignore ambient proxies.

End-to-end paths proven by tests: goal → plan → approval gate → approved
fetch → verified result in the task; goal → approved memory save → later
memory search finds it; multi goal → child approval parks parent → approve
→ remaining child runs → aggregated result; refusal paths (private
address, redirect to metadata address, credentials, odd port, non-text,
unapproved memory save stores nothing, remote health read refused).

## Status against the mission specifications

Legend: Implemented+Tested here or in the base branch / Partial / Planned.

| Area | Status | Notes |
| --- | --- | --- |
| Chat | Implemented+Tested (base) | Streaming, conversations in SQLite, relevance-gated memory context. |
| Memory | Implemented+Tested | FTS5 ranked search, lessons, now agent memory tools. Semantic/vector memory: Planned. |
| Agent | Implemented+Tested | Planner (rules + LLM with strict plan validation), orchestrator, queue/worker, leases, approvals, verification, cancel/retry/recovery, audit chain. |
| Multi-Agent | Implemented+Tested (this cycle) | Sequential child agents with parent aggregation. Parallel children and model-based decomposition: Planned. |
| Tools | Implemented+Tested | calculator, workspace list/read/write, shell (approval), web_fetch, memory search/save. |
| Software/app/game development | Partial | Shell + workspace writing can build code under approval; no dedicated project scaffolding, test-runner tool, or game tooling yet. |
| Content and video production | Planned | No image/video generation or editing tools. Needs a provider decision and cost approval. |
| Voice | Partial (base, phone) | Voice layer on the phone chat; no server-side STT/TTS pipeline tested here. |
| Media understanding | Planned | No image/audio/video input understanding in the agent path. |
| Project management | Partial | Tasks/queue/approvals/lessons exist; no projects, milestones, or scheduling UI beyond the task queue. |
| Browser | Partial (this cycle) | Approved single-page fetch with SSRF defences. Interactive browsing (click/forms/login), search engine tool: Planned. On the phone, TLS is shimmed, so https fetch there is unverified. |
| Workspaces/devices | Partial (base) | Sandboxed workspace, LAN pairing, phone profile. Multi-device sync (section 14 design): Planned, not implemented. |
| Security | Implemented+Tested | Approval binding, single-use approvals, audit hash chain + anchors, encrypted audit details, loopback/LAN guards, secret redaction, no secrets in repo. Rate limiting and per-device revocation: Planned. |
| Multi-model | Implemented+Tested (base) | Ollama local, on-device model transport, OpenAI/Claude/Gemini behind one interface, keys on device only, routing/fallback. Real cloud calls unverified here (no keys, by design). |
| Interfaces RTL/LTR | Partial | Arabic RTL UI (five screens in base; four more screens exist unmerged on `feature/ui-complete`). English LTR toggle: Planned. |
| Android app | Partial, unverified this cycle | `phone/` is a native Java app embedding CPython, the real backend and an on-device model (not a WebView shell presented as final), with a Gradle-free build script. **No Java/Android SDK/NDK in this environment, so no APK was built or verified in this cycle.** Building needs JDK 17, Android build-tools/platform, NDK, cross-built CPython and llama.cpp (see `phone/README.md`). |

## Blockers and next step

- APK build/verification: blocked on the Android toolchain above.
- LAN socket tests: blocked on this environment's TCP restrictions.
- Push to GitHub: not done. It needs the GitHub App installed on
  `ye348164-svg/youssef-ai` and approval at push time.
- Most important next step: verify and merge the unmerged branches in
  dependency order (constrained decoding, then the UI screens), re-running
  the full suite after each, then build the phone APK where the toolchain
  exists and test it on a real device. After that: media understanding and
  content/video tools, which need the owner's provider/cost decision.
