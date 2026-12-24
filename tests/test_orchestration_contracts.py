import unittest

from nova_intelligence.orchestration.contracts import (
    ExecutionContext,
    ExecutionResult,
    Task,
)


class TestTask(unittest.TestCase):
    def test_valid_task(self):
        task = Task("task-1", "researcher", {"query": "AI"}, {})
        self.assertEqual(task.input["query"], "AI")

    def test_nested_data_is_immutable(self):
        source = {"nested": {"items": [1, 2]}}
        task = Task("task-1", "researcher", source, {})
        source["nested"]["items"].append(3)

        self.assertEqual(task.input["nested"]["items"], (1, 2))
        with self.assertRaises(TypeError):
            task.input["new"] = "value"
        with self.assertRaises(TypeError):
            task.input["nested"]["new"] = "value"

    def test_invalid_identity_rejected(self):
        with self.assertRaises(ValueError):
            Task("", "researcher", {}, {})
        with self.assertRaises(ValueError):
            Task("task-1", " ", {}, {})

    def test_non_mapping_input_rejected(self):
        with self.assertRaises(ValueError):
            Task("task-1", "researcher", [], {})

    def test_non_string_mapping_key_rejected(self):
        with self.assertRaises(ValueError):
            Task("task-1", "researcher", {1: "invalid"}, {})

    def test_unsupported_values_rejected(self):
        with self.assertRaises(ValueError):
            Task("task-1", "researcher", {"value": {1, 2}}, {})

    def test_non_finite_numbers_rejected(self):
        with self.assertRaises(ValueError):
            Task("task-1", "researcher", {"value": float("nan")}, {})


class TestExecutionContext(unittest.TestCase):
    def test_valid_context(self):
        context = ExecutionContext(
            "request-1", "local-user", {"read:inbox"}, {}
        )
        self.assertIn("read:inbox", context.permissions)

    def test_permission_string_rejected(self):
        with self.assertRaises(ValueError):
            ExecutionContext("request-1", "user", "read:inbox", {})

    def test_invalid_permission_rejected(self):
        with self.assertRaises(ValueError):
            ExecutionContext("request-1", "user", {""}, {})

    def test_metadata_is_immutable(self):
        context = ExecutionContext(
            "request-1", "user", set(), {"source": {"name": "local"}}
        )
        with self.assertRaises(TypeError):
            context.metadata["source"]["name"] = "changed"


class TestExecutionResult(unittest.TestCase):
    def test_success_result(self):
        result = ExecutionResult(
            "task-1", "researcher", True, {"answer": "found"}
        )
        self.assertTrue(result.success)
        self.assertEqual(result.output["answer"], "found")

    def test_failure_requires_error_code(self):
        with self.assertRaises(ValueError):
            ExecutionResult("task-1", "researcher", False)

    def test_success_cannot_contain_error(self):
        with self.assertRaises(ValueError):
            ExecutionResult(
                "task-1", "researcher", True, error_code="FAILED"
            )

    def test_negative_duration_rejected(self):
        with self.assertRaises(ValueError):
            ExecutionResult(
                "task-1", "researcher", True, duration_ms=-1
            )

    def test_boolean_duration_rejected(self):
        with self.assertRaises(ValueError):
            ExecutionResult(
                "task-1", "researcher", True, duration_ms=True
            )

    def test_output_is_immutable(self):
        result = ExecutionResult(
            "task-1", "researcher", True, {"items": [1, 2]}
        )
        with self.assertRaises(TypeError):
            result.output["new"] = "value"
        self.assertEqual(result.output["items"], (1, 2))


if __name__ == "__main__":
    unittest.main()
