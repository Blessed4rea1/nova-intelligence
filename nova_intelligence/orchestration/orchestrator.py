"""Deterministic task dispatch for NOVA INTELLIGENCE."""

import time

from .authority import ContextAuthority
from .contracts import ExecutionContext, ExecutionResult, Task
from .registry import AgentRegistry
from .task_log import MissingTaskLog, TaskLog


class Orchestrator:
    """Dispatches tasks to explicitly registered agents.

    With a task log, every task is recorded before its agent runs and again when
    it ends, and every refusal is recorded. A task that can't be recorded does
    not run. NovaRuntime always sets a task log and an authority; leaving either
    out here skips that control.
    """

    def __init__(self, registry, authority=None, task_log=None):
        if not isinstance(registry, AgentRegistry):
            raise TypeError("registry must be an AgentRegistry")
        if authority is not None and not isinstance(authority, ContextAuthority):
            raise TypeError("authority must be a ContextAuthority or None")
        if task_log is not None and not isinstance(task_log, (TaskLog, MissingTaskLog)):
            raise TypeError("task_log must be a TaskLog or None")
        self.registry = registry
        self._authority = authority
        self._log = task_log

    @staticmethod
    def _failure(task, error_code, error_message, duration_ms=0.0):
        return ExecutionResult(
            task_id=task.task_id,
            agent=task.agent,
            success=False,
            error_code=error_code,
            error_message=error_message,
            duration_ms=duration_ms,
        )

    def _refuse(self, task, context, verified, error_code, error_message, missing=()):
        if self._log is not None:
            try:
                self._log.refused(task, context, verified, error_code, missing)
            except Exception as exc:
                error_message += " (not recorded: {})".format(type(exc).__name__)
        return self._failure(task, error_code, error_message)

    def execute(self, task, context):
        if not isinstance(task, Task):
            raise TypeError("task must be a Task")
        if not isinstance(context, ExecutionContext):
            raise TypeError("context must be an ExecutionContext")

        verified = self._authority is not None and self._authority.verify(context)

        if self._authority is not None and not verified:
            return self._refuse(task, context, verified, "CONTEXT_NOT_ISSUED",
                                "Execution context was not issued by the authority")

        agent = self.registry.resolve(task.agent)

        if agent is None:
            return self._refuse(task, context, verified, "AGENT_NOT_FOUND",
                                "Requested agent is not registered")

        required = self.registry.required_permissions(task.agent)
        missing = required.difference(context.permissions)

        if missing:
            return self._refuse(task, context, verified, "PERMISSION_DENIED",
                                "Required permissions were not granted", missing)

        if self._log is None:
            return self._run(agent, task, context)

        try:
            run = self._log.started(task, context, verified)
        except Exception as exc:
            return self._failure(
                task, "TASK_LOG_UNAVAILABLE",
                "The task was not run because it could not be recorded ({})".format(
                    type(exc).__name__))

        result = self._run(agent, task, context)

        try:
            self._log.finished(run, result)
        except Exception as exc:
            return self._failure(
                task, "TASK_RESULT_NOT_RECORDED",
                "The task ran, but its result could not be recorded ({})".format(
                    type(exc).__name__),
                result.duration_ms)
        return result

    def _run(self, agent, task, context):
        started = time.perf_counter()

        try:
            result = agent.execute(task, context)
        except Exception:
            elapsed = (time.perf_counter() - started) * 1000
            return self._failure(task, "AGENT_EXECUTION_FAILED",
                                 "Agent execution failed", elapsed)

        elapsed = (time.perf_counter() - started) * 1000

        if type(result) is not ExecutionResult:
            return self._failure(task, "INVALID_AGENT_RESULT",
                                 "Agent returned an unsupported result type", elapsed)

        if result.task_id != task.task_id or result.agent != task.agent:
            return self._failure(task, "RESULT_IDENTITY_MISMATCH",
                                 "Agent returned a result for another task", elapsed)

        return ExecutionResult(
            task_id=result.task_id,
            agent=result.agent,
            success=result.success,
            output=result.output,
            error_code=result.error_code,
            error_message=result.error_message,
            duration_ms=elapsed,
        )
