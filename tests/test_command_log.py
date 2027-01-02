"""Backups, restores, checks and refused spaces leave a record, away from what they are about."""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nova_intelligence import __main__ as nova
from nova_intelligence import actions
from nova_intelligence import backup, spaces
from nova_intelligence.orchestration import TaskLog
from tests.test_ask import CODE, DEBUG, AskBase, Local


class TestCommandLog(AskBase):
    def setUp(self):
        super().setUp()
        top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, top, True)
        self.top = Path(top)
        self.path = os.path.join(self.home, "nova_tasks.db")
        self.run_nova(DEBUG, replies=["y"], provider=Local(CODE))
        self.own = self.data
        self.assertEqual(self.commands(), [])  # an ordinary task is in its own log

    def nova(self, *args, data=None):
        self.data = data or self.own
        return self.run_nova(*args, provider=Local())

    def test_each_one_is_recorded(self):
        self.assertEqual(self.nova("--verify"), 0, self.err)
        self.assertEqual(self.nova("--backup", str(self.top)), 0, self.err)
        made, = self.top.iterdir()
        new = str(self.top / "new")
        self.assertEqual(self.nova("--restore", str(made), data=new), 0, self.err)
        self.assertEqual(self.nova("--restore", str(made), data=new), 2)
        self.assertEqual(self.nova("--verify", data=str(self.top)), 1)  # nothing to check
        self.assertEqual(self.commands(), [
            ("command:verify", "done"), ("command:backup", "done"), ("command:restore", "done"),
            ("command:restore", "COMMAND_FAILED"), ("command:verify", "PROBLEM_FOUND")])
        with sqlite3.connect(self.path) as db:
            text = str(db.execute("SELECT * FROM audit").fetchall())
        db.close()
        self.assertNotIn(self.top.name, text)  # no paths
        self.assertNotIn(os.path.basename(self.own), text)

    def test_a_restored_folder_and_a_checked_backup_stay_exact(self):
        self.assertEqual(self.nova("--backup", str(self.top)), 0, self.err)
        made, = self.top.iterdir()
        self.assertEqual(self.nova("--verify", data=str(made)), 0, self.err)
        new = self.top / "new"
        self.assertEqual(self.nova("--restore", str(made), data=str(new)), 0, self.err)
        listed = json.loads((made / "backup.json").read_text())["files"]
        self.assertEqual({p.name: backup._digest(p.read_bytes()) for p in new.iterdir()}, listed)

    def test_the_beginning_is_saved_first(self):
        """So one that was killed half way still shows."""
        def killed(*_):
            self.assertEqual([a for a, _ in self.log(self.home)], ["task_started"])
            raise KeyboardInterrupt
        with mock.patch.object(backup, "back_up", killed):
            self.assertEqual(self.nova("--backup", str(self.top)), 1)
        self.assertEqual(self.commands(), [("command:backup", "COMMAND_FAILED")])

    def test_a_refusal_names_the_command_and_the_space(self):
        folders = {n: str(self.top / n) for n in ("mine", "work", "files")}
        for folder in folders.values():
            os.mkdir(folder)
        Path(spaces.FILE).write_text(json.dumps({"commercial": {
            "data": folders["work"], "folders": [folders["files"]]}}))
        work = folders["work"]
        self.assertEqual(self.nova("--memories", data=work), 2)
        self.assertEqual(self.nova("--forget", "0", data=work), 2)
        self.assertEqual(self.nova("hello", data=work), 2)
        self.assertEqual(self.nova("--defend", folders["files"]), 2)
        self.data = None
        self.assertEqual(self.run_nova("--memories", "--space", "personal", provider=Local()), 2)
        self.assertEqual(self.run_nova("--defend", folders["mine"], "--space", "commercial",
                                       provider=Local()), 2)
        self.assertEqual(self.run_nova("--verify", "--space", "commercial", provider=Local()), 1)
        Path(spaces.FILE).write_text("{")
        self.assertEqual(self.nova("--status"), 2)
        self.assertEqual(self.commands(), [
            ("command:memories", "SPACE_REFUSED"), ("command:forget", "SPACE_REFUSED"),
            ("command:ask", "SPACE_REFUSED"), ("command:defend", "SPACE_REFUSED"),
            ("command:memories:personal", "SPACE_REFUSED"),
            ("command:defend:commercial", "SPACE_REFUSED"),
            ("command:verify:commercial", "PROBLEM_FOUND"), ("command:status", "SPACE_REFUSED")])
        self.assertEqual(os.listdir(work), [])

    def test_every_command_has_its_name(self):
        """A new one that is not listed would be recorded as a plain question."""
        with mock.patch.object(nova.spaces, "choose", side_effect=RuntimeError) as choose:
            self.nova("x")
        args, = choose.call_args.args
        plain = {"request", "file", "folder", "outside", "model", "data", "space", "env",
                 "mode"}
        self.assertEqual(set(vars(args)) - plain, set(actions.COMMANDS))

    def test_it_can_be_checked_and_backed_up_like_any_other(self):
        self.nova("--verify")
        self.assertEqual(self.nova("--verify", data=self.home), 0, self.out)
        self.assertIn("command:verify, done", self.out)
        self.assertEqual(self.nova("--backup", str(self.top), data=self.home), 0, self.err)
        self.assertEqual(self.nova("--verify", data=self.home), 0, self.out)
        self.assertIn("command:backup, done", self.out)

    def test_they_still_work_when_they_can_not_be_recorded(self):
        self.nova("--verify")
        with TaskLog(self.path):  # another NOVA is using it
            self.assertEqual(self.nova("--verify"), 0)
            self.assertIn("could not be recorded", self.err)
        db = sqlite3.connect(self.path)
        with db:
            db.execute("UPDATE audit SET payload=replace(payload, 'verify', 'backup')")
        db.close()
        before = Path(self.path).read_bytes()
        self.assertEqual(self.nova("--backup", str(self.top)), 0)
        self.assertIn("could not be recorded", self.err)
        Path(spaces.FILE).write_text("{")
        self.assertEqual(self.nova("--memories"), 2)  # still refused
        self.assertIn("could not be recorded", self.err)
        self.assertIn("error: ", self.err)
        self.assertEqual(Path(self.path).read_bytes(), before)  # kept as evidence
        os.remove(spaces.FILE)
        self.assertEqual(self.nova("--verify", data=self.home), 1)
        self.assertIn("PROBLEM Task log", self.out)

    def test_an_end_that_can_not_be_recorded(self):
        with mock.patch.object(TaskLog, "finished", side_effect=OSError("disk full")):
            self.assertEqual(self.nova("--verify"), 0)
        self.assertIn("could not be recorded: disk full", self.err)


if __name__ == "__main__":
    unittest.main()
