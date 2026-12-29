"""--status looks and starts nothing, and a model elsewhere never gets the request."""
import os
import unittest
from unittest import mock

from nova_intelligence.orchestration import TaskLog
from nova_intelligence.providers import (OllamaProvider, ProviderConnectionError,
                                         ProviderHTTPError, ProviderNotLocalError,
                                         ProviderProtocolError, ProviderTimeoutError)
from tests.test_ask import CODE, DEBUG, SECRET, AskBase, Local


class TestStatus(AskBase):
    def status(self, found=None):
        provider = Local()
        if found is not None:
            provider.found = found
        return self.run_nova("--status", provider=provider)

    def test_ready_and_no_tasks_yet(self):
        self.assertEqual(self.status(), 0)
        self.assertIn("small:3b is ready and runs on this computer (3.1B, Q4<U+001B>[2J)", self.out)
        self.assertIn("No tasks are recorded", self.out)
        self.assertEqual((os.listdir(self.data), self.prompts, self.provider.sent), ([], [], []))

    def test_not_ready(self):
        for error, text in ((ProviderConnectionError("x"), "Is it running?"),
                            (ProviderTimeoutError("x"), "took too long"),
                            (ProviderNotLocalError("x"), "doesn't run on this computer"),
                            (ProviderHTTPError(404, "x"), "ollama list"),
                            (ProviderHTTPError(500, "x"), "refused"),
                            (ProviderProtocolError("x"), "can't read")):
            with self.subTest(text):
                self.assertEqual(self.status(error), 1)
                self.assertIn(text, self.out)
                self.assertNotIn("is ready", self.out)
                self.assertEqual("ollama list" in self.out, text == "ollama list")

    def test_it_sums_up_the_last_answers(self):
        self.run_nova(DEBUG, replies=["y"], provider=Local(CODE))
        self.run_nova(DEBUG, replies=["y"], provider=Local(ProviderTimeoutError(SECRET)))
        self.assertEqual(self.status(), 0)
        self.assertIn("The task log is intact.", self.out)
        self.assertIn("Of the model's last 2 tasks, 1 gave an answer, in 0 s", self.out)
        self.assertIn("1 x PROVIDER_TIMEOUT", self.out)
        self.assertNotIn(SECRET, self.out)
        self.assertEqual(self.status(ProviderConnectionError("x")), 1)
        self.assertIn("The task log is intact.", self.out)

    def test_a_damaged_log_is_an_error(self):
        self.run_nova(DEBUG, replies=["y"], provider=Local(CODE))
        with open(os.path.join(self.data, "nova_tasks.db"), "r+b") as file:
            file.write(b"damaged!")
        self.assertEqual(self.status(), 2)
        self.assertNotIn("intact", self.out)

    def test_it_takes_no_request(self):
        self.assertEqual(self.run_nova("x", "--status", provider=Local()), 2)

    def test_a_remote_model_is_named_and_gets_nothing(self):
        with mock.patch("nova_intelligence.providers.ollama.post_json", return_value={
                "remote_host": "h", "details": {"format": "gguf"}}) as post:
            self.assertEqual(self.run_nova(SECRET + " " + DEBUG, replies=["coder"],
                                           provider=OllamaProvider("m")), 1)
        self.assertIn("PROVIDER_NOT_LOCAL", self.out)
        self.assertIn("Choose one with --model", self.out)
        self.assertNotIn(SECRET, str(post.call_args_list))


class TestRecent(unittest.TestCase):
    def test_newest_first_only_these_agents_and_only_finished(self):
        from nova_intelligence.orchestration import ContextAuthority, ExecutionResult, Task
        context = ContextAuthority({"u": []}).issue("u")
        with TaskLog(":memory:") as log:
            for number, agent in enumerate(("llm", "tool:x", "coder", "llm", "coder")):
                run = log.started(Task("t", agent, {}, {}), context, True, 1)
                if number < 4:
                    log.finished(run, ExecutionResult(
                        "t", agent, number != 2, error_code="E" if number == 2 else None,
                        error_message="m" if number == 2 else None, duration_ms=number * 1000))
            agents = {"llm", "coder"}
            self.assertEqual(log.recent(agents, 9),
                             [("llm", None, 3), ("coder", "E", 2), ("llm", None, 0)])
            self.assertEqual(log.recent(agents, 1), [("llm", None, 3)])
            # A cloud model's times say nothing about the one on this computer.
            for cloud in (True, False):
                log.finished(log.started(Task("t", "llm", {}, {}), context, True, 1, None,
                                         ("p", cloud)),
                             ExecutionResult("t", "llm", True, duration_ms=8000 + cloud * 1000))
            self.assertEqual(log.recent(agents, 2), [("llm", None, 8), ("llm", None, 3)])
        with self.assertRaises(RuntimeError):
            log.recent(agents, 1)


if __name__ == "__main__":
    unittest.main()
