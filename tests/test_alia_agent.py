"""Tests for the NOVA ALIA specialist-agent adapter."""

import unittest

from nova_intelligence.alia.client import (
    ALIAAuthenticationError,
    ALIAClientError,
    ALIAHTTPClient,
    ALIAProtocolError,
)
from nova_intelligence.orchestration import (
    AgentRegistry,
    ExecutionContext,
    Orchestrator,
    Task,
)
from nova_intelligence.orchestration.alia_agent import ALIAAgent


class FakeALIAClient(ALIAHTTPClient):
    """Test double that never performs network or lifecycle operations."""

    def __init__(self, response="ALIA response", error=None):
        self.response = response
        self.error = error
        self.calls = []

    def chat(self, messages):
        self.calls.append(messages)
        if self.error is not None:
            raise self.error
        return self.response


class TestALIAAgent(unittest.TestCase):
    def setUp(self):
        self.client = FakeALIAClient()
        self.agent = ALIAAgent(self.client)

        registry = AgentRegistry()
        registry.register(self.agent)
        self.orchestrator = Orchestrator(registry)

        self.context = ExecutionContext(
            request_id="request-alia",
            principal="test-user",
            permissions={"alia:chat"},
            metadata={},
        )

    def make_task(self, messages=None, agent="alia"):
        if messages is None:
            messages = [{"role": "user", "content": "Hello ALIA"}]
        return Task(
            task_id="task-alia",
            agent=agent,
            input={"messages": messages},
            metadata={},
        )

    def test_successful_chat(self):
        result = self.orchestrator.execute(
            self.make_task(),
            self.context,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.output["response"], "ALIA response")
        self.assertEqual(result.output["service"], "alia")
        self.assertEqual(len(self.client.calls), 1)
        self.assertEqual(
            self.client.calls[0],
            [{"role": "user", "content": "Hello ALIA"}],
        )

    def test_multiple_user_and_assistant_messages_are_supported(self):
        messages = [
            {"role": "user", "content": "First question"},
            {"role": "assistant", "content": "First answer"},
            {"role": "user", "content": "Follow-up"},
        ]

        result = self.orchestrator.execute(
            self.make_task(messages),
            self.context,
        )

        self.assertTrue(result.success)
        self.assertEqual(len(self.client.calls[0]), 3)

    def test_missing_permission_blocks_chat(self):
        context = ExecutionContext(
            request_id="request-denied",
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
        self.assertEqual(self.client.calls, [])

    def test_direct_execution_also_checks_permission(self):
        context = ExecutionContext(
            request_id="request-direct-denied",
            principal="test-user",
            permissions=set(),
            metadata={},
        )

        result = self.agent.execute(self.make_task(), context)

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "PERMISSION_DENIED")
        self.assertEqual(self.client.calls, [])

    def test_invalid_message_collection_is_rejected(self):
        result = self.orchestrator.execute(
            self.make_task("not a message list"),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "INVALID_TASK_INPUT")
        self.assertEqual(self.client.calls, [])

    def test_system_role_is_rejected(self):
        result = self.orchestrator.execute(
            self.make_task([
                {"role": "system", "content": "Unexpected system message"},
                {"role": "user", "content": "Hello"},
            ]),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "INVALID_TASK_INPUT")
        self.assertEqual(self.client.calls, [])

    def test_final_assistant_message_is_rejected(self):
        result = self.orchestrator.execute(
            self.make_task([
                {"role": "user", "content": "Hello"},
                {"role": "assistant", "content": "A reply"},
            ]),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "INVALID_TASK_INPUT")
        self.assertEqual(self.client.calls, [])

    def test_empty_message_content_is_rejected(self):
        result = self.orchestrator.execute(
            self.make_task([
                {"role": "user", "content": "   "},
            ]),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "INVALID_TASK_INPUT")
        self.assertEqual(self.client.calls, [])

    def test_memory_commands_need_their_own_permission(self):
        commands = (
            "Remember that I like tea",
            "  REMEMBER THAT I like tea",
            "List my memories",
            "What do you remember??",
            "Update memory 7: new text",
            "update memory #7 to new text",
            "Forget my memories",
        )
        allowed = ExecutionContext(
            request_id="request-memory",
            principal="test-user",
            permissions={"alia:chat", "alia:memory"},
            metadata={},
        )
        for text in commands:
            with self.subTest(text=text):
                task = self.make_task([{"role": "user", "content": text}])
                self.client.calls.clear()

                denied = self.orchestrator.execute(task, self.context)
                self.assertEqual(denied.error_code, "PERMISSION_DENIED")
                self.assertIn("alia:memory", denied.error_message)
                self.assertEqual(self.client.calls, [])

                self.assertTrue(self.orchestrator.execute(task, allowed).success)
                self.assertEqual(len(self.client.calls), 1)

    def test_ordinary_messages_are_not_memory_commands(self):
        for messages in (
            [{"role": "user", "content": "Do you remember that film?"}],
            [{"role": "user", "content": "How does computer memory work?"}],
            # ALIA only acts on the last message.
            [
                {"role": "user", "content": "Remember that I like tea"},
                {"role": "user", "content": "Hello"},
            ],
        ):
            with self.subTest(messages=messages):
                result = self.orchestrator.execute(
                    self.make_task(messages), self.context
                )
                self.assertTrue(result.success)

    def test_message_limit_is_explained(self):
        for messages, words in (
            ([{"role": "user", "content": "Hi"}] * 21, "20 messages"),
            ([{"role": "user", "content": "x" * 4001}], "4000 characters"),
        ):
            with self.subTest(words=words):
                result = self.orchestrator.execute(
                    self.make_task(messages), self.context
                )
                self.assertEqual(result.error_code, "INVALID_TASK_INPUT")
                self.assertIn(words, result.error_message)
        self.assertEqual(self.client.calls, [])

    def test_authentication_error_is_sanitised(self):
        self.client.error = ALIAAuthenticationError(
            "Sensitive authentication detail"
        )

        result = self.orchestrator.execute(
            self.make_task(),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(
            result.error_code,
            "ALIA_AUTHENTICATION_FAILED",
        )
        self.assertNotIn(
            "Sensitive authentication detail",
            result.error_message,
        )

    def test_protocol_error_is_sanitised(self):
        self.client.error = ALIAProtocolError(
            "Sensitive protocol detail"
        )

        result = self.orchestrator.execute(
            self.make_task(),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "ALIA_PROTOCOL_ERROR")
        self.assertNotIn(
            "Sensitive protocol detail",
            result.error_message,
        )

    def test_client_error_is_sanitised(self):
        self.client.error = ALIAClientError(
            "Sensitive connection detail"
        )

        result = self.orchestrator.execute(
            self.make_task(),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(result.error_code, "ALIA_REQUEST_FAILED")
        self.assertNotIn(
            "Sensitive connection detail",
            result.error_message,
        )

    def test_empty_response_is_rejected(self):
        self.client.response = "   "

        result = self.orchestrator.execute(
            self.make_task(),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(
            result.error_code,
            "INVALID_ALIA_RESPONSE",
        )

    def test_non_string_response_is_rejected(self):
        self.client.response = {"unexpected": "object"}

        result = self.orchestrator.execute(
            self.make_task(),
            self.context,
        )

        self.assertFalse(result.success)
        self.assertEqual(
            result.error_code,
            "INVALID_ALIA_RESPONSE",
        )

    def test_wrong_agent_name_is_rejected(self):
        with self.assertRaises(ValueError):
            self.agent.execute(
                self.make_task(agent="llm"),
                self.context,
            )

    def test_invalid_task_type_is_rejected(self):
        with self.assertRaises(TypeError):
            self.agent.execute(object(), self.context)

    def test_invalid_context_type_is_rejected(self):
        with self.assertRaises(TypeError):
            self.agent.execute(self.make_task(), object())

    def test_non_client_constructor_argument_is_rejected(self):
        with self.assertRaises(TypeError):
            ALIAAgent(object())

    def test_adapter_does_not_take_ownership_of_client_lifecycle(self):
        self.orchestrator.execute(self.make_task(), self.context)

        self.assertTrue(hasattr(self.client, "chat"))
        self.assertEqual(len(self.client.calls), 1)


if __name__ == "__main__":
    unittest.main()
