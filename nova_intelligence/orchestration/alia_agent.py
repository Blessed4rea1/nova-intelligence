"""Specialist-agent adapter for the isolated ALIA personal assistant."""

from nova_intelligence.alia.client import (
    ALIAAuthenticationError,
    ALIAClientError,
    ALIAHTTPClient,
    ALIAProtocolError,
)
from .agent import Agent
from .contracts import ExecutionContext, ExecutionResult, Task


class ALIAAgent(Agent):
    """Routes authorised chat tasks through an existing ALIA HTTP client.

    The caller owns client authentication and lifecycle management.
    """

    NAME = "alia"
    REQUIRED_PERMISSIONS = frozenset({"alia:chat"})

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
        except (TypeError, ValueError):
            return self._failure(
                task,
                "INVALID_TASK_INPUT",
                "The ALIA chat messages are invalid.",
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
