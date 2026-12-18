"""Deterministic task dispatch for NOVA INTELLIGENCE."""

import time

from .authority import ContextAuthority
from .contracts import ExecutionContext, ExecutionResult, Task
from .registry import AgentRegistry


class Orchestrator:
    """Dispatches tasks to explicitly registered agents."""

    def __init__(self, registry, authority=None):
        if not isinstance(registry, AgentRegistry):
            raise TypeError("registry must be an AgentRegistry")
        if authority is not None and not isinstance(authority, ContextAuthority):
            raise TypeError("authority must be a ContextAuthority or None")
        self.registry = registry
        self._authority = authority

    def execute(self, task, context):
        if not isinstance(task, Task):
            raise TypeError("task must be a Task")
        if not isinstance(context, ExecutionContext):
            raise TypeError("context must be an ExecutionContext")

        if self._authority is not None and not self._authority.verify(context):
            return ExecutionResult(
                task_id=task.task_id,
                agent=task.agent,
                success=False,
                error_code="CONTEXT_NOT_ISSUED",
                error_message="Execution context was not issued by the authority",
            )

        agent = self.registry.resolve(task.agent)

        if agent is None:
            return ExecutionResult(
                task_id=task.task_id,
                agent=task.agent,
                success=False,
                error_code="AGENT_NOT_FOUND",
                error_message="Requested agent is not registered",
            )

        required = self.registry.required_permissions(task.agent)
        missing = required.difference(context.permissions)

        if missing:
            return ExecutionResult(
                task_id=task.task_id,
                agent=task.agent,
                success=False,
                error_code="PERMISSION_DENIED",
                error_message="Required permissions were not granted",
            )

        started = time.perf_counter()

        try:
            result = agent.execute(task, context)
        except Exception:
            elapsed = (time.perf_counter() - started) * 1000
            return ExecutionResult(
                task_id=task.task_id,
                agent=task.agent,
                success=False,
                error_code="AGENT_EXECUTION_FAILED",
                error_message="Agent execution failed",
                duration_ms=elapsed,
            )

        elapsed = (time.perf_counter() - started) * 1000

        if type(result) is not ExecutionResult:
            return ExecutionResult(
                task_id=task.task_id,
                agent=task.agent,
                success=False,
                error_code="INVALID_AGENT_RESULT",
                error_message="Agent returned an unsupported result type",
                duration_ms=elapsed,
            )

        if result.task_id != task.task_id or result.agent != task.agent:
            return ExecutionResult(
                task_id=task.task_id,
                agent=task.agent,
                success=False,
                error_code="RESULT_IDENTITY_MISMATCH",
                error_message="Agent returned a result for another task",
                duration_ms=elapsed,
            )

        return ExecutionResult(
            task_id=result.task_id,
            agent=result.agent,
            success=result.success,
            output=result.output,
            error_code=result.error_code,
            error_message=result.error_message,
            duration_ms=elapsed,
        )
