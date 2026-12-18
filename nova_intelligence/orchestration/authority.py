"""Context authority: the only source of trusted ExecutionContext objects.

Permissions are never taken from the caller. The authority resolves them
from its own policy (principal -> permissions) and seals each context with
an HMAC. The Orchestrator rejects any context it did not issue, including
genuine contexts whose fields were altered after issue.

Authenticating the principal is still the application's job: call
``issue`` only after you have verified who the caller is.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, Optional

from .contracts import ExecutionContext


class UnknownPrincipalError(PermissionError):
    """The principal is not listed in the authority's policy."""


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw(v) for v in value]
    return value


def _payload(context: ExecutionContext) -> bytes:
    return json.dumps(
        {
            "request_id": context.request_id,
            "principal": context.principal,
            "permissions": sorted(context.permissions),
            "metadata": _thaw(context.metadata),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


class ContextAuthority:
    """Issues and verifies sealed execution contexts from a fixed policy."""

    def __init__(
        self,
        policy: Mapping[str, Iterable[str]],
        key: Optional[bytes] = None,
    ) -> None:
        if not isinstance(policy, Mapping):
            raise TypeError("policy must map principals to permissions")

        frozen = {}
        for principal, permissions in policy.items():
            if not isinstance(principal, str) or not principal.strip():
                raise ValueError("policy principals must be non-empty strings")
            if isinstance(permissions, (str, bytes)):
                raise ValueError("policy permissions must be an iterable")
            perms = frozenset(permissions)
            for p in perms:
                if not isinstance(p, str) or not p or p != p.strip():
                    raise ValueError("policy permissions must be clean strings")
            frozen[principal] = perms

        if key is None:
            key = secrets.token_bytes(32)
        if not isinstance(key, bytes) or len(key) < 32:
            raise ValueError("key must be at least 32 bytes")

        self._policy = MappingProxyType(frozen)
        self._key = key

    @classmethod
    def from_policy_file(cls, path, key: Optional[bytes] = None):
        """Load ``{"principals": {"name": ["perm", ...]}}`` from JSON.

        Keep this file outside anything NOVA's agents can write to.
        """
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        principals = data.get("principals") if isinstance(data, dict) else None
        if not isinstance(principals, dict):
            raise ValueError("policy file needs a 'principals' object")
        return cls(principals, key=key)

    @property
    def principals(self):
        return tuple(sorted(self._policy))

    def permissions_for(self, principal: str) -> frozenset:
        if principal not in self._policy:
            raise UnknownPrincipalError("principal is not in the policy")
        return self._policy[principal]

    def issue(
        self,
        principal: str,
        request_id: Optional[str] = None,
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> ExecutionContext:
        """Issue a sealed context for an already-authenticated principal."""
        permissions = self.permissions_for(principal)
        unsealed = ExecutionContext(
            request_id or uuid.uuid4().hex,
            principal,
            permissions,
            metadata or {},
        )
        seal = hmac.new(self._key, _payload(unsealed), hashlib.sha256).hexdigest()
        return ExecutionContext(
            unsealed.request_id,
            unsealed.principal,
            unsealed.permissions,
            _thaw(unsealed.metadata),
            seal=seal,
        )

    def verify(self, context: ExecutionContext) -> bool:
        if not isinstance(context, ExecutionContext) or not context.seal:
            return False
        expected = hmac.new(self._key, _payload(context), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, context.seal):
            return False
        # Policy is the source of truth even for sealed contexts.
        return self._policy.get(context.principal) == context.permissions
