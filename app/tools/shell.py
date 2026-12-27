"""One shell tool, and the four things that make it survivable.

It is destructive by definition: a command can do anything the process can do.
So it never runs without a human approving the exact command text, it always has
a timeout, it always reports the exit code, its output is capped, and its
environment is built from an allowlist so no secret the server holds is inherited.

What this is not: a filesystem jail. A command runs as the same user with the
same access as the server, and `cd /` or `cat /etc/passwd` is not blocked by this
module. The control is the approval of the literal command, not containment. That
limit is deliberate and written down in docs/tools-permissions.md.
"""

import os
import signal
import subprocess
import time

from .base import Tool, ToolError, SANDBOX_PROCESS, TIER_DESTRUCTIVE
from .sandbox import DEFAULT_MAX_OUTPUT_BYTES, cap_bytes, scrub_environment, workspace_root

MAX_COMMAND_LENGTH = 2000
MAX_TIMEOUT_SECONDS = 10
DEFAULT_TIMEOUT_SECONDS = 10
SHELL = "/bin/sh"


def _clamp_timeout(timeout_seconds: int) -> int:
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int):
        raise ToolError("timeout_seconds must be an integer")
    if timeout_seconds < 1:
        raise ToolError("timeout_seconds must be at least 1")
    return min(timeout_seconds, MAX_TIMEOUT_SECONDS)


def _checked_command(command: str) -> str:
    if not isinstance(command, str):
        raise ToolError("command must be text")
    text = command.strip()
    if not text:
        raise ToolError("command is empty")
    if len(text) > MAX_COMMAND_LENGTH:
        raise ToolError(f"command is longer than {MAX_COMMAND_LENGTH} characters")
    if "\x00" in text:
        raise ToolError("command contains a null byte")
    return text


def preview_shell(command: str, timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS) -> dict:
    """The exact command, where it runs and with what environment. Runs nothing."""
    text = _checked_command(command)
    timeout = _clamp_timeout(timeout_seconds)
    env = scrub_environment()
    return {
        "action": "run a shell command",
        "command": text,
        "interpreter": f"{SHELL} -c",
        "cwd": str(workspace_root()),
        "timeout_seconds": timeout,
        "environment": {key: env[key] for key in sorted(env)},
        "note": "the command runs as the same user as the server; it is not jailed to the workspace",
    }


def run_shell(command: str, timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS) -> dict:
    """Run one command inside the workspace and report exactly what it did."""
    text = _checked_command(command)
    timeout = _clamp_timeout(timeout_seconds)
    if not os.path.exists(SHELL):
        raise ToolError("this machine has no /bin/sh, so the shell tool cannot run")
    cwd = workspace_root()
    env = scrub_environment()
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            [SHELL, "-c", text],
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,  # its own process group, so the whole tree can be stopped
        )
    except OSError as exc:
        raise ToolError(f"the command could not be started: {exc.strerror or exc}") from None

    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        # A command that ignores its budget is killed with everything it started.
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except OSError:
            process.kill()
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        raise ToolError(
            f"the command did not finish within {timeout}s and its process group was killed"
        ) from None
    duration_ms = int((time.monotonic() - started) * 1000)
    out_text, out_cut, out_bytes = cap_bytes(stdout or b"", DEFAULT_MAX_OUTPUT_BYTES)
    err_text, err_cut, err_bytes = cap_bytes(stderr or b"", DEFAULT_MAX_OUTPUT_BYTES)
    return {
        "command": text,
        "cwd": str(cwd),
        "exit_code": process.returncode,
        "stdout": out_text,
        "stderr": err_text,
        "stdout_bytes": out_bytes,
        "stderr_bytes": err_bytes,
        "truncated": out_cut or err_cut,
        "duration_ms": duration_ms,
    }


SHELL_TOOL = Tool(
    name="shell_run",
    description="نفّذ أمر شل جوّه مساحة العمل وبيرجّع كود الخروج والمخرجات.",
    params={
        "command": "الأمر المطلوب تنفيذه",
        "timeout_seconds": "أقصى مدة بالثواني (١ إلى ١٠، افتراضي ١٠)",
    },
    func=run_shell,
    tier=TIER_DESTRUCTIVE,
    sandbox=SANDBOX_PROCESS,
    timeout=MAX_TIMEOUT_SECONDS + 2,
    dry_run=preview_shell,
)
