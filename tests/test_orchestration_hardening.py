import unittest

from nova_intelligence.orchestration import (
    Agent,
    AgentRegistry,
    ExecutionContext,
    ExecutionResult,
    Orchestrator,
    Task,
)


class MutablePermissionAgent(Agent):
    NAME = "mutable_permissions"
    REQUIRED_PERMISSIONS = {"read:inbox"}

    def execute(self, task, context):
        return ExecutionResult(task.task_id, self.NAME, True, {})


class TestOrchestrationHardening(unittest.TestCase):
    def setUp(self):
        self.registry = AgentRegistry()
        self.agent = MutablePermissionAgent()
        self.registry.register(self.agent)
        self.orchestrator = Orchestrator(self.registry)
        self.task = Task("task-1", self.agent.NAME, {}, {})

    def test_permissions_are_snapshotted_at_registration(self):
        self.agent.REQUIRED_PERMISSIONS = set()
        context = ExecutionContext("request-1", "user", set(), {})
        result = self.orchestrator.execute(self.task, context)
        self.assertEqual(result.error_code, "PERMISSION_DENIED")

    def test_permission_snapshot_cannot_be_mutated(self):
        permissions = self.registry.required_permissions(self.agent.NAME)
        self.assertIsInstance(permissions, frozenset)

    def test_wrong_task_type_rejected(self):
        context = ExecutionContext("request-1", "user", set(), {})
        with self.assertRaises(TypeError):
            self.orchestrator.execute({}, context)

    def test_wrong_context_type_rejected(self):
        with self.assertRaises(TypeError):
            self.orchestrator.execute(self.task, {})


if __name__ == "__main__":
    unittest.main()
