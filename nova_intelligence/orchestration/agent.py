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

    @abstractmethod
    def execute(self, task: Task, context: ExecutionContext) -> ExecutionResult:
        """Execute a task and return a standardised result."""
        raise NotImplementedError
