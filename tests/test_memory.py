"""NOVA remembers only what a person approved, keeps it here, and can forget it."""
import io
import json
import os
import sqlite3
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from nova_intelligence import NovaRuntime
from nova_intelligence import __main__ as nova
from nova_intelligence.cie.store import Store
from nova_intelligence.orchestration import (ContextAuthority, ForgetMemory, Memories,
                                             ReadMemories, SaveMemory, Task, ToolRefused,
                                             ToolRegistry, memory)
from nova_intelligence.orchestration.files import digest
from nova_intelligence.orchestration.memory import MAX_MEMORY_BYTES, memory_text
from nova_intelligence.orchestration.passages import select_notes
from nova_intelligence.providers import ProviderRouter
from tests.test_files import FileBase
from tests.test_task_log import LogBase
from tests.test_workflows import CloudScripted, Scripted

NOTE = "My zebra-4417 is called Miisu."
ANSWER = "Your zebra is called Miisu.\nQUOTE: My zebra-4417 is called Miisu."


def raw(path):
    with open(path, "rb") as file:
        return file.read()


class TestText(unittest.TestCase):
    def test_kept_word_for_word_on_one_line(self):
        self.assertEqual(memory_text("  My cat's Õnne,\n born  2020! "),
                         "My cat's Õnne, born 2020!")

    def test_refused(self):
        for text in ("", " \n ", "a\0b", "a\x1b[2Jb", "a\u202eb", "a\u200bb", "a\ud800",
                     "x" * (MAX_MEMORY_BYTES + 1), "Õ" * (MAX_MEMORY_BYTES // 2 + 1)):
            with self.subTest(ascii(text[:9])), self.assertRaises(ToolRefused):
                memory_text(text)
        self.assertEqual(len(memory_text("x" * MAX_MEMORY_BYTES)), MAX_MEMORY_BYTES)

    def test_passwords_and_keys(self):
        for text in ("My wifi password is hunter2", "Password: hunter2", "my PIN is 4821",
                     "The pass code for the shed is 99", "bank passwords are in a=1 b=2",
                     "The door code = 12#", "api key: abc", "My recovery codes are 11 22",
                     "ghp_" + "a" * 36, "use sk-" + "a1" * 15):
            with self.subTest(text), self.assertRaisesRegex(ToolRefused, "password"):
                memory_text(text)
        for text in ("I pinned the map", "The spare key is with Jaan", "Crispin is my cousin",
                     "My postcode is 10111"):
            self.assertEqual(memory_text(text), text)


class StoreBase(FileBase):
    def setUp(self):
        super().setUp()
        self.file = os.path.join(self.top, "m.db")
        self.notes = Memories(self.file)


class TestStore(StoreBase):
    def texts(self):
        return [m["text"] for m in Memories(self.file).all()]

    def test_saved_in_order_and_still_there_later(self):
        self.assertEqual([self.notes.add(t) for t in ("one", "two")], [1, 2])
        self.assertEqual(self.texts(), ["one", "two"])
        self.assertRegex(self.notes.get(2)["saved"], r"^\d{4}-\d\d-\d\d$")

    def test_looking_creates_nothing(self):
        self.assertEqual(self.notes.all(), [])
        with self.assertRaises(ToolRefused):
            self.notes.get(1)
        self.assertFalse(os.path.exists(self.file))

    def test_forgetting_removes_the_text_from_the_file(self):
        for text in ("one", NOTE, "three"):
            self.notes.add(text)
        self.assertIn(b"zebra", raw(self.file))
        self.notes.remove(2)
        self.assertEqual(self.texts(), ["one", "three"])
        self.assertNotIn(b"zebra", raw(self.file))
        with self.assertRaisesRegex(ToolRefused, "no memory"):
            self.notes.remove(2)

    def test_a_number_is_never_used_again(self):
        self.notes.add("one")
        self.notes.remove(1)
        self.assertEqual(self.notes.add("two"), 2)

    def test_the_same_note_and_a_full_memory(self):
        self.notes.add("My cat")
        for step in (self.notes.check_new, self.notes.add):
            with self.assertRaisesRegex(ToolRefused, "already"):
                step("my CAT")
            with mock.patch.object(memory, "MAX_MEMORIES", 1), \
                    self.assertRaisesRegex(ToolRefused, "full"):
                step("other")
        self.assertEqual(self.texts(), ["My cat"])

    def test_another_programs_database_is_left_alone(self):
        Store(self.file).db.close()  # such as CIE's
        before = digest(raw(self.file))
        for step in (self.notes.all, lambda: self.notes.add("x"), lambda: self.notes.remove(1)):
            with self.assertRaisesRegex(ToolRefused, "another program"):
                step()
        self.assertEqual(digest(raw(self.file)), before)

    def test_a_damaged_or_busy_file(self):
        self.write("m.db", b"not a database" * 100)
        with self.assertRaisesRegex(ToolRefused, "damaged"):
            self.notes.all()
        os.remove(self.file)
        self.notes.add("one")
        real = sqlite3.connect
        other = real(self.file, isolation_level=None)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        with mock.patch.object(sqlite3, "connect", lambda *a, **k: real(*a, timeout=0, **k)), \
                self.assertRaisesRegex(ToolRefused, "another program"):
            self.notes.add("two")
        other.execute("ROLLBACK")
        self.assertEqual(self.texts(), ["one"])

    def test_a_failure_half_way_saves_nothing(self):
        self.notes.add("one")
        with self.assertRaises(ZeroDivisionError), self.notes._open() as db:
            db.execute("DELETE FROM memories")
            1 / 0
        self.assertEqual(self.texts(), ["one"])


class TestWorkflow(LogBase):
    def setUp(self):
        super().setUp()
        self.log = self.open()
        self.notes = Memories(os.path.join(self.folder, "m.db"))
        self.local, self.cloud, self.asked = Scripted(), CloudScripted(), []
        self.every = ["tool:save_memory", "tool:read_memories", "tool:forget_memory",
                      "agent:memory-keeper", "llm:cloud"]
        self.authority = ContextAuthority({"all": self.every, **{
            "no " + p: [q for q in self.every if q != p] for p in self.every}})

    def go(self, workflow, task_input, allow=True, who="all", default="ollama", during=None):
        self.local.answers, self.cloud.answers = [ANSWER], [ANSWER]
        registry = ToolRegistry()
        for tool in (SaveMemory, ReadMemories, ForgetMemory):
            registry.register(tool(self.notes))
        registry.seal()

        def ask(request):
            self.asked.append(request)
            if during:
                during()
            return allow
        runtime = NovaRuntime(ProviderRouter({"ollama": self.local, "cloud": self.cloud},
                                             default),
                              authority=self.authority, task_log=self.log, tools=registry,
                              ask=ask)
        return runtime.execute(Task("t1", workflow, task_input, {}), self.authority.issue(who))

    def test_the_approved_text_is_what_is_saved(self):
        result = self.go("remember", {"text": "  My zebra-4417  is called\nMiisu. "})
        self.assertTrue(result.success, result.error_message)
        self.assertIn("Remember exactly this:\n  " + NOTE, self.asked[0].text())
        self.assertEqual([(m["id"], m["text"]) for m in self.notes.all()], [(1, NOTE)])
        self.assertEqual(self.local.sent, [])  # no model had a hand in it

    def test_a_no_changes_nothing(self):
        self.assertEqual(self.go("remember", {"text": NOTE}, allow=False).error_code,
                         "APPROVAL_DENIED")
        self.assertFalse(os.path.exists(self.notes.path))
        self.notes.add(NOTE)
        self.assertEqual(self.go("forget", {"id": 1}, allow=False).error_code, "APPROVAL_DENIED")
        self.assertEqual(len(self.notes.all()), 1)

    def test_every_save_asks_again(self):
        for text in ("one", "two"):
            self.assertTrue(self.go("remember", {"text": text}).success)
        self.assertEqual(len(self.asked), 2)

    def test_nobody_is_asked_about_what_is_refused(self):
        self.notes.add(NOTE)
        for workflow, task_input in (("remember", {"text": NOTE}), ("remember", {"text": " "}),
                                     ("remember", {"text": "My PIN is 4821"}),
                                     ("forget", {"id": 7})):
            self.assertEqual(self.go(workflow, task_input).error_code, "TOOL_REFUSED")
        self.assertEqual(self.asked, [])

    def test_saved_by_another_nova_during_the_question(self):
        result = self.go("remember", {"text": NOTE}, during=lambda: self.notes.add(NOTE))
        self.assertEqual(result.error_code, "TOOL_REFUSED")
        self.assertEqual(len(self.notes.all()), 1)

    def test_forgetting_shows_the_text_first(self):
        self.notes.add("one")
        self.notes.add(NOTE)
        self.assertTrue(self.go("forget", {"id": 2}).success)
        self.assertRegex(self.asked[0].text(), r"Forget memory 2, saved on [\d-]+:\n  " + NOTE)
        self.assertEqual([m["text"] for m in self.notes.all()], ["one"])

    def test_answers_from_the_notes_without_changing_them(self):
        self.notes.add(NOTE)
        self.notes.add("Later note.")
        before = digest(raw(self.notes.path))
        result = self.go("recall", {"request": "What is my zebra called?"})
        self.assertTrue(result.success, result.error_message)
        self.assertEqual(result.output["response"], ANSWER)
        self.assertEqual(result.critic["status"], "unproven")
        self.assertRegex(result.output["material"],
                         r"^[\d-]{10}: " + NOTE + r"\n[\d-]{10}: Later note\.\n$")
        self.assertIn(NOTE, self.local.sent[0][1]["content"])
        self.assertEqual((self.asked, digest(raw(self.notes.path))), ([], before))

    def test_a_made_up_quote_is_noticed(self):
        self.notes.add("My horse is brown.")
        self.assertEqual(self.go("recall", {"request": "Zebra?"}).critic["status"], "failed")

    def test_nothing_saved_yet(self):
        result = self.go("recall", {"request": "Zebra?"})
        self.assertIsNone(result.output["response"])
        self.assertEqual(self.local.sent, [])

    def test_many_notes(self):
        for n in range(80):
            self.notes.add("Filler {} about nothing in particular at all.".format(n))
        self.notes.add(NOTE)
        self.notes.add("x" * MAX_MEMORY_BYTES)
        output = self.go("recall", {"request": "What is my zebra called?"}).output
        self.assertFalse(output["complete"])
        self.assertIn(NOTE, output["material"])
        self.assertLessEqual(len(output["material"]), 1000)
        longest = self.go("recall", {"request": "x" * MAX_MEMORY_BYTES}).output
        self.assertIn("x" * MAX_MEMORY_BYTES, longest["material"])  # never cut in two

    def test_which_notes_the_model_sees(self):
        notes = ["my cat sleeps", "a", "the cat eats", "b", "c"]
        self.assertEqual(select_notes(notes, "Cat?", 99), ("\n".join(notes) + "\n", True))
        # The best match, then the newest, but shown oldest first.
        self.assertEqual(select_notes(notes, "Which cats eats?", 31),
                         ("my cat sleeps\nthe cat eats\nb\nc\n", False))
        self.assertEqual(select_notes(notes, "Dog?", 4), ("b\nc\n", False))

    def test_notes_never_go_to_a_cloud_model(self):
        self.notes.add(NOTE)
        result = self.go("recall", {"request": "Zebra?"}, default="cloud")
        self.assertEqual(result.error_code, "GUARDIAN_LOCAL_ONLY")
        result = self.go("memory-keeper", {"request": "Zebra?", "material": NOTE,
                                           "provider": "cloud"})
        self.assertEqual(result.error_code, "GUARDIAN_LOCAL_ONLY")
        self.assertEqual(self.go("recall", {"request": "Zebra?", "provider": "cloud"}
                                 ).error_code, "WORKFLOW_FAILED")
        self.assertEqual((self.local.sent, self.cloud.sent), ([], []))

    def test_each_permission_is_needed(self):
        self.notes.add(NOTE)
        for missing, workflow, task_input in (
                ("tool:save_memory", "remember", {"text": "x"}),
                ("tool:forget_memory", "forget", {"id": 1}),
                ("tool:read_memories", "list-memories", {}),
                ("tool:read_memories", "recall", {"request": "x"}),
                ("agent:memory-keeper", "recall", {"request": "x"})):
            result = self.go(workflow, task_input, who="no " + missing)
            self.assertEqual(result.error_code, "PERMISSION_DENIED", (missing, workflow))
        self.assertEqual((self.asked, self.local.sent, len(self.notes.all())), ([], [], 1))

    def test_the_input_is_exact(self):
        for workflow, task_input in (("remember", {"text": "a", "id": 1}), ("remember", {}),
                                     ("list-memories", {"x": 1}), ("forget", {"id": 1, "x": 1}),
                                     ("recall", {"request": " "}),
                                     ("recall", {"request": "x" * 1001})):
            self.assertEqual(self.go(workflow, task_input).error_code, "WORKFLOW_FAILED")
        for id in ("1", True):
            self.assertEqual(self.go("forget", {"id": id}).error_code, "TOOL_INPUT_INVALID")

    def test_the_log_holds_no_notes(self):
        self.go("remember", {"text": NOTE})
        self.go("recall", {"request": "What is my zebra called?"})
        self.go("list-memories", {})
        self.go("forget", {"id": 1})
        rows = json.dumps([r["payload"] for r in self.log._store.q("SELECT payload FROM audit")])
        for step in ("save_memory", "read_memories", "forget_memory", "memory-keeper"):
            self.assertIn(step, rows)
        self.assertNotIn("zebra", rows)
        self.assertNotIn("Miisu", rows)


class TestCommand(FileBase):
    def run_nova(self, *args, typed=lambda code: code):
        self.provider, self.prompts = Scripted(), []
        self.provider.answers = [ANSWER]

        def ask(prompt):
            self.prompts.append(prompt)
            return typed(prompt.split()[1])
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = nova.main([*args, "--data", self.top], ask, self.provider)
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def test_remember_recall_list_and_forget(self):
        self.assertEqual(self.run_nova(NOTE, "--remember"), 0, self.err)
        self.assertIn("--forget 1", self.out)
        self.assertEqual(self.run_nova("--recall", "What is my zebra called?"), 0, self.err)
        self.assertIn("called Miisu", self.out)
        self.assertNotIn("more than the model", self.out)
        self.assertEqual(self.run_nova("--memories"), 0)
        self.assertRegex(self.out, r"^ +1  [\d-]{10}  " + NOTE)
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.run_nova("--forget", "1"), 0)
        self.assertEqual(self.run_nova("--memories"), 0)
        self.assertIn("remembers nothing yet", self.out)
        self.assertEqual(self.run_nova("--recall", "Zebra?"), 1)
        self.assertIn("remembers nothing yet", self.out)

    def test_only_the_code_saves_or_forgets(self):
        for text in ("", "y", "yes"):
            self.assertEqual(self.run_nova("--remember", NOTE, typed=lambda code: text), 1)
        self.assertFalse(os.path.exists(os.path.join(self.top, "nova_memory.db")))
        self.run_nova("--remember", NOTE)
        self.assertEqual(self.run_nova("--forget", "1", typed=lambda code: "y"), 1)
        self.run_nova("--memories")
        self.assertIn(NOTE, self.out)

    def test_many_notes_say_so(self):
        notes = Memories(os.path.join(self.top, "nova_memory.db"))
        for n in range(80):
            notes.add("Filler {} about nothing in particular at all.".format(n))
        notes.add(NOTE)
        self.assertEqual(self.run_nova("--recall", "What is my zebra called?"), 0)
        self.assertIn("more than the model", self.out)

    def test_wrong_use(self):
        for args in (("--memories", "x"), ("--forget", "1", "x"), ("--recall", " "),
                     ("--recall", "x" * 1001)):
            self.assertEqual(self.run_nova(*args), 2, args)
        self.assertEqual(self.prompts, [])


if __name__ == "__main__":
    unittest.main()
