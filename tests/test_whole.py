"""NOVA as a whole, from what a person types to what is left on the disk.

The other tests look at one part each and give it stand-ins for the rest. Here NOVA is a program of
its own, the person types into it, and the model answers over a real connection. Only the model
is a stand-in, because a real one says something else each time. ``quality.py`` measures those.
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import nova_intelligence
from nova_intelligence import actions, monitor
from nova_intelligence.cie.engine import CIE
from nova_intelligence.providers import OllamaProvider
from nova_intelligence.routing import AgentRouter
from tests.fake_ollama import MODEL, FakeOllama
from tests.test_ask import CODE, DEBUG, Local
from tests.test_changes import reply as changed
from tests.test_testing import reply as written_tests
from tests.test_work import WorkBase

SECONDS = 60
# The command as you type it, apart from where Ollama is.
START = ("import sys; from nova_intelligence import __main__ as nova; "
         "from nova_intelligence.providers import OllamaProvider; "
         "sys.exit(nova.main(sys.argv[2:], provider=OllamaProvider({!r}, sys.argv[1], "
         "temperature=0)))".format(MODEL))
APPROVE = re.compile(r"Type (\d{4}) to allow this once, or anything else to refuse: $")
PROMPT = re.compile(r": $")
RENT = "The rent is 700 euros. PRIVATE-4417\n"
SUMS = "def zebra_add(a, b):\n    return a + b\n"
FOUND = "700 euros\nQUOTE: The rent is 700 euros."
LETTER = "Dear Ann, the rent is 700 euros."


class Running:
    """One command in a program of its own, and the person who types into it."""

    def __init__(self, address, args, folder, home):
        env = {k: os.environ[k] for k in ("SystemRoot", "PATH", "TEMP", "TMP", "LOCALAPPDATA")
               if k in os.environ}
        env.update(USERPROFILE=home, HOME=home,
                   PYTHONPATH=str(Path(nova_intelligence.__file__).parent.parent))
        self.process = subprocess.Popen([sys.executable, "-c", START, address, *args], cwd=folder,
                                        env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT)
        self.out, self._read, self._ended = "", 0, False
        self._more = threading.Condition()
        self._reader = threading.Thread(target=self._listen, daemon=True)
        self._reader.start()

    def _listen(self):
        while True:
            data = os.read(self.process.stdout.fileno(), 65536)
            with self._more:
                self.out += data.decode("utf-8", "replace").replace("\r\n", "\n")
                self._ended = not data
                self._more.notify_all()
            if not data:
                return

    def until(self, pattern):
        """Wait for a prompt that has not been answered yet."""
        with self._more:
            found = self._more.wait_for(
                lambda: pattern.search(self.out[self._read:]) or self._ended, SECONDS)
            if not hasattr(found, "group"):
                raise AssertionError("it never asked. It said:\n" + self.out)
            asked, self._read = self.out[self._read:], len(self.out)
            return found, asked

    def type(self, text):
        self.process.stdin.write(text.encode("ascii") + b"\n")
        self.process.stdin.flush()

    def answer(self, text):
        self.until(PROMPT)
        self.type(text)

    def approve(self, tool, yes=True):
        found, asked = self.until(APPROVE)
        if "'tool:{}'".format(tool) not in asked:
            raise AssertionError("not {}:\n{}".format(tool, asked))
        self.type(found.group(1) if yes else "yes")
        return asked

    def end(self):
        code = self.process.wait(SECONDS)
        self._reader.join(SECONDS)
        return code

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        self._reader.join(SECONDS)
        self.process.stdin.close()
        self.process.stdout.close()


@unittest.skipUnless(os.name == "nt", "NOVA acts on Windows only")
class WholeBase(unittest.TestCase):
    def setUp(self):
        top = tempfile.TemporaryDirectory()
        self.addCleanup(top.cleanup)
        self.top = os.path.realpath(top.name)
        for name in ("home", "data", "work", "kept"):
            os.mkdir(self.path(name))
        self.rent = Path(self.path("work"), "rent.txt")
        self.rent.write_bytes(RENT.encode())
        Path(self.path("work"), "sums.py").write_bytes(SUMS.encode())
        self.says = []
        self.ollama = FakeOllama(lambda messages: self.says.pop(0))
        self.addCleanup(self.ollama.close)

    def path(self, *names):
        return os.path.join(self.top, *names)

    def start(self, *args, says=(), data="data"):
        self.says[:] = says
        running = Running(self.ollama.address, [*args, "--data", self.path(data)],
                          self.path("work"), self.path("home"))
        self.addCleanup(running.close)
        return running

    def ends(self, running, code=0):
        self.assertEqual(running.end(), code, running.out)
        self.assertNotIn("Traceback", running.out)
        self.assertEqual(self.says, [], "the model was asked less than this test expects")
        return running.out

    def do(self, *args, code=0, **more):
        return self.ends(self.start(*args, **more), code)

    def outcomes(self):
        """What the task log says of each step, oldest first: (agent, how it ended)."""
        db = sqlite3.connect(self.path("data", "nova_tasks.db"))
        try:
            entries = [(action, json.loads(payload)) for action, payload in db.execute(
                "SELECT action, payload FROM audit ORDER BY id")]
        finally:
            db.close()
        ended = {e["run"]: e["error_code"] or "done" for a, e in entries if a == "task_finished"}
        return [(e["agent"], ended.get(e["run"])) for a, e in entries if a == "task_started"]


class TestADay(WholeBase):
    def test_from_the_first_note_to_a_restored_backup(self):
        # A note
        running = self.start("My landlord is called Ann. PRIVATE-4417", "--remember")
        self.assertIn("called Ann", running.approve("save_memory"))
        self.ends(running)

        # A job: the steps are accepted once, and the file is asked about by itself
        running = self.start("Read rent.txt, find the rent, look up my landlord and write to them",
                             "--do", says=["1. reader: find the rent\n2. notes: who is my landlord\n"
                                           "3. writer: write to the landlord", FOUND,
                                           "Ann\nQUOTE: My landlord is called Ann.", LETTER])
        running.answer("y")
        self.assertIn("rent.txt", running.approve("read_file"))
        out = self.ends(running)
        self.assertIn(LETTER, out)
        self.assertIn("The job is done.", out)
        planner, reader, notes, writer = (str(chat) for chat in self.ollama.chats)
        self.assertNotIn("700", planner)  # it plans before anything is opened
        self.assertIn("The rent is 700 euros.", reader)
        self.assertIn("called Ann", notes)
        self.assertIn("700 euros", writer)
        self.assertIn("Answer: Ann", writer)
        self.assertNotIn("PRIVATE-4417", writer)  # it gets answers, not the file

        # A change, and back
        running = self.start("Make it 800", "--edit", "rent.txt",
                             says=[changed(RENT.replace("700", "800").rstrip())])
        running.approve("read_file")
        self.assertIn("+The rent is 800 euros.", running.approve("change_file"))
        self.ends(running)
        self.assertEqual(self.rent.read_bytes(), RENT.replace("700", "800").encode())
        running = self.start("--undo")
        running.approve("undo_change")
        self.ends(running)
        self.assertEqual(self.rent.read_bytes(), RENT.encode())

        # Code that the model wrote, in the real sandbox
        running = self.start("--test", "sums.py", says=[written_tests()])
        running.approve("read_file")
        running.approve("run_tests")
        self.assertIn("tests passed", self.ends(running))

        # What is left behind
        self.assertIn("The task log is intact.", self.do("--status"))
        self.assertIn("Every record NOVA keeps here passed", self.do("--verify"))
        self.assertEqual({end for _, end in self.outcomes()}, {"done"})
        for name in os.listdir(self.path("data")):
            if name.startswith("nova_tasks"):
                self.assertNotIn(b"PRIVATE-4417", Path(self.path("data", name)).read_bytes())
        self.assertEqual(sorted(os.listdir(self.path("work"))), ["rent.txt", "sums.py"])

        # Lost and restored
        before = self.outcomes()
        self.do("--backup", self.path("kept"))
        backup, = os.listdir(self.path("kept"))
        os.rename(self.path("data"), self.path("lost"))
        self.do("--restore", self.path("kept", backup))
        self.assertEqual(self.outcomes(), before)
        self.assertIn("called Ann", self.do("--memories"))
        self.assertIn("Every record NOVA keeps here passed", self.do("--verify"))


class TestCutShort(WholeBase):
    """NOVA or its model stops in the middle. Nothing is half done, and NOVA goes on after."""

    def goes_on(self, unfinished):
        self.assertEqual(self.rent.read_bytes(), RENT.encode())
        self.assertIn(unfinished, self.outcomes())
        self.assertIn("Every record NOVA keeps here passed", self.do("--verify"))
        self.ollama.go.set()
        running = self.start("What is the rent?", "--read", "rent.txt", says=[FOUND])
        running.approve("read_file")
        self.assertIn("700 euros", self.ends(running))
        self.assertIn("Every record NOVA keeps here passed", self.do("--verify"))

    def test_nova_is_killed_while_the_model_writes(self):
        self.ollama.go.clear()
        running = self.start("Make it 800", "--edit", "rent.txt",
                             says=[changed("The rent is 800 euros.")])
        running.approve("read_file")
        self.assertTrue(self.ollama.began.wait(SECONDS))
        running.close()
        self.ollama.go.set()
        self.goes_on(("editor", None))

    def test_nova_is_killed_while_it_asks(self):
        running = self.start("Make it 800", "--edit", "rent.txt",
                             says=[changed("The rent is 800 euros.")])
        running.approve("read_file")
        running.until(APPROVE)
        running.close()
        self.goes_on(("edit-document", None))

    def test_the_model_stops_in_the_middle_of_a_job(self):
        running = self.start("Read rent.txt, find the rent and write a letter", "--do", says=[
            "1. reader: find the rent\n2. writer: write a letter\n3. writer: shorten it",
            FOUND, None])
        running.answer("y")
        running.approve("read_file")
        out = self.ends(running, code=1)
        self.assertIn("Stopped at step 3 of 4", out)
        self.assertNotIn("Step 4 of 4", out)
        self.assertEqual(len(self.ollama.chats), 3)  # it was not asked again
        self.goes_on(("writer", "PROVIDER_REQUEST_FAILED"))

    def test_a_second_nova_does_nothing_while_the_first_works(self):
        first = self.start("What is the rent?", "--read", "rent.txt", says=[FOUND])
        found, _ = first.until(APPROVE)
        second = self.start("I like tea", "--remember", says=[FOUND])
        self.assertEqual(second.end(), 2)
        self.assertIn("already open in another NOVA process", second.out)
        first.type(found.group(1))
        self.assertIn("700 euros", self.ends(first))
        self.assertIn("remembers nothing yet", self.do("--memories"))
        self.goes_on(("reader", "done"))


class TestRefusals(WholeBase):
    def test_a_person_who_refuses(self):
        running = self.start("Make it 800", "--edit", "rent.txt",
                             says=[changed("The rent is 800 euros.")])
        running.approve("read_file")
        running.approve("change_file", yes=False)
        self.ends(running, code=1)
        self.assertEqual(self.rent.read_bytes(), RENT.encode())
        running = self.start("What is the rent?", "--read", "rent.txt")
        running.approve("read_file", yes=False)
        self.ends(running, code=1)
        self.assertEqual(len(self.ollama.chats), 1)  # the model never saw it

    def test_a_model_that_runs_elsewhere_gets_nothing(self):
        self.ollama.found = {"remote_host": "https://ollama.example", "remote_model": "big",
                             "details": {"format": "gguf"}}
        running = self.start("What is the rent?", "--read", "rent.txt")
        running.approve("read_file")
        self.assertIn("PROVIDER_NOT_LOCAL", self.ends(running, code=1))
        self.assertEqual(self.ollama.chats, [])


class TestTogether(WorkBase):
    """The terminal, the dashboard, monitoring and backups look at the same records."""

    def test_the_dashboard_with_a_model_over_a_connection(self):
        says = ["1. reader: find the rent\n2. writer: write to Ann", FOUND, LETTER]
        ollama = FakeOllama(lambda messages: says.pop(0))
        self.addCleanup(ollama.close)
        self.use(OllamaProvider(MODEL, ollama.address, temperature=0))
        self.start("Read note.txt, find the rent and write to Ann", "do")
        self.assertEqual(self.reply(self.question(), "y"), 200)
        question = self.until(lambda f: (f["question"] or {}).get("kind") == "approve")["question"]
        self.reply(question, question["code"])
        self.assertIn(LETTER, self.end())
        self.assertEqual(says, [])
        self.assertEqual(self.run_nova("--verify"), 0, self.out + self.err)
        _, found = self.post("/api/activity", {"show": "all", "skip": 0})
        self.assertIn("writer", [run["what"] for run in found["runs"]])

    def test_everyone_notices_a_changed_record(self):
        self.run_nova(DEBUG, replies=["y"], provider=Local(CODE))

        def problems():
            look = {
                "--verify": self.run_nova("--verify") != 0,
                "--status": self.run_nova("--status", provider=Local()) != 0,
                "--backup": self.run_nova("--backup", self.home) != 0,
                "a new request": self.run_nova(DEBUG, replies=["y"], provider=Local(CODE)) != 0,
                "monitor": any(p["name"] == "Task log" and p["state"] == "problem"
                               for p in monitor.look("development", Local(), self.data)),
            }
            status, body, _ = self.send("GET", "/api/health", **self.mine)
            look["health page"] = any(p["name"] == "Task log" and p["state"] == "problem"
                                      for p in json.loads(body)["parts"])
            _, found = self.post("/api/activity", {"show": "all", "skip": 0})
            look["activity page"] = not any(r["what"] == "debugger" for r in found["runs"])
            return look
        self.assertEqual(set(problems().values()), {False}, problems())
        db = sqlite3.connect(os.path.join(self.data, "nova_tasks.db"))
        with db:
            db.execute("UPDATE audit SET payload=replace(payload, 'debugger', 'reviewer') "
                       "WHERE id=1")
        db.close()
        self.assertEqual(set(problems().values()), {True}, problems())

    def test_what_cie_learns_is_what_the_next_request_uses(self):
        path = os.path.join(self.data, "nova_router.db")

        def used():
            self.assertEqual(self.run_nova(DEBUG, replies=["debugger"], provider=Local(CODE)), 0)
            return self.rows("nova_router.db", "SELECT config_id FROM telemetry WHERE env='real' "
                                               "ORDER BY rowid DESC LIMIT 1")[0][0]
        # It finds nothing better than the router's own settings, so it starts from poor ones.
        poor = {**AgentRouter.DEFAULT, "alpha": 0.1, "lowercase": False, "strip_punct": False}
        with mock.patch.object(AgentRouter, "DEFAULT", poor):
            CIE(path, AgentRouter).store.close()
        first = used()
        cie = CIE(path, AgentRouter)
        self.addCleanup(cie.store.close)
        self.assertIn("promoted", cie.run_cycle()["action"])
        learned = cie.reg.production(AgentRouter.NAME)
        self.assertNotEqual(learned, first)
        self.assertEqual(used(), learned)
        self.assertEqual(cie.reg.rollback(AgentRouter.NAME, "a test"), first)
        self.assertEqual(used(), first)
        self.assertEqual(self.run_nova("--verify"), 0, self.out)


if __name__ == "__main__":
    unittest.main()
