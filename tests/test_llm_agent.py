"""Tests for the NOVA LLM specialist agent."""

import unittest

from nova_intelligence.orchestration import (
    AgentRegistry,
    ExecutionContext,
    LLMAgent,
    Orchestrator,
    Task,
)
from nova_intelligence.providers import (
    ChatProvider,
    ProviderError,
    ProviderRouter,
)


class FakeProvider(ChatProvider):
    REQUIRED_PERMISSIONS = frozenset()
    def __init__(self, response="Test response", error=None):
        self.response = response
        self.error = error
        self.calls = 0

    def chat(self, messages):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.response


class CloudFakeProvider(FakeProvider):
    REQUIRED_PERMISSIONS = frozenset({"llm:cloud"})


class TestLLMAgent(unittest.TestCase):
    def setUp(self):
        self.local = FakeProvider("Local response")
        self.cloud = CloudFakeProvider("Cloud response")

        self.router = ProviderRouter(
            {
                "ollama": self.local,
                "nvidia": self.cloud,
            },
            default_provider="ollama",
        )

        self.agent = LLMAgent(self.router)
        self.registry = AgentRegistry()
        self.registry.register(self.agent)
        self.orchestrator = Orchestrator(self.registry)

        self.context = ExecutionContext(
            request_id="request-1",
            principal="test-user",
            permissions={"llm:chat"},
            metadata={},
        )

    def make_task(self, task_input=None):
        if task_input is None:
            task_input = {
                "messages": [
                    {"role": "user", "content": "Hello NOVA"}
                ]
            }

        return Task(
            task_id="task-1",
            agent="llm",
            input=task_input,
            metadata={},
        )

    def test_default_provider_is_used(self):
        result = self.orchestrator.execute(
            self.make_task(),
            self.context,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.output["response"], "Local response")
        self.assertEqual(result.output["provider"], "ollama")
        self.assertEqual(self.local.calls, 1)
        self.assertEqual(self.cloud.calls, 0)

    def test_explicit_provider_is_used(self):
        cloud_context = ExecutionContext(
            request_id="request-explicit-cloud",
            principal="test-user",
            permissions={"llm:chat", "llm:cloud"},
            metadata={},
        )

        result = self.orchestrator.execute(
            self.make_task({
                "messages": [
                    {"role": "user", "content": "Hello NOVA"}
                ],
                "provider": "nvidia",
            }),
            cloud_context,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.output["response"], "Cloud response")
        self.assertEqual(result.output["provider"], "nvidia")
        self.assertEqual(self.local.calls, 0)
        self.assertEqual(self.cloud.calls, 1)

    def test_missing_permission_blocks_provider_execution(self):
        context = ExecutionContext(
            request_id="request-2",
            principal="test-user",
            permissions=set(),
            metadata={},
        )

        result = self.orchestrator.execute(
            self.make_task(),
            context,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "PERMISSION_DENIED")
        self.assertEqual(self.local.calls, 0)

    def test_cloud_permission_is_required_even_when_provider_is_renamed(self):
        renamed_router = ProviderRouter(
            {"remote-model": self.cloud},
            default_provider="remote-model",
        )
        renamed_agent = LLMAgent(renamed_router)
        registry = AgentRegistry()
        registry.register(renamed_agent)
        orchestrator = Orchestrator(registry)

        result = orchestrator.execute(
            self.make_task(),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "PROVIDER_PERMISSION_DENIED")
        self.assertEqual(self.cloud.calls, 0)

    def test_cloud_default_provider_requires_permission(self):
        cloud_router = ProviderRouter(
            {"remote-model": self.cloud},
            default_provider="remote-model",
        )
        cloud_agent = LLMAgent(cloud_router)
        registry = AgentRegistry()
        registry.register(cloud_agent)
        orchestrator = Orchestrator(registry)

        result = orchestrator.execute(self.make_task(), self.context)

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "PROVIDER_PERMISSION_DENIED")
        self.assertEqual(self.cloud.calls, 0)

    def test_cloud_provider_requires_separate_permission(self):
        result = self.orchestrator.execute(
            self.make_task({
                "messages": [
                    {"role": "user", "content": "Hello NOVA"}
                ],
                "provider": "nvidia",
            }),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "PROVIDER_PERMISSION_DENIED")
        self.assertEqual(self.cloud.calls, 0)

    def test_cloud_provider_runs_with_explicit_permission(self):
        context = ExecutionContext(
            request_id="request-cloud",
            principal="test-user",
            permissions={"llm:chat", "llm:cloud"},
            metadata={},
        )

        result = self.orchestrator.execute(
            self.make_task({
                "messages": [
                    {"role": "user", "content": "Hello NOVA"}
                ],
                "provider": "nvidia",
            }),
            context,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.output["provider"], "nvidia")
        self.assertEqual(self.cloud.calls, 1)

    def test_invalid_messages_are_rejected(self):
        result = self.orchestrator.execute(
            self.make_task({"messages": "not a message list"}),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "INVALID_TASK_INPUT")
        self.assertEqual(self.local.calls, 0)

    def test_unknown_provider_is_rejected(self):
        result = self.orchestrator.execute(
            self.make_task({
                "messages": [
                    {"role": "user", "content": "Hello NOVA"}
                ],
                "provider": "unknown",
            }),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(
            result.error_code,
            "PROVIDER_CONFIGURATION_ERROR",
        )
        self.assertEqual(self.local.calls, 0)
        self.assertEqual(self.cloud.calls, 0)

    def test_provider_failure_is_sanitised(self):
        self.local.error = ProviderError(
            "Sensitive internal provider detail"
        )

        result = self.orchestrator.execute(
            self.make_task(),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "PROVIDER_REQUEST_FAILED")
        self.assertNotIn(
            "Sensitive internal provider detail",
            result.error_message,
        )

    def test_provider_failure_does_not_trigger_cloud_fallback(self):
        self.local.error = ProviderError("Local provider unavailable")

        result = self.orchestrator.execute(
            self.make_task(),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(self.local.calls, 1)
        self.assertEqual(self.cloud.calls, 0)

    def test_empty_provider_response_is_rejected(self):
        self.local.response = "   "

        result = self.orchestrator.execute(
            self.make_task(),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(
            result.error_code,
            "INVALID_PROVIDER_RESPONSE",
        )

    def test_non_router_constructor_argument_is_rejected(self):
        with self.assertRaises(TypeError):
            LLMAgent(object())


if __name__ == "__main__":
    unittest.main()


