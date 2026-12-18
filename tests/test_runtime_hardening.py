"""Additional runtime composition and permission validation tests."""

import unittest

from nova_intelligence import NovaRuntime
from nova_intelligence.orchestration import (
    Agent,
    AgentRegistry,
    ContextAuthority,
    ExecutionContext,
    ExecutionResult,
    Task,
)
from nova_intelligence.providers import ChatProvider, ProviderRouter


class FakeProvider(ChatProvider):
    REQUIRED_PERMISSIONS = frozenset()
    def chat(self, messages):
        return "test response"


class InvalidPermissionAgent(Agent):
    NAME = "invalid-permission-agent"
    REQUIRED_PERMISSIONS = {" llm:chat "}

    def execute(self, task, context):
        return ExecutionResult(
            task_id=task.task_id,
            agent=task.agent,
            success=True,
            output={},
        )


class OversizedPermissionAgent(Agent):
    NAME = "oversized-permission-agent"
    REQUIRED_PERMISSIONS = {"p" * 257}

    def execute(self, task, context):
        return ExecutionResult(
            task_id=task.task_id,
            agent=task.agent,
            success=True,
            output={},
        )


class RuntimeHardeningTests(unittest.TestCase):
    def setUp(self):
        provider = FakeProvider()
        self.router = ProviderRouter(
            {"ollama": provider},
            default_provider="ollama",
        )

    def test_runtime_rejects_llm_task_without_permission(self):
        authority = ContextAuthority({"test-user": set()})
        runtime = NovaRuntime(self.router, authority=authority)
        task = Task(
            "permission-test",
            "llm",
            {"messages": [{"role": "user", "content": "Hello"}]},
            {},
        )
        context = authority.issue("test-user", "request-permission-test")

        result = runtime.execute(task, context)

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "PERMISSION_DENIED")

    def test_registry_rejects_permission_with_surrounding_whitespace(self):
        registry = AgentRegistry()

        with self.assertRaises(ValueError):
            registry.register(InvalidPermissionAgent())

    def test_registry_rejects_permission_longer_than_256_characters(self):
        registry = AgentRegistry()

        with self.assertRaises(ValueError):
            registry.register(OversizedPermissionAgent())


if __name__ == "__main__":
    unittest.main()
