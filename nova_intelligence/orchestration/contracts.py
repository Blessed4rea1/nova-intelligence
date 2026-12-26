"""Validated, immutable contracts for NOVA orchestration."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Optional


def _require_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("{} must be a non-empty string".format(name))
    if len(value) > 256:
        raise ValueError("{} exceeds 256 characters".format(name))
    return value


def _freeze(value: Any) -> Any:
    """Validate JSON-compatible values and recursively freeze containers."""
    if value is None or isinstance(value, (str, bool, int)):
        return value

    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Non-finite numbers are not permitted")
        return value

    if isinstance(value, Mapping):
        frozen = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("Mapping keys must be strings")
            frozen[key] = _freeze(item)
        return MappingProxyType(frozen)

    if isinstance(value, (list, tuple)):  # a frozen list is a tuple
        return tuple(_freeze(item) for item in value)

    raise ValueError(
        "Unsupported value type: {}".format(type(value).__name__)
    )


MAX_TIME_LIMIT_SECONDS = 3600.0


def validate_time_limit(value: Any) -> float:
    """Return a time limit in seconds as a float, or raise ValueError."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 < value <= MAX_TIME_LIMIT_SECONDS
    ):
        raise ValueError(
            "time limit must be more than 0 and at most {:g} seconds".format(
                MAX_TIME_LIMIT_SECONDS)
        )
    return float(value)


@dataclass(frozen=True)
class Task:
    """A validated request dispatched to one explicitly named agent.

    ``time_limit`` can shorten the agent's own limit, in seconds. A longer one
    has no effect.
    """

    task_id: str
    agent: str
    input: Mapping[str, Any]
    metadata: Mapping[str, Any]
    time_limit: Optional[float] = None

    def __post_init__(self):
        _require_text(self.task_id, "task_id")
        _require_text(self.agent, "agent")

        if not isinstance(self.input, Mapping):
            raise ValueError("input must be a mapping")
        if not isinstance(self.metadata, Mapping):
            raise ValueError("metadata must be a mapping")

        if self.time_limit is not None:
            object.__setattr__(
                self, "time_limit", validate_time_limit(self.time_limit))

        object.__setattr__(self, "input", _freeze(self.input))
        object.__setattr__(self, "metadata", _freeze(self.metadata))


@dataclass(frozen=True)
class ExecutionContext:
    """Trusted, request-scoped authorisation data supplied by the application.

    Build contexts only through ``ContextAuthority.issue``: it resolves
    permissions from policy and sets ``seal``. An Orchestrator configured
    with an authority rejects any context without a valid seal, so a
    hand-built context, or a sealed one with edited fields, is refused.
    The authority does not authenticate the principal; the application
    must do that before calling ``issue``.
    """

    request_id: str
    principal: str
    permissions: frozenset
    metadata: Mapping[str, Any]
    seal: str = field(default="", repr=False, compare=False)

    def __post_init__(self):
        _require_text(self.request_id, "request_id")
        _require_text(self.principal, "principal")
        if not isinstance(self.seal, str):
            raise ValueError("seal must be a string")

        if isinstance(self.permissions, (str, bytes)):
            raise ValueError("permissions must contain permission strings")

        try:
            permissions = frozenset(self.permissions)
        except TypeError as exc:
            raise ValueError(
                "permissions must be an iterable of strings"
            ) from exc

        for permission in permissions:
            _require_text(permission, "permission")

        if not isinstance(self.metadata, Mapping):
            raise ValueError("metadata must be a mapping")

        object.__setattr__(self, "permissions", permissions)
        object.__setattr__(self, "metadata", _freeze(self.metadata))


@dataclass(frozen=True)
class ExecutionResult:
    """Standard result returned by an orchestration agent.

    ``critic`` says what code could prove about a successful answer. Only the
    orchestrator sets it. Anything an agent puts there is dropped.
    """

    task_id: str
    agent: str
    success: bool
    output: Any = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    duration_ms: float = 0.0
    critic: Optional[Mapping[str, Any]] = None

    def __post_init__(self):
        _require_text(self.task_id, "task_id")
        _require_text(self.agent, "agent")

        if not isinstance(self.success, bool):
            raise ValueError("success must be a boolean")

        if self.success and (
            self.error_code is not None or
            self.error_message is not None
        ):
            raise ValueError("Successful results cannot contain errors")

        if not self.success and not self.error_code:
            raise ValueError("Failed results require an error_code")

        if self.error_code is not None:
            _require_text(self.error_code, "error_code")
        if self.error_message is not None:
            _require_text(self.error_message, "error_message")

        if (
            isinstance(self.duration_ms, bool) or
            not isinstance(self.duration_ms, (int, float)) or
            not math.isfinite(self.duration_ms) or
            self.duration_ms < 0
        ):
            raise ValueError(
                "duration_ms must be a finite non-negative number"
            )

        object.__setattr__(self, "output", _freeze(self.output))
        object.__setattr__(self, "critic", _freeze(self.critic))
