"""Asking NOVA from the dashboard: only its owner sees it, only a fresh code approves, one thing
runs at a time while others wait, stopping stops, and nothing of it is kept."""
import json
import os
import threading
import time
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest import main, mock

from nova_intelligence import __main__ as nova
from nova_intelligence import actions, spaces
from nova_intelligence.dashboard import server, signin, work
from nova_intelligence.orchestration import Memories
from nova_intelligence.providers import ProviderConnectionError, ProviderNotLocalError
from tests.test_ask import CODE, DEBUG, Local
from tests.test_dashboard import PRIVATE, ServerBase
from tests.test_programs import ADD, PROGRAM, PYTHON
from tests.test_changes import reply as changed
from tests.test_testing import reply as written_tests

GENERAL = "zq xv"  # the router has no idea, so it asks


class Slow(Local):
    """Answers only when told to."""
    REQUIRED_PERMISSIONS = frozenset()

    def __init__(self, *replies):
        super().__init__(*replies)
        self.go, self.began = threading.Event(), threading.Event()

    def chat(self, messages):
        self.began.set()
        self.go.wait(20)
        return super().chat(messages)


class WorkBase(ServerBase):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.settle)
        self.note = os.path.join(self.data, "note.txt")
        Path(self.note).write_text("The rent is 700 euros.", encoding="utf-8")
        self.server.desk = work.Desk(self.provider, self.data, None, [self.data])
        self.mine, self.last = self.enter(), None

    def settle(self):
        found = self.server.desk.close()
        if found is not None:
            found.join()

    def use(self, provider):
        self.server.desk._provider = provider
        return provider

    def post(self, address, body, who=None):
        status, data, _ = self.send("POST", address, body, **(who or self.mine))
        return status, json.loads(data)

    def start(self, request, kind="ask", about=""):
        status, found = self.post("/api/ask", {"kind": kind, "request": request, "about": about})
        self.assertEqual(status, 200, found)
        self.last = found["id"]
        return self.last

    def look(self, who=None, after=0, id=None):
        status, found = self.post("/api/work", {"id": id or self.last, "after": after}, who)
        self.assertEqual(status, 200, found)
        return found

    def until(self, ready):
        # Long, because a busy computer can stall for ten seconds. Something stuck still fails.
        end = time.monotonic() + 60
        while time.monotonic() < end:
            found = self.look()
            if ready(found):
                return found
            time.sleep(0.01)
        self.fail(found)

    def question(self):
        return self.until(lambda f: f.get("question") or not f["busy"])["question"]

    def reply(self, question, reply, who=None):
        return self.post("/api/answer", {"question": question["id"], "reply": reply}, who)[0]

    def end(self):
        found = self.until(lambda f: not f["busy"])
        return "\n".join(line["text"] for line in found["lines"])


class TestAsking(WorkBase):
    def test_nothing_runs_until_an_agent_is_chosen(self):
        self.use(self.provider).replies = [CODE]
        self.start(DEBUG)
        question = self.question()
        self.assertEqual(question["kind"], "pick")
        self.assertEqual({o["name"] for o in question["options"]}, set(actions.AGENTS))
        self.assertEqual(self.provider.sent, [])
        for bad in ("y", "", "planner", "reader", "tool:read_file"):
            self.assertEqual(self.reply(question, bad), 409)
        self.assertEqual(self.reply(question, "debugger"), 200)
        text = self.end()
        self.assertIn("Answer from debugger", text)
        self.assertIn("Critic: ", text)
        self.assertEqual(len(self.provider.sent), 1)

    def test_cancelling(self):
        self.start(DEBUG)
        self.assertEqual(self.reply(self.question(), "q"), 200)
        self.assertIn("Cancelled. Nothing was run.", self.end())
        self.assertEqual(self.provider.sent, [])

    def test_a_file_opens_only_with_its_code(self):
        for reply, opened in (("", False), ("wrong", False), ("right", True)):
            with self.subTest(reply):
                provider = self.use(Local("The rent is 700 euros."))
                self.start("What is the rent?", "read", "note.txt")
                question = self.question()
                self.assertEqual(question["kind"], "approve")
                self.assertRegex(question["code"], r"^\d{4}$")
                self.assertIn("note.txt", question["text"])
                code = question["code"]
                other = "{:04d}".format((int(code) + 1) % 10_000)
                self.assertEqual(self.reply(question, {"wrong": other, "right": code}.get(
                    reply, reply)), 200)
                text = self.end()
                self.assertEqual("Answer from read-document" in text, opened)
                self.assertEqual("You refused." in text, not opened)
                self.assertEqual(len(provider.sent), int(opened))

    def test_an_answer_fits_one_question_once(self):
        self.start("What is the rent?", "read", self.note)
        first = self.question()
        self.assertEqual(self.reply({"id": "x"}, first["code"]), 409)
        self.assertEqual(self.reply(first, "nope"), 200)
        self.assertEqual(self.reply(first, first["code"]), 409)
        self.end()
        self.start("What is the rent?", "read", self.note)
        second = self.question()
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(self.reply(first, second["code"]), 409)
        self.assertEqual(self.reply(second, ""), 200)
        self.end()
        self.assertEqual(self.provider.sent, [])

    def test_codes_differ(self):
        found = work.Work("o", "r", None, None, [])
        codes = []
        with mock.patch.object(found, "_wait", side_effect=lambda *a, **q: codes.append(
                q["code"]) or ""):
            for _ in range(20):
                self.assertIs(found.approve(mock.Mock(text=lambda: "x")), False)
        self.assertGreater(len(set(codes)), 15)

    def test_no_answer_in_time_refuses(self):
        self.assertEqual(work.APPROVAL_SECONDS, 300)
        with mock.patch.object(work, "APPROVAL_SECONDS", 0.05):
            self.start("What is the rent?", "read", self.note)
            text = self.end()
        self.assertIn("You didn't answer in time", text)
        with mock.patch.object(work, "ASK_SECONDS", 0.05):
            self.start(DEBUG)
            self.assertIn("Stopped.", self.end())
        self.assertEqual(self.provider.sent, [])

    def test_only_the_folders_named_at_the_start(self):
        secret = os.path.join(self.home, "secret.txt")
        Path(secret).write_text(PRIVATE, encoding="utf-8")
        for path in (secret, "..\\" + os.path.basename(self.home) + "\\secret.txt"):
            with self.subTest(path):
                self.start("What is in it?", "read", path)
                text = self.end()
                self.assertIn("Not done: ", text)
                self.assertNotIn(PRIVATE, text)
        self.assertEqual(self.provider.sent, [])
        self.assertEqual(self.look()["folders"], [os.path.abspath(self.data)])

    def test_a_web_page_and_memory(self):
        with mock.patch.object(actions.FetchPage, "run") as fetch:
            self.start("What is it?", "web", "example.com")
            question = self.question()
            self.assertIn("https://example.com", question["text"])
            self.assertEqual(self.reply(question, ""), 200)
            self.end()
        fetch.assert_not_called()
        Memories(os.path.join(self.data, "nova_memory.db")).add("My dog is called Rex")
        self.use(Local("Rex"))
        self.start("What is my dog called?", "recall")
        self.assertIn("Rex", self.end())

    def test_a_problem_and_a_fault(self):
        self.start("x" * 2 * actions.MAX_INPUT_BYTES)
        found = self.until(lambda f: not f["busy"])
        self.assertEqual(found["lines"][-1]["kind"], "problem")
        self.assertIn("over 4,000 bytes", found["lines"][-1]["text"])
        err = StringIO()
        with mock.patch.object(actions, "handle", side_effect=ValueError(PRIVATE)), \
                redirect_stderr(err):
            self.start("x")
            text = self.end()
        self.assertIn("ValueError", text)
        self.assertNotIn(PRIVATE, text + err.getvalue())

    def test_hidden_characters_are_gone(self):
        self.use(Local("a\u202e\x1b[2Jb"))
        self.start("What do we remember?", "read", self.note)
        question = self.question()
        self.reply(question, question["code"])
        text = self.end()
        self.assertIn("a[2Jb", text)
        found = work.Work("o", "r", None, None, [])
        found.say("a\u202eb")
        found.problem("c\x1bd")
        self.assertEqual([line["text"] for line in found.look(0)["lines"]], ["ab", "cd"])
        found.close()  # and then nothing of it is held any longer
        self.assertEqual(found._lines, [])

    def test_requests_that_are_not_right(self):
        good = {"kind": "ask", "request": "x", "about": ""}
        for change in ({"kind": "edit"}, {"kind": "alia"}, {"kind": "dashboard"}, {"kind": "backup"},
                       {"kind": "restore"}, {"kind": "verify"}, {"kind": "file"},
                       {"kind": "memories"}, {"kind": "undo"}, {"kind": "forget", "about": "1"},
                       {"kind": "forget", "about": "one", "request": ""}, {"about": None},
                       {"kind": "forget", "about": "-1", "request": ""}, {"kind": "use"}, {"kind": []},
                       {"kind": None}, {"request": 1}, {"request": " "}, {"about": "x"},
                       {"kind": "read"}, {"kind": "read", "about": " "}, {"kind": "web"},
                       {"kind": "read", "about": "x" * 2001}, {"folder": "C:\\"}, {"data": "."}):
            with self.subTest(change):
                self.assertEqual(self.post("/api/ask", {**good, **change})[0], 400)
        for address, bodies in (
                ("/api/work", ({}, {"id": 1, "after": 0}, {"id": None, "after": -1},
                               {"id": None, "after": True})),
                ("/api/answer", ({}, {"question": 1, "reply": ""}, {"question": "x", "reply": 1}))):
            for body in bodies:
                with self.subTest(address, body=body):
                    self.assertEqual(self.post(address, body)[0], 400)
        self.assertEqual(self.look()["id"], None)

    def test_only_what_is_new_is_sent_again(self):
        self.start(DEBUG)
        self.reply(self.question(), "debugger")
        self.end()
        whole = self.look()
        self.assertEqual(whole["request"], DEBUG)
        part = self.look(after=2, id=whole["id"])
        self.assertEqual((part["lines"], part["count"]), (whole["lines"][2:], whole["count"]))
        self.assertEqual(self.look(after=2, id="another")["lines"], whole["lines"])


class TestOwner(WorkBase):
    def test_a_new_sign_in_or_signing_out_refuses_what_waits(self):
        for how in ("again", "out"):
            with self.subTest(how):
                self.start("What is the rent?", "read", self.note)
                question = self.question()
                held, old = self.server.desk._running, self.mine
                if how == "out":
                    self.assertEqual(self.post("/api/sign-out", {})[0], 200)
                    held.join()
                    self.assertFalse(held.busy)  # at once, not when someone signs in again
                self.mine = self.enter()
                self.assertEqual(self.reply(question, question["code"], old), 401)
                self.assertEqual(self.reply(question, question["code"]), 409)
                held.join()
                self.assertFalse(held.busy)
                self.assertIsNone(self.look()["id"])
        self.assertEqual(self.provider.sent, [])
        self.assertNotIn("open-file", str(self.log()).replace("task_refused", ""))

    def test_work_of_an_earlier_sign_in_is_never_shown(self):
        provider = self.use(Slow(PRIVATE))
        self.start(GENERAL)
        self.reply(self.question(), "llm")
        self.assertTrue(provider.began.wait(20))
        held = self.server.desk._running
        self.mine = self.enter()
        held.join()
        self.assertFalse(held.busy)  # it doesn't wait for the model
        provider.go.set()
        self.assertNotIn(PRIVATE, str(self.look()) + str(held._lines))
        self.assertEqual(self.server.desk._talk, [])

    def test_a_start_that_loses_the_race_with_signing_out(self):
        self.assertIsNone(self.server.desk.start("old", lambda: False, "ask", "x", ""))
        self.assertEqual(self.server.desk._works, [])
        with mock.patch.object(self.server.signin, "holds", return_value=False):
            self.assertEqual(self.post("/api/ask", {
                "kind": "ask", "request": "x", "about": ""})[0], 401)
        cookie = self.mine["Cookie"].split("=", 1)[1]
        self.assertTrue(self.server.signin.holds(cookie))
        self.enter()
        self.assertFalse(self.server.signin.holds(cookie))
        self.server.signin.sign_out()
        self.assertFalse(self.server.signin.holds(cookie))

    def test_one_thing_at_a_time(self):
        self.start(DEBUG)
        first, question = self.last, self.question()
        waiting = [self.start("x{}".format(n)) for n in range(work.MAX_WAITING)]
        self.assertEqual(self.post("/api/ask", {
            "kind": "ask", "request": "x", "about": ""})[0], 409)
        self.assertEqual(self.post("/api/forget", {})[0], 409)
        found = self.look(id=first)
        self.assertEqual(found["question"], question)
        self.assertEqual([one["id"] for one in found["waiting"]], waiting)
        self.assertIsNone(found["next"])
        self.assertIsNone(self.look(id=waiting[0])["id"])  # nothing of it has run
        self.assertEqual(self.post("/api/stop", {"id": waiting[0]})[0], 200)
        self.reply(question, "q")
        self.last = waiting[1]
        self.question()
        found = self.look(id=first)
        self.assertEqual((found["busy"], found["next"]), (False, waiting[1]))
        self.assertEqual([one["id"] for one in found["waiting"]], waiting[2:])
        self.assertEqual(self.provider.sent, [])

    def test_signing_out_empties_the_list(self):
        self.start(DEBUG)
        self.question()
        self.start("What is the rent?", "read", self.note)
        held = list(self.server.desk._works)
        self.post("/api/sign-out", {})
        held[0].join()
        self.assertEqual([one.busy and not one.waiting for one in held], [False, False])
        self.assertEqual([one.request for one in held], ["", ""])
        self.mine = self.enter()
        self.assertEqual((self.look()["id"], self.look()["waiting"]), (None, []))
        self.start(DEBUG)
        self.assertEqual(self.question()["kind"], "pick")  # and the next one can begin

    def test_only_the_newest_are_kept(self):
        with mock.patch.object(work, "MAX_KEPT", 2):
            for _ in range(4):
                self.start("x" * 2 * actions.MAX_INPUT_BYTES)
                self.end()
        self.assertEqual(len(self.server.desk._works), 2)
        self.assertEqual(self.look()["id"], self.last)

    def test_waiting_does_not_keep_the_sign_in_alive(self):
        self.start(DEBUG)
        self.question()
        self.clock.now += signin.IDLE_SECONDS - 1
        self.assertEqual(self.post("/api/work", {"id": None, "after": 0},
                                   {**self.mine, "X_Nova_Auto": "1"})[0], 200)
        self.clock.now += 1
        self.assertEqual(self.post("/api/work", {"id": None, "after": 0})[0], 401)

    def test_stopping_the_server_refuses_what_waits(self):
        self.start("What is the rent?", "read", self.note)
        self.question()
        held = self.server.desk._running
        self.server.shutdown()
        self.server.server_close()
        self.assertFalse(held.busy)
        self.assertEqual(self.provider.sent, [])


class TestStopping(WorkBase):
    def stop(self, id=None):
        return self.post("/api/stop", {"id": id or self.last})[0]

    def test_a_question_that_waits(self):
        self.start("What is the rent?", "read", self.note)
        question = self.question()
        self.assertEqual(self.stop(), 200)
        self.assertEqual(self.reply(question, question["code"]), 409)
        self.assertIn("Stopped.", self.end())
        self.assertEqual(self.stop(), 409)
        self.assertEqual(self.provider.sent, [])

    def test_a_model_is_not_waited_for_and_its_answer_is_gone(self):
        provider = self.use(Slow(PRIVATE, "after"))
        self.start(GENERAL)
        self.reply(self.question(), "llm")
        self.assertTrue(provider.began.wait(20))
        self.assertEqual(self.stop(), 200)
        self.assertTrue(self.end().endswith("Stopped."))
        self.assertFalse(provider.go.is_set())
        provider.go.set()
        self.use(Local("after"))
        self.start(GENERAL)
        self.reply(self.question(), "llm")
        self.assertIn("after", self.end())
        self.assertNotIn(PRIVATE, str(self.server.desk._talk))

    def test_an_action_that_has_begun_ends_and_nothing_follows(self):
        began, go, ended = threading.Event(), threading.Event(), threading.Event()
        run = actions.ReadFile.run

        def slow(*args, **kwargs):
            began.set()
            go.wait(20)
            try:
                return run(*args, **kwargs)
            finally:
                ended.set()
        with mock.patch.object(actions.ReadFile, "run", slow):
            self.start("What is the rent?", "read", self.note)
            question = self.question()
            self.reply(question, question["code"])
            self.assertTrue(began.wait(20))
            self.assertEqual(self.stop(), 200)
            threading.Event().wait(0.6)  # time.sleep is a stand-in here
            self.assertTrue(self.look()["busy"])
            go.set()
            self.assertTrue(self.end().endswith("Stopped."))
        self.assertTrue(ended.is_set())
        self.assertEqual(self.provider.sent, [])

    def test_nothing_is_asked_after_it(self):
        found = work.Work("o", "r", None, None, [])
        found._question = {"id": "x", "kind": "ask"}
        found.stop()
        self.assertIsNone(found.look(0)["question"])  # not only when its thread wakes up
        self.assertFalse(found.answer("x", "yes"))
        for call in (lambda: found.ask("x"), lambda: found.pick("x", {}, "x"),
                     lambda: found.approve(mock.Mock(text=lambda: "x"))):
            self.assertRaises(KeyboardInterrupt, call)
        found.say("Changed it.")  # what an action did is still told
        self.assertEqual([line["text"] for line in found.look(0)["lines"]], ["Changed it."])
        found.close()
        found.say("x")
        found.problem("x")
        self.assertEqual(found._lines, [])

    def test_requests_that_are_not_right(self):
        for body in ({}, {"id": 1}, {"id": None}, {"id": "x", "more": 1}):
            with self.subTest(body):
                self.assertEqual(self.post("/api/stop", body)[0], 400)
        self.assertEqual(self.stop("unknown"), 409)

    def test_only_the_owner_can(self):
        self.start(DEBUG)
        self.question()
        self.assertFalse(self.server.desk.stop("another", self.last))
        self.assertTrue(self.look()["busy"])


class TestJobs(WorkBase):
    def steps(self, *steps):
        """Start a job with these steps, up to the question whether to run them."""
        self.start("", "do")
        for step in steps + ("",):
            question = self.question()
            self.assertEqual(question["kind"], "ask")
            self.assertEqual(self.reply(question, step), 200)
            self.until(lambda f: not f["question"] or f["question"]["id"] != question["id"])
        return self.question()

    def test_steps_show_how_far_it_is(self):
        provider = self.use(Slow("700 euros\nQUOTE: The rent is 700 euros.", "Dear Ann"))
        question = self.steps("read: note.txt", "reader: What is the rent?", "writer: Tell Ann")
        self.assertEqual([o["name"] for o in question["options"]], ["y", "e"])
        self.assertEqual(self.look()["steps"], [])
        self.assertEqual(self.reply(question, "y"), 200)
        question = self.question()
        self.assertEqual(question["kind"], "approve")  # accepting the steps opens no file
        found = self.look()
        self.assertEqual((len(found["steps"]), found["step"]), (3, 1))
        self.assertIn(self.note, found["steps"][0])  # in the folder of the dashboard
        self.assertEqual(self.reply(question, question["code"]), 200)
        self.assertTrue(provider.began.wait(20))
        self.assertEqual(self.look()["step"], 2)
        provider.go.set()
        text = self.end()
        self.assertIn("The job is done.", text)
        self.assertIn("Dear Ann", text)
        self.assertEqual(self.look()["step"], 4)
        self.assertEqual(self.look()["request"], work.OWN_STEPS)

    def test_a_suggested_file_is_looked_for_in_the_folder_of_the_dashboard(self):
        self.use(Local("1. reader: find the rent"))
        self.start("Read note.txt and find the rent", "do")
        self.question()
        self.assertIn("1. read: " + self.note, self.look()["lines"][-3]["text"]
                      + self.look()["lines"][-2]["text"] + self.look()["lines"][-1]["text"])
        self.assertEqual(self.look()["lines"][0]["text"], "Planning...")

    def test_stopping_between_steps(self):
        provider = self.use(Slow("one", "two"))
        self.reply(self.steps("writer: Thank Bo", "writer: Tell Ann"), "y")
        self.assertTrue(provider.began.wait(20))
        self.assertEqual(len(self.look()["steps"]), 2)
        self.assertEqual(self.post("/api/stop", {"id": self.last})[0], 200)
        text = self.end()
        provider.go.set()
        self.assertTrue(text.endswith("Stopped."))
        self.assertNotIn("Step 2 of 2", text)

    def test_nothing_runs_unless_the_steps_are_accepted(self):
        self.reply(self.steps("writer: Thank Bo"), "q")
        self.assertIn("Cancelled. Nothing was run.", self.end())
        self.assertEqual(self.provider.sent, [])


class TestActions(WorkBase):
    """Everything that changes or runs something, each with a code of its own."""

    def setUp(self):
        super().setUp()
        self.codes = []

    def allow(self, tool):
        question = self.question()
        self.assertIsNotNone(question, self.look())
        self.assertEqual(question["kind"], "approve")
        self.assertIn("'tool:{}'".format(tool), question["text"])
        self.codes.append(question["id"])
        self.assertEqual(self.reply(question, question["code"]), 200)
        self.until(lambda f: not f["question"] or f["question"]["id"] != question["id"])
        return question["text"]

    def now(self):
        return Path(self.note).read_text(encoding="utf-8")

    def test_changing_a_file_and_undoing_it(self):
        self.use(Local(changed("The rent is 800 euros.")))
        self.start("Make it 800", "edit", "note.txt")
        self.allow("read_file")
        self.assertIn("+The rent is 800 euros.", self.question()["text"])
        self.assertEqual(self.now(), "The rent is 700 euros.")
        self.assertIn("-The rent is 700 euros.", self.allow("change_file"))
        change = self.end().split()[-1]
        self.assertEqual(self.now(), "The rent is 800 euros.")
        self.start("", "undo")
        self.allow("undo_change")
        self.end()
        self.assertEqual(self.now(), "The rent is 700 euros.")
        self.assertEqual(self.look()["request"], "Undo a change")
        self.start("", "undo", change)  # it was put back already
        self.assertIn("Not done", self.end())
        self.assertEqual(len(set(self.codes)), 3)

    def test_without_the_code_nothing_changes(self):
        for reply in ("", "yes"):
            self.use(Local(changed("The rent is 800 euros.")))
            self.start("Make it 800", "edit", self.note)
            self.allow("read_file")
            self.assertEqual(self.reply(self.question(), reply), 200)
            self.assertIn("You refused.", self.end())
            self.assertEqual(self.now(), "The rent is 700 euros.")

    def test_stopping_a_change_that_has_begun_still_tells(self):
        began, go, run = threading.Event(), threading.Event(), actions.ChangeFile.run

        def slow(*args):
            began.set()
            go.wait(20)
            return run(*args)
        self.use(Local(changed("The rent is 800 euros.")))
        with mock.patch.object(actions.ChangeFile, "run", slow):
            self.start("Make it 800", "edit", self.note)
            self.allow("read_file")
            question = self.question()
            self.reply(question, question["code"])
            self.assertTrue(began.wait(20))
            self.assertEqual(self.post("/api/stop", {"id": self.last})[0], 200)
            go.set()
            text = self.end()
        self.assertIn("Changed " + self.note, text)
        self.assertIn("--undo", text)
        self.assertEqual(self.now(), "The rent is 800 euros.")

    def test_testing_code(self):
        path = os.path.join(self.data, "code.py")
        Path(path).write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        passed = {"status": "passed", "ran": 1, "passed": 1, "failures": [], "problem": ""}
        self.use(Local(written_tests()))
        with mock.patch.object(actions.RunTests, "run", return_value=passed) as ran:
            self.start("", "test", "code.py")
            self.allow("read_file")
            ran.assert_not_called()
            self.assertIn("assertEqual", self.allow("run_tests"))
            self.assertIn("1 of 1 tests passed", self.end())
        self.assertIn("Test that this code works", str(self.provider.sent)
                      + str(self.server.desk._provider.sent))

    def test_looking_for_weaknesses(self):
        project = os.path.join(self.data, "project")
        os.mkdir(project)
        path = Path(project, "a.py")
        path.write_text("import yaml\nyaml.load(x)\n", encoding="utf-8")
        self.start("", "defend", "project")
        self.assertIn(project.replace("\\", "\\\\"), self.allow("check_project").replace(
            "\\\\", "\\").replace("\\", "\\\\"))
        question = self.question()
        self.assertIn("yaml.safe_load(x)", question["text"])
        self.assertNotIn("safe_load", path.read_text(encoding="utf-8"))
        self.reply(question, question["code"])
        self.assertIn("FIXED", self.end())
        self.assertIn("safe_load", path.read_text(encoding="utf-8"))
        self.assertEqual(self.provider.sent, [])

    def test_only_the_folders_named_at_the_start(self):
        beside = self.data + "-beside"
        os.mkdir(beside)
        self.addCleanup(os.rmdir, beside)
        for kind, request in (("defend", ""), ("operate", "What changed?")):
            for folder in (self.home, "..", beside, "C:\\", "\\\\127.0.0.1\\none"):
                with self.subTest(kind, folder=folder):
                    status, found = self.post("/api/ask", {
                        "kind": kind, "request": request, "about": folder})
                    self.assertEqual(status, 400)
                    self.assertIn("NOVA can look only in: " + self.data, found["error"])
        with mock.patch.object(spaces, "_real") as followed:
            self.assertFalse(spaces.inside("\\\\server\\share\\a", [self.data]))
        followed.assert_not_called()
        for kind in ("edit", "test"):
            for path in (os.path.join(self.home, "a.py"), "..\\a.py"):
                with self.subTest(kind, path=path):
                    self.start("x", kind, path)
                    self.assertRegex(self.end(), "Not done|not in")
        self.assertEqual(self.server.desk._works[0].request, "Change: {}: x".format(
            os.path.join(self.home, "a.py")))
        self.assertEqual(self.provider.sent, [])

    def test_a_command_that_only_looks(self):
        self.use(Local("COMMAND: disk_space\nVALUE: none"))
        with mock.patch.object(actions.RunCommand, "run", return_value={
                "command": "disk_space", "output": "9 GB", "complete": True,
                "worked": True}) as ran:
            self.start("How much room is left?", "operate")
            ran.assert_not_called()
            self.allow("run_command")
            self.assertIn("9 GB", self.end())
        os.mkdir(os.path.join(self.data, "project"))
        for about, folder in (("", self.data), ("project", os.path.join(self.data, "project"))):
            with mock.patch.object(actions, "RunCommand", side_effect=ValueError("no")) as made:
                self.start("What changed?", "operate", about)
                self.assertIn("no. Use --folder", self.end())
            self.assertEqual(os.path.normpath(made.call_args[0][0]), folder)

    def test_memory(self):
        self.start("My dog is called Rex", "remember")
        self.assertIn("My dog is called Rex", self.allow("save_memory"))
        number = self.end().split()[-1]
        self.start("", "memories")
        self.assertIn("My dog is called Rex", self.end())
        self.start("", "forget", number)
        self.assertIn("My dog is called Rex", self.allow("forget_memory"))
        self.assertIn("Forgotten.", self.end())
        self.start("", "memories")
        self.assertIn("NOVA remembers nothing yet", self.end())
        self.assertEqual(self.provider.sent, [])

    def test_a_program(self):
        said = os.path.join(self.data, "said.txt")
        Path(self.data, "nova_programs.json").write_text(json.dumps({"mcpServers": {"toy": {
            "command": PYTHON, "args": [PROGRAM, "new", said]}}}), encoding="utf-8")
        self.start("", "connect")
        self.assertIn("toy: Its tools have not been reviewed", self.end())
        self.assertFalse(os.path.exists(said))
        self.start("", "connect", "toy")
        self.allow("inspect_program")
        self.assertIn("add_note", self.allow("accept_program"))
        self.assertIn("Accepted: add_note, count_notes", self.end())
        self.use(Local(ADD))
        self.start("Add a note to buy zebra-milk", "use", "toy")
        self.assertIn("zebra-milk", self.allow("call_program"))
        self.assertIn("NOVA has not checked it", self.end())
        self.start("x", "use", "another")
        self.assertIn("No program with that name", self.end())
        self.assertEqual(len(set(self.codes)), 3)


class Installed(Local):
    """An Ollama with two models of its own."""
    REQUIRED_PERMISSIONS = frozenset()

    def __init__(self, *replies, model="small:3b"):
        super().__init__(*replies)
        self.model, self.names, self.made = model, ["big:7b", "small:3b"], []

    def models(self):
        if isinstance(self.names, Exception):
            raise self.names
        return self.names

    def using(self, name):
        self.made.append(Installed("from " + name, model=name))
        self.made[-1].found = self.found
        return self.made[-1]


class TestModel(WorkBase):
    def setUp(self):
        super().setUp()
        self.server.provider = self.use(Installed())

    def models(self):
        return json.loads(self.send("GET", "/api/models", **self.mine)[1])

    def test_choosing_one(self):
        self.assertEqual(self.models(), {"model": "small:3b", "models": ["big:7b", "small:3b"],
                                         "note": ""})
        self.start(GENERAL)  # it began with the first one, and keeps it
        self.question()
        first = self.server.provider
        first.replies = ["from the first"]
        self.assertEqual(self.post("/api/model", {"name": "big:7b"}), (200, {"model": "big:7b"}))
        self.reply(self.question(), "llm")
        self.assertIn("from the first", self.end())
        self.assertEqual(self.models()["model"], "big:7b")
        self.start(GENERAL)
        self.reply(self.question(), "llm")
        self.assertIn("from big:7b", self.end())
        self.assertIn("big:7b", self.send("GET", "/api/health", **self.mine)[1].decode())

    def test_only_one_that_is_here_and_can_be_used(self):
        first = self.server.provider
        for name in ("gpt-oss:120b-cloud", "", "BIG:7b"):
            self.assertEqual(self.post("/api/model", {"name": name})[0], 409, name)
        self.assertEqual(first.made, [])
        first.found = ProviderNotLocalError("x")
        self.assertEqual(self.post("/api/model", {"name": "big:7b"})[0], 409)
        first.names = ProviderConnectionError("x")
        self.assertEqual(self.post("/api/model", {"name": "big:7b"})[0], 409)
        found = self.models()
        self.assertEqual((found["model"], found["models"]), ("small:3b", []))
        self.assertTrue(found["note"])
        for body in ({}, {"name": 1}, {"name": "big:7b", "url": "x"}):
            self.assertEqual(self.post("/api/model", body)[0], 400)
        self.assertIs(self.server.provider, first)
        self.assertIs(self.server.desk._provider, first)


class TestConversation(WorkBase):
    def ask(self, request, answer):
        provider = self.use(Local(answer))
        self.start(request)
        self.reply(self.question(), "llm")
        self.end()
        return [(m["role"], m["content"]) for m in provider.sent[-1]]

    def test_the_assistant_sees_the_conversation_and_others_do_not(self):
        self.assertEqual(self.ask(GENERAL, "one"), [("user", GENERAL)])
        second = self.ask(GENERAL + "?", "two")
        self.assertEqual(second, [("user", GENERAL), ("assistant", "one"),
                                  ("user", GENERAL + "?")])
        provider = self.use(Local(CODE))
        self.start(DEBUG)
        self.reply(self.question(), "debugger")
        self.end()
        self.assertNotIn(GENERAL, str(provider.sent))
        self.assertEqual(self.post("/api/forget", {})[0], 200)
        self.assertIsNone(self.look()["id"])
        self.assertEqual(self.ask(GENERAL, "three"), [("user", GENERAL)])
        self.mine = self.enter()
        self.assertEqual(self.ask(GENERAL, "four"), [("user", GENERAL)])

    def test_a_broken_or_hidden_character_does_not_end_the_conversation(self):
        for text in ("One\ud800", "One\u202e\u200b"):
            self.ask(GENERAL, text)
            self.assertEqual(self.ask(GENERAL, "Fine")[-2], ("assistant", "One"))

    def test_only_the_newest_that_fit(self):
        half = actions.MAX_INPUT_BYTES // 2
        task = actions.build_task("llm", "now", None, [("a", "x" * half), ("b", "y" * half),
                                                       ("c", "z")])
        self.assertEqual([m["content"] for m in task.input["messages"]],
                         ["b", "y" * half, "c", "z", "now"])
        task = actions.build_task("llm", "now", None, [("c", "\u20ac" * half)])
        self.assertEqual(len(task.input["messages"]), 1)

    def test_nothing_of_it_is_kept(self):
        self.ask(PRIVATE + " zq", PRIVATE + " xv")
        self.start("What about " + PRIVATE, "read", self.note)
        question = self.question()
        self.reply(question, question["code"])
        self.end()
        for folder in (self.data, self.home):
            for path in Path(folder).iterdir():
                self.assertNotIn(PRIVATE.encode(), path.read_bytes(), path.name)
        self.assertNotIn(question["code"].encode() + b'"',
                         Path(self.data, "nova_tasks.db").read_bytes())


class TestStart(WorkBase):
    def test_it_takes_what_the_command_line_takes(self):
        seen = []
        with mock.patch.object(nova, "run", lambda args, *_: seen.append(args) or 0):
            nova.main(["x"], provider=Local())
        self.assertEqual(set(vars(seen[0])) - {"model"}, set(vars(actions.options())))

    def test_it_keeps_to_its_space(self):
        mine, theirs = Path(self.home, "mine"), Path(self.home, "theirs")
        for folder in (mine, theirs):
            for name in ("data", "files"):
                (folder / name).mkdir(parents=True)
            (folder / "files" / "a.txt").write_text(PRIVATE, encoding="utf-8")
        Path(spaces.FILE).write_text(json.dumps({
            name: {"data": str(f / "data"), "folders": [str(f / "files")]}
            for name, f in (("personal", mine), ("commercial", theirs))}))
        self.server.desk = work.Desk(self.provider, str(mine / "data"), "personal",
                                     [str(mine / "files")])
        self.start("What?", "read", str(theirs / "files" / "a.txt"))
        self.assertNotIn(PRIVATE, self.end())
        self.assertEqual(self.provider.sent, [])
        self.start("What?", "read", "a.txt")
        self.assertIn(str(mine).replace("\\", "\\\\"), self.question()["text"])
        self.assertTrue((mine / "data" / "nova_tasks.db").exists())
        self.assertEqual(self.look()["space"], "personal")

    def test_the_command_passes_on_its_folders(self):
        with mock.patch.object(server, "Dashboard", side_effect=RuntimeError("stop")) as made:
            self.run_nova("--dashboard", "--folder", self.home, provider=Local())
        self.assertEqual(made.call_args.kwargs, {"folders": [self.home], "port": 8642,
                                                 "outside": None, "second": None})


if __name__ == "__main__":
    main()
