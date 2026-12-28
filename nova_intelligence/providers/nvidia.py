"""Hosted NVIDIA NIM chat provider."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from .contracts import (
    ChatProvider,
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderProtocolError,
    validate_messages,
)
from .transport import MAX_TIMEOUT_SECONDS, post_json


class NVIDIAProvider(ChatProvider):
    """NVIDIA NIM provider using an environment-supplied API key."""

    REQUIRED_PERMISSIONS = frozenset({"llm:cloud"})

    DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"

    def __init__(
        self,
        model: str,
        api_key_env: str = "NVIDIA_API_KEY",
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 90.0,
    ):
        if not isinstance(model, str) or not model.strip():
            raise ProviderConfigurationError("A NVIDIA model name is required")

        if (
            not isinstance(api_key_env, str)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", api_key_env)
        ):
            raise ProviderConfigurationError("Invalid API key environment name")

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

        if not isinstance(base_url, str):
            raise ProviderConfigurationError("NVIDIA URL must be a string")

        parsed = urlsplit(base_url.strip())

        if (
            parsed.scheme.lower() != "https"
            or (parsed.hostname or "").lower() != "integrate.api.nvidia.com"
            or parsed.username
            or parsed.password
            or parsed.path.rstrip("/") != "/v1"
            or parsed.query
            or parsed.fragment
        ):
            raise ProviderConfigurationError(
                "NVIDIA endpoint must use the official HTTPS API origin and /v1 path"
            )

        self.model = model.strip()
        self.api_key_env = api_key_env
        self.base_url = "https://integrate.api.nvidia.com/v1"
        self.timeout = float(timeout)

    def chat(self, messages: Sequence[Mapping[str, Any]]) -> str:
        api_key = os.environ.get(self.api_key_env)

        if not isinstance(api_key, str) or not api_key.strip():
            raise ProviderConfigurationError(
                "NVIDIA API key environment variable is not configured"
            )

        # Python's own error for a header it can't send would hold the whole key.
        if not re.fullmatch(r"[!-~]+", api_key.strip()):
            raise ProviderConfigurationError(
                "The NVIDIA API key holds characters that no key has. Copy it again"
            )

        validated = validate_messages(messages)

        result = post_json(
            self.base_url + "/chat/completions",
            {
                "model": self.model,
                "messages": validated,
                "stream": False,
            },
            {"Authorization": "Bearer " + api_key.strip()},
            self.timeout,
        )

        choices = result.get("choices")

        if not isinstance(choices, list) or not choices:
            raise ProviderProtocolError(
                "NVIDIA response did not contain completion choices"
            )

        first = choices[0]

        if not isinstance(first, dict):
            raise ProviderProtocolError("NVIDIA returned an invalid choice")

        message = first.get("message")

        if not isinstance(message, dict):
            raise ProviderProtocolError(
                "NVIDIA response did not contain a message object"
            )

        content = message.get("content")

        if not isinstance(content, str) or not content.strip():
            raise ProviderProtocolError(
                "NVIDIA response did not contain valid assistant text"
            )

        return content
