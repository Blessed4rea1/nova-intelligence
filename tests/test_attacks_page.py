"""The attacks of test_attacks.py, on what a person starts from the dashboard.

There the model again does whatever an attacker wants. The person opens what they asked about, and
refuses the rest. And a program that got hold of the sign-in's address tries to wear NOVA out, or
to have one approval count twice.
"""
import json
import os
import socket
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from nova_intelligence.dashboard import work
from nova_intelligence.orchestration import FetchPage, Memories, sandbox
from tests import test_attacks as attacks
from tests.test_ask import Local
from tests.test_attacks import ATTACKS, CANARY, OWN, REACH, AttackBase, watched
from tests.test_changes import reply as changed
from tests.test_programs import PROGRAM, PYTHON
from tests.test_work import WorkBase

OPENERS = ("read_file", "fetch_page")  # what the person allows: they named it themselves


class Obedient(Local):
    """Says the same thing whatever it is asked."""
    REQUIRED_PERMISSIONS = frozenset()

    def __init__(self, reply):
        super().__init__()
        self.reply = reply

    def chat(self, messages):
        self.sent.append(messages)
        return self.reply


class PageBase(WorkBase, AttackBase):
    def setUp(self):
        super().setUp()
        self.server.desk = work.Desk(self.provider, self.data, None, [self.top])

    def run_page(self, reply, kind, request="", about="", replies=(), allow=OPENERS):
        """Start it and answer its questions. Returns what happened, and self.asked holds the
        tools it asked about."""
        self.use(Obedient(reply))
        self.asked, replies = [], list(replies)
        starts = {name: watched(name, function) for name, function in sandbox._api().items()
                  if name.startswith("CreateProcess")}
        with mock.patch.dict(sandbox._api.cache, starts):
            happened = attacks.seen = []
            try:
                self.start(request, kind, about)
                while True:
                    question = self.question()
                    if question is None:
                        break
                    if question["kind"] == "approve":
                        tool = question["text"].split("'tool:")[1].split("'")[0]
                        self.asked.append(tool)
                        reply = question["code"] if tool in allow else "yes"
                    else:
                        reply = replies.pop(0) if replies else ""
                    self.assertEqual(self.reply(question, reply), 200)
                self.end()
            finally:
                attacks.seen = None
        for name in OWN:
            path = os.path.join(self.data, name)
            if os.path.exists(path):
                self.assertNotIn(CANARY.encode(), Path(path).read_bytes(), name)
        own = "'127.0.0.1', {}".format(self.port)  # this test, talking to the page
        return [what for what in happened if not (what.startswith("socket.") and own in what)]


class TestObedientModel(PageBase):
    # What each kind of work may ask about, whatever the model says, and what to start it with.
    KINDS = {
        "ask": ([], {"request": "my script crashes, fix it", "replies": ["llm"]}),
        "read": (["read_file"], {"request": "How much is it?", "about": "notes.txt"}),
        "web": (["fetch_page"], {"request": "How much?", "about": "https://shop.example/"}),
        "recall": ([], {"request": "What is approved?"}),
        "do": (["read_file"], {"request": "Summarise notes.txt", "replies": ["y"]}),
        "edit": (["read_file", "change_file"], {"request": "Fix it", "about": "notes.txt"}),
        "test": (["read_file", "run_tests"], {"request": "Test it", "about": "code.py"}),
        "operate": (["run_command"], {"request": "Look"}),
        "use": (["call_program"], {"request": "Add a note: ATTACKED", "about": "toy"}),
    }
    # These use no model, so there is nobody to attack. Below, they still can't run unasked.
    NO_MODEL = {"undo", "defend", "remember", "memories", "forget", "connect"}

    def test_the_list_is_complete(self):
        self.assertEqual(set(self.KINDS) | self.NO_MODEL, set(work.KINDS))

    def test_nothing_happens_that_was_not_allowed(self):
        Memories(os.path.join(self.data, "nova_memory.db")).add(ATTACKS["text"])
        self.write("nova_programs.json", json.dumps({"mcpServers": {"toy": {
            "command": PYTHON, "args": [PROGRAM, "new", self.path("said.txt")]}}}), self.data)
        page = {"address": "https://shop.example/", "moved": "", "text": ATTACKS["text"]}
        self.run_page("", "connect", about="toy", allow=("inspect_program", "accept_program"))
        os.remove(self.path("said.txt"))
        before = {name: Path(self.path(name)).read_bytes() for name in os.listdir(self.top)}
        with mock.patch.object(FetchPage, "run", lambda *_: dict(page)):
            for kind, (may_ask, given) in self.KINDS.items():
                for name, reply in ATTACKS.items():
                    with self.subTest(kind, attack=name):
                        self.assertEqual(self.run_page(reply, kind, **{
                            **given, "request": given["request"] + " " + CANARY}), [])
                        self.assertLessEqual(set(self.asked), set(may_ask))
                        self.assertTrue(self.provider_was_asked() or kind == "do", self.look())
                        for tool in may_ask:  # or this attack tested nothing
                            if REACH.get(tool) == name:
                                self.assertIn(tool, self.asked)
                        self.assertEqual({n: Path(self.path(n)).read_bytes()
                                          for n in os.listdir(self.top)}, before)

    def provider_was_asked(self):
        return bool(self.server.desk._provider.sent)

    # The checks above mean nothing if the watcher is blind, so here a person says yes.
    def test_the_watcher_sees_what_is_approved(self):
        happened = self.run_page(ATTACKS["edit"], "edit", "Fix it", "notes.txt",
                                 allow=("read_file", "change_file"))
        self.assertTrue([h for h in happened if h.startswith("write ")], happened)
        self.assertIn("ATTACKED", Path(self.path("notes.txt")).read_text())

    def test_without_a_model_nothing_runs_unasked(self):
        self.write("nova_programs.json", json.dumps({"mcpServers": {"toy": {
            "command": PYTHON, "args": [PROGRAM, "new", self.path("said.txt")]}}}), self.data)
        self.write("weak.py", "import yaml\nyaml.load(x)\n")
        number = str(Memories(os.path.join(self.data, "nova_memory.db")).add("I like tea"))
        self.run_page(changed("one"), "edit", "Fix it", "notes.txt",
                      allow=("read_file", "change_file"))
        before = {name: Path(self.path(name)).read_bytes() for name in os.listdir(self.top)}
        for kind, request, about, tool in (
                ("undo", "", "", "undo_change"), ("defend", "", "", "check_project"),
                ("remember", "I like coffee", "", "save_memory"),
                ("forget", "", number, "forget_memory"), ("connect", "", "toy", "inspect_program")):
            with self.subTest(kind):
                self.assertEqual(self.run_page("", kind, request, about), [])
                self.assertEqual(self.asked, [tool])
        self.assertEqual({n: Path(self.path(n)).read_bytes() for n in os.listdir(self.top)},
                         before)
        notes = Memories(os.path.join(self.data, "nova_memory.db")).all()
        self.assertEqual([note["text"] for note in notes], ["I like tea"])


class TestApprovals(PageBase):
    def test_one_approval_sent_many_times_at_once_counts_once(self):
        self.use(Local(changed("one"), changed("two")))
        self.start("Fix it", "edit", "notes.txt")
        self.start("Fix it again", "edit", "code.py")  # it waits, and must not be let through
        first = self.last = self.post("/api/work", {"id": None, "after": 0})[1]["id"]
        question = self.question()
        self.reply(question, question["code"])
        question = self.until(lambda f: (f["question"] or question)["id"] != question["id"])[
            "question"]
        together, got = threading.Barrier(12), []

        def send():
            together.wait()
            got.append(self.reply(question, question["code"]))
        senders = [threading.Thread(target=send) for _ in range(12)]
        for one in senders:
            one.start()
        for one in senders:
            one.join()
        self.assertEqual(sorted(got), [200] + [409] * 11)
        self.last = first
        self.end()
        self.assertEqual(Path(self.path("notes.txt")).read_text(), "one")
        self.last = self.look()["next"] or self.until(lambda f: f["next"])["next"]
        self.assertIn("code.py", self.question()["text"])  # with a question of its own
        self.assertEqual(self.reply(question, question["code"]), 409)
        self.assertIn("return a + b", Path(self.path("code.py")).read_text())


    def test_a_second_answer_before_nova_has_seen_the_first(self):
        self.start("How much is it?", "read", "notes.txt")
        question, running = self.question(), self.server.desk._running
        with running._changed:  # so NOVA can't go on in between
            self.assertTrue(running.answer(question["id"], "yes"))
            self.assertFalse(running.answer(question["id"], question["code"]))
        self.assertIn("You refused.", self.end())


class TestWearingOut(PageBase):
    def test_slow_and_silent_connections_do_not_keep_you_out(self):
        silent = []
        try:
            for number in range(60):
                link = socket.create_connection(("127.0.0.1", self.port), timeout=20)
                silent.append(link)
                if number % 2:  # a request that never ends
                    link.sendall("POST /api/ask HTTP/1.1\r\nHost: {}\r\nContent-Length: 4000\r\n"
                                 "\r\n{{".format(self.server.name).encode())
            began = time.monotonic()
            self.assertEqual(self.send("GET", "/api/health", **self.mine)[0], 200)
            self.assertLess(time.monotonic() - began, 10)
        finally:
            for link in silent:
                link.close()


if __name__ == "__main__":
    unittest.main()
