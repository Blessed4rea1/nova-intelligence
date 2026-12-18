"""Explicit provider selection for NOVA INTELLIGENCE."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

from .contracts import (
    ChatProvider,
    ProviderConfigurationError,
)


LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
CLOUD_PERMISSION = "llm:cloud"


def effective_permissions(provider: ChatProvider) -> frozenset:
    """Permissions a provider really needs, whatever its class claims.

    * Declarations are unioned along the class hierarchy, so a subclass
      cannot drop a permission its parent requires (e.g. a subclass of
      NVIDIAProvider declaring ``frozenset()`` still needs ``llm:cloud``).
    * Any provider whose ``base_url`` is not a loopback host needs
      ``llm:cloud``, whatever it declares.
    """
    perms = set()
    for klass in type(provider).__mro__:
        declared = klass.__dict__.get("REQUIRED_PERMISSIONS")
        if isinstance(declared, frozenset):
            perms |= declared

    base_url = getattr(provider, "base_url", None)
    if base_url is not None:
        try:
            host = (urlsplit(str(base_url)).hostname or "").lower()
        except ValueError:
            host = ""
        if host not in LOOPBACK_HOSTS:
            perms.add(CLOUD_PERMISSION)

    return frozenset(perms)


class ProviderRouter:
    """Routes chat requests to an explicitly selected provider.

    No automatic fallback is performed. Provider failures are propagated
    to the caller so that cloud usage can never happen unexpectedly.
    """

    def __init__(
        self,
        providers: Mapping[str, ChatProvider],
        default_provider: str = "ollama",
    ) -> None:
        if not isinstance(providers, Mapping) or not providers:
            raise ProviderConfigurationError(
                "At least one provider must be registered"
            )

        registered = {}
        required_permissions = {}

        for name, provider in providers.items():
            if (
                not isinstance(name, str)
                or not name
                or name != name.strip()
            ):
                raise ProviderConfigurationError(
                    "Provider names must be non-empty strings without surrounding whitespace"
                )

            if not isinstance(provider, ChatProvider):
                raise ProviderConfigurationError(
                    "Every registered provider must implement ChatProvider"
                )

            declaration = type(provider).__dict__.get(
                "REQUIRED_PERMISSIONS"
            )
            if not isinstance(declaration, frozenset):
                raise ProviderConfigurationError(
                    "Providers must explicitly declare REQUIRED_PERMISSIONS "
                    "as a frozenset on their concrete class"
                )

            for permission in declaration:
                if (
                    not isinstance(permission, str)
                    or not permission
                    or permission != permission.strip()
                    or len(permission) > 256
                ):
                    raise ProviderConfigurationError(
                        "Provider permission declarations are invalid"
                    )

            registered[name] = provider
            required_permissions[name] = effective_permissions(provider)

        if (
            not isinstance(default_provider, str)
            or default_provider not in registered
        ):
            raise ProviderConfigurationError(
                "The default provider must be registered"
            )

        self._providers = MappingProxyType(registered)
        self._required_permissions = MappingProxyType(
            required_permissions
        )
        self._default_provider = default_provider

    @property
    def default_provider(self) -> str:
        """Return the configured default provider name."""
        return self._default_provider

    @property
    def provider_names(self) -> tuple[str, ...]:
        """Return registered provider names in registration order."""
        return tuple(self._providers)

    def required_permissions_for(
        self,
        provider: str | None = None,
    ) -> frozenset:
        """Return the immutable permission snapshot for a selected provider."""
        selected = self._default_provider if provider is None else provider

        if not isinstance(selected, str) or selected not in self._providers:
            raise ProviderConfigurationError(
                "Unknown provider: {!r}".format(selected)
            )

        return self._required_permissions[selected]

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        provider: str | None = None,
    ) -> str:
        """Send a conversation to the selected provider.

        If provider is omitted, the configured default is used.
        Provider errors are deliberately not caught or rerouted.
        """
        selected = self._default_provider if provider is None else provider

        if not isinstance(selected, str) or selected not in self._providers:
            raise ProviderConfigurationError(
                "Unknown provider: {!r}".format(selected)
            )

        return self._providers[selected].chat(messages)
