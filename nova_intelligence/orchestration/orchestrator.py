"""Deterministic task dispatch for NOVA INTELLIGENCE."""

import threading
import time

from .authority import ContextAuthority
from .contracts import ExecutionContext, ExecutionResult, Task
from .registry import AgentRegistry
from .task_log import MissingTaskLog, TaskLog


# Waiting in short steps keeps Ctrl+C working on Windows, where one long wait
# can't be interrupted.
WAIT_STEP_SECONDS = 0.25


class _Run:
    """One agent call in its own thread, which the caller may stop waiting for."""

    def __init__(self, work, on_late):
        self._work, self._on_late = work, on_late
        self._lock = threading.Lock()
        self._done, self._settled = threading.Event(), threading.Event()
        self._result = self._error = None
        self.abandoned = False
        # A daemon thread, so an agent that never returns can't keep NOVA open.
        self._thread = threading.Thread(target=self._main, daemon=True)

    def _main(self):
        try:
            self._result = self._work()
        except BaseException as exc:  # handed to the caller, see run()
            self._error = exc
        with self._lock:
            self._done.set()
            abandoned = self.abandoned
        if abandoned:
            self._settled.wait()  # the late record follows the timeout's own
            self._on_late(self._result)

    def run(self, seconds):
        """Return the result, or None if time ran out and the run was abandoned."""
        deadline = time.monotonic() + seconds
        try:
            try:
                self._thread.start()
            except RuntimeError:  # the system has no room for another thread
                self._done.set()  # so nothing is running
                raise
            while True:
                left = deadline - time.monotonic()
                if left <= 0 or self._done.wait(min(left, WAIT_STEP_SECONDS)):
                    break
        except BaseException:  # Ctrl+C, even during start(): the agent is running
            self.abandon()
            raise
        if self.abandon():
            return None
        if self._error is not None:
            raise self._error
        return self._result

    def abandon(self):
        """Stop waiting, unless the agent has already ended."""
        with self._lock:
            self.abandoned = not self._done.is_set()
            return self.abandoned

    def settle(self):
        self._settled.set()


class Orchestrator:
    """Dispatches tasks to explicitly registered agents.

    With a task log, every task is recorded before its agent runs and again when
    it ends, and every refusal is recorded. A task that can't be recorded does
    not run. NovaRuntime always sets a task log and an authority; leaving either
    out here skips that control.

    Each agent has a total time limit, which a task can shorten. When it runs
    out the caller gets TASK_TIMEOUT at once, and a later answer is discarded.
    Python can't stop a running thread, so the agent may still be working. Until
    it ends, new tasks are refused with AGENT_BUSY, both for that agent and for any
    other in the same busy group (agents that share a model).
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
        self._overdue = {}  # busy group -> abandoned runs that have not ended
        self._overdue_lock = threading.Lock()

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

        with self._overdue_lock:
            busy = self._overdue.get(self.registry.busy_group(task.agent), 0)

        if busy:
            return self._refuse(task, context, verified, "AGENT_BUSY",
                                "The agent, or another using the same model, is "
                                "still finishing a task that timed out")

        limit = self.registry.time_limit(task.agent)
        if task.time_limit is not None:
            limit = min(limit, task.time_limit)

        if self._log is None:
            return self._run_limited(agent, task, context, limit, None)

        try:
            run = self._log.started(task, context, verified, limit)
        except Exception as exc:
            return self._failure(
                task, "TASK_LOG_UNAVAILABLE",
                "The task was not run because it could not be recorded ({})".format(
                    type(exc).__name__))

        return self._run_limited(agent, task, context, limit, run)

    def _run_limited(self, agent, task, context, limit, run):
        """Run the agent and record how it ended. run is None without a task log."""
        def late(result):
            try:
                if run is not None and result is not None:
                    self._log.finished(run, result, late=True)
            except Exception:
                pass  # the log may be closed by now, and the timeout is already recorded
            finally:
                self._count_overdue(task.agent, -1)

        call = _Run(lambda: self._run(agent, task, context), late)
        started = time.perf_counter()
        try:
            try:
                result = call.run(limit)
            except RuntimeError:  # its thread could not start
                result = self._failure(task, "AGENT_EXECUTION_FAILED",
                                       "Agent execution failed")
            if result is None:
                result = self._failure(
                    task, "TASK_TIMEOUT",
                    "The task passed its time limit. The agent may still finish it",
                    (time.perf_counter() - started) * 1000)
            return result if run is None else self._record(task, run, result)
        finally:
            if call.abandoned:
                self._count_overdue(task.agent, 1)
            call.settle()

    def _count_overdue(self, name, change):
        group = self.registry.busy_group(name)
        with self._overdue_lock:
            self._overdue[group] = self._overdue.get(group, 0) + change

    def _record(self, task, run, result):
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
