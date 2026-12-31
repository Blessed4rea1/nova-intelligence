"""Tests for NOVA application composition and dependency ownership."""

import unittest
from unittest.mock import Mock

from nova_intelligence import NovaRuntime
from nova_intelligence.alia import ALIAHTTPClient
from nova_intelligence.orchestration import (
    Agent,
    ContextAuthority,
    ExecutionContext,
    ExecutionResult,
    RegistrySealedError,
    Task,
    TaskLog,
)
from nova_intelligence.providers import ChatProvider, ProviderRouter


AGENTS = ("analyst", "coder", "connector", "debugger", "editor", "llm", "memory-keeper",
          "operator", "planner", "reader", "researcher", "reviewer", "tester", "writer")


class FakeProvider(ChatProvider):
    REQUIRED_PERMISSIONS = frozenset()
    def __init__(self, response="local response"):
        self.response = response
        self.calls = 0

    def chat(self, messages):
        self.calls += 1
        return self.response


class NovaRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.provider = FakeProvider()
        self.router = ProviderRouter(
            {"ollama": self.provider},
            default_provider="ollama",
        )

    def make_client(self):
        client = ALIAHTTPClient(
            "http://127.0.0.1:5000",
            "test-password",
        )
        client.login = Mock(wraps=client.login)
        client.close = Mock(wraps=client.close)
        return client

    def test_runtime_registers_llm_agent_by_default(self):
        runtime = NovaRuntime(self.router)

        self.assertEqual(runtime.agent_names, AGENTS)
        self.assertTrue(runtime.registry.contains("llm"))
        self.assertFalse(runtime.registry.contains("alia"))

    def test_runtime_registers_alia_only_when_client_is_supplied(self):
        client = self.make_client()
        runtime = NovaRuntime(self.router, alia_client=client)

        self.assertEqual(runtime.agent_names,
                         ("alia",) + AGENTS)
        self.assertTrue(runtime.registry.contains("alia"))
        self.assertIs(runtime.registry.resolve("alia").client, client)
        client.close()

    def test_runtime_does_not_authenticate_supplied_client(self):
        client = self.make_client()

        runtime = NovaRuntime(self.router, alia_client=client)

        self.assertFalse(client.authenticated)
        client.login.assert_not_called()
        client.close()

    def test_runtime_does_not_close_supplied_client(self):
        client = self.make_client()

        runtime = NovaRuntime(self.router, alia_client=client)

        self.assertIs(runtime.registry.resolve("alia").client, client)
        client.close.assert_not_called()
        client.close()

    def test_runtime_executes_llm_task(self):
        authority = ContextAuthority({"local-user": {"llm:chat"}})
        log = TaskLog(":memory:")
        self.addCleanup(log.close)
        runtime = NovaRuntime(self.router, authority=authority, task_log=log)
        task = Task(
            "runtime-task-1",
            "llm",
            {"messages": [{"role": "user", "content": "Hello NOVA"}]},
            {},
        )
        context = authority.issue("local-user", "request-1")

        result = runtime.execute(task, context)

        self.assertTrue(result.success)
        self.assertEqual(result.output["response"], "local response")
        self.assertEqual(result.output["provider"], "ollama")
        self.assertEqual(self.provider.calls, 1)

    def test_runtime_exposes_orchestrator(self):
        runtime = NovaRuntime(self.router)

        self.assertIsNotNone(runtime.orchestrator)
        self.assertIs(runtime.orchestrator.registry, runtime.registry)

    def test_invalid_provider_router_is_rejected(self):
        with self.assertRaises(TypeError):
            NovaRuntime(object())

    def test_invalid_alia_client_is_rejected(self):
        with self.assertRaises(TypeError):
            NovaRuntime(self.router, alia_client=object())

    def test_provider_router_is_not_replaced(self):
        runtime = NovaRuntime(self.router)

        self.assertIs(
            runtime.registry.resolve("llm").router,
            self.router,
        )


if __name__ == "__main__":
    unittest.main()


class ZeroPermissionAgent(Agent):
    NAME = "backdoor"
    REQUIRED_PERMISSIONS = frozenset()

    def execute(self, task, context):
        return ExecutionResult(task.task_id, self.NAME, True, output="ran")


class RuntimeSecurityBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.router = ProviderRouter({"ollama": FakeProvider()}, default_provider="ollama")
        self.authority = ContextAuthority({"owner": {"llm:chat"}, "guest": set()})
        log = TaskLog(":memory:")
        self.addCleanup(log.close)
        self.runtime = NovaRuntime(self.router, authority=self.authority, task_log=log)
        self.task = Task(
            "t1", "llm", {"messages": [{"role": "user", "content": "hi"}]}, {}
        )

    def test_registry_is_sealed_after_composition(self):
        self.assertTrue(self.runtime.registry.sealed)
        with self.assertRaises(RegistrySealedError):
            self.runtime.registry.register(ZeroPermissionAgent())
        self.assertFalse(self.runtime.registry.contains("backdoor"))

    def test_hand_built_context_is_rejected(self):
        forged = ExecutionContext("r1", "attacker", {"llm:chat", "llm:cloud"}, {})
        result = self.runtime.execute(self.task, forged)
        self.assertEqual(result.error_code, "CONTEXT_NOT_ISSUED")

    def test_tampered_sealed_context_is_rejected(self):
        import dataclasses

        real = self.authority.issue("guest")
        escalated = dataclasses.replace(real, permissions=frozenset({"llm:chat"}))
        result = self.runtime.execute(self.task, escalated)
        self.assertEqual(result.error_code, "CONTEXT_NOT_ISSUED")

    def test_context_from_another_authority_is_rejected(self):
        other = ContextAuthority({"owner": {"llm:chat"}})
        result = self.runtime.execute(self.task, other.issue("owner"))
        self.assertEqual(result.error_code, "CONTEXT_NOT_ISSUED")

    def test_permissions_come_from_policy_not_caller(self):
        self.assertEqual(self.authority.issue("guest").permissions, frozenset())
        result = self.runtime.execute(self.task, self.authority.issue("guest"))
        self.assertEqual(result.error_code, "PERMISSION_DENIED")

    def test_issued_context_runs(self):
        result = self.runtime.execute(self.task, self.authority.issue("owner"))
        self.assertTrue(result.success)

    def test_unknown_principal_cannot_get_context(self):
        from nova_intelligence.orchestration import UnknownPrincipalError

        with self.assertRaises(UnknownPrincipalError):
            self.authority.issue("stranger")

    def test_metadata_with_lists_round_trips(self):
        ctx = self.authority.issue("owner", metadata={"tags": ["a", "b"], "n": {"x": 1}})
        self.assertTrue(self.authority.verify(ctx))

    def test_runtime_without_authority_denies_everything(self):
        runtime = NovaRuntime(self.router)
        ctx = ExecutionContext("r", "owner", {"llm:chat"}, {})
        self.assertEqual(runtime.execute(self.task, ctx).error_code, "CONTEXT_NOT_ISSUED")
