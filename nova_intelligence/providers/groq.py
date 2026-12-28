"""Hosted Groq chat provider."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from typing import Any, Optional

from .contracts import (
    ChatProvider,
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderProtocolError,
    ProviderRateLimitError,
    completion_text,
    validate_messages,
)
from .transport import MAX_TIMEOUT_SECONDS, post_json
from .usage import DailyLimit

# A token is never shorter than a byte. The rest is what the provider adds itself.
OVERHEAD_TOKENS = 256


class GroqProvider(ChatProvider):
    """Groq provider using an environment-supplied API key and a daily limit.

    The limit isn't optional. The address is fixed, so the key can't be sent
    anywhere else.
    """

    REQUIRED_PERMISSIONS = frozenset({"llm:cloud"})

    BASE_URL = "https://api.groq.com/openai/v1"
    DEFAULT_MODEL = "openai/gpt-oss-120b"

    def __init__(
        self,
        limit: DailyLimit,
        model: str = DEFAULT_MODEL,
        api_key_env: str = "GROQ_API_KEY",
        timeout: float = 60.0,
        temperature: Optional[float] = None,
        max_answer_tokens: int = 4096,
    ):
        if not isinstance(limit, DailyLimit):
            raise ProviderConfigurationError("Groq needs a DailyLimit")
        if not isinstance(model, str) or not model.strip():
            raise ProviderConfigurationError("A Groq model name is required")
        if not isinstance(api_key_env, str) or not re.fullmatch(
                r"[A-Za-z_][A-Za-z0-9_]*", api_key_env):
            raise ProviderConfigurationError("Invalid API key environment name")
        if type(timeout) not in (int, float) or not 0 < timeout <= MAX_TIMEOUT_SECONDS:
            raise ProviderConfigurationError(
                "Timeout must be positive, finite and at most 300 seconds")
        if temperature is not None and (
                type(temperature) not in (int, float) or not 0 <= temperature <= 2):
            raise ProviderConfigurationError("Temperature must be from 0 to 2")
        if type(max_answer_tokens) is not int or max_answer_tokens < 1:
            raise ProviderConfigurationError("max_answer_tokens must be a positive number")

        self.limit = limit
        self.model = model.strip()
        self.api_key_env = api_key_env
        self.base_url = self.BASE_URL
        self.timeout = float(timeout)
        self.temperature = temperature
        self.max_answer_tokens = max_answer_tokens

    def chat(self, messages: Sequence[Mapping[str, Any]]) -> str:
        api_key = os.environ.get(self.api_key_env, "").strip()
        if not api_key:
            raise ProviderConfigurationError(
                "Groq API key environment variable is not configured")
        # Python's own error for a header it can't send would hold the whole key.
        if not re.fullmatch(r"[!-~]+", api_key):
            raise ProviderConfigurationError(
                "The Groq API key holds characters that no key has. Copy it again")

        validated = validate_messages(messages)
        body = {
            "model": self.model,
            "messages": validated,
            "stream": False,
            # Includes any hidden reasoning, so this is the most the answer can cost.
            "max_completion_tokens": self.max_answer_tokens,
        }
        if self.temperature is not None:
            body["temperature"] = self.temperature

        most = self.max_answer_tokens + OVERHEAD_TOKENS + sum(
            len(m["content"].encode("utf-8")) for m in validated)
        day = self.limit.reserve(most)
        try:
            result = post_json(self.BASE_URL + "/chat/completions", body,
                               {"Authorization": "Bearer " + api_key}, self.timeout)
        except ProviderConnectionError:  # it never fully got there
            self.limit.correct(day, most, 0, sent=False)
            raise
        except (ProviderAuthenticationError, ProviderRateLimitError):  # turned away
            self.limit.correct(day, most, 0)
            raise

        usage = result.get("usage")
        used = usage.get("total_tokens") if isinstance(usage, dict) else None
        if type(used) is int and used > 0:
            self.limit.correct(day, most, used)

        text = completion_text(result, "Groq")
        if result["choices"][0].get("finish_reason") == "length":
            raise ProviderProtocolError("Groq's answer was cut off at the token limit")
        return text
