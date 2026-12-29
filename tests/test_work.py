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
from tests.test_ask import CODE, DEBUG, Local
from tests.test_dashboard import PRIVATE, ServerBase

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

    def start(self, request, kind="ask", about=None):
        status, found = self.post("/api/ask", {"kind": kind, "request": request, "about": about})
        self.assertEqual(status, 200, found)
        self.last = found["id"]
        return self.last

    def look(self, who=None, after=0, id=None):
        status, found = self.post("/api/work", {"id": id or self.last, "after": after}, who)
        self.assertEqual(status, 200, found)
        return found

    def until(self, ready):
        for _ in range(1000):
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
        good = {"kind": "ask", "request": "x", "about": None}
        for change in ({"kind": "edit"}, {"kind": "operate"}, {"kind": "dashboard"}, {"kind": []},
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
        self.assertIsNone(self.server.desk.start("old", lambda: False, "ask", "x", None))
        self.assertEqual(self.server.desk._works, [])
        with mock.patch.object(self.server.signin, "holds", return_value=False):
            self.assertEqual(self.post("/api/ask", {
                "kind": "ask", "request": "x", "about": None})[0], 401)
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
            "kind": "ask", "request": "x", "about": None})[0], 409)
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

    def test_nothing_is_said_or_asked_after_it(self):
        found = work.Work("o", "r", None, None, [])
        found._question = {"id": "x", "kind": "ask"}
        found.stop()
        self.assertIsNone(found.look(0)["question"])  # not only when its thread wakes up
        self.assertFalse(found.answer("x", "yes"))
        for call in (lambda: found.say("x"), lambda: found.problem("x"),
                     lambda: found.ask("x"), lambda: found.pick("x", {}, "x"),
                     lambda: found.approve(mock.Mock(text=lambda: "x"))):
            self.assertRaises(KeyboardInterrupt, call)
        found._end("say", "Stopped.")
        self.assertEqual([line["text"] for line in found.look(0)["lines"]], ["Stopped."])
        found.close()
        found._end("say", "Stopped.")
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
        self.assertEqual(made.call_args.kwargs, {"folders": [self.home]})


if __name__ == "__main__":
    main()
