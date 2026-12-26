"""Base interface for NOVA specialist agents."""

from abc import ABC, abstractmethod

from .contracts import ExecutionContext, ExecutionResult, Task


class Agent(ABC):
    """A specialist capable of executing a validated task."""

    NAME = None
    REQUIRED_PERMISSIONS = frozenset()
    # Seconds a whole task may take. Keep it above any network timeout the agent
    # uses, so that its more specific error arrives first.
    TIME_LIMIT = 60.0
    # Agents sharing something that does one job at a time, such as a model, set
    # the same object here. After a timeout they all wait until it is free again.
    busy_group = None

    @abstractmethod
    def execute(self, task: Task, context: ExecutionContext) -> ExecutionResult:
        """Execute a task and return a standardised result."""
        raise NotImplementedError
