"""Deterministic task dispatch for NOVA INTELLIGENCE."""

import threading
import time

from .authority import ContextAuthority
from .contracts import MAX_TIME_LIMIT_SECONDS, ExecutionContext, ExecutionResult, Task
from .limited_run import LimitedRun
from .llm_agent import LLMAgent
from .registry import AgentRegistry
from .task_critic import TaskCritic
from .task_guardian import TaskGuardian
from .task_log import MissingTaskLog, TaskLog
from .tools import PREFIX, ToolRunner
from .workflows import UnusableAnswer, Workflow


class Orchestrator:
    """Dispatches tasks to explicitly registered agents.

    With a task log, every task is recorded before its agent runs and again when
    it ends, and every refusal is recorded. A task that can't be recorded does
    not run. NovaRuntime always sets a task log, an authority, Guardian and Critic;
    leaving one out here skips that control.

    Guardian checks each task and each workflow step before it runs, and can only
    refuse. Critic labels each successful answer with what code could prove.

    Only a workflow can use tools, as steps of its own that run between agents. An
    agent never holds a tool, so one that has timed out can't start anything, and
    waiting for a person's approval doesn't count towards any time limit.

    Each agent has a total time limit, which a task can shorten. When it runs
    out the caller gets TASK_TIMEOUT at once, and a later answer is discarded.
    Python can't stop a running thread, so the agent may still be working. Until
    it ends, new tasks are refused with AGENT_BUSY, both for that agent and for any
    other in the same busy group (agents that share a model).

    A task can name a workflow instead of an agent. Its steps are ordinary tasks
    that run one at a time with the requester's own context, so no step has more
    permissions than the requester. Nothing runs unless the requester has the
    permissions of every step.
    """

    def __init__(self, registry, authority=None, task_log=None, workflows=(),
                 guardian=None, critic=None, tools=None):
        if not isinstance(registry, AgentRegistry):
            raise TypeError("registry must be an AgentRegistry")
        if authority is not None and not isinstance(authority, ContextAuthority):
            raise TypeError("authority must be a ContextAuthority or None")
        if task_log is not None and not isinstance(task_log, (TaskLog, MissingTaskLog)):
            raise TypeError("task_log must be a TaskLog or None")
        if guardian is not None and not isinstance(guardian, TaskGuardian):
            raise TypeError("guardian must be a TaskGuardian or None")
        if critic is not None and not isinstance(critic, TaskCritic):
            raise TypeError("critic must be a TaskCritic or None")
        if tools is not None and not isinstance(tools, ToolRunner):
            raise TypeError("tools must be a ToolRunner or None")
        self.registry = registry
        self._tools = tools
        self._guardian, self._critic = guardian, critic
        self._authority = authority
        self._log = task_log
        self._workflows = {}
        for workflow in workflows:
            if not isinstance(workflow, Workflow):
                raise TypeError("workflows must be Workflow objects")
            if workflow.NAME in self._workflows or registry.contains(workflow.NAME):
                raise ValueError("Name already in use: {}".format(workflow.NAME))
            if not workflow.AGENTS or not all(map(self._available, workflow.AGENTS)):
                raise ValueError("{} needs registered agents and tools".format(workflow.NAME))
            self._workflows[workflow.NAME] = workflow
        self._overdue = {}  # busy group -> abandoned runs that have not ended
        self._overdue_lock = threading.Lock()

    def _available(self, step):
        """Whether a workflow's step names a registered agent or tool."""
        if step.startswith(PREFIX):
            return self._tools is not None and step in self._tools.names
        return self.registry.contains(step)

    def _permissions(self, step):
        return ({step} if step.startswith(PREFIX)
                else self.registry.required_permissions(step))

    def _time_limit(self, step):
        return (self._tools.time_limit(step) if step.startswith(PREFIX)
                else self.registry.time_limit(step))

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

    def _refuse(self, task, context, verified, error_code, error_message, missing=(),
                link=None):
        if self._log is not None:
            try:
                self._log.refused(task, context, verified, error_code, missing, link)
            except Exception as exc:
                error_message += " (not recorded: {})".format(type(exc).__name__)
        return self._failure(task, error_code, error_message)

    def execute(self, task, context):
        if not isinstance(task, Task):
            raise TypeError("task must be a Task")
        if not isinstance(context, ExecutionContext):
            raise TypeError("context must be an ExecutionContext")
        return self._execute(task, context)

    @property
    def workflow_names(self):
        return tuple(sorted(self._workflows))

    def _execute(self, task, context, link=None, origin=None):
        """For a workflow's step, link is its place in the log (see TaskLog.started)
        and origin is the task the requester sent."""
        verified = self._authority is not None and self._authority.verify(context)

        if self._authority is not None and not verified:
            return self._refuse(task, context, verified, "CONTEXT_NOT_ISSUED",
                                "Execution context was not issued by the authority",
                                link=link)

        workflow = self._workflows.get(task.agent)
        agents = (task.agent,) if workflow is None else workflow.AGENTS

        if workflow is None and not self.registry.contains(task.agent):
            return self._refuse(task, context, verified, "AGENT_NOT_FOUND",
                                "Requested agent is not registered", link=link)

        required = frozenset().union(*map(self._permissions, agents))
        missing = required.difference(context.permissions)

        if missing:
            return self._refuse(task, context, verified, "PERMISSION_DENIED",
                                "Required permissions were not granted", missing, link)

        if self._guardian is not None and workflow is None:  # its steps are checked
            try:
                refusal = self._guardian.check(
                    self.registry.resolve(task.agent), task, origin)
            except Exception:
                refusal = ("GUARDIAN_FAILED", "Guardian could not check the task")
            if refusal is not None:
                return self._refuse(task, context, verified, *refusal, link=link)

        with self._overdue_lock:
            busy = any(self._overdue.get(self.registry.busy_group(a), 0) for a in agents)

        if busy:
            return self._refuse(task, context, verified, "AGENT_BUSY",
                                "The agent, or another using the same model, is "
                                "still finishing a task that timed out", link=link)

        limit = sum(map(self._time_limit, agents))
        if task.time_limit is not None:
            limit = min(limit, task.time_limit)

        run = None
        agent = None if workflow is not None else self.registry.resolve(task.agent)
        try:
            if self._log is not None:
                run = self._log.started(
                    task, context, verified, limit, link,
                    agent.destination(task) if isinstance(agent, LLMAgent) else None)
        except Exception as exc:
            return self._failure(
                task, "TASK_LOG_UNAVAILABLE",
                "The task was not run because it could not be recorded ({})".format(
                    type(exc).__name__))

        if workflow is not None:
            result = self._run_workflow(workflow, task, context, limit, run)
            return result if run is None else self._record(task, run, result)
        return self._run_limited(agent, task, context, limit, run)

    def _run_workflow(self, workflow, task, context, limit, run):
        """Run the steps in order. run is the workflow's own id in the task log."""
        started = time.perf_counter()

        def failure(error_code, error_message):
            return self._failure(task, error_code, error_message,
                                 (time.perf_counter() - started) * 1000)

        number, output = 0, None
        try:
            steps = workflow.steps(task.input)
            while True:
                agent, step_input = steps.send(output)
                number += 1
                if number > len(workflow.AGENTS) or agent != workflow.AGENTS[number - 1]:
                    return failure("WORKFLOW_FAILED", "The workflow left its fixed steps")
                left = limit - (time.perf_counter() - started)
                if left <= 0:
                    return failure("TASK_TIMEOUT", "The workflow passed its time limit")
                step = Task(task.task_id, agent, step_input, {},
                            min(left, MAX_TIME_LIMIT_SECONDS))
                link = {"workflow_run": run, "step": number}
                if agent.startswith(PREFIX):
                    result, waited = self._tools.run_step(step, context, link)
                    started += waited  # a person's thinking time isn't the workflow's
                else:
                    result = self._execute(step, context, link, task)
                if not result.success:
                    return failure(result.error_code, "Step {} ({}) failed: {}".format(
                        number, agent, result.error_message or "no reason given")[:256])
                output = result.output
        except StopIteration as end:
            answer = end.value
        except UnusableAnswer:
            return failure("STEP_ANSWER_UNUSABLE", "The answer from step {} ({}) could not "
                           "be used".format(number, workflow.AGENTS[number - 1]))
        except Exception:
            return failure("WORKFLOW_FAILED", "The workflow failed")
        try:
            return ExecutionResult(task.task_id, task.agent, True, answer,
                                   duration_ms=(time.perf_counter() - started) * 1000,
                                   critic=self._assess(task, answer))
        except ValueError:
            return failure("WORKFLOW_FAILED", "The workflow gave an unsupported result")

    def _assess(self, task, output):
        return None if self._critic is None else self._critic.assess(task, output)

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

        call = LimitedRun(lambda: self._run(agent, task, context), late)
        started = time.perf_counter()
        try:
            try:
                result = call.run(limit, may_stop=True)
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
            critic=self._assess(task, result.output) if result.success else None,
        )
