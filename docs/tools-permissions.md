# Tools, permission tiers, the sandbox and the audit log

This is the layer that lets an agent act on a machine without handing it the
machine. It is written for whoever has to answer the question "what did this
thing actually do", so it says what is enforced and, just as plainly, what is not.

## 1. Every tool declares itself

A tool is a `Tool` object (`app/tools/base.py`). Registration is explicit: a tool
that is not registered cannot be called, because the executor resolves every name
through the registry and refuses a name it does not hold.

A declaration carries:

| Field | Meaning |
| --- | --- |
| `name` | lower_snake_case, 2-64 characters |
| `description` | one sentence, one line, at most 240 characters |
| `params` | a description for each argument, exactly matching the function's arguments |
| `schema` | the argument schema; derived from the signature unless given, and checked against it at registration |
| `tier` | `read_only`, `write` or `destructive` |
| `sandbox` | `none`, `workspace` or `process` |
| `timeout` | seconds; a tool may ask for less than the global ceiling, never more |
| `dry_run` | a callable that describes the effect without producing it |

`ToolRegistry.register()` refuses a declaration that leaves any of that vague:
a bad name, a two-line description, params that do not match the signature, a
schema whose properties do not match it, a `*args` signature, a write tool with
no sandbox, a timeout that is not a sane number.

`RISK_SAFE` / `RISK_CONFIRM` still exist because callers and older tests speak in
them. They are derived from the tier now: `destructive` is `confirm`, everything
else is `safe`.

## 2. The tiers and the gate

`app/agent/policy.py` answers one question with the tier and nothing else:

* **read_only** - allow. It cannot change anything.
* **write** - allow, because a write tool only acts inside the sandbox it names.
  A write tool with `sandbox="none"` is denied at registration and denied again
  by the executor.
* **destructive** - require approval, always. No argument, actor or "already
  confirmed" flag turns this into an allow.

Destructive covers delete, overwrite, send, spend and running a shell command.
Today that is `workspace_write` (it overwrites) and `shell_run`.

### The approval shows the real thing

An approval is not a sentence like "the agent wants to write a file". The
executor builds a **preview** from the real arguments and the real filesystem
state, and stores it with the approval:

* `workspace_write` - the resolved absolute path, create or overwrite, the byte
  count, the SHA-256 of the content that would land, the SHA-256 and size of the
  file being replaced, and the folders that would be created.
* `shell_run` - the exact command text, the interpreter, the working directory,
  the timeout and the environment the command will see.

A dry run (`POST /api/tools/{name}/dry-run`) produces the same preview through
the same code and changes nothing: no file, no folder, no approval row.

### The approval is bound, and the binding is checked

An approval is bound to one tool, one exact argument set (`args_hash`), one
task, one step, and the exact preview text (`preview_hash`). It is single use
and expires after `APPROVAL_TTL_HOURS`.

Before the executor spends it, it re-checks every one of those and recomputes the
preview. If the world changed after the human read the preview - the target file
is different, the arguments differ - the call is refused and **the approval stays
unspent**, so the call it was really granted for can still run. This is the
confused-deputy case: a yes to one write is not a yes to another.

## 3. The sandbox

`app/tools/sandbox.py` owns both boundaries.

**Paths.** Every file tool resolves its path there. Absolute paths, `..`, drive
letters, symlinks anywhere in the chain, and paths that resolve outside the root
are refused, not normalised. Writes and reads open through a directory-descriptor
walk with `O_NOFOLLOW` on every component, so a link swapped in between the check
and the open is refused too. On a platform without `supports_dir_fd` the tools
refuse to touch files rather than fall back to a plain `open`.

**The process.** A command gets an environment built from an allowlist (`PATH`,
`LANG`, `TERM`, `TZ`, `TMPDIR`), with `HOME` set to the workspace root. Nothing
the server holds is inherited: a provider key added to the environment tomorrow is
not in a command's environment today. Output is capped at 64 KiB per stream, the
exit code is captured, and the command runs in its own process group with a
timeout; on timeout the group is killed.

**What the sandbox is not.** The shell tool is not a filesystem jail. A command
runs as the same user with the same access as the server, and `cd /` or
`cat /etc/passwd` is not blocked. The control on a command is the approval of its
literal text, not containment. A real jail needs a container or a separate user,
and this build does not have one.

## 4. The audit log

Two records are written for every call, and neither is optional.

* `audit_log` - the existing hash-chained application log, which the rest of the
  app and its tests read (`action='tool.execute'`).
* `tool_calls` (`app/tools/audit_log.py`) - one row per call with: the tool, its
  tier, the arguments hash next to a redacted readable copy of the arguments, the
  decision (`ran`, `refused`, `awaiting_approval`, `dry_run`, `failed`), who
  decided (`user` for an approval, `policy` for a read-only call), the approval
  id, the task and step, the duration in milliseconds, the exit status
  (`ok`, `failed`, `timeout`, `refused`, `unconfirmed`, `not_run`), and a hash
  and byte count of the result.

It survives a restart because it is a table in the same SQLite database, and it is
chained like the main log, so a deleted or edited row breaks `verify_chain()`
instead of disappearing quietly.

Asking what happened on a day:

```
GET /api/tools/audit?day=2026-12-27
GET /api/tools/audit?day=2026-12-27&tool=shell_run&decision=ran
```

or from Python: `app.tools.audit_log.entries(day=..., tool=..., decision=...)`,
`summary(day)`, `verify_chain()`.

## 5. What still does not work

Written down here so nobody has to discover it in production.

1. **The shell is not jailed.** See above. It is approval-gated, not contained.
   A user who approves `rm -rf ~` gets `rm -rf ~`.
2. **The log lives in the same file as the data it describes.** A person with
   write access to the database can rewrite the chain from the point they edit.
   The main audit log has an out-of-database anchor; `tool_calls` does not yet.
3. **A dry run reads the filesystem.** It reports the truth at the moment it runs;
   a preview is not a lock. That is why the preview is recomputed at execution and
   a change refuses the call.
4. **The `write` tier has no tool of its own yet.** Every shipped tool is either
   read-only or destructive, so the write tier is exercised by tests, not by a
   real tool.
5. **Per-tool timeouts are capped by the global ceiling.** `TOOL_TIMEOUT_SECONDS`
   wins even when a tool asks for longer, so a long command needs the operator to
   raise the ceiling, not the tool to declare it.
6. **The interface does not show the preview yet.** It is in the approval object
   the API returns (`approval.preview`) and in the dry-run endpoint, but the page
   does not render it.
7. **`unconfirmed` is a real state.** If a destructive tool is killed after its
   budget, the log says the effect may or may not have happened. Nothing retries
   it; a person has to look.
