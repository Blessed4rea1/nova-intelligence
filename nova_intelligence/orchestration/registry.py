"""Explicit registry of available NOVA specialist agents."""

from types import MappingProxyType

from .agent import Agent
from .contracts import validate_time_limit


class RegistrySealedError(RuntimeError):
    """Raised when registering an agent after the registry was sealed."""


class AgentRegistry:
    """Stores explicitly registered agents, their permissions and time limits.

    Call ``seal()`` once composition is finished; afterwards no agent can
    be added, so nothing can register a zero-permission agent at runtime.
    """

    def __init__(self):
        self._agents = {}
        self._permissions = {}
        self._time_limits = {}
        self._busy_groups = {}
        self._sealed = False

    def seal(self):
        self._sealed = True

    @property
    def sealed(self):
        return self._sealed

    def register(self, agent, time_limit=None):
        """Add an agent. ``time_limit`` replaces the agent's own TIME_LIMIT."""
        if self._sealed:
            raise RegistrySealedError("Agent registry is sealed")
        if not isinstance(agent, Agent):
            raise TypeError("Registered objects must implement Agent")

        name = agent.NAME
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Agent NAME must be a non-empty string")
        if len(name) > 256:
            raise ValueError("Agent NAME exceeds 256 characters")
        if name != name.strip():
            raise ValueError(
                "Agent NAME cannot contain surrounding whitespace"
            )

        if name in self._agents:
            raise ValueError("Agent already registered: {}".format(name))

        permissions = agent.REQUIRED_PERMISSIONS
        if isinstance(permissions, (str, bytes)):
            raise ValueError("REQUIRED_PERMISSIONS must be an iterable")

        try:
            permissions = frozenset(permissions)
        except TypeError as exc:
            raise ValueError("Invalid agent permissions") from exc

        for permission in permissions:
            if not isinstance(permission, str) or not permission.strip():
                raise ValueError(
                    "Agent permissions must be non-empty strings"
                )
            if len(permission) > 256:
                raise ValueError(
                    "Agent permissions cannot exceed 256 characters"
                )
            if permission != permission.strip():
                raise ValueError(
                    "Agent permissions cannot contain surrounding whitespace"
                )

        time_limit = validate_time_limit(
            agent.TIME_LIMIT if time_limit is None else time_limit)

        self._agents[name] = agent
        self._time_limits[name] = time_limit
        self._busy_groups[name] = name if agent.busy_group is None else agent.busy_group
        self._permissions[name] = permissions
        return name

    def resolve(self, name):
        if not isinstance(name, str):
            return None
        return self._agents.get(name)

    def required_permissions(self, name):
        return self._permissions.get(name)

    def time_limit(self, name):
        return self._time_limits.get(name)

    def busy_group(self, name):
        """What the agent keeps busy: itself, or something it shares with others."""
        return self._busy_groups.get(name)

    def contains(self, name):
        return self.resolve(name) is not None

    @property
    def names(self):
        return tuple(sorted(self._agents))

    @property
    def agents(self):
        return MappingProxyType(self._agents)
