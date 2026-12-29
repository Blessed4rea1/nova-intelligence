"""NOVA changes a file only as shown and approved, keeps the old one, and can undo it."""
import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from nova_intelligence import NovaRuntime
from nova_intelligence import __main__ as nova
from nova_intelligence import actions
from nova_intelligence.orchestration import (Backups, ChangeFile, ContextAuthority, ReadFile,
                                             Task, ToolRefused, ToolRegistry, UndoChange,
                                             changes, files)
from nova_intelligence.orchestration.files import digest
from nova_intelligence.orchestration.workflows import in_style_of
from nova_intelligence.providers import ProviderRouter
from tests.test_files import FileBase
from tests.test_task_log import LogBase
from tests.test_workflows import Scripted

OLD = "Gate notes\n\nThe zebra-4417 gate opens at nine.\nTulips need sun.\n"
NEW = OLD.replace("nine", "ten")
KILLED = 9


def reply(text):
    return "<file>\n" + text + "\n</file>"


class ChangeBase(FileBase):
    def setUp(self):
        super().setUp()
        self.write("docs/notes.txt", OLD)
        self.kept = os.path.join(self.top, "kept")
        self.backups = Backups(self.kept)
        self.change = ChangeFile([self.folder], self.backups)
        self.undo = UndoChange([self.folder], self.backups)

    def now(self, path=None):
        with open(path or self.path, "rb") as f:
            return f.read()

    def args(self, text=NEW, path=None):
        path = path or self.path
        return {"path": path, "text": text, "sha256": digest(self.now(path))}

    def do(self, tool, args):
        args = tool.check(args)
        lines = tool.preview(args)
        return tool.run(args), lines

    def no(self, reason, tool, args, step="check"):
        with self.assertRaises(ToolRefused) as caught:
            getattr(tool, step)(args)
        self.assertIn(reason, str(caught.exception))


class TestChange(ChangeBase):
    def test_changes_the_file_and_undo_restores_it_exactly(self):
        for old in (OLD.encode(), b"\xef\xbb\xbf" + OLD.replace("\n", "\r\n").encode()):
            self.write("docs/notes.txt", old)
            done, _lines = self.do(self.change, self.args())
            bom = b"\xef\xbb\xbf" if old.startswith(b"\xef") else b""
            self.assertEqual(self.now(), bom + NEW.encode())
            self.assertEqual(done["path"], self.path)
            self.do(self.undo, {"change": done["change"]})
            self.assertEqual(self.now(), old)
        self.assertEqual(sorted(os.listdir(self.folder)), ["notes.txt"])  # nothing left over

    def test_shows_every_changed_line(self):
        long = "".join("line {}\n".format(n) for n in range(500))
        self.write("docs/notes.txt", long)
        new = "".join("row {}\n".format(n) for n in range(500))
        _done, lines = self.do(self.change, self.args(new))
        self.assertEqual(lines[0], "File: " + self.path)
        self.assertEqual(lines[1], "500 lines removed (-), 500 lines added (+)")
        for n in range(500):
            self.assertIn("-line {}".format(n), lines)
            self.assertIn("+row {}".format(n), lines)

    def test_shows_changes_that_are_hard_to_see(self):
        for new in (OLD.rstrip("\n"), OLD.replace("\n", "\r\n", 1), OLD.replace("sun.", "sun. "),
                    OLD.replace("sun.", "sun\u200b.")):
            with self.subTest(repr(new)):
                lines = self.change.preview(self.change.check(self.args(new)))
                self.assertNotIn("0 lines removed (-), 0 lines added (+)", lines)
                self.assertTrue([x for x in lines[2:] if x[:1] in "+-" and x])

    def test_changing_every_line_ending_is_not_hidden(self):
        lines = self.change.preview(self.change.check(self.args(OLD.replace("\n", "\r\n"))))
        self.assertIn("4 lines removed (-), 4 lines added (+)", lines)

    def test_warns_about_broken_python(self):
        path = self.write("docs/a.py", "x = 1\n")
        self.assertIn("WARNING", self.change.preview(self.args("x = = 1\n", path))[0])
        self.assertNotIn("WARNING", self.change.preview(self.args("x = 2\n", path))[0])

    def test_warns_when_an_edit_removes_something_still_used(self):
        """What qwen2.5-coder:3b really did when asked to round the tax."""
        old = ("RATE = 0.2\n\n\ndef total(prices):\n    return sum(prices) + EXTRA\n\n\n"
               "def tax(amount):\n    return amount * RATE\n")
        path = self.write("docs/a.py", old)
        lines = self.change.preview(self.args(old.replace("RATE = 0.2\n\n\n", ""), path))
        self.assertTrue(lines[0].endswith("no longer defined: RATE"), lines[0])  # not EXTRA
        self.assertNotIn("WARNING", self.change.preview(
            self.args(old.replace("0.2", "0.3"), path))[0])

    def test_refuses_if_the_file_changed_at_any_point(self):
        args = self.args()
        for step in ("check", "preview", "run"):
            self.write("docs/notes.txt", OLD + "mine\n")
            self.no("has changed", self.change, args, step)
            self.assertEqual(self.now(), (OLD + "mine\n").encode())

    def test_looks_once_more_just_before_replacing(self):
        args, real = self.args(), changes._write

        def write(path, data, like=None):
            real(path, data, like)
            if path.endswith(".tmp") and ".nova-" in path:
                self.write("docs/notes.txt", "mine\n")

        with mock.patch.object(changes, "_write", write):
            self.no("has changed", self.change, args, "run")
        self.assertEqual(self.now(), b"mine\n")
        self.assertEqual(os.listdir(self.folder), ["notes.txt"])

    def test_refuses_unsuitable_text(self):
        for text, reason in (("", "empty"), (" \n", "empty"), ("a\0b", "not text"),
                             (OLD, "changes nothing"), ("x" * 50_001, "over 50,000"),
                             ('password = "hunter2hunter2"', "password or key"),
                             ("\ud800", "can't be saved")):
            with self.subTest(reason):
                self.no(reason, self.change, self.args(text))
        self.assertEqual(self.now(), OLD.encode())
        self.assertFalse(os.path.exists(self.kept))

    def test_the_reading_rules_apply(self):
        args = self.args(path=self.outside)
        self.no("not in a folder", self.change, args)
        db = self.write("docs/nova_cie.db")
        self.no("plain text", self.change, self.args(path=db))
        self.no("not in a folder", self.change, {**args, "path": self.outside + "x"})
        linked = os.path.join(self.folder, "innocent.txt")
        os.link(self.outside, linked)
        self.no("second name", self.change, self.args(path=linked))
        self.no("second name", self.change, self.args(path=linked), "run")

    def test_its_own_code_is_off_limits(self):
        path = os.path.realpath(changes.__file__)
        tool = ChangeFile([os.path.dirname(path)], self.backups)
        for step in ("check", "preview", "run"):
            self.no("own code", tool, self.args("x = 1\n", path), step)

    def test_read_only_files_are_left_alone(self):
        os.chmod(self.path, 0o444)
        self.addCleanup(os.chmod, self.path, 0o666)
        self.no("read-only", self.change, self.args())

    @unittest.skipUnless(os.name == "nt", "Windows file attributes")
    def test_hidden_files_are_left_alone(self):
        subprocess.run(["attrib", "+h", self.path], check=True)
        self.no("hidden", self.change, self.args())

    @unittest.skipUnless(os.name == "nt", "Windows permissions")
    def test_permissions_and_the_download_mark_are_kept(self):
        subprocess.run(["icacls", self.path, "/inheritance:d", "/remove", "*S-1-5-32-545"],
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["icacls", self.path, "/deny", "*S-1-5-7:(R)"], check=True,
                       stdout=subprocess.DEVNULL)
        with open(self.path + ":Zone.Identifier", "w") as f:
            f.write("[ZoneTransfer]\nZoneId=3\n")

        def rules(path):
            out = subprocess.run(["icacls", path], capture_output=True, text=True).stdout
            return out.replace(path, "").split("\n\n")[0].split()

        before = rules(self.path)
        done, _lines = self.do(self.change, self.args())
        self.assertEqual(rules(self.path), before)
        self.assertIn("ANONYMOUS", " ".join(before))
        self.assertEqual(rules(os.path.join(self.kept, done["change"] + ".bak")), before)
        with open(self.path + ":Zone.Identifier") as f:
            self.assertIn("ZoneId=3", f.read())

    @unittest.skipUnless(os.name == "nt", "other systems allow this")
    def test_a_file_open_in_another_program_is_left_alone(self):
        args = self.args()
        with open(self.path, "rb"):
            self.no("another program", self.change, args, "run")
        self.assertEqual(self.now(), OLD.encode())
        self.assertEqual(os.listdir(self.folder), ["notes.txt"])
        self.assertIsNone(self.backups.latest())

    def test_no_backup_means_no_change(self):
        with mock.patch.object(Backups, "save", side_effect=OSError):
            self.no("can't be changed", self.change, self.args(), "run")
        self.assertEqual(self.now(), OLD.encode())


class TestUndo(ChangeBase):
    def step(self, text):
        return self.do(self.change, self.args(text))[0]["change"]

    def undo_latest(self):
        change = self.backups.latest()
        return change and self.do(self.undo, {"change": change})[0]["change"]

    def test_goes_back_one_change_at_a_time_and_forward_again(self):
        with mock.patch.object(changes.time, "time_ns", side_effect=range(1, 99)):
            self.step("one\n")
            self.step("two\n")
            back = self.undo_latest()
            self.assertEqual(self.now(), b"one\n")
            self.do(self.undo, {"change": back})  # undoing the undo
            self.assertEqual(self.now(), b"two\n")
            self.undo_latest()
            self.undo_latest()
            self.assertEqual(self.now(), OLD.encode())
            self.assertIsNone(self.undo_latest())

    def test_the_newest_change_to_any_file_comes_first(self):
        other = self.write("docs/other.txt", OLD)
        with mock.patch.object(changes.time, "time_ns", side_effect=range(1, 99)):
            self.step(NEW)
            newer = self.do(self.change, self.args("other\n", other))[0]["change"]
        self.assertEqual(self.backups.latest(), newer)

    def test_never_overwrites_later_work(self):
        change = self.step(NEW)
        self.write("docs/notes.txt", NEW + "mine\n")
        self.assertIsNone(self.backups.latest())
        for step in ("check", "preview", "run"):
            self.no("has changed", self.undo, {"change": change}, step)
        self.assertEqual(self.now(), (NEW + "mine\n").encode())

    def test_shows_the_difference_first(self):
        change = self.step(NEW)
        lines = self.undo.preview({"change": change})
        self.assertIn("Undoes the change made on", lines[0])
        self.assertIn("-The zebra-4417 gate opens at ten.", lines)
        self.assertIn("+The zebra-4417 gate opens at nine.", lines)

    def test_bad_ids_and_damaged_backups(self):
        change = self.step(NEW)
        for bad in ("", "..", "../notes", change + "/../x", "newest", change.upper() + "0"):
            self.no("not the id", self.undo, {"change": bad})
        self.no("no backup", self.undo, {"change": "20260101-000000-abcdef"})
        with open(os.path.join(self.kept, change + ".bak"), "ab") as f:
            f.write(b"x")
        self.no("damaged", self.undo, {"change": change})
        self.assertEqual(self.now(), NEW.encode())

    def test_a_record_cannot_point_outside_the_folders(self):
        change = self.step(NEW)
        record = os.path.join(self.kept, change + ".json")
        with open(record) as f:
            data = json.load(f)
        with open(record, "w") as f:
            json.dump({**data, "path": self.outside, "after": digest(self.now(self.outside))}, f)
        for step in ("check", "preview", "run"):
            self.no("not in a folder", self.undo, {"change": change}, step)

    def test_a_record_cannot_make_it_contact_another_computer(self):
        change = self.step(NEW)
        record = os.path.join(self.kept, change + ".json")
        with open(record) as f:
            data = json.load(f)
        with open(record, "w") as f:
            json.dump({**data, "path": "\\\\server\\share\\a.txt"}, f)
        with mock.patch.object(files, "open", side_effect=AssertionError, create=True):
            for step in ("check", "preview", "run"):
                self.no("file on this computer", self.undo, {"change": change}, step)

    def test_git_ignores_the_backups(self):
        self.step(NEW)
        with open(os.path.join(self.kept, ".gitignore")) as f:
            self.assertEqual(f.read(), "*\n")


CHILD = """
import os, sys
from nova_intelligence.orchestration import Backups, ChangeFile, UndoChange, changes
target, half, count = int(sys.argv[1]), sys.argv[2] == "half", 0

def stops(real, name):
    def step(*args):
        global count
        count += 1
        if count == target:
            if half and name == "_write":
                with open(args[0], "xb") as f:
                    f.write(args[1][:len(args[1]) // 2])
            os._exit(9)
        return real(*args)
    return step

changes._write = stops(changes._write, "_write")
changes._copy_access = stops(changes._copy_access, "_copy_access")
real_os = changes.os
class Os:
    replace = staticmethod(stops(real_os.replace, "replace"))
    def __getattr__(self, name):
        return getattr(real_os, name)
changes.os = Os()
tool = {"change": ChangeFile, "undo": UndoChange}[sys.argv[3]]([sys.argv[4]], Backups(sys.argv[5]))
import json
tool.run(json.loads(sys.argv[6]))
"""


class TestKilled(ChangeBase):
    """NOVA is killed before every step of a write, and halfway through each file."""

    def sweep(self, name, before, after):
        stops = 0
        for how in ("before", "half"):
            for target in range(1, 30):
                self.setUp()
                args = self.args()
                if name == "undo":
                    args = {"change": self.do(self.change, args)[0]["change"]}
                done = subprocess.run(
                    [sys.executable, "-c", CHILD, str(target), how, name, self.folder, self.kept,
                     json.dumps(args)], capture_output=True, text=True)
                self.assertIn(done.returncode, (0, KILLED), done.stderr)
                if done.returncode == 0:
                    self.assertEqual(self.now(), after)
                    break
                stops += 1
                with self.subTest(how=how, target=target):
                    self.assertEqual(self.now(), before)
                    self.assertEqual(self.do(getattr(self, name), args)[0]["path"], self.path)
                    self.assertEqual(self.now(), after)
        self.assertGreaterEqual(stops, 12)

    def test_a_change(self):
        self.sweep("change", OLD.encode(), NEW.encode())

    def test_an_undo(self):
        self.sweep("undo", NEW.encode(), OLD.encode())


class TestStyle(unittest.TestCase):
    def test_line_endings_and_empty_ends_are_kept(self):
        for old, new, wanted in (
                ("a\nb\n", "a\nc", "a\nc\n"), ("a\r\nb\r\n", "a\nc", "a\r\nc\r\n"),
                ("a\nb", "a\nc\n", "a\nc"), ("\n\na\n\n", "b", "\n\nb\n\n"),
                ("a\r\nb", "x\r\ny\n", "x\r\ny")):
            with self.subTest(repr(old)):
                self.assertEqual(in_style_of(old, new), wanted)


class TestEditDocument(LogBase, ChangeBase):
    def setUp(self):
        LogBase.setUp(self)
        log_path = self.path
        ChangeBase.setUp(self)
        self.document, self.log_path = self.path, log_path
        self.local, self.asked = Scripted(), []
        self.path = log_path
        self.log = self.open()
        self.path = self.document
        every = ["tool:read_file", "agent:editor", "tool:change_file", "tool:undo_change"]
        self.authority = ContextAuthority({"all": every, **{
            "no " + p: [q for q in every if q != p] for p in every}})

    def go(self, answers=(reply(NEW),), allow=lambda n: True, who="all", workflow="edit-document",
           **task_input):
        self.local.answers = list(answers)
        registry = ToolRegistry()
        for tool in (ReadFile([self.folder]), self.change, self.undo):
            registry.register(tool)
        registry.seal()

        def ask(request):
            self.asked.append(request)
            return allow(len(self.asked))

        runtime = NovaRuntime(ProviderRouter({"ollama": self.local}), authority=self.authority,
                              task_log=self.log, tools=registry, ask=ask)
        return runtime.execute(Task("t1", workflow, task_input or {
            "request": "Make it ten.", "path": self.document}, {}), self.authority.issue(who))

    def test_two_approvals_then_the_change(self):
        result = self.go()
        self.assertTrue(result.success, result.error_message)
        self.assertEqual(self.now(), NEW.encode())
        self.assertEqual([r.tool for r in self.asked], ["tool:read_file", "tool:change_file"])
        shown = self.asked[1].text()
        self.assertIn("+The zebra-4417 gate opens at ten.", shown)
        self.assertIn(self.document, shown)
        undone = self.go(workflow="undo-edit", change=result.output["change"])
        self.assertTrue(undone.success, undone.error_message)
        self.assertEqual(self.now(), OLD.encode())

    def test_a_no_changes_nothing(self):
        for stop in (1, 2):
            self.asked = []
            result = self.go(allow=lambda n: n != stop)
            self.assertEqual(result.error_code, "APPROVAL_DENIED")
            self.assertEqual(self.now(), OLD.encode())
            self.assertFalse(os.path.exists(self.kept))

    def test_an_edit_made_during_the_question_wins(self):
        def allow(n):
            if n == 2:
                self.write("docs/notes.txt", "mine\n")
            return True
        self.assertEqual(self.go(allow=allow).error_code, "TOOL_REFUSED")
        self.assertEqual(self.now(), b"mine\n")

    def test_an_edit_made_while_the_model_works_wins(self):
        def answer():
            self.write("docs/notes.txt", "mine\n")
            return reply(NEW)
        self.assertEqual(self.go([answer]).error_code, "TOOL_REFUSED")
        self.assertEqual((self.now(), len(self.asked)), (b"mine\n", 1))

    def test_the_question_shows_what_cannot_be_seen(self):
        self.go([reply(NEW.replace("sun.", "sun\u202e\x1b[2J.  "))])
        shown = self.asked[1].text()
        self.assertNotIn("\n<space>\n", shown)  # an unchanged empty line looks empty
        self.assertIn("+Tulips need sun<U+202E><U+001B>[2J.<space><space>", shown)
        self.assertNotIn("\x1b", shown)

    def test_every_permission_is_needed_before_anyone_is_asked(self):
        for missing in ("tool:read_file", "agent:editor", "tool:change_file"):
            self.assertEqual(self.go(who="no " + missing).error_code, "PERMISSION_DENIED")
        self.assertEqual(self.go(who="no tool:undo_change", workflow="undo-edit",
                                 change="x").error_code, "PERMISSION_DENIED")
        self.assertEqual((self.asked, self.local.sent), ([], []))

    def test_unusable_answers_change_nothing(self):
        for answer in ("Done!", "<file>\n" + NEW, "Sure:\n" + reply(NEW), reply(NEW) + "\nDone",
                       reply(NEW + "</material-0123456789ab>")):
            self.assertEqual(self.go([answer]).error_code, "EDIT_UNREADABLE", answer)
        self.assertEqual(self.go([reply(OLD)]).error_code, "TOOL_REFUSED")
        self.assertEqual(self.now(), OLD.encode())
        self.assertNotIn("tool:change_file", [r.tool for r in self.asked])

    def test_a_file_too_big_for_the_model_is_not_cut(self):
        self.write("docs/notes.txt", OLD * 40)
        self.assertEqual(self.go().error_code, "INPUT_TOO_LONG")
        self.assertEqual(self.local.sent, [])

    def test_the_input_is_exact(self):
        for task_input in ({"request": "x"}, {"request": " ", "path": self.document},
                           {"request": "x", "path": self.document, "text": "y"}):
            self.assertEqual(self.go(**task_input).error_code, "WORKFLOW_FAILED")
        self.assertEqual(self.go(workflow="undo-edit", change="x", path="y").error_code,
                         "WORKFLOW_FAILED")
        self.assertEqual(self.asked, [])

    def test_the_log_holds_no_text_or_path(self):
        self.go()
        rows = json.dumps([r["payload"] for r in self.log._store.q("SELECT payload FROM audit")])
        self.assertIn("tool:change_file", rows)
        for private in ("zebra-4417", "notes.txt", "Make it ten"):
            self.assertNotIn(private, rows)


class TestCommand(ChangeBase):
    def run_nova(self, *args, answers=(reply(NEW),), typed=lambda code: code, folder=True):
        self.prompts, provider = [], Scripted()
        provider.answers = list(answers)

        def ask(prompt):
            self.prompts.append(prompt)
            return typed(prompt.split()[1])

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = nova.main([*args, *(["--folder", self.folder] if folder else []),
                              "--data", self.top], ask, provider)
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def test_edit_undo_and_undo_the_undo(self):
        self.assertEqual(self.run_nova("Make it ten.", "--edit", self.path), 0, self.err)
        self.assertEqual(self.now(), NEW.encode())
        self.assertIn("+The zebra-4417 gate opens at ten.", self.out)
        self.assertEqual(self.run_nova("--undo"), 0, self.err)
        self.assertEqual((self.now(), len(self.prompts)), (OLD.encode(), 1))
        self.assertEqual(self.run_nova("--undo", self.out.split()[-1]), 0, self.err)
        self.assertEqual(self.now(), NEW.encode())
        self.assertTrue(os.path.isdir(os.path.join(self.top, ".nova-backups")))

    def test_anything_but_the_code_changes_nothing(self):
        for typed in ("", "y", "yes"):
            self.assertEqual(self.run_nova("x", "--edit", self.path, typed=lambda c: typed), 1)
            self.assertEqual(self.now(), OLD.encode())
        self.run_nova("Make it ten.", "--edit", self.path)
        self.assertEqual(self.run_nova("--undo", typed=lambda c: ""), 1)
        self.assertEqual(self.now(), NEW.encode())

    def test_an_old_console_shows_codes_for_what_it_cannot_print(self):
        screen = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
        with mock.patch.object(sys, "stdout", screen), \
                mock.patch.object(actions, "handle", side_effect=lambda *a: print("n\u0456ne")):
            nova.main(["x"], provider=Scripted())
        screen.flush()
        self.assertIn(b"n\\u0456ne", screen.buffer.getvalue())

    def test_problems_are_explained(self):
        self.assertEqual(self.run_nova("--undo"), 2)
        self.assertIn("no change to undo", self.err)
        self.assertEqual(self.run_nova("x", "--undo"), 2)
        self.assertIn("takes no request", self.err)
        self.assertEqual(self.run_nova(" ", "--edit", self.path), 2)
        self.assertEqual(self.prompts, [])
        with self.assertRaises(SystemExit):
            self.run_nova("x", "--edit", self.path, "--read", self.path)

    def test_a_damaged_backup_is_reported(self):
        self.run_nova("Make it ten.", "--edit", self.path)
        kept = os.path.join(self.top, ".nova-backups")
        backup = next(n for n in os.listdir(kept) if n.endswith(".bak"))
        with open(os.path.join(kept, backup), "ab") as f:
            f.write(b"x")
        self.assertEqual(self.run_nova("--undo"), 2)
        self.assertIn("damaged", self.err)


if __name__ == "__main__":
    unittest.main()
