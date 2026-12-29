"""Tests for the single command: suggest, confirm, run, present."""

import io
import json
import os
import socket
import sqlite3
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from nova_intelligence import __main__ as nova
from nova_intelligence import actions
from nova_intelligence import spaces
from nova_intelligence.providers import (
    ChatProvider, ProviderConnectionError, ProviderError,
    ProviderTimeoutError)
from nova_intelligence.providers.transport import post_json
from nova_intelligence.routing import TaskRouter
from nova_intelligence.routing.examples import AGENTS as ROUTED

DEBUG = "my script crashes with a KeyError, please fix the error"
VAGUE = "fix this"
SECRET = "zebra-4417"
CODE = "```python\ndef add(a, b):\n    return a + b\n```"


class Scripted(ChatProvider):
    """Gives each reply in turn. An exception is raised instead."""
    REQUIRED_PERMISSIONS = frozenset()

    def __init__(self, *replies):
        self.replies, self.sent = list(replies), []

    def chat(self, messages):
        self.sent.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


class Local(Scripted):
    """Also says whether its model is ready. An exception is raised instead."""
    REQUIRED_PERMISSIONS = frozenset()
    model = "small:3b"
    found = {"parameter_size": "3.1B", "quantization_level": "Q4\x1b[2J"}

    def check(self):
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


class AskBase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = folder.name
        pause = patch.object(actions.time, "sleep")
        self.pause = pause.start()
        self.addCleanup(pause.stop)
        # Not the spaces and the command log of whoever runs the tests.
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = home.name
        listed = patch.object(spaces, "FILE", os.path.join(self.home, "spaces.json"))
        listed.start()
        self.addCleanup(listed.stop)

    def run_nova(self, *args, replies=(), provider=None):
        """Return the exit code. Running out of replies is an error in the test."""
        replies, self.prompts = list(replies), []

        def ask(prompt):
            self.prompts.append(prompt)
            reply = replies.pop(0)
            if isinstance(reply, BaseException):
                raise reply
            return reply

        self.provider = provider or Scripted(CODE)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = nova.main([*args, *(["--data", self.data] if self.data else [])], ask, self.provider)
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def rows(self, name, query, folder=None):
        db = sqlite3.connect(os.path.join(folder or self.data, name))
        try:
            return db.execute(query).fetchall()
        finally:
            db.close()

    def log(self, folder=None):
        return [(action, json.loads(payload)) for action, payload in
                self.rows("nova_tasks.db", "SELECT action, payload FROM audit ORDER BY id",
                          folder)]

    def commands(self):
        """What the command log says, as ``(command, result)``."""
        if not os.path.exists(os.path.join(self.home, "nova_tasks.db")):
            return []
        entries, found = self.log(self.home), []
        for action, entry in entries:
            if action == "task_refused":
                found.append((entry["agent"], entry["error_code"]))
            elif action == "task_finished":
                name, = [e["agent"] for a, e in entries
                         if a == "task_started" and e["run"] == entry["run"]]
                found.append((name, entry["error_code"] or "done"))
        return found

    def outcomes(self):
        return self.rows("nova_router.db", "SELECT category, success, task_id FROM telemetry "
                                           "WHERE env='real'")

    def file(self, content):
        path = os.path.join(self.data, "material.txt")
        with open(path, "wb") as f:
            f.write(content)
        return path

    # --- confirming -----------------------------------------------------------


class AskTests(AskBase):
    def test_accepting_the_suggestion_runs_it(self):
        self.assertEqual(self.run_nova(DEBUG, replies=["y"]), 0)
        self.assertIn("Suggested agent: debugger", self.out)
        self.assertIn("Answer from debugger", self.out)
        self.assertEqual([p["agent"] for _, p in self.log() if "agent" in p], ["debugger"])

    def test_another_agent_can_be_named(self):
        self.assertEqual(self.run_nova(DEBUG, replies=[" Coder "]), 0)
        self.assertIn("Answer from coder", self.out)

    def test_nothing_runs_without_a_clear_yes(self):
        # Enter, numbers and leftover pasted lines are not a yes.
        for replies in (["q"], ["", "", ""], ["1", "ok", "def f():"], [EOFError()],
                        [KeyboardInterrupt()], ["planner", "alia", "reviewed-code"]):
            with self.subTest(replies=replies):
                self.assertEqual(self.run_nova(DEBUG, replies=replies), 1)
                self.assertEqual(self.provider.sent, [])
                self.assertEqual(self.log(), [])
                self.assertEqual(self.outcomes(), [])

    def test_unsure_offers_no_default(self):
        self.assertEqual(self.run_nova(VAGUE, replies=["y", "yes", "y"]), 1)
        self.assertIn("can't tell", self.out)
        self.assertNotIn("Type y", self.prompts[0])
        self.assertEqual(self.provider.sent, [])

    def test_choices_match_the_router_and_leave_out_planner(self):
        self.assertEqual(set(actions.AGENTS), set(ROUTED) - {"assistant"} | {"llm"})
        self.assertNotIn("planner", actions.AGENTS)

    def test_the_policy_allows_no_cloud_or_alia(self):
        self.assertEqual(set(actions.POLICY[actions.USER]),
                         {"llm:chat", "agent:coder", "agent:debugger", "agent:analyst",
                          "agent:reviewer", "agent:writer",
                          "tool:read_file", "agent:reader",  # for --read
                          "tool:change_file", "agent:editor", "tool:undo_change",
                          "agent:tester", "tool:run_tests",  # for --test
                          "agent:operator", "tool:run_command",  # for --operate
                          "agent:researcher", "tool:fetch_page",  # for --web
                          "tool:save_memory", "tool:read_memories", "tool:forget_memory",
                          "agent:memory-keeper",  # for --remember, --recall and --forget
                          "tool:inspect_program", "tool:accept_program",  # for --connect
                          "tool:reviewed_tools", "tool:call_program", "agent:connector",
                          "agent:planner",  # for --do
                          "tool:check_project", "tool:fix_weakness"})

    # --- what is sent and kept ------------------------------------------------

    def test_every_choice_can_run_with_a_file(self):
        path = self.file(b"\xef\xbb\xbfname,age\r\nAnn,30\r\n")
        for agent in actions.AGENTS:
            with self.subTest(agent=agent):
                code = self.run_nova("what is this", "--file", path, replies=[agent])
                self.assertEqual(code, 0, self.out + self.err)
                self.assertIn("Ann,30", self.provider.sent[0][-1]["content"])
                self.assertNotIn("\ufeff", self.provider.sent[0][-1]["content"])

    def test_the_request_is_asked_for_if_left_out(self):
        self.assertEqual(self.run_nova(replies=[DEBUG, "y"]), 0)
        self.assertIn(DEBUG, self.provider.sent[0][-1]["content"])

    def test_no_text_is_stored(self):
        path = self.file(SECRET.encode())
        self.assertEqual(self.run_nova(DEBUG + " " + SECRET, "--file", path, replies=["y"],
                                       provider=Scripted(CODE + SECRET)), 0)
        os.remove(path)
        for name in os.listdir(self.data):
            with open(os.path.join(self.data, name), "rb") as f:
                self.assertNotIn(SECRET.encode(), f.read(), name)

    def test_cie_learns_the_choice(self):
        self.run_nova(DEBUG, replies=["y"])
        self.run_nova(DEBUG, replies=["coder"])
        self.run_nova(VAGUE, replies=["llm"])
        rows = self.outcomes()
        self.assertEqual([r[:2] for r in rows],
                         [("debugger", 1), ("coder", 0), ("assistant", 0)])
        self.assertEqual([r[2] for r in rows], [p["task_id"] for a, p in self.log()
                                                if a == "task_started"])

    def test_a_choice_that_cannot_be_saved_does_not_stop_the_answer(self):
        with patch.object(TaskRouter, "record", side_effect=sqlite3.OperationalError("locked")):
            self.assertEqual(self.run_nova(DEBUG, replies=["y"]), 0)
        self.assertIn("not saved for CIE", self.out)
        self.assertIn("Answer from debugger", self.out)

    # --- retrying -------------------------------------------------------------

    def test_an_unreachable_model_is_tried_once_more(self):
        down = ProviderConnectionError("down")
        self.assertEqual(self.run_nova(DEBUG, replies=["y"], provider=Scripted(down, CODE)), 0)
        self.assertEqual(len(self.prompts), 1)
        self.pause.assert_called_once_with(actions.RETRY_AFTER_SECONDS)
        # Both attempts are in the log, under one task id.
        self.assertEqual([a for a, _ in self.log()], ["task_started", "task_finished"] * 2)
        self.assertEqual(len({p["task_id"] for a, p in self.log() if a == "task_started"}), 1)
        self.assertEqual(len(self.outcomes()), 1)

    def test_only_one_retry(self):
        down = ProviderConnectionError("down")
        self.assertEqual(self.run_nova(DEBUG, replies=["y"], provider=Scripted(down, down)), 1)
        self.assertEqual(len(self.provider.sent), 2)
        self.assertIn("Is Ollama running?", self.out)

    def test_nothing_else_is_retried(self):
        for error in (ProviderTimeoutError("slow"), ProviderError("lost"), ValueError("bug")):
            with self.subTest(error=error):
                self.assertEqual(
                    self.run_nova(DEBUG, replies=["y"], provider=Scripted(error)), 1)
                self.assertEqual(len(self.provider.sent), 1)
                self.pause.assert_not_called()

    # --- presenting -----------------------------------------------------------

    def test_critics_label_is_shown(self):
        for agent, answer, expected in (
                ("coder", CODE, "Critic: UNPROVEN"),
                ("coder", "```python\ndef f(:\n```", "Critic: FAILED"),
                ("coder", "no code", "  - holds exactly one code block"),
                ("writer", "Dear Sam", "Critic: UNCHECKED")):
            with self.subTest(answer=answer):
                self.assertEqual(
                    self.run_nova(DEBUG, replies=[agent], provider=Scripted(answer)), 0)
                self.assertIn(expected, self.out)
                self.assertEqual("has not been run" in self.out, agent == "coder")

    def test_control_characters_are_removed(self):
        self.run_nova(DEBUG, replies=["writer"],
                      provider=Scripted("a\x1b[2Jb\r\x07\tc\n\u202ed é"))
        self.assertIn("a[2Jb\tc\nd é", self.out)

    # --- refusing -------------------------------------------------------------

    def test_bad_input_is_refused_before_asking(self):
        for args in ((" ",), (DEBUG, "--file", os.path.join(self.data, "none.txt")),
                     (DEBUG, "--file", self.file(b"\xff\xfe\x00")),
                     ("x" * (actions.MAX_INPUT_BYTES + 1),)):
            with self.subTest(args=args):
                self.assertEqual(self.run_nova(*args), 2)
                self.assertIn("error: ", self.err)
        for content in (b" \n", b"x" * actions.MAX_INPUT_BYTES, "é".encode() * 9000):
            with self.subTest(size=len(content)):
                self.assertEqual(self.run_nova(DEBUG, "--file", self.file(content)), 2)

    def test_a_damaged_router_database_is_refused(self):
        self.run_nova(DEBUG, replies=["y"])
        path = os.path.join(self.data, "nova_router.db")
        db = sqlite3.connect(path)
        db.execute("UPDATE audit SET actor='someone' WHERE id=1")
        db.commit()
        db.close()
        self.assertEqual(self.run_nova(DEBUG), 2)
        self.assertIn("integrity", self.err)

    def test_a_missing_router_database_with_an_anchor_is_refused(self):
        self.run_nova(DEBUG, replies=["y"])
        os.remove(os.path.join(self.data, "nova_router.db"))
        self.assertEqual(self.run_nova(DEBUG), 2)
        self.assertFalse(os.path.exists(os.path.join(self.data, "nova_router.db")))


class SafeToRetryTests(unittest.TestCase):
    """The retry rule depends on how real connections fail."""

    def serve(self, handle):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def main():
            conn, _ = server.accept()
            with conn:
                handle(conn)
        thread = threading.Thread(target=main, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        return "http://127.0.0.1:{}".format(server.getsockname()[1])

    def test_a_refused_connection_is_safe_to_retry(self):
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        with self.assertRaises(ProviderConnectionError):
            post_json("http://127.0.0.1:{}".format(port), {}, {}, 10, False)

    def test_a_connection_lost_after_sending_is_not(self):
        url = self.serve(lambda conn: conn.recv(65536))
        with self.assertRaises(ProviderError) as caught:
            post_json(url, {}, {}, 10, False)
        self.assertNotIsInstance(caught.exception, ProviderConnectionError)

    def test_a_timeout_is_not(self):
        done = threading.Event()
        self.addCleanup(done.set)
        url = self.serve(lambda conn: done.wait(5))
        with self.assertRaises(ProviderTimeoutError):
            post_json(url, {}, {}, 0.3, False)


if __name__ == "__main__":
    unittest.main()
