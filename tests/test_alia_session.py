"""NOVA starts, uses, repairs and ends a real stand-in for ALIA (tests/fake_alia.py)."""
import ctypes
import itertools
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import venv
from contextlib import closing
from pathlib import Path
from unittest import mock

from nova_intelligence import __main__ as nova
from nova_intelligence import actions
from nova_intelligence.alia.client import ALIAHTTPClient, ALIATimeoutError
from nova_intelligence.alia.process import ALIAProcessError
from nova_intelligence.alia.sandbox import DEFAULT_MODEL
from nova_intelligence.alia.session import ALIASession, sandbox_manager
from nova_intelligence.providers import ProviderConnectionError, ProviderNotLocalError
from tests.test_ask import AskBase, Local

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "stand-in-password"  # as in fake_alia.py, which can only run as ALIA


def is_running(pid):
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x100000, False, pid)  # may wait for it
    if not handle:
        return False
    try:
        return kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) != 0
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


@unittest.skipUnless(os.name == "nt", "ALIA runs on Windows")
class SessionBase(AskBase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.base = Path(folder.name).resolve()
        cls.alia = cls.base / "alia-app"
        (cls.alia / "alia" / "security").mkdir(parents=True)
        shutil.copy(ROOT / "tests" / "fake_alia.py", cls.alia / "app.py")
        (cls.alia / "alia" / "security" / "setup_password.py").write_text("")
        (cls.alia / "alia_memory.db").write_bytes(b"the real memories")
        venv.create(cls.alia / ".venv313")

    def setUp(self):
        super().setUp()
        self.nova_root = Path(tempfile.mkdtemp(dir=self.base))
        sandbox = self.nova_root / ".sandbox" / "s"
        sandbox.mkdir(parents=True)
        self.seen_path = sandbox / "seen.jsonl"
        with closing(sqlite3.connect(sandbox / "alia_sandbox.db")) as db:
            db.execute("CREATE TABLE auth_credentials(id INTEGER)")
            db.execute("INSERT INTO auth_credentials VALUES(1)")
            db.commit()
        with closing(socket.socket()) as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        self.manager = sandbox_manager(self.alia, None, "s", port, self.nova_root)
        self.addCleanup(self.manager.stop)

    def seen(self):
        if not self.seen_path.exists():
            return []
        return [json.loads(line) for line in self.seen_path.read_text("utf-8").splitlines()]


class TestNoticingACrash(unittest.TestCase):
    """The connection can drop before Windows reports that ALIA ended."""

    def ask(self, *running, error="ALIA_REQUEST_FAILED"):
        manager = mock.Mock()
        type(manager).running = mock.PropertyMock(
            side_effect=itertools.chain(running, itertools.repeat(running[-1])))
        session = ALIASession(manager)
        session.client = mock.Mock()
        result = mock.Mock(success=False, error_code=error)
        with mock.patch("nova_intelligence.alia.session.ENDING_SECONDS", 0.3):
            restarted = session.ask("hello", lambda messages: result)[1]
        self.assertEqual(manager.start.called, restarted)
        return restarted

    def test_a_late_report_still_restarts_it(self):
        self.assertTrue(self.ask(True, True, False))

    def test_a_working_alia_is_left_alone(self):
        self.assertFalse(self.ask(True))
        self.assertFalse(self.ask(True, error="PERMISSION_DENIED"))


class TestCommand(SessionBase):
    def talk(self, *questions, passwords=(PASSWORD,), found=None, timeout=20, **more):
        provider = Local()
        provider.model = more.get("model", DEFAULT_MODEL)
        provider.found = found or Local.found
        hidden = mock.Mock(side_effect=list(passwords))
        real = ALIASession
        with mock.patch.object(actions, "sandbox_manager", return_value=self.manager), \
                mock.patch.object(nova.getpass, "getpass", hidden), \
                mock.patch.object(actions, "ALIASession", lambda m: real(m, timeout)):
            code = self.run_nova(questions[0], "--alia", str(self.alia),
                                 replies=[*questions[1:], ""], provider=provider)
        self.hidden = hidden
        self.assertFalse(self.manager.running)
        self.assertTrue(self.manager._port_available())
        return code

    def test_a_conversation_from_start_to_end(self):
        self.assertEqual(self.talk("hello", "and now?"), 0, self.err)
        self.assertIn("1 messages, last: hello", self.out)
        self.assertIn("3 messages, last: and now?", self.out)
        self.assertIn("Critic: UNCHECKED", self.out)
        self.assertIn("ALIA has been stopped.", self.out)
        self.assertEqual(self.seen(), ["hello", "and now?", "logout"])

    def test_the_password_and_the_text_are_kept_nowhere(self):
        self.talk("zebra-4417", "crash")
        self.assertNotIn(PASSWORD, self.out + self.err + str(self.prompts))
        for folder in (Path(self.data), self.nova_root / ".sandbox" / "s"):
            for path in folder.iterdir():
                self.assertNotIn(PASSWORD.encode(), path.read_bytes(), path)
        self.assertNotIn(b"zebra", (Path(self.data) / "nova_tasks.db").read_bytes())
        self.assertEqual((self.alia / "alia_memory.db").read_bytes(), b"the real memories")

    def test_a_wrong_password_can_be_typed_again(self):
        self.assertEqual(self.talk("hello", passwords=["wrong", PASSWORD]), 0)
        self.assertIn("did not accept that password", self.out)

    def test_no_password_sends_nothing(self):
        for passwords, code in ((["wrong"] * 3, 2), ([""], 2), ([KeyboardInterrupt()], 1)):
            with self.subTest(passwords):
                self.assertEqual(self.talk("hello", passwords=passwords), code)
                self.assertEqual("not logged in" in self.err, code == 2)
                self.assertEqual(self.seen(), [])
        self.assertEqual(self.hidden.call_count, 1)

    def test_an_expired_login_is_renewed_and_the_question_reaches_alia_once(self):
        self.assertEqual(self.talk("expire", "again"), 0)
        self.assertIn("last: again", self.out)
        self.assertEqual(self.seen(), ["expire", "again", "logout"])
        self.assertEqual(self.hidden.call_count, 1)

    def test_after_a_crash_alia_is_started_again_but_the_question_is_not_repeated(self):
        self.assertEqual(self.talk("hello", "crash", "are you there?"), 0)
        self.assertIn("ALIA_REQUEST_FAILED", self.out)
        self.assertIn("started it again. Your question was not sent again", self.out)
        self.assertIn("3 messages, last: are you there?", self.out)  # the crash left no trace
        self.assertEqual(self.seen(), ["hello", "crash", "are you there?", "logout"])

    def test_a_stuck_alia_is_started_again(self):
        self.assertEqual(self.talk("hang", "hello", timeout=2), 0)
        self.assertIn("ALIA_TIMEOUT", self.out)
        self.assertIn("NOVA started it again", self.out)
        self.assertIn("last: hello", self.out)
        self.assertEqual(self.seen().count("hang"), 1)

    def test_an_error_from_a_working_alia_does_not_restart_it(self):
        self.assertEqual(self.talk("error"), 1)
        self.assertIn("ALIA_REQUEST_FAILED", self.out)
        self.assertNotIn("started it again", self.out)

    def test_a_restart_that_fails_ends_the_conversation(self):
        steps = iter((self.manager.start, mock.Mock(side_effect=ALIAProcessError("no luck"))))
        with mock.patch.object(self.manager, "start", lambda: next(steps)()):
            self.assertEqual(self.talk("crash", "hello"), 2)
        self.assertIn("no luck", self.err)
        self.assertEqual(self.seen(), ["crash"])

    def test_a_login_that_fails_without_an_answer_ends_cleanly(self):
        with mock.patch.object(ALIAHTTPClient, "login", side_effect=ALIATimeoutError("too slow")):
            self.assertEqual(self.talk("hello"), 2)
        self.assertIn("too slow", self.err)
        self.assertEqual(self.seen(), [])

    def test_memory_commands_never_reach_alia(self):
        self.assertEqual(self.talk("Remember that I like tea"), 1)
        self.assertIn("PERMISSION_DENIED", self.out)
        self.assertEqual(self.talk("hello", "Remember that I like tea"), 0)  # one was answered
        self.assertEqual(self.seen(), ["logout", "hello", "logout"])

    def test_a_question_that_can_not_be_sent_leaves_the_conversation_open(self):
        self.assertEqual(self.talk("hello", "x" * 4001, "still here?"), 0)
        self.assertIn("Not sent: ", self.out)
        self.assertIn("3 messages, last: still here?", self.out)

    def test_long_answers_and_long_conversations_fit(self):
        self.assertEqual(self.talk("long", *map(str, range(11))), 0)
        self.assertNotIn("INVALID_TASK_INPUT", self.out)
        self.assertIn("19 messages, last: 10", self.out)

    def test_nothing_starts_unless_the_model_runs_here(self):
        for found, model in ((ProviderNotLocalError("x"), DEFAULT_MODEL),
                             (ProviderConnectionError("x"), DEFAULT_MODEL), (None, "other:7b")):
            with self.subTest(found=found, model=model), \
                    mock.patch.object(self.manager, "start") as start:
                self.assertEqual(self.talk("hello", found=found, model=model), 2)
                start.assert_not_called()
                self.hidden.assert_not_called()

    def test_the_model_is_checked_before_every_question(self):
        check = mock.Mock(side_effect=[{}, {}, ProviderNotLocalError("x")])
        with mock.patch.object(Local, "check", check):
            self.assertEqual(self.talk("hello", "secret"), 0)
        self.assertIn("Not sent: ALIA's model can't be used", self.out)
        self.assertEqual(self.seen(), ["hello", "logout"])

    def test_a_sandbox_without_a_password(self):
        os.remove(self.manager.paths.database_path)
        self.assertEqual(self.talk("hello"), 2)
        self.assertIn("nova_intelligence.alia.live_test", self.err)

    def test_an_empty_question_starts_nothing(self):
        self.assertEqual(self.talk(" "), 2)
        self.assertEqual(self.seen(), [])


class TestProcess(SessionBase):
    def test_stop_ends_what_alia_started_and_frees_the_port(self):
        session = ALIASession(self.manager, 10)
        session.start()
        session.login(PASSWORD)
        child = int(session.client.chat([{"role": "user", "content": "child"}]).split()[1])
        self.assertTrue(is_running(child))
        session.close()
        self.assertTrue(self.manager._port_available())
        deadline = time.monotonic() + 5  # Windows ends it a moment later
        while is_running(child):
            self.assertLess(time.monotonic(), deadline, "it outlived ALIA")
            time.sleep(0.05)

    def test_a_task_that_passed_its_time_limit_also_restarts_alia(self):
        manager, late = mock.Mock(running=True), mock.Mock(success=False, error_code="TASK_TIMEOUT")
        session = ALIASession(manager)
        session.client = mock.Mock()
        self.assertEqual(session.ask("hello", lambda messages: late), (late, True))
        self.assertEqual(manager.mock_calls, [mock.call.stop(), mock.call.start()])
        self.assertEqual(session.messages, [])

    def test_stop_says_if_the_port_is_still_in_use(self):
        self.manager.shutdown_timeout = 1.0
        self.manager.start()
        with mock.patch.object(self.manager, "_port_available", return_value=False), \
                self.assertRaisesRegex(ALIAProcessError, "still running"):
            self.manager.stop()
        self.assertFalse(self.manager.running)

    def test_alia_ends_when_nova_is_killed(self):
        code = ("import sys, time\nfrom nova_intelligence.alia.session import sandbox_manager\n"
                "m = sandbox_manager(sys.argv[1], None, 's', int(sys.argv[2]), sys.argv[3])\n"
                "m.start()\nprint('up', flush=True)\ntime.sleep(60)\n")
        other = subprocess.Popen(
            [sys.executable, "-c", code, str(self.alia), str(self.manager.port),
             str(self.nova_root)], cwd=ROOT, stdout=subprocess.PIPE, text=True)
        self.addCleanup(other.stdout.close)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        self.assertEqual(other.stdout.readline(), "up\n")
        self.assertFalse(self.manager._port_available())
        other.kill()
        deadline = time.monotonic() + 10
        while not self.manager._port_available():
            self.assertLess(time.monotonic(), deadline, "ALIA outlived NOVA")
            time.sleep(0.1)


if __name__ == "__main__":
    unittest.main()
