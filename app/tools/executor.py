"""The tool executor: the only place a tool is ever run.

Every caller — the orchestrator, an API endpoint, a future shell — goes through
execute(). Policy and the approval gate are enforced here, inside the execution
boundary, so a caller cannot reach a tool by another route. Anything unexpected
fails closed: nothing runs and the failure is audited.
"""

from dataclasses import dataclass, field
from typing import Any

from ..agent import approvals as approvals_store
from ..services import audit
from .base import ToolError
from .registry import ToolRegistry
from ..agent.policy import ALLOW, DENY, REQUIRE_APPROVAL, PolicyEngine


@dataclass
class ExecutionRequest:
    tool: str
    args: dict = field(default_factory=dict)
    approval_id: int | None = None
    task_id: int | None = None
    step_id: int | None = None
    actor: str = "api"


@dataclass
class ExecutionResult:
    ok: bool
    decision: str
    output: Any = None
    error: str | None = None
    approval: dict | None = None

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "decision": self.decision,
            "output": self.output,
            "error": self.error,
            "approval": self.approval,
        }


class ToolExecutor:
    def __init__(self, registry: ToolRegistry, policy: PolicyEngine | None = None):
        self.registry = registry
        self.policy = policy or PolicyEngine(registry)

    # ------------------------------------------------------------------ public
    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        try:
            return self._execute(request)
        except Exception as exc:  # noqa: BLE001 - fail closed, never crash the caller
            audit.record(
                "tool.execute",
                actor=request.actor,
                tool=request.tool,
                task_id=request.task_id,
                step_id=request.step_id,
                approval_id=request.approval_id,
                decision=DENY,
                outcome="error",
                detail=f"{type(exc).__name__}: {exc}",
            )
            return ExecutionResult(ok=False, decision=DENY, error="internal error while executing the tool")

    # ----------------------------------------------------------------- internal
    def _execute(self, request: ExecutionRequest) -> ExecutionResult:
        tool_name = request.tool if isinstance(request.tool, str) else ""
        args = request.args if isinstance(request.args, dict) else None
        fingerprint = approvals_store.args_hash(tool_name, args or {})

        if args is None:
            audit.record(
                "tool.execute",
                actor=request.actor,
                tool=tool_name,
                task_id=request.task_id,
                step_id=request.step_id,
                decision=DENY,
                outcome="denied",
                detail="tool arguments must be an object",
            )
            return ExecutionResult(ok=False, decision=DENY, error="tool arguments must be an object")

        decision, reason = self.policy.decide(tool_name, args)

        if decision == DENY:
            audit.record(
                "tool.execute",
                actor=request.actor,
                tool=tool_name,
                task_id=request.task_id,
                step_id=request.step_id,
                args_hash=fingerprint,
                decision=DENY,
                outcome="denied",
                detail=reason,
            )
            return ExecutionResult(ok=False, decision=DENY, error=reason)

        if decision == REQUIRE_APPROVAL:
            if request.approval_id is None:
                approval = approvals_store.create(
                    request.task_id,
                    request.step_id,
                    tool_name,
                    args,
                    reason=reason,
                )
                audit.record(
                    "tool.execute",
                    actor=request.actor,
                    tool=tool_name,
                    task_id=request.task_id,
                    step_id=request.step_id,
                    approval_id=approval["id"],
                    args_hash=fingerprint,
                    decision=REQUIRE_APPROVAL,
                    outcome="approval_requested",
                    detail=reason,
                )
                return ExecutionResult(
                    ok=False,
                    decision=REQUIRE_APPROVAL,
                    error="approval required",
                    approval=approval,
                )
            try:
                approvals_store.consume(
                    request.approval_id, tool_name, args,
                    task_id=request.task_id, step_id=request.step_id,
                )
            except approvals_store.ApprovalError as exc:
                audit.record(
                    "tool.execute",
                    actor=request.actor,
                    tool=tool_name,
                    task_id=request.task_id,
                    step_id=request.step_id,
                    approval_id=request.approval_id,
                    args_hash=fingerprint,
                    decision=DENY,
                    outcome="approval_refused",
                    detail=str(exc),
                )
                return ExecutionResult(ok=False, decision=DENY, error=str(exc))

        # From here the action is authorised. Any failure is recorded and nothing
        # is retried behind the caller's back.
        tool = self.registry.get(tool_name)
        result = tool.run(args)
        if not result.ok:
            audit.record(
                "tool.execute",
                actor=request.actor,
                tool=tool_name,
                task_id=request.task_id,
                step_id=request.step_id,
                approval_id=request.approval_id,
                args_hash=fingerprint,
                decision=decision,
                outcome="failed",
                detail=result.error,
            )
            return ExecutionResult(ok=False, decision=decision, error=result.error)

        audit.record(
            "tool.execute",
            actor=request.actor,
            tool=tool_name,
            task_id=request.task_id,
            step_id=request.step_id,
            approval_id=request.approval_id,
            args_hash=fingerprint,
            decision=decision,
            outcome="ok",
        )
        return ExecutionResult(ok=True, decision=decision, output=result.output)
