"""Specialist-agent adapter for the isolated ALIA personal assistant."""

import re

from nova_intelligence.alia.client import (
    ALIAAuthenticationError,
    ALIAClientError,
    ALIAHTTPClient,
    ALIAMessageLimitError,
    ALIAProtocolError,
    ALIATimeoutError,
)
from .agent import Agent
from .contracts import ExecutionContext, ExecutionResult, Task


# ALIA acts on these chat messages itself, without its model: they save, change or
# list memories. Copied from ALIA's alia/memory/commands.py, so update both together.
_MEMORY_LISTS = ("what do you remember", "show my memories", "list my memories")
_MEMORY_CHANGES = (
    re.compile(
        r"^update\s+memory\s+#?(\d+)\s*(?::|\bto\b\s*:?|-)\s*(.*)$",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"^(update|edit|change|modify|correct|delete|remove|erase|forget)"
        r"\s+(my\s+)?memor(y|ies)\b",
        re.IGNORECASE,
    ),
)


def is_memory_command(text):
    """Return whether ALIA would treat this message as a memory command."""
    text = text.strip()
    lower = text.lower()
    return (
        lower.startswith("remember that ")
        or lower.rstrip("?") in _MEMORY_LISTS
        or any(pattern.match(text) for pattern in _MEMORY_CHANGES)
    )


class ALIAAgent(Agent):
    """Routes authorised chat tasks through an existing ALIA HTTP client.

    The caller owns client authentication and lifecycle management.

    Memory commands also need ``alia:memory``. Ordinary chat does not, and ALIA
    may use its saved memories when it answers.
    """

    NAME = "alia"
    REQUIRED_PERMISSIONS = frozenset({"alia:chat"})
    TIME_LIMIT = 220.0  # above ALIAHTTPClient.DEFAULT_TIMEOUT
    MEMORY_PERMISSION = "alia:memory"

    def __init__(self, client):
        if not isinstance(client, ALIAHTTPClient):
            raise TypeError("client must be an ALIAHTTPClient")
        self.client = client

    def _failure(self, task, error_code, message):
        return ExecutionResult(
            task_id=task.task_id,
            agent=self.NAME,
            success=False,
            error_code=error_code,
            error_message=message,
        )

    def execute(self, task, context):
        if not isinstance(task, Task):
            raise TypeError("task must be a Task")
        if not isinstance(context, ExecutionContext):
            raise TypeError("context must be an ExecutionContext")
        if task.agent != self.NAME:
            raise ValueError("task is not assigned to the ALIA agent")

        if not self.REQUIRED_PERMISSIONS.issubset(context.permissions):
            return self._failure(
                task,
                "PERMISSION_DENIED",
                "The request is not authorised to use ALIA chat.",
            )

        try:
            messages = ALIAHTTPClient._validate_messages(
                task.input.get("messages")
            )
        except ALIAMessageLimitError as exc:
            return self._failure(task, "INVALID_TASK_INPUT", f"{exc}.")
        except (TypeError, ValueError):
            return self._failure(
                task,
                "INVALID_TASK_INPUT",
                "The ALIA chat messages are invalid.",
            )

        # ALIA only looks for a command in the last message.
        if (
            self.MEMORY_PERMISSION not in context.permissions
            and is_memory_command(messages[-1]["content"])
        ):
            return self._failure(
                task,
                "PERMISSION_DENIED",
                "ALIA memory commands need the alia:memory permission.",
            )

        try:
            response = self.client.chat(messages)
        except ALIAAuthenticationError:
            return self._failure(
                task,
                "ALIA_AUTHENTICATION_FAILED",
                "ALIA authentication failed.",
            )
        except ALIAProtocolError:
            return self._failure(
                task,
                "ALIA_PROTOCOL_ERROR",
                "ALIA returned an invalid response.",
            )
        except ALIATimeoutError:
            return self._failure(
                task,
                "ALIA_TIMEOUT",
                "ALIA did not answer in time.",
            )
        except ALIAClientError:
            return self._failure(
                task,
                "ALIA_REQUEST_FAILED",
                "The ALIA request could not be completed.",
            )

        if not isinstance(response, str) or not response.strip():
            return self._failure(
                task,
                "INVALID_ALIA_RESPONSE",
                "ALIA returned an empty or invalid response.",
            )

        return ExecutionResult(
            task_id=task.task_id,
            agent=self.NAME,
            success=True,
            output={
                "response": response,
                "service": "alia",
            },
        )
