"""Shared contracts and errors for NOVA language-model providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any


MAX_MESSAGES = 100
MAX_MESSAGE_BYTES = 1024 * 1024
MAX_TOTAL_MESSAGE_BYTES = 2 * 1024 * 1024

ALLOWED_ROLES = frozenset({"system", "user", "assistant"})


class ProviderError(Exception):
    """Base exception for provider failures."""


class ProviderConfigurationError(ProviderError):
    """Provider configuration is missing or invalid."""


class ProviderNotLocalError(ProviderConfigurationError):
    """The model would run on someone else's computer. Nothing was sent to it."""


class ProviderAuthenticationError(ProviderError):
    """Provider rejected the supplied credentials."""


class ProviderRateLimitError(ProviderError):
    """Provider rate limit was reached."""


class ProviderLimitReached(ProviderError):
    """The daily limit set for this provider doesn't allow the request. Nothing was sent."""


class ProviderBudgetReached(ProviderError):
    """The provider itself refused, because a spending limit set there is reached."""


class ProviderContentRefused(ProviderError):
    """The provider's own filter refused the text or the answer."""


class ProviderNotApproved(ProviderError):
    """Nobody has just approved this exact request. Nothing was sent."""


class ProviderTimeoutError(ProviderError):
    """Provider request timed out."""


class ProviderConnectionError(ProviderError):
    """The request never fully reached the provider, so it is safe to send again."""


class ProviderHTTPError(ProviderError):
    """Provider returned an unsuccessful HTTP status."""

    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__("Provider returned HTTP {}: {}".format(status, message))


class ProviderProtocolError(ProviderError):
    """Provider returned an invalid or unexpected response."""


class ProviderAnswerCutOff(ProviderProtocolError):
    """The answer reached the token limit before its end."""


def validate_messages(
    messages: Sequence[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Validate and copy a conversation before sending it to a provider."""

    if (
        isinstance(messages, (str, bytes))
        or not isinstance(messages, Sequence)
        or not messages
    ):
        raise ValueError("messages must be a non-empty sequence")

    if len(messages) > MAX_MESSAGES:
        raise ValueError("Conversation exceeds the permitted message count")

    validated = []
    total_bytes = 0

    for message in messages:
        if not isinstance(message, Mapping):
            raise ValueError("Every message must be a mapping")

        role = message.get("role")
        content = message.get("content")

        if not isinstance(role, str) or role not in ALLOWED_ROLES:
            raise ValueError("Unsupported conversation role")

        if not isinstance(content, str) or not content.strip():
            raise ValueError("Every message must have non-empty string content")

        content_bytes = len(content.encode("utf-8"))

        if content_bytes > MAX_MESSAGE_BYTES:
            raise ValueError("A message exceeds the permitted size")

        total_bytes += content_bytes

        if total_bytes > MAX_TOTAL_MESSAGE_BYTES:
            raise ValueError("Conversation exceeds the permitted total size")

        validated.append({"role": role, "content": content})

    if validated[-1]["role"] != "user":
        raise ValueError("The final conversation message must be from the user")

    return validated


def completion_text(result: Mapping[str, Any], name: str) -> str:
    """Return the text of a chat completion in OpenAI's format."""
    choices = result.get("choices")

    if not isinstance(choices, list) or not choices:
        raise ProviderProtocolError(
            "{} response did not contain completion choices".format(name)
        )

    first = choices[0]

    if not isinstance(first, dict):
        raise ProviderProtocolError("{} returned an invalid choice".format(name))

    message = first.get("message")

    if not isinstance(message, dict):
        raise ProviderProtocolError(
            "{} response did not contain a message object".format(name)
        )

    content = message.get("content")

    if not isinstance(content, str) or not content.strip():
        raise ProviderProtocolError(
            "{} response did not contain valid assistant text".format(name)
        )

    return content


class ChatProvider(ABC):
    """Common synchronous interface implemented by every chat provider.

    Every concrete provider must declare REQUIRED_PERMISSIONS directly
    on its class as a frozenset of additional authorisation permissions.
    An empty frozenset means the provider declares no additional
    permissions beyond those required by its agent.
    """

    REQUIRED_PERMISSIONS = None

    @abstractmethod
    def chat(self, messages: Sequence[Mapping[str, Any]]) -> str:
        """Return the assistant's text response."""
        raise NotImplementedError
