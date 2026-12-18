"""Base interface for NOVA specialist agents."""

from abc import ABC, abstractmethod

from .contracts import ExecutionContext, ExecutionResult, Task


class Agent(ABC):
    """A specialist capable of executing a validated task."""

    NAME = None
    REQUIRED_PERMISSIONS = frozenset()

    @abstractmethod
    def execute(self, task: Task, context: ExecutionContext) -> ExecutionResult:
        """Execute a task and return a standardised result."""
        raise NotImplementedError
