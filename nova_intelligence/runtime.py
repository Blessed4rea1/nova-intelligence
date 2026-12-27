"""Explicit application composition for NOVA INTELLIGENCE."""

from dataclasses import replace
from typing import Callable, Mapping, Optional, Tuple

from nova_intelligence.alia import ALIAHTTPClient
from nova_intelligence.orchestration import (
    ALIAAgent,
    AgentRegistry,
    ContextAuthority,
    ExecutionContext,
    ExecutionResult,
    LLMAgent,
    Orchestrator,
    Task,
    TaskCritic,
    TaskGuardian,
    TaskLog,
    ToolRegistry,
    ToolRunner,
)
from nova_intelligence.orchestration.specialists import SPECIALISTS
from nova_intelligence.orchestration.task_log import MissingTaskLog
from nova_intelligence.orchestration.tools import PREFIX
from nova_intelligence.orchestration.workflows import WORKFLOWS
from nova_intelligence.providers import ProviderRouter
from nova_intelligence.routing import Route, TaskRouter


class NovaRuntime:
    """Compose NOVA agents without taking ownership of their dependencies.

    The caller creates and configures providers and clients. An ALIA client,
    when supplied, must be authenticated before ALIA chat tasks are executed.

    Every task must carry a context issued by ``authority``. Permissions
    come from the authority's policy, never from the caller. Without an
    authority the runtime uses an empty policy and denies everything.

    Guardian checks every task before it runs, and Critic labels every answer.
    Neither can be switched off here.

    Every task is recorded in ``task_log``, which the caller opens and closes.
    Without one, no task runs.

    ``time_limits`` maps agent names to seconds and replaces their defaults.
    A task can ask for less time than its agent's limit, never more.

    ``tools`` is a sealed registry, used only by workflows that need one, and
    ``ask`` puts each approval to a person (see ToolRunner). They need an authority
    and a task log. A workflow whose tools are missing is left out.

    The agent registry is sealed once composition finishes. This runtime
    does not start processes, authenticate clients, close dependencies,
    or execute CIE improvement cycles.
    """

    def __init__(
        self,
        provider_router: ProviderRouter,
        alia_client: Optional[ALIAHTTPClient] = None,
        authority: Optional[ContextAuthority] = None,
        task_log: Optional[TaskLog] = None,
        time_limits: Optional[Mapping[str, float]] = None,
        task_router: Optional[TaskRouter] = None,
        tools: Optional[ToolRegistry] = None,
        ask: Optional[Callable] = None,
    ) -> None:
        if not isinstance(provider_router, ProviderRouter):
            raise TypeError("provider_router must be a ProviderRouter")

        if alia_client is not None and not isinstance(
            alia_client, ALIAHTTPClient
        ):
            raise TypeError("alia_client must be an ALIAHTTPClient or None")

        # ToolRunner refuses a missing authority or log.
        runner = None if tools is None else ToolRunner(tools, authority, task_log, ask)
        names = () if runner is None else runner.names

        if authority is None:
            authority = ContextAuthority({})
        elif not isinstance(authority, ContextAuthority):
            raise TypeError("authority must be a ContextAuthority or None")

        if task_log is None:
            task_log = MissingTaskLog()
        elif not isinstance(task_log, TaskLog):
            raise TypeError("task_log must be a TaskLog or None")

        if task_router is None:
            task_router = TaskRouter()
        elif not isinstance(task_router, TaskRouter):
            raise TypeError("task_router must be a TaskRouter or None")
        self._task_router = task_router
        # General questions go to ALIA if it is connected.
        self._assistant = "llm" if alia_client is None else "alia"

        agents = [LLMAgent(provider_router)]
        agents += [specialist(provider_router) for specialist in SPECIALISTS]

        if alia_client is not None:
            agents.append(ALIAAgent(alia_client))

        limits = dict(time_limits or {})
        registry = AgentRegistry()
        for agent in agents:
            registry.register(agent, limits.pop(agent.NAME, None))

        if limits:
            raise ValueError("time_limits names agents that are not registered")

        registry.seal()
        self._registry = registry
        self._orchestrator = Orchestrator(
            registry, authority, task_log, [
                workflow() for workflow in WORKFLOWS
                if all(step in names for step in workflow.AGENTS if step.startswith(PREFIX))],
            TaskGuardian(), TaskCritic(), runner)

    @property
    def registry(self) -> AgentRegistry:
        """Return the sealed agent registry."""
        return self._registry

    @property
    def orchestrator(self) -> Orchestrator:
        """Return the task orchestrator."""
        return self._orchestrator

    @property
    def agent_names(self) -> Tuple[str, ...]:
        """Return the names of registered specialist agents."""
        return self._registry.names

    @property
    def workflow_names(self) -> Tuple[str, ...]:
        """Return the names of the fixed workflows a task can ask for."""
        return self._orchestrator.workflow_names

    def route(self, request: str) -> Route:
        """Suggest an agent for a request. Nothing runs.

        If ``agent`` is None the router is unsure: ask the user, offering
        ``options``. Whoever sends the task still needs its permissions.
        """
        found = self._task_router.route(request)
        return replace(found, agent=self._named(found.agent),
                       options=tuple(map(self._named, found.options)))

    def record_route(self, route: Route, chosen: str, task_id: str) -> None:
        """Tell CIE which agent the user wanted, whether or not it was suggested."""
        def label(name):
            return "assistant" if name == self._assistant else name

        self._task_router.record(replace(route, agent=label(route.agent)), label(chosen),
                                 task_id)

    def _named(self, label: Optional[str]) -> Optional[str]:
        return self._assistant if label == "assistant" else label

    def execute(
        self,
        task: Task,
        context: ExecutionContext,
    ) -> ExecutionResult:
        """Dispatch a task using a context issued by trusted application code.

        The runtime does not treat the context principal as authenticated
        merely because an ExecutionContext instance was supplied.
        """
        return self._orchestrator.execute(task, context)
