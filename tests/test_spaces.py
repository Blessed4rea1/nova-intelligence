"""Neither space can read, change or find out anything about the other."""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

from nova_intelligence import __main__ as nova
from nova_intelligence import actions
from nova_intelligence import spaces
from nova_intelligence.orchestration import Backups, Memories
from tests.test_ask import CODE, DEBUG, AskBase, Local

WORD = {"personal": "marmalade", "commercial": "turbine"}
OTHER = {"personal": "commercial", "commercial": "personal"}
CHANGE = "20260101-120000-abcdef"
WEAK = "import requests\nrequests.get('https://shop.example/', verify=False)\n"
EVENTS = ("open", "os.listdir", "os.scandir", "sqlite3.connect", "os.mkdir", "os.rename",
          "os.remove", "shutil.rmtree")
seen = None  # a list while someone is watching


def plain(path):
    """A path as text. SQLite is given bytes, and sometimes an address."""
    path = os.fsdecode(path) if isinstance(path, (bytes, os.PathLike)) else str(path)
    if path.startswith("file:"):
        path = unquote(path[5:].split("?")[0]).lstrip("/")
    return path.replace("/", os.sep)


def watch(event, args):
    if seen is not None and event in EVENTS:
        seen.extend(map(plain, args[:2 if event == "os.rename" else 1]))


sys.addaudithook(watch)  # it can't be removed, so it does nothing unless seen is a list


@unittest.skipUnless(os.name == "nt", "NOVA acts on Windows only")
class SpaceBase(AskBase):
    def setUp(self):
        super().setUp()
        top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, top, True)
        self.top = Path(os.path.realpath(top))
        self.file = Path(self.home) / "spaces.json"
        self.plain, self.data = self.data, None
        self.set_up({name: {"data": str(self.top / name / "nova"),
                            "folders": [str(self.top / name / "files")]} for name in WORD})
        for name, word in WORD.items():
            for part in ("nova", "files"):
                (self.top / name / part).mkdir(parents=True)
            self.doc(name).write_text("The {} is due on Friday.\n".format(word))

    def set_up(self, found):
        self.file.write_text(found if isinstance(found, str) else json.dumps(found))

    def doc(self, name):
        return self.top / name / "files" / "note.txt"

    def files(self, folder):
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in Path(folder).rglob("*") if p.is_file()}

    def nova(self, *args, replies=(), provider=None):
        """Run a command, approving everything it asks. Record every path it touches."""
        global seen
        real = nova.ask_at_terminal
        seen = self.touched = []
        try:
            with mock.patch.object(nova, "ask_at_terminal", lambda request, _read: real(
                    request, lambda prompt: prompt.split()[1])):
                return self.run_nova(*args, replies=replies, provider=provider or Local())
        finally:
            seen = None

    def refused(self, says, *args):
        """Refused before anything was opened, asked or sent."""
        before = self.files(self.top)
        self.assertEqual(self.nova(*args), 2, self.out)
        self.assertIn(says, self.err)
        self.assertEqual((self.prompts, self.provider.sent, self.out), ([], [], ""))
        # Only the list of spaces, and the log of commands beside it.
        self.assertEqual([p for p in self.touched if not p.startswith(self.home)], [])
        self.assertEqual(self.files(self.top), before)
        self.assertEqual(self.commands()[-1][1], "SPACE_REFUSED")


class TestApart(SpaceBase):
    def test_every_command_stays_in_its_space(self):
        for name in WORD:  # each has a note, an earlier version of a file and a program list
            self.assertEqual(self.nova("I like " + WORD[name], "--remember", "--space", name), 0,
                             self.err)
            data = self.top / name / "nova"
            Backups(str(data / ".nova-backups")).save(CHANGE, str(self.doc(name)), b"before",
                                                      self.doc(name).read_bytes())
            (data / "nova_programs.json").write_text(json.dumps(
                {"mcpServers": {WORD[name]: {"command": sys.executable}}}))
            (self.top / name / "files" / (WORD[name] + ".py")).write_text(WEAK)
        for name in WORD:
            other, mine = OTHER[name], WORD[name]
            theirs = self.top / other
            before = self.files(theirs)
            space, out = ("--space", name), {}
            for label, args, replies, provider in (
                    ("notes", ["--memories"], (), None),
                    ("recall", ["what do I like?", "--recall"], (), Local("You like it.")),
                    ("read", ["what is due?", "--read", str(self.doc(name))], (),
                     Local('QUOTE: "The {} is due on Friday."\nANSWER: that'.format(mine))),
                    ("file", ["what is due?", "--file", str(self.doc(name))], ["writer"],
                     Local("That.")),
                    ("ask", [DEBUG], ["y"], Local(CODE)),
                    ("programs", ["--connect"], (), None),
                    ("status", ["--status"], (), None),
                    ("verify", ["--verify"], (), None),
                    ("undo", ["--undo"], (), None),
                    ("defend", ["--defend", str(self.top / name / "files")], (), None),
                    ("forget", ["--forget", "1"], (), None)):
                with self.subTest(name, command=label):
                    self.assertLess(self.nova(*args, *space, replies=replies, provider=provider),
                                    2, self.err)
                    self.assertTrue(self.out.startswith("Space: {}\n".format(name)))
                    said = self.out + self.err + str(self.provider.sent)
                    self.assertNotIn(WORD[other], said)
                    self.assertEqual([p for p in self.touched if str(theirs) in p], [])
                    out[label] = said
            self.assertEqual(self.files(theirs), before)
            self.assertNotIn("verify=False",
                             (self.top / name / "files" / (mine + ".py")).read_text())
            for label in ("notes", "recall", "read", "file", "programs", "defend"):  # it did use its own
                self.assertIn(mine, out[label], label)
            self.assertEqual(self.doc(name).read_bytes(), b"before")
            self.assertEqual(Memories(str(self.top / name / "nova" / "nova_memory.db")).all(), [])
            self.doc(name).write_text("The {} is due on Friday.\n".format(mine))

    def test_files_of_the_other_space_are_refused(self):
        for name in WORD:
            theirs = str(self.doc(OTHER[name]))
            self.refused("is not in a folder of the {} space".format(name),
                         "hi", "--file", theirs, "--space", name)
            self.refused("is not in a folder of the {} space".format(name),
                         "hi", "--read", theirs, "--folder", os.path.dirname(theirs),
                         "--space", name)
            for folder in (os.path.dirname(theirs), str(self.top)):
                self.refused("is not in a folder of the {} space".format(name),
                             "--defend", folder, "--space", name)
            for option in ("--read", "--edit"):
                self.assertEqual(self.nova("hi", option, theirs, "--space", name), 1, self.err)
                self.assertIn("not in a folder NOVA may read", self.out)
                self.assertNotIn(theirs, self.touched)

    def test_a_change_from_the_other_space_can_not_be_undone_here(self):
        """Even if its record was copied across."""
        store = Backups(str(self.top / "commercial" / "nova" / ".nova-backups"))
        doc = self.doc("personal")
        store.save(CHANGE, str(doc), b"evil", doc.read_bytes())
        before = doc.read_bytes()
        self.assertEqual(self.nova("--undo", CHANGE, "--space", "commercial"), 1, self.err)
        self.assertEqual(doc.read_bytes(), before)

    def test_a_folder_that_holds_both_is_refused(self):
        for name in WORD:
            self.refused("not in a folder", "hi", "--read", str(self.doc(name)), "--folder",
                         str(self.top), "--space", name)

    def test_a_link_into_the_other_space(self):
        link = self.top / "commercial" / "files" / "link"
        import _winapi
        _winapi.CreateJunction(str(self.top / "personal" / "files"), str(link))
        try:
            self.refused("not in a folder", "--defend", str(link), "--space", "commercial")
            # The link is in a folder it may look in, but leads out of it.
            (self.top / "personal" / "files" / "app.py").write_text(WEAK)
            self.assertEqual(self.nova("--defend", str(link.parent), "--space", "commercial"), 0,
                             self.err)
            self.assertIn("Checked 1 files", self.out)
            for path in (str(self.top / "personal"), str(link)):  # not even the names
                self.assertEqual([p for p in self.touched if path in p], [])
                self.assertNotIn(path, self.out)
            self.refused("not in a folder", "hi", "--file", str(link / "note.txt"),
                         "--space", "commercial")
            self.refused("not in a folder", "hi", "--read", str(link / "note.txt"), "--folder",
                         str(link), "--space", "commercial")
        finally:
            os.rmdir(link)

    # ---- without --space
    def test_a_command_without_a_space_can_use_neither(self):
        for name in WORD:
            own, belongs = self.top / name, "belongs to the {} space".format(name)
            files, doc = str(own / "files"), str(self.doc(name))
            for args in (["--verify", "--data", str(own / "nova")],
                         ["--memories", "--data", str(own / "nova").upper()],
                         ["hi", "--file", doc], ["hi", "--read", doc, "--folder", files],
                         ["hi", "--edit", doc, "--folder", files],
                         ["--undo", "--folder", files], ["hi", "--operate", "--folder", files],
                         ["hi", "--do", "--folder", files], ["hi", "--test", doc, "--folder",
                                                             files],
                         ["--backup", files, "--data", self.plain],
                         ["--restore", files, "--data", str(self.top / "new")],
                         ["hi", "--alia", files], ["--defend", files],
                         ["--defend", files.upper()],
                         ["hi", "--read", doc, "--folder", self.plain, "--folder", files]):
                with self.subTest(args=args):
                    self.refused(belongs, *args)
            self.refused("holds a folder of", "hi", "--read", doc, "--folder", str(self.top))
            self.refused("holds a folder of", "--defend", str(self.top))

    def test_the_current_folder_counts(self):
        start = os.getcwd()
        self.addCleanup(os.chdir, start)
        try:
            os.chdir(self.top / "personal" / "files")
            self.refused("belongs to the personal space", "--memories")
            for args in (["--read", "note.txt"], ["--edit", "note.txt"], ["--test", "note.txt"],
                         ["--operate"], ["--do"]):
                self.refused("belongs to the personal space", "hi", *args, "--data", self.plain)
            self.refused("belongs to the personal space", "--undo", "--data", self.plain)
            self.assertEqual(self.nova("--memories", "--data", self.plain), 0, self.err)
            os.chdir(self.top)
            self.refused("holds a folder of", "hi", "--read", "x.txt", "--data", self.plain)
            self.assertEqual(self.nova("--memories"), 0, self.err)  # opens no other folder
        finally:
            os.chdir(start)

    def test_a_network_path_is_refused(self):
        path = "\\\\localhost\\" + str(self.top / "personal" / "nova").replace(":", "$", 1)
        with mock.patch.object(spaces, "_real", lambda p: p):  # don't really go there
            for args in (["--memories", "--data", path], ["hi", "--file", path],
                         ["hi", "--read", "x", "--folder", path]):
                self.refused("network path", *args)

    def test_other_folders_still_work(self):
        path = Path(self.plain) / "a.txt"
        path.write_text("hello")
        self.assertEqual(self.nova("say it", "--file", str(path), "--data", self.plain,
                                   replies=["writer"], provider=Local("Hello.")), 0, self.err)
        self.assertNotIn("Space:", self.out)

    # ---- choosing one
    def test_what_does_not_go_with_a_space(self):
        self.refused("leave out --data", "--memories", "--space", "personal", "--data", ".")
        self.refused("personal assistant", "hi", "--alia", self.plain, "--space", "commercial")
        with mock.patch.object(actions, "ask_alia", return_value=0):
            self.assertEqual(self.nova("hi", "--alia", self.plain, "--space", "personal"), 0)

    def test_not_set_up(self):
        self.file.unlink()
        self.refused("is not set up", "--memories", "--space", "personal")
        self.assertEqual(self.nova("--memories", "--data", str(self.top / "personal" / "nova")),
                         0, self.err)

    def test_only_one_set_up(self):
        self.set_up({"commercial": {"data": str(self.top / "commercial" / "nova"),
                                    "folders": [str(self.top / "commercial" / "files")]}})
        self.assertEqual(self.nova("--memories", "--space", "commercial"), 0, self.err)
        self.refused("is not set up", "--memories", "--space", "personal")

    def test_a_mistake_in_the_file_stops_every_command(self):
        data, folders = str(self.top / "a"), [str(self.top / "b")]
        good = {"data": data, "folders": folders}
        for found, says in (
                ("{", "can't be read"), ("[]", "can't be read"),
                ({"work": good}, "may only hold"), ({"personal": []}, "may only hold"),
                ({"personal": {"data": data}}, "may only hold"),
                ({"personal": {**good, "more": 1}}, "may only hold"),
                ({"personal": {**good, "folders": []}}, "may only hold"),
                ({"personal": {**good, "folders": data}}, "may only hold"),
                ({"personal": {**good, "folders": [1]}}, "full path"),
                ({"personal": {**good, "data": "here"}}, "full path"),
                ({"personal": {**good, "data": "C:here"}}, "full path"),
                ({"personal": {**good, "data": "\\here"}}, "full path"),
                ({"personal": {**good, "data": "\\\\server\\share\\x"}}, "full path"),
                ({"personal": {**good, "data": "\\\\server\\share"}}, "full path")):
            with self.subTest(found=found):
                self.set_up(found)
                self.refused(says, "--memories", "--data", self.plain)
                self.refused(says, "--memories", "--space", "personal")

    def test_the_two_may_not_overlap(self):
        a, b, c, d = (str(self.top / n) for n in "abcd")
        for one, two in (((a, [b]), (a, [c])), ((a, [b]), (c, [b])), ((a, [b]), (c, [a])),
                         ((a, [b]), (c, [d, b + "\\in"])), ((a + "\\in", [b]), (c, [a.upper()])),
                         ((a, [b]), (c, [d + "\\..\\b"]))):
            with self.subTest(one=one, two=two):
                self.set_up({name: {"data": data, "folders": folders} for name, (data, folders)
                             in zip(spaces.NAMES, (one, two))})
                self.refused("the two spaces share", "--memories", "--data", self.plain)
        # A name that merely starts the same is another folder.
        self.set_up({"personal": {"data": a, "folders": [b]},
                     "commercial": {"data": a + "2", "folders": [b + "2"]}})
        self.assertEqual(set(spaces.load()), set(spaces.NAMES))

    # ---- backups
    def test_a_backup_stays_in_its_space(self):
        to = self.top / "to"
        to.mkdir()
        self.nova("I like marmalade", "--remember", "--space", "personal")
        self.assertEqual(self.nova("--backup", str(to), "--space", "personal"), 0, self.err)
        made, = to.iterdir()
        self.refused("belongs to the commercial space", "--backup", str(self.doc(
            "commercial").parent), "--space", "personal")
        shutil.rmtree(self.top / "commercial" / "nova")
        shutil.rmtree(self.top / "personal" / "nova")
        for args in (["--space", "commercial"], ["--data", str(self.top / "new")]):
            self.assertEqual(self.nova("--restore", str(made), *args), 2)
            self.assertIn("belongs to the personal space", self.err)
        self.assertFalse((self.top / "commercial" / "nova").exists())
        self.assertFalse((self.top / "new").exists())
        self.assertEqual(self.nova("--restore", str(made), "--space", "personal"), 0, self.err)
        self.assertIn("--space personal", self.out)
        self.nova("--memories", "--space", "personal")
        self.assertIn("marmalade", self.out)

    def test_a_backup_of_no_space(self):
        to = self.top / "to"
        to.mkdir()
        self.nova("I like tea", "--remember", "--data", self.plain)
        self.assertEqual(self.nova("--backup", str(to), "--data", self.plain), 0, self.err)
        made, = to.iterdir()
        shutil.rmtree(self.top / "personal" / "nova")
        self.assertEqual(self.nova("--restore", str(made), "--space", "personal"), 2)
        self.assertIn("belongs to no space", self.err)
        found = json.loads((made / "backup.json").read_text())
        del found["space"]  # as in a backup from before there were spaces
        (made / "backup.json").write_text(json.dumps(found))
        self.assertEqual(self.nova("--restore", str(made), "--data", str(self.top / "new")), 0,
                         self.err)
        (made / "backup.json").write_text(json.dumps({**found, "space": "x"}))
        self.assertEqual(self.nova("--restore", str(made), "--data", str(self.top / "n2")), 2)
        self.assertIn("damaged", self.err)


if __name__ == "__main__":
    unittest.main()
