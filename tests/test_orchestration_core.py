import unittest

from nova_intelligence.orchestration import (
    Agent,
    AgentRegistry,
    ExecutionContext,
    ExecutionResult,
    Orchestrator,
    Task,
)


class EchoAgent(Agent):
    NAME = "echo"
    REQUIRED_PERMISSIONS = frozenset({"task:execute"})

    def execute(self, task, context):
        return ExecutionResult(
            task.task_id, self.NAME, True, {"received": task.input["value"]}
        )


class RaisingAgent(Agent):
    NAME = "raising"

    def execute(self, task, context):
        raise RuntimeError("sensitive internal detail")


class InvalidResultAgent(Agent):
    NAME = "invalid"

    def execute(self, task, context):
        return {"success": True}


class MismatchedAgent(Agent):
    NAME = "mismatch"

    def execute(self, task, context):
        return ExecutionResult("another-task", self.NAME, True, {})


class TestAgentRegistry(unittest.TestCase):
    def setUp(self):
        self.registry = AgentRegistry()

    def test_register_and_resolve(self):
        agent = EchoAgent()
        self.assertEqual(self.registry.register(agent), "echo")
        self.assertIs(self.registry.resolve("echo"), agent)

    def test_duplicate_registration_rejected(self):
        self.registry.register(EchoAgent())
        with self.assertRaises(ValueError):
            self.registry.register(EchoAgent())

    def test_non_agent_rejected(self):
        with self.assertRaises(TypeError):
            self.registry.register(object())

    def test_invalid_name_rejected(self):
        class InvalidAgent(Agent):
            NAME = " "

            def execute(self, task, context):
                raise NotImplementedError

        with self.assertRaises(ValueError):
            self.registry.register(InvalidAgent())

    def test_registry_view_is_immutable(self):
        self.registry.register(EchoAgent())
        with self.assertRaises(TypeError):
            self.registry.agents["other"] = EchoAgent()

    def test_names_are_sorted(self):
        class ZebraAgent(Agent):
            NAME = "zebra"

            def execute(self, task, context):
                raise NotImplementedError

        self.registry.register(ZebraAgent())
        self.registry.register(EchoAgent())
        self.assertEqual(self.registry.names, ("echo", "zebra"))


class TestOrchestrator(unittest.TestCase):
    def setUp(self):
        self.registry = AgentRegistry()
        self.registry.register(EchoAgent())
        self.orchestrator = Orchestrator(self.registry)
        self.task = Task("task-1", "echo", {"value": "hello"}, {})
        self.context = ExecutionContext(
            "request-1", "local-user", {"task:execute"}, {}
        )

    def test_successful_dispatch(self):
        result = self.orchestrator.execute(self.task, self.context)
        self.assertTrue(result.success)
        self.assertEqual(result.output["received"], "hello")
        self.assertGreaterEqual(result.duration_ms, 0)

    def test_missing_agent(self):
        task = Task("task-2", "unknown", {}, {})
        result = self.orchestrator.execute(task, self.context)
        self.assertEqual(result.error_code, "AGENT_NOT_FOUND")

    def test_permission_denied_before_execution(self):
        context = ExecutionContext("request-2", "user", set(), {})
        result = self.orchestrator.execute(self.task, context)
        self.assertEqual(result.error_code, "PERMISSION_DENIED")

    def test_agent_exception_is_contained(self):
        self.registry.register(RaisingAgent())
        task = Task("task-3", "raising", {}, {})
        result = self.orchestrator.execute(task, self.context)
        self.assertEqual(result.error_code, "AGENT_EXECUTION_FAILED")
        self.assertNotIn("sensitive", result.error_message)

    def test_invalid_agent_result_rejected(self):
        self.registry.register(InvalidResultAgent())
        task = Task("task-4", "invalid", {}, {})
        result = self.orchestrator.execute(task, self.context)
        self.assertEqual(result.error_code, "INVALID_AGENT_RESULT")

    def test_mismatched_result_identity_rejected(self):
        self.registry.register(MismatchedAgent())
        task = Task("task-5", "mismatch", {}, {})
        result = self.orchestrator.execute(task, self.context)
        self.assertEqual(result.error_code, "RESULT_IDENTITY_MISMATCH")

    def test_agent_failure_is_preserved(self):
        class FailedAgent(Agent):
            NAME = "failed"

            def execute(self, task, context):
                return ExecutionResult(
                    task.task_id, self.NAME, False,
                    error_code="UPSTREAM_FAILURE",
                    error_message="Upstream service unavailable",
                )

        self.registry.register(FailedAgent())
        task = Task("task-6", "failed", {}, {})
        result = self.orchestrator.execute(task, self.context)
        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "UPSTREAM_FAILURE")


if __name__ == "__main__":
    unittest.main()
