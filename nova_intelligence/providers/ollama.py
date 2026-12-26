"""Local Ollama chat provider."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, Optional
from urllib.parse import urlsplit

from .contracts import (
    ChatProvider,
    ProviderConfigurationError,
    ProviderProtocolError,
    validate_messages,
)
from .transport import MAX_TIMEOUT_SECONDS, post_json


class OllamaProvider(ChatProvider):
    """Chat provider restricted to a local Ollama loopback endpoint."""

    REQUIRED_PERMISSIONS = frozenset()

    def __init__(
        self,
        model: str = "qwen2.5-coder:3b",
        base_url: str = "http://127.0.0.1:11434",
        timeout: float = 120.0,
        temperature: Optional[float] = None,
    ):
        if not isinstance(model, str) or not model.strip():
            raise ProviderConfigurationError("A model name is required")

        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
            or timeout > MAX_TIMEOUT_SECONDS
        ):
            raise ProviderConfigurationError(
                "Timeout must be positive, finite and at most 300 seconds"
            )

        if temperature is not None and (
            isinstance(temperature, bool)
            or not isinstance(temperature, (int, float))
            or not 0 <= temperature <= 2
        ):
            raise ProviderConfigurationError("Temperature must be between 0 and 2")

        if not isinstance(base_url, str):
            raise ProviderConfigurationError("Ollama URL must be a string")

        try:
            parsed = urlsplit(base_url.strip())
            hostname = parsed.hostname
            port = parsed.port
        except ValueError as exc:
            raise ProviderConfigurationError("Invalid Ollama URL or port") from exc

        if (
            parsed.scheme.lower() != "http"
            or (hostname or "").lower()
            not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username
            or parsed.password
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise ProviderConfigurationError(
                "Ollama must use an HTTP loopback URL without credentials or paths"
            )

        port = 11434 if port is None else port
        if not 1 <= port <= 65535:
            raise ProviderConfigurationError("Ollama port must be between 1 and 65535")

        self.model = model.strip()
        host = "[{}]".format(hostname) if ":" in hostname else hostname
        self.base_url = "http://{}:{}".format(host, port)
        self.timeout = float(timeout)
        # None keeps the model's own setting. 0 makes answers nearly repeatable.
        self.temperature = temperature

    def chat(self, messages: Sequence[Mapping[str, Any]]) -> str:
        validated = validate_messages(messages)

        body = {"model": self.model, "messages": validated, "stream": False}
        if self.temperature is not None:
            body["options"] = {"temperature": self.temperature}

        result = post_json(
            self.base_url + "/api/chat",
            body,
            {},
            self.timeout,
            use_environment_proxy=False,
        )

        message = result.get("message")

        if not isinstance(message, dict):
            raise ProviderProtocolError(
                "Ollama response did not contain a message object"
            )

        content = message.get("content")

        if not isinstance(content, str) or not content.strip():
            raise ProviderProtocolError(
                "Ollama response did not contain valid assistant text"
            )

        return content

