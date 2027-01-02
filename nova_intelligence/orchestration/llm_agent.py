"""LLM-backed specialist agent using NOVA's shared provider router."""

from nova_intelligence.providers import (
    ProviderAnswerCutOff,
    ProviderAuthenticationError,
    ProviderBudgetReached,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderContentRefused,
    ProviderError,
    ProviderLimitReached,
    ProviderNotApproved,
    ProviderNotLocalError,
    ProviderRateLimitError,
    ProviderRouter,
    ProviderTimeoutError,
    validate_messages,
)
from nova_intelligence.providers.router import CLOUD_PERMISSION

from .agent import Agent
from .contracts import ExecutionContext, ExecutionResult, Task


# Failures that need nothing but a name of their own. The first that fits is used.
FAILURES = (
    (ProviderAuthenticationError, "PROVIDER_KEY_REFUSED", "The provider refused NOVA's key"),
    (ProviderRateLimitError, "PROVIDER_RATE_LIMITED", "The provider gets too many requests"),
    (ProviderBudgetReached, "PROVIDER_BUDGET_REACHED",
     "The spending limit set at the provider is reached"),
    (ProviderContentRefused, "PROVIDER_CONTENT_REFUSED",
     "The provider's own filter refused the text or the answer"),
    (ProviderNotApproved, "PROVIDER_NOT_APPROVED",
     "Nobody approved this exact request, so nothing was sent"),
    (ProviderAnswerCutOff, "ANSWER_CUT_OFF", "The answer was cut off at the token limit"),
    (ProviderError, "PROVIDER_REQUEST_FAILED", "The language model request failed"),
)


class InputTooLong(ValueError):
    """The task input is valid but too long for the model."""


class UnusableAnswer(Exception):
    """The model answered, but the agent's rules don't allow the answer."""

    def __init__(self, error_code, error_message):
        super().__init__(error_message)
        self.error_code, self.error_message = error_code, error_message


class LLMAgent(Agent):
    """Executes validated chat tasks through an explicitly configured router."""

    NAME = "llm"
    REQUIRED_PERMISSIONS = frozenset({"llm:chat"})
    LOCAL_ONLY = False  # True: Guardian refuses to send its input to a cloud provider
    TIME_LIMIT = 150.0  # above the providers' default timeouts (at most 120)

    def __init__(self, router):
        if not isinstance(router, ProviderRouter):
            raise TypeError("router must be a ProviderRouter")
        self.router = router
        self.busy_group = router

    def build_messages(self, task_input):
        """Return the conversation to send. Raise ValueError if the input is invalid."""
        return task_input.get("messages")

    def read_answer(self, response):
        """Return extra output taken from the answer. Raise UnusableAnswer to refuse it."""
        return {}

    def destination(self, task):
        """Return ``(provider, whether it is a cloud one)`` for the task log, or None if
        no such provider exists, so nothing can be sent."""
        provider = task.input.get("provider")
        try:
            needs = self.router.required_permissions_for(provider)
        except (ProviderConfigurationError, TypeError):
            return None
        return (self.router.default_provider if provider is None else provider,
                CLOUD_PERMISSION in needs)

    def execute(self, task, context):
        if not isinstance(task, Task):
            raise TypeError("task must be a Task")
        if not isinstance(context, ExecutionContext):
            raise TypeError("context must be an ExecutionContext")
        if task.agent != self.NAME:
            raise ValueError("Task is assigned to another agent")

        provider = task.input.get("provider")

        try:
            validated_messages = validate_messages(self.build_messages(task.input))
        except InputTooLong:
            return ExecutionResult(
                task_id=task.task_id,
                agent=self.NAME,
                success=False,
                error_code="INPUT_TOO_LONG",
                error_message="The task input is too long for the model",
            )
        except (TypeError, ValueError):
            return ExecutionResult(
                task_id=task.task_id,
                agent=self.NAME,
                success=False,
                error_code="INVALID_TASK_INPUT",
                error_message="The task input is invalid",
            )

        if provider is not None and (
            not isinstance(provider, str) or not provider.strip()
        ):
            return ExecutionResult(
                task_id=task.task_id,
                agent=self.NAME,
                success=False,
                error_code="INVALID_PROVIDER_SELECTION",
                error_message="The requested provider selection is invalid",
            )

        selected_provider = (
            self.router.default_provider if provider is None else provider
        )

        try:
            provider_permissions = self.router.required_permissions_for(
                selected_provider
            )
        except ProviderConfigurationError:
            return ExecutionResult(
                task_id=task.task_id,
                agent=self.NAME,
                success=False,
                error_code="PROVIDER_CONFIGURATION_ERROR",
                error_message="The requested provider is unavailable",
            )

        if not provider_permissions.issubset(context.permissions):
            return ExecutionResult(
                task_id=task.task_id,
                agent=self.NAME,
                success=False,
                error_code="PROVIDER_PERMISSION_DENIED",
                error_message="The selected provider was not authorised",
            )

        try:
            response = self.router.chat(
                validated_messages,
                provider=provider,
            )
        except ProviderNotLocalError:
            return ExecutionResult(
                task_id=task.task_id,
                agent=self.NAME,
                success=False,
                error_code="PROVIDER_NOT_LOCAL",
                error_message="The model does not run on this computer, so nothing was sent",
            )
        except ProviderConfigurationError:
            return ExecutionResult(
                task_id=task.task_id,
                agent=self.NAME,
                success=False,
                error_code="PROVIDER_CONFIGURATION_ERROR",
                error_message="The requested provider is unavailable",
            )
        except ProviderLimitReached as exc:
            return ExecutionResult(
                task_id=task.task_id,
                agent=self.NAME,
                success=False,
                error_code="PROVIDER_LIMIT_REACHED",
                error_message=str(exc),
            )
        except ProviderTimeoutError:
            return ExecutionResult(
                task_id=task.task_id,
                agent=self.NAME,
                success=False,
                error_code="PROVIDER_TIMEOUT",
                error_message="The language model did not answer in time",
            )
        except ProviderConnectionError:
            return ExecutionResult(
                task_id=task.task_id,
                agent=self.NAME,
                success=False,
                error_code="PROVIDER_UNREACHABLE",
                error_message="The language model could not be reached",
            )
        except ProviderError as exc:
            code, message = next(found for kind, *found in FAILURES if isinstance(exc, kind))
            return ExecutionResult(
                task_id=task.task_id,
                agent=self.NAME,
                success=False,
                error_code=code,
                error_message=message,
            )

        if not isinstance(response, str) or not response.strip():
            return ExecutionResult(
                task_id=task.task_id,
                agent=self.NAME,
                success=False,
                error_code="INVALID_PROVIDER_RESPONSE",
                error_message="The provider returned an invalid response",
            )

        try:
            extra = self.read_answer(response)
        except UnusableAnswer as exc:
            return ExecutionResult(
                task_id=task.task_id,
                agent=self.NAME,
                success=False,
                error_code=exc.error_code,
                error_message=exc.error_message,
            )

        return ExecutionResult(
            task_id=task.task_id,
            agent=self.NAME,
            success=True,
            output={
                "response": response,
                "provider": selected_provider,
                **extra,
            },
        )

