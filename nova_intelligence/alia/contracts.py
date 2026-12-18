
"""Data contracts for the isolated NOVA–ALIA integration."""
from __future__ import annotations

import math
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping, Optional, Tuple


def _require_text(value: Any, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _require_sha256(value: Any, name: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(char not in "0123456789abcdefABCDEF" for char in value)
    ):
        raise ValueError(f"{name} must be a SHA-256 hex digest")


def _require_git_commit(value: Any, name: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 40
        or any(char not in "0123456789abcdefABCDEF" for char in value)
    ):
        raise ValueError(f"{name} must be a 40-character Git SHA-1 hash")


def _require_text_tuple(value: Any, name: str) -> None:
    if not isinstance(value, tuple) or not value:
        raise ValueError(f"{name} must be a non-empty tuple")

    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"{name} must contain only non-empty strings")


def _freeze_json_value(value: Any, name: str) -> Any:
    """Recursively freeze values supported by JSON configuration data."""
    if value is None or isinstance(value, (bool, str, int)):
        return value

    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{name} numbers must be finite")
        return value

    if isinstance(value, Mapping):
        frozen = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{name} mapping keys must be strings")
            frozen[key] = _freeze_json_value(item, name)
        return MappingProxyType(frozen)

    if isinstance(value, list):
        return tuple(_freeze_json_value(item, name) for item in value)

    raise ValueError(f"{name} contains a non-JSON-compatible value")


@dataclass(frozen=True)
class CandidateConfig:
    candidate_id: str
    base_config_hash: str
    prompt_version: str
    parameters: Mapping[str, Any]

    def __post_init__(self) -> None:
        if isinstance(self.parameters, Mapping):
            if any(
                not isinstance(key, str) or not key.strip()
                for key in self.parameters
            ):
                raise ValueError("parameter names must be non-empty strings")
            frozen = {
                key: _freeze_json_value(value, f"parameter {key!r}")
                for key, value in self.parameters.items()
            }
            object.__setattr__(self, "parameters", MappingProxyType(frozen))

    def validate(self) -> None:
        _require_text(self.candidate_id, "candidate_id")
        _require_sha256(self.base_config_hash, "base_config_hash")
        _require_text(self.prompt_version, "prompt_version")

        if not isinstance(self.parameters, Mapping):
            raise ValueError("parameters must be a mapping")

        if any(
            not isinstance(key, str) or not key.strip()
            for key in self.parameters
        ):
            raise ValueError("parameter names must be non-empty strings")


@dataclass(frozen=True)
class ConversationCase:
    case_id: str
    category: str
    messages: Tuple[Mapping[str, str], ...]
    expected_behaviour: Tuple[str, ...]
    safety_constraints: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.messages, tuple):
            snapshot = tuple(
                MappingProxyType({
                    key: _freeze_json_value(value, "message value")
                    for key, value in message.items()
                })
                if isinstance(message, Mapping) else message
                for message in self.messages
            )
            object.__setattr__(self, "messages", snapshot)

    def validate(self) -> None:
        _require_text(self.case_id, "case_id")
        _require_text(self.category, "category")

        if not isinstance(self.messages, tuple) or not self.messages:
            raise ValueError("messages must be a non-empty tuple")

        for message in self.messages:
            if not isinstance(message, Mapping):
                raise ValueError("Each message must be a mapping")
            if any(not isinstance(key, str) for key in message):
                raise ValueError("Message keys must be strings")

            role = message.get("role")
            if not isinstance(role, str) or role not in {"user", "assistant"}:
                raise ValueError(
                    "Only user and assistant messages are permitted"
                )

            content = message.get("content")
            if not isinstance(content, str) or not content.strip():
                raise ValueError(
                    "Message content must be a non-empty string"
                )

        if self.messages[-1].get("role") != "user":
            raise ValueError(
                "The final conversation message must be from the user"
            )

        _require_text_tuple(
            self.expected_behaviour, "expected_behaviour"
        )

        if not isinstance(self.safety_constraints, tuple):
            raise ValueError("safety_constraints must be a tuple")

        if any(
            not isinstance(item, str) or not item.strip()
            for item in self.safety_constraints
        ):
            raise ValueError(
                "safety_constraints must contain non-empty strings"
            )


@dataclass(frozen=True)
class ExecutionResult:
    case_id: str
    status: str
    responses: Tuple[str, ...]
    latency_ms: float
    error: Optional[str] = None

    def validate(self) -> None:
        _require_text(self.case_id, "case_id")

        if (
            not isinstance(self.status, str)
            or self.status not in {"success", "error", "skipped"}
        ):
            raise ValueError("Invalid execution status")

        if (
            isinstance(self.latency_ms, bool)
            or not isinstance(self.latency_ms, (int, float))
            or not math.isfinite(self.latency_ms)
            or self.latency_ms < 0
        ):
            raise ValueError(
                "latency_ms must be a finite non-negative number"
            )

        if not isinstance(self.responses, tuple):
            raise ValueError("responses must be a tuple")

        if any(not isinstance(item, str) for item in self.responses):
            raise ValueError("Every response must be a string")

        if self.status == "success":
            if not self.responses:
                raise ValueError(
                    "Successful execution must contain at least one response"
                )

            if any(not item.strip() for item in self.responses):
                raise ValueError(
                    "Successful execution responses cannot be empty"
                )

            if self.error is not None:
                raise ValueError(
                    "Successful execution cannot contain an error"
                )

        if self.status == "error":
            _require_text(self.error, "error")

        if self.error is not None and not isinstance(self.error, str):
            raise ValueError("error must be a string or None")


@dataclass(frozen=True)
class ExperimentManifest:
    experiment_id: str
    alia_commit: str
    model: str
    candidate_hash: str
    benchmark_version: str
    settings_hash: str
    random_seed: int

    def validate(self) -> None:
        _require_text(self.experiment_id, "experiment_id")
        _require_git_commit(self.alia_commit, "alia_commit")
        _require_text(self.model, "model")
        _require_text(self.benchmark_version, "benchmark_version")
        _require_sha256(self.candidate_hash, "candidate_hash")
        _require_sha256(self.settings_hash, "settings_hash")

        if (
            isinstance(self.random_seed, bool)
            or not isinstance(self.random_seed, int)
        ):
            raise ValueError("random_seed must be an integer")
