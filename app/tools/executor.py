"""The tool executor: the only place a tool is ever run.

Every caller — the orchestrator, an API endpoint, a future shell — goes through
execute(). Policy, the permission tier and the approval gate are enforced here,
inside the execution boundary, so a caller cannot reach a tool by another route.
Anything unexpected fails closed: nothing runs and the failure is audited.

Two records are written for every call, and neither is optional:

* the existing hash-chained audit log, which the rest of the application and its
  tests already read;
* the tool audit log (app.tools.audit_log), which carries the tier, the readable
  arguments next to their hash, who decided, the duration, the exit status and a
  hash of the result.

A destructive call is never described to the human in a vague sentence: the
preview is built from the real arguments and the real filesystem state, it is
stored with the approval, and it is recomputed before the approval is spent. A
call whose preview no longer matches is refused and the approval stays unspent.
"""

import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .. import config
from ..agent import approvals as approvals_store
from .. import lessons, lessons_text
from ..db import connect
from ..services import audit
from ..services.secrets import redact, redact_tree
from . import audit_log
from .base import (
    SANDBOX_NONE,
    TIER_DESTRUCTIVE,
    TIER_WRITE,
    ToolError,
    set_deadline,
)
from .isolation import run_isolated
from .registry import ToolRegistry, build_default_registry
from ..agent.policy import ALLOW, DENY, REQUIRE_APPROVAL, PolicyEngine


# Tools that execute caller-chosen code. On the public server these
# are owner-only: a regular account approving its own shell command
# is not a safety boundary. project_build is not refused whole: it
# still creates files for anyone, but its test-execution stage is
# skipped for non-owners (see app.tools.creation._may_execute_code).
CODE_EXECUTION_TOOLS = frozenset({
    "shell_run", "code_test", "project_verify",
})


@dataclass
class ExecutionRequest:
    tool: str
    args: dict = field(default_factory=dict)
    approval_id: int | None = None
    task_id: int | None = None
    step_id: int | None = None
    actor: str = "api"
    user_id: int | None = None
    # Verified owner flag from the request context when the caller has
    # one; None means "resolve from user_id" (background worker path).
    is_owner: bool | None = None


@dataclass
class ExecutionResult:
    ok: bool
    decision: str
    output: Any = None
    error: str | None = None
    approval: dict | None = None
    call_id: str | None = None
    tier: str | None = None
    preview: dict | None = None
    exit_status: str | None = None
    duration_ms: int | None = None

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "decision": self.decision,
            "output": self.output,
            "error": self.error,
            "approval": self.approval,
            "call_id": self.call_id,
            "tier": self.tier,
            "preview": self.preview,
            "exit_status": self.exit_status,
            "duration_ms": self.duration_ms,
        }


# Only tools the application actually ships can be moved into their own process;
# a tool that exists only in a caller's registry stays on the in-process path.
_DEFAULT_TOOLS = frozenset(build_default_registry().names())
_SLOTS_LOCK = threading.Lock()
_SLOTS: dict[int, threading.BoundedSemaphore] = {}


def _slot() -> threading.BoundedSemaphore:
    """The process-wide limit on how many tools may run at the same moment."""
    size = max(1, int(config.MAX_CONCURRENT_TOOL_RUNS))
    with _SLOTS_LOCK:
        if size not in _SLOTS:
            _SLOTS[size] = threading.BoundedSemaphore(size)
        return _SLOTS[size]


def timeout_for(tool) -> float:
    """The wall-clock budget of one call.

    The configured ceiling is the ceiling: a tool may ask for less, never for
    more, so a tool cannot talk itself into a longer run than the operator set.
    """
    ceiling = max(1, int(config.TOOL_TIMEOUT_SECONDS))
    declared = getattr(tool, "timeout", None)
    if declared:
        # Long tools (video/project) declare their real budget; cap only by
        # the long ceiling so they are not killed at the fast-tool limit.
        long_ceiling = max(ceiling, int(getattr(config, "TOOL_LONG_TIMEOUT_SECONDS", 600)))
        return max(1.0, min(float(declared), float(long_ceiling)))
    return float(ceiling)


def _run_tool(tool, args, slot=None, seconds: float | None = None, user_id=None,
              is_owner: bool = False):
    """Run a tool with a wall-clock budget.

    The tool gets a deadline it can check while it works (the workspace reader
    does). A tool that ignores it is abandoned: the caller is told the call timed
    out and its result is thrown away, never returned late.
    """
    budget = float(seconds or max(1, int(config.TOOL_TIMEOUT_SECONDS)))
    box: dict = {}

    def worker():
        from ..identity import set_current_owner
        from ..users import set_current_user
        from .sandbox import set_workspace_user
        set_current_user(user_id)
        set_workspace_user(user_id)
        set_current_owner(bool(is_owner))
        set_deadline(budget)
        try:
            box["result"] = tool.run(args)
        except Exception as exc:  # noqa: BLE001 - reported to the caller below
            box["error"] = exc
        finally:
            set_deadline(None)
            if slot is not None:
                # The slot is released by the worker itself, so a tool that
                # outlives its deadline keeps occupying capacity until it really
                # ends. Capacity never overstates what is running.
                slot.release()

    thread = threading.Thread(target=worker, name="tool-run", daemon=True)
    thread.start()
    thread.join(budget)
    if thread.is_alive():
        return None, "timeout"
    if "error" in box:
        raise box["error"]
    return box["result"], None


def _claim_execution(approval_id: int, tool: str, fingerprint: str) -> bool:
    """Reserve this approval's single execution before the tool runs.

    The row is written first so a crash between the action and its audit entry
    cannot lead to the action being repeated: a second attempt finds the row and
    is refused.
    """
    try:
        with connect() as c:
            c.execute(
                "INSERT INTO executions(approval_id, tool, args_hash, status) VALUES (?, ?, ?, 'started')",
                (approval_id, tool, fingerprint),
            )
        return True
    except sqlite3.IntegrityError:
        return False


def _finish_execution(approval_id: int, status: str) -> None:
    with connect() as c:
        c.execute(
            "UPDATE executions SET status=?, finished_at=CURRENT_TIMESTAMP WHERE approval_id=?",
            (status, approval_id),
        )


def _cap_output(output: Any) -> Any:
    """Redact and bound what a tool hands back to a caller.

    A tool is not a trusted producer of text: its output can carry a token it
    read from somewhere, so the value is scrubbed before it leaves the executor
    and before its size is measured.
    """
    output = redact_tree(output)
    try:
        size = len(json.dumps(output, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        size = len(str(output).encode("utf-8"))
    if size <= config.MAX_TOOL_OUTPUT_BYTES:
        return output
    text = str(output)
    return {
        "truncated": True,
        "limit_bytes": config.MAX_TOOL_OUTPUT_BYTES,
        "preview": text[:2000],
    }


def _args_summary(args: dict) -> str:
    """A short, redacted description of what a failed call was asked to do.

    The raw arguments are never copied into a lesson: they can carry a path, a
    token or a file's content, and a lesson is text that is later put in front of
    the model.
    """
    try:
        text = json.dumps(args, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        text = str(args)
    return redact(text)[:200]


def _capture_tool_failure(tool_name: str, args: dict, error: str, request: "ExecutionRequest",
                          description: str = "") -> None:
    """Write down a failed tool call as a lesson. Never raises.

    The tool's own description is kept in the lesson on purpose: it is written in
    the language the user speaks, so a later Arabic message can find an English
    tool error by full-text search instead of matching nothing.

    This is capture only. Nothing here can change a decision: the gate has
    already run, and no lesson is ever read by the policy engine.
    """
    hint = f" ({description})" if description else ""
    # The error string is redacted before it is stored: a lesson is text that is
    # later put in front of the model, so it must not carry a token or a key.
    trigger, correct = lessons_text.tool_failure(tool_name, redact(str(error)), hint)
    lessons.safe_capture(
        trigger,
        correct,
        wrong=_args_summary(args),
        source_kind="tool_failure",
        source_ref=f"tool:{tool_name}:task:{request.task_id or '-'}:step:{request.step_id or '-'}",
    )


def _preview_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def call_decision(decision: str, outcome: str) -> str:
    """What happened to this call, in the words a person reading the log needs.

    The policy decision (allow / require_approval / deny) says what the gate
    thought; this says what actually became of the call. Both are recorded: the
    first in the application audit log, the second in the tool audit log.
    """
    if outcome == "approval_requested":
        return audit_log.AWAITING_APPROVAL
    if decision == audit_log.DRY_RUN:
        return audit_log.DRY_RUN
    if outcome == "ok":
        return audit_log.RAN
    if outcome in {"denied", "approval_refused", "preview_changed", "busy"}:
        return audit_log.REFUSED
    return audit_log.FAILED


class ToolExecutor:
    def __init__(self, registry: ToolRegistry, policy: PolicyEngine | None = None):
        self.registry = registry
        self.policy = policy or PolicyEngine(registry)

    # ------------------------------------------------------------------ public

    @staticmethod
    def _scope_user(request: ExecutionRequest) -> None:
        from ..users import set_current_user
        from .sandbox import set_workspace_user

        set_workspace_user(request.user_id)
        set_current_user(request.user_id)

    @staticmethod
    def _code_execution_refusal(request: ExecutionRequest,
                                tool_name: str) -> str | None:
        """Owner-only shell/code execution on the public server."""
        if tool_name not in CODE_EXECUTION_TOOLS:
            return None
        if config.AUTH_MODE != "public":
            return None  # local single-owner machine, as before
        if request.is_owner is True:
            return None
        if request.is_owner is None:
            from ..identity import owner_by_user_id

            # Background path: resolve from the stored account.
            if owner_by_user_id(request.user_id):
                return None
        return ("تنفيذ الشل والكود على السيرفر العام للمالك بس؛ "
                "حسابك يقدر يبني ويعدل ملفات من غير ما يشغل كود على السيرفر.")

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        if request.is_owner is None:
            # Capture the verified-owner flag only when it belongs to
            # this same account, before scoping switches the context.
            from ..identity import current_is_owner
            from ..users import current_user_id

            if current_user_id() is not None \
                    and current_user_id() == request.user_id:
                request.is_owner = current_is_owner()
        self._scope_user(request)
        try:
            return self._execute(request)
        except Exception as exc:  # noqa: BLE001 - fail closed, never crash the caller
            self._record(
                request,
                tool_name=request.tool if isinstance(request.tool, str) else "",
                tier="",
                args=request.args if isinstance(request.args, dict) else {},
                fingerprint=None,
                decision=DENY,
                outcome="error",
                exit_status="error",
                started=time.monotonic(),
                error=f"{type(exc).__name__}: {exc}",
            )
            return ExecutionResult(
                ok=False, decision=DENY, error=redact("internal error while executing the tool")
            )

    def preview(self, request: ExecutionRequest) -> dict:
        """Say exactly what this call would do. Runs nothing, approves nothing.

        A dry run is free of effect: it never writes, never deletes, never spends
        and never creates an approval. It is the same preview the approval gate
        shows, produced by the same code, so what a person reads before approving
        is what a dry run prints.
        """
        self._scope_user(request)
        started = time.monotonic()
        tool_name = request.tool if isinstance(request.tool, str) else ""
        args = request.args if isinstance(request.args, dict) else {}
        fingerprint = approvals_store.args_hash(tool_name, args)
        if not self.registry.has(tool_name):
            error = str(ToolError(f"unknown tool: {tool_name!r}; registered tools are: "
                                  f"{', '.join(self.registry.names()) or 'none'}"))
            self._record(request, tool_name=tool_name, tier="", args=args, fingerprint=fingerprint,
                         decision=DENY, outcome="denied", exit_status="refused",
                         started=started, error=error)
            return {"ok": False, "tool": tool_name, "error": error}
        tool = self.registry.get(tool_name)
        refusal = self._code_execution_refusal(request, tool_name)
        if refusal:
            self._record(request, tool_name=tool_name, tier=tool.tier,
                         args=args, fingerprint=fingerprint, decision=DENY,
                         outcome="denied", exit_status="refused",
                         started=started, error=refusal)
            return {"ok": False, "tool": tool_name, "tier": tool.tier,
                    "error": refusal}
        try:
            tool.validate_args(args)
        except ToolError as exc:
            self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                         fingerprint=fingerprint, decision=DENY, outcome="denied",
                         exit_status="refused", started=started, error=str(exc))
            return {"ok": False, "tool": tool_name, "tier": tool.tier, "error": str(exc)}
        preview = tool.preview(args)
        text = tool.preview_text(args)
        self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                     fingerprint=fingerprint, decision=audit_log.DRY_RUN, outcome="previewed",
                     exit_status="not_run", started=started, result=preview)
        return {
            "ok": bool(preview.get("ok")),
            "tool": tool_name,
            "tier": tool.tier,
            "requires_approval": tool.tier == TIER_DESTRUCTIVE,
            "preview": preview,
            "preview_hash": _preview_hash(text),
            "error": preview.get("error"),
        }

    # ----------------------------------------------------------------- logging
    def _record(
        self,
        request: ExecutionRequest,
        *,
        tool_name: str,
        tier: str,
        args: dict,
        fingerprint: str | None,
        decision: str,
        outcome: str,
        exit_status: str,
        started: float,
        result=None,
        error: str | None = None,
        approval_id: int | None = None,
        reason: str | None = None,
        decided_by: str | None = None,
        call_id: str | None = None,
    ) -> None:
        duration_ms = int((time.monotonic() - started) * 1000)
        audit.record(
            "tool.execute",
            actor=request.actor,
            tool=tool_name,
            task_id=request.task_id,
            step_id=request.step_id,
            approval_id=approval_id if approval_id is not None else request.approval_id,
            args_hash=fingerprint,
            decision=decision,
            outcome=outcome,
            detail=error or reason,
        )
        audit_log.record(
            tool=tool_name,
            tier=tier,
            args=args,
            args_hash=fingerprint or "",
            decision=call_decision(decision, outcome),
            exit_status=exit_status,
            actor=request.actor,
            decided_by=decided_by,
            reason=reason,
            approval_id=approval_id if approval_id is not None else request.approval_id,
            task_id=request.task_id,
            step_id=request.step_id,
            duration_ms=duration_ms,
            result=result,
            error=error,
            call_id=call_id,
        )

    # ----------------------------------------------------------------- internal
    def _execute(self, request: ExecutionRequest) -> ExecutionResult:
        started = time.monotonic()
        call_id = audit_log.new_call_id()
        tool_name = request.tool if isinstance(request.tool, str) else ""
        args = request.args if isinstance(request.args, dict) else None
        fingerprint = approvals_store.args_hash(tool_name, args or {})

        if args is None:
            self._record(request, tool_name=tool_name, tier="", args={}, fingerprint=None,
                         decision=DENY, outcome="denied", exit_status="refused",
                         started=started, error="tool arguments must be an object", call_id=call_id)
            return ExecutionResult(ok=False, decision=DENY, error="tool arguments must be an object",
                                   call_id=call_id)

        decision, reason = self.policy.decide(tool_name, args)
        tool = self.registry.get(tool_name) if self.registry.has(tool_name) else None
        tier = tool.tier if tool is not None else ""

        if decision == DENY:
            self._record(request, tool_name=tool_name, tier=tier, args=args,
                         fingerprint=fingerprint, decision=DENY, outcome="denied",
                         exit_status="refused", started=started, error=reason, call_id=call_id)
            return ExecutionResult(ok=False, decision=DENY, error=reason, tier=tier, call_id=call_id)

        # A policy object is not trusted to know what this executor holds. The
        # shipped policy denies a name it cannot resolve, but a different policy
        # could allow one, so the call is refused here instead of reaching an
        # attribute read on a tool that does not exist.
        if tool is None:
            message = str(ToolError(f"unknown tool: {tool_name!r}; registered tools are: "
                                    f"{', '.join(self.registry.names()) or 'none'}"))
            self._record(request, tool_name=tool_name, tier="", args=args,
                         fingerprint=fingerprint, decision=DENY, outcome="denied",
                         exit_status="refused", started=started, error=message, call_id=call_id)
            return ExecutionResult(ok=False, decision=DENY, error=message, tier="", call_id=call_id,
                                   exit_status="refused")

        # Defence in depth: policy already refuses this, and the executor refuses
        # it again rather than trusting that the policy object was the real one.
        if tool.tier == TIER_WRITE and tool.sandbox == SANDBOX_NONE:
            message = "a write tool with no sandbox is refused"
            self._record(request, tool_name=tool_name, tier=tier, args=args,
                         fingerprint=fingerprint, decision=DENY, outcome="denied",
                         exit_status="refused", started=started, error=message, call_id=call_id)
            return ExecutionResult(ok=False, decision=DENY, error=message, tier=tier, call_id=call_id)

        refusal = self._code_execution_refusal(request, tool_name)
        if refusal:
            self._record(request, tool_name=tool_name, tier=tier, args=args,
                         fingerprint=fingerprint, decision=DENY, outcome="denied",
                         exit_status="refused", started=started, error=refusal,
                         call_id=call_id)
            return ExecutionResult(ok=False, decision=DENY, error=refusal,
                                   tier=tier, call_id=call_id,
                                   exit_status="refused")

        if tool.tier in (TIER_WRITE, TIER_DESTRUCTIVE) \
                and tool_name != "workspace_write" \
                and tool.sandbox != SANDBOX_NONE:
            # One workspace, one quota: a write-shaped tool may not
            # start when the workspace is already full. (workspace_write
            # checks its own projected size, so shrinking a file while
            # over quota stays possible.)
            from .sandbox import ensure_workspace_capacity

            try:
                ensure_workspace_capacity(1)
            except ToolError as exc:
                self._record(request, tool_name=tool_name, tier=tier, args=args,
                             fingerprint=fingerprint, decision=DENY,
                             outcome="denied", exit_status="refused",
                             started=started, error=str(exc), call_id=call_id)
                return ExecutionResult(ok=False, decision=DENY, error=str(exc),
                                       tier=tier, call_id=call_id,
                                       exit_status="refused")

        if decision == REQUIRE_APPROVAL:
            return self._gated(request, tool, args, fingerprint, started, call_id)

        return self._run(request, tool, args, fingerprint, started, call_id, decision)

    def _gated(self, request, tool, args, fingerprint, started, call_id) -> ExecutionResult:
        """The approval gate: request one, or spend one that still matches."""
        tool_name = tool.name
        if request.approval_id is None:
            preview = tool.preview(args)
            preview_text = tool.preview_text(args)
            approval = approvals_store.create(
                request.task_id,
                request.step_id,
                tool_name,
                args,
                reason="this call changes something and needs a human decision",
                preview=preview_text,
                preview_hash=_preview_hash(preview_text),
                tier=tool.tier,
            )
            self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                         fingerprint=fingerprint, decision=REQUIRE_APPROVAL,
                         outcome="approval_requested", exit_status="not_run",
                         started=started, reason="approval required",
                         approval_id=approval["id"], call_id=call_id)
            return ExecutionResult(
                ok=False,
                decision=REQUIRE_APPROVAL,
                error="approval required",
                approval=approval,
                call_id=call_id,
                tier=tool.tier,
                preview=preview,
                exit_status="not_run",
            )

        # An approval is being spent. Everything is checked before it is burned,
        # so a call that does not match leaves the real approval unspent.
        try:
            approval_row = approvals_store.check(
                request.approval_id, tool_name, args,
                task_id=request.task_id, step_id=request.step_id,
            )
        except approvals_store.ApprovalError as exc:
            self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                         fingerprint=fingerprint, decision=DENY, outcome="approval_refused",
                         exit_status="refused", started=started, error=str(exc),
                         call_id=call_id)
            return ExecutionResult(ok=False, decision=DENY, error=redact(str(exc)), tier=tool.tier,
                                   call_id=call_id)

        if (approval_row or {}).get("user_id") != request.user_id:
            # An approval is its owner's yes, for their workspace/effects.
            # Knowing an id + exact args must not let another account
            # spend it under their own user context.
            message = "approval belongs to a different user"
            self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                         fingerprint=fingerprint, decision=DENY,
                         outcome="approval_refused", exit_status="refused",
                         started=started, error=message, call_id=call_id)
            return ExecutionResult(ok=False, decision=DENY, error=message,
                                   tier=tool.tier, call_id=call_id)
        expected_preview = tool.preview_text(args)
        stored_hash = (approval_row or {}).get("preview_hash") or ""
        if stored_hash and stored_hash != _preview_hash(expected_preview):
            message = (
                "the preview this approval was granted for no longer matches this call: "
                "the arguments or the files it points at changed after the approval"
            )
            self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                         fingerprint=fingerprint, decision=DENY, outcome="preview_changed",
                         exit_status="refused", started=started, error=message,
                         approval_id=request.approval_id, call_id=call_id)
            return ExecutionResult(ok=False, decision=DENY, error=message, tier=tool.tier,
                                   call_id=call_id)

        # Take a slot before spending the approval: a busy refusal must not use
        # up the one approval the caller has.
        slot = _slot()
        if not slot.acquire(blocking=False):
            self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                         fingerprint=fingerprint, decision=DENY, outcome="busy",
                         exit_status="refused", started=started,
                         error="too many tool runs are already in flight",
                         approval_id=request.approval_id, call_id=call_id)
            return ExecutionResult(ok=False, decision=DENY,
                                   error="too many tool runs are already in flight; try again",
                                   tier=tool.tier, call_id=call_id)
        try:
            approvals_store.consume(
                request.approval_id, tool_name, args,
                task_id=request.task_id, step_id=request.step_id,
                claim_execution=True,
            )
        except approvals_store.ApprovalError as exc:
            slot.release()  # nothing ran, so the capacity goes back
            self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                         fingerprint=fingerprint, decision=DENY, outcome="approval_refused",
                         exit_status="refused", started=started, error=str(exc),
                         approval_id=request.approval_id, call_id=call_id)
            return ExecutionResult(ok=False, decision=DENY, error=redact(str(exc)), tier=tool.tier,
                                   call_id=call_id)

        return self._run(request, tool, args, fingerprint, started, call_id,
                         REQUIRE_APPROVAL, slot=slot,
                         decided_by=(approval_row or {}).get("decided_by") or "user")

    def _run(self, request, tool, args, fingerprint, started, call_id, decision,
             slot=None, decided_by=None) -> ExecutionResult:
        """Run an authorised tool. Any failure is recorded and nothing is retried."""
        tool_name = tool.name
        if slot is None:
            slot = _slot()
            if not slot.acquire(blocking=False):
                self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                             fingerprint=fingerprint, decision=DENY, outcome="busy",
                             exit_status="refused", started=started,
                             error="too many tool runs are already in flight",
                             call_id=call_id)
                return ExecutionResult(ok=False, decision=DENY,
                                       error="too many tool runs are already in flight; try again",
                                       tier=tool.tier, call_id=call_id)
        budget = timeout_for(tool)
        if (
            config.ISOLATE_STATE_CHANGING_TOOLS
            and tool.tier == TIER_DESTRUCTIVE
            and tool_name in _DEFAULT_TOOLS
        ):
            try:
                isolated = (
                    run_isolated(tool_name, args, budget, user_id=request.user_id)
                    if request.user_id is not None
                    else run_isolated(tool_name, args, budget)
                )
            except Exception as exc:  # noqa: BLE001 - the slot must come back
                slot.release()
                self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                             fingerprint=fingerprint, decision=decision, outcome="unconfirmed",
                             exit_status="unconfirmed", started=started,
                             error=f"the isolated run failed: {type(exc).__name__}",
                             decided_by=decided_by, call_id=call_id)
                if request.approval_id is not None:
                    _finish_execution(request.approval_id, "unconfirmed")
                return ExecutionResult(ok=False, decision=decision, tier=tool.tier, call_id=call_id,
                                       exit_status="unconfirmed",
                                       error="the tool run could not be confirmed; check before retrying")
            if isolated["status"] == "stuck":
                # It is still running, so its capacity stays taken.
                self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                             fingerprint=fingerprint, decision=decision, outcome="unconfirmed",
                             exit_status="unconfirmed", started=started,
                             error="the tool process could not be stopped and may still be running",
                             decided_by=decided_by, call_id=call_id)
                if request.approval_id is not None:
                    _finish_execution(request.approval_id, "unconfirmed")
                return ExecutionResult(ok=False, decision=decision, tier=tool.tier, call_id=call_id,
                                       exit_status="unconfirmed",
                                       error="the tool process could not be stopped and may still be running")
            slot.release()
            if isolated["status"] == "killed":
                self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                             fingerprint=fingerprint, decision=decision, outcome="unconfirmed",
                             exit_status="timeout", started=started,
                             error="the tool process was stopped; whether the operation took effect is unknown",
                             decided_by=decided_by, call_id=call_id)
                if request.approval_id is not None:
                    _finish_execution(request.approval_id, "unconfirmed")
                return ExecutionResult(ok=False, decision=decision, tier=tool.tier, call_id=call_id,
                                       exit_status="timeout",
                                       error=("the tool was stopped after its time budget and may or may not have "
                                              "taken effect; check before retrying"))
            if isolated["status"] == "error":
                self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                             fingerprint=fingerprint, decision=decision, outcome="failed",
                             exit_status="failed", started=started, error=isolated.get("error"),
                             decided_by=decided_by, call_id=call_id)
                if request.approval_id is not None:
                    _finish_execution(request.approval_id, "failed")
                _capture_tool_failure(tool_name, args, str(isolated.get("error") or "error"), request,
                                      getattr(tool, "description", ""))
                return ExecutionResult(ok=False, decision=decision, tier=tool.tier, call_id=call_id,
                                       exit_status="failed", error=redact(isolated.get("error")))
            if request.approval_id is not None:
                _finish_execution(request.approval_id, "ok" if isolated["status"] == "ok" else "failed")
            if isolated["status"] != "ok":
                self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                             fingerprint=fingerprint, decision=decision, outcome="failed",
                             exit_status="failed", started=started, error=isolated.get("error"),
                             decided_by=decided_by, call_id=call_id)
                _capture_tool_failure(tool_name, args, str(isolated.get("error") or "error"), request,
                                      getattr(tool, "description", ""))
                return ExecutionResult(ok=False, decision=decision, tier=tool.tier, call_id=call_id,
                                       exit_status="failed", error=redact(isolated.get("error")))
            output = _cap_output(isolated.get("output"))
            self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                         fingerprint=fingerprint, decision=decision, outcome="ok",
                         exit_status="ok", started=started, result=output,
                         decided_by=decided_by, call_id=call_id)
            return ExecutionResult(ok=True, decision=decision, output=output, tier=tool.tier,
                                   call_id=call_id, exit_status="ok")

        try:
            owner_flag = request.is_owner
            if owner_flag is None:
                from ..identity import owner_by_user_id

                owner_flag = owner_by_user_id(request.user_id)
            result, timed_out = _run_tool(
                tool, args, slot, budget, user_id=request.user_id,
                is_owner=bool(owner_flag))
        except Exception as exc:  # noqa: BLE001 - the tool raised: capture it, then fail closed
            # A tool that raises is a real tool failure and is worth learning
            # from. It is captured here and re-raised unchanged, so the caller
            # sees exactly what it saw before: fail closed, never crash the caller.
            _capture_tool_failure(tool_name, args, f"{type(exc).__name__}: {exc}", request,
                                  getattr(tool, "description", ""))
            raise

        if timed_out:
            # An in-process tool that outlives its budget is abandoned, not
            # stopped: its thread keeps running and may still act. The outcome is
            # therefore unconfirmed, and an unconfirmed outcome writes no lesson
            # (the same rule the isolated stuck/killed paths follow): a lesson
            # saying the call failed would push a retry of something that may
            # still be happening.
            self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                         fingerprint=fingerprint, decision=decision, outcome="timeout",
                         exit_status="timeout", started=started,
                         error="the tool did not finish inside its time budget and was abandoned; "
                               "it may still be running",
                         decided_by=decided_by, call_id=call_id)
            if request.approval_id is not None:
                _finish_execution(request.approval_id, "timeout")
            return ExecutionResult(ok=False, decision=decision, tier=tool.tier, call_id=call_id,
                                   exit_status="timeout",
                                   error="the tool did not finish inside its time budget and was "
                                         "abandoned; it may still be running")

        if request.approval_id is not None:
            _finish_execution(request.approval_id, "ok" if result.ok else "failed")
        if not result.ok:
            self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                         fingerprint=fingerprint, decision=decision, outcome="failed",
                         exit_status="failed", started=started, error=result.error,
                         decided_by=decided_by, call_id=call_id)
            _capture_tool_failure(tool_name, args, str(result.error or "error"), request,
                                  getattr(tool, "description", ""))
            return ExecutionResult(ok=False, decision=decision, tier=tool.tier, call_id=call_id,
                                   exit_status="failed", error=redact(result.error))

        output = _cap_output(result.output)
        self._record(request, tool_name=tool_name, tier=tool.tier, args=args,
                     fingerprint=fingerprint, decision=decision, outcome="ok",
                     exit_status="ok", started=started, result=output,
                     decided_by=decided_by, call_id=call_id)
        return ExecutionResult(ok=True, decision=decision, output=output, tier=tool.tier,
                               call_id=call_id, exit_status="ok")
