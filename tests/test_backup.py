"""--backup copies all of NOVA's data and proves it. --restore overwrites nothing."""
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

from nova_intelligence import __main__ as nova
from nova_intelligence import backup, records
from nova_intelligence.cie.engine import CIE
from nova_intelligence.orchestration import Backups, Memories, TaskLog
from tests import test_records
from tests.test_ask import CODE, DEBUG, AskBase, Local

CHANGE = "20260101-120000-abcdef"
OLD_ANCHOR = "nova_cie.db.before-recovery-3-0123456789ab.audit-head"


class TestBackup(AskBase):
    use = test_records.TestVerify.use
    make_cie = test_records.TestVerify.make_cie
    change = test_records.TestVerify.change

    def setUp(self):
        super().setUp()
        self.top = Path(self.data)
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, True)
        self.other = Path(other)
        self.to, self.drills = self.other / "to", self.other / "drills"
        self.to.mkdir()
        self.drills.mkdir()
        patch = mock.patch.object(tempfile, "tempdir", str(self.drills))
        patch.start()
        self.addCleanup(patch.stop)

    def fill(self):
        """Every kind of file NOVA keeps, and two it makes again by itself."""
        self.use()
        self.make_cie()
        path = self.top / "notes.txt"
        path.write_bytes(b"new")
        Backups(str(self.top / ".nova-backups")).save(CHANGE, str(path), b"old", b"new")
        (self.top / "nova_programs.json").write_text('{"p": {"command": ["x"]}}')
        (self.top / "nova_programs_reviewed.json").write_text('{"p": {}}')
        (self.top / OLD_ANCHOR).write_text("{}")
        (self.top / ".nova-sandbox").mkdir()
        (self.top / ".nova-sandbox" / "x").write_text("x")

    def files(self, folder):
        return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in folder.rglob("*") if p.is_file()}

    def back_up(self, code=0):
        before = self.files(self.top)
        self.assertEqual(self.run_nova("--backup", str(self.to), provider=Local()), code,
                         self.out + self.err)
        self.assertEqual(self.files(self.top), before)
        self.assertEqual((self.prompts, self.provider.sent), ([], []))
        self.assertEqual(list(self.drills.iterdir()), [])
        made = list(self.to.iterdir())
        self.assertEqual(len(made), 0 if code else 1, made)
        return None if code else made[0]

    def restore(self, source, code=0, to=None):
        self.data = str(to or self.other / "restored")
        existed = os.path.exists(self.data)
        before = self.files(source)
        self.assertEqual(self.run_nova("--restore", str(source), provider=Local()), code,
                         self.out + self.err)
        self.assertEqual(self.files(source), before)
        self.assertEqual(os.path.exists(self.data), existed or not code)
        self.assertEqual(list(self.other.glob("*.partial-*")), [])
        return Path(self.data)

    def rows(self, path, table):
        db = sqlite3.connect(str(path))
        try:
            return db.execute("SELECT * FROM " + table).fetchall()
        finally:
            db.close()

    # ---- there and back
    def test_everything_comes_back(self):
        self.fill()
        made = self.back_up()
        self.assertRegex(made.name, r"^nova-backup-\d{8}-\d{6}$")
        self.assertIn("Drill passed", self.out)
        self.assertIn(str(made), self.out)
        self.assertIn("not encrypted", self.out)
        new = self.restore(made)
        self.assertIn("Anything newer is not in it", self.out)
        self.assertIn(str(new), self.out)
        for db, tables in (("nova_tasks.db", ("audit",)), ("nova_router.db", ("audit", "configs")),
                           ("nova_cie.db", ("audit", "configs", "production", "telemetry")),
                           ("nova_memory.db", ("memories",))):
            for table in tables:
                rows = self.rows(self.top / db, table)
                self.assertEqual(self.rows(new / db, table), rows)
                self.assertTrue(rows or table == "telemetry")
        same = {n: h for n, h in self.files(self.top).items() if not n.endswith(".db")
                and not n.startswith(".nova-sandbox") and n not in ("notes.txt",
                                                                    "nova_tasks.db.lock")}
        self.assertEqual({n: h for n, h in self.files(new).items() if not n.endswith(".db")}, same)
        for name in (OLD_ANCHOR, "nova_programs.json", ".nova-backups/{}.bak".format(CHANGE),
                     ".nova-backups/.gitignore", "nova_cie.db.audit-head"):
            self.assertIn(name, same)

    def test_nova_goes_on_from_the_restored_data(self):
        self.fill()
        self.restore(self.back_up())
        self.assertEqual(self.run_nova(DEBUG, replies=["y"], provider=Local(CODE)), 0, self.err)
        self.assertEqual(self.run_nova("--verify", provider=Local()), 0, self.out)
        self.assertEqual([m["text"] for m in Memories(
            os.path.join(self.data, "nova_memory.db")).all()], ["I like tea"])
        CIE(os.path.join(self.data, "nova_cie.db")).store.close()

    def test_a_backup_is_kept_out_of_git(self):
        self.use()
        self.assertEqual((self.back_up() / ".gitignore").read_text(), "*\n")

    def test_same_drive_or_another(self):
        self.use()
        self.back_up()
        self.assertIn("same drive", self.out)
        real = os.stat

        def elsewhere(path, *args, **kwargs):
            found = real(path, *args, **kwargs)
            return (mock.Mock(st_dev=-1, st_mode=found.st_mode) if path == self.data
                    else found)
        with mock.patch.object(backup, "back_up", return_value=(str(self.to), ["x"])), \
                mock.patch.object(nova.os, "stat", elsewhere):
            self.run_nova("--backup", str(self.to), provider=Local())
        self.assertNotIn("same drive", self.out)

    @test_records.real_time
    def test_while_nova_is_writing(self):
        self.use()
        stop = threading.Event()

        def write():
            with TaskLog(str(self.top / "nova_tasks.db")) as log:
                while not stop.is_set():
                    log._write("task_refused", {"agent": "a", "error_code": "NO"})
                    time.sleep(0.02)
        writer = threading.Thread(target=write)
        writer.start()
        try:
            for n in range(4):
                to = self.to / str(n)
                to.mkdir()
                made, _held = backup.back_up(self.data, str(to))
                self.assertGreater(len(self.rows(Path(made) / "nova_tasks.db", "audit")), 2)
        finally:
            stop.set()
            writer.join()

    def test_a_copy_taken_between_two_writes_is_taken_again(self):
        self.use()
        real, left = backup._snapshot, [2]

        def early(source, target):
            real(source, target)
            if source.endswith("nova_tasks.db") and left[0]:
                left[0] -= 1
                db = sqlite3.connect(target)
                with db:
                    db.execute("DELETE FROM audit WHERE id=(SELECT MAX(id) FROM audit)")
                    db.execute("UPDATE sqlite_sequence SET seq=seq-1")
                db.close()
        with mock.patch.object(backup, "_snapshot", early):
            self.back_up()
        self.assertEqual(left, [0])

    def test_a_log_that_never_holds_still(self):
        self.use()
        with mock.patch.object(backup, "preflight", side_effect=backup.IntegrityError("x")):
            self.back_up(2)
        self.assertIn("Close NOVA", self.err)

    # ---- no backup unless it is a good one
    def test_damaged_records_are_not_backed_up(self):
        self.fill()
        self.change("nova_tasks.db", "UPDATE audit SET payload='{}' WHERE id=1")
        with mock.patch.object(records, "PAUSE", 0):
            self.back_up(2)
        self.assertIn("Task log: ", self.err)

    def test_nothing_to_back_up(self):
        self.back_up(2)
        self.assertIn("nothing to back up", self.err)

    def test_the_folder_must_exist(self):
        self.use()
        self.assertEqual(self.run_nova("--backup", str(self.to / "no"), provider=Local()), 2)
        self.assertIn("is not a folder", self.err)
        self.assertEqual(list(self.to.iterdir()), [])

    def test_a_failed_drill_leaves_no_backup(self):
        self.fill()
        real, real_audit = backup.restore, backup.AuditLog.audit

        def loses_a_record(source, data):
            made, held = real(source, data)
            return made, held[1:]

        def damages(source, data):
            found = real(source, data)
            (Path(data) / "nova_cie.db.audit-head").write_text("{}")
            return found

        def breaks(log, *args):
            real_audit(log, *args)
            Path(log.anchor_path).write_text("{}")
        for where, name, put in ((backup, "restore", loses_a_record), (backup, "restore", damages),
                                 (backup.AuditLog, "audit", breaks)):
            with self.subTest(put.__name__), mock.patch.object(where, name, put):
                self.back_up(2)

    def test_a_full_disk_leaves_nothing(self):
        self.fill()
        real = backup.durable.write_new

        def full(path, data):
            if path.endswith(".bak"):
                raise OSError(28, "No space left on device")
            real(path, data)
        with mock.patch.object(backup.durable, "write_new", full):
            self.back_up(2)
        made = self.back_up()
        with mock.patch.object(backup.durable, "write_new", full):
            self.restore(made, 2)

    def test_a_backup_never_replaces_another(self):
        self.use()
        with mock.patch.object(backup.time, "strftime", return_value="nova-backup-x"):
            made = self.back_up()
            before = self.files(made)
            self.assertEqual(self.run_nova("--backup", str(self.to), provider=Local()), 2)
        self.assertEqual(self.files(made), before)
        self.assertEqual(list(self.to.iterdir()), [made])

    # ---- restoring
    def test_an_existing_folder_is_left_alone(self):
        self.fill()
        made = self.back_up()
        empty = self.other / "empty"
        empty.mkdir()
        for folder in (self.top, empty):
            before = self.files(folder)
            self.restore(made, 2, folder)
            self.assertIn("Give --data the name of a new folder", self.err)
            self.assertEqual(self.files(folder), before)

    def test_a_folder_that_appears_meanwhile_is_left_alone(self):
        self.use()
        made = self.back_up()
        new = self.other / "new"
        real = backup._checked

        def slow(folder):
            new.mkdir()
            return real(folder)
        with mock.patch.object(backup, "_checked", slow), self.assertRaises(backup.BackupProblem):
            backup.restore(str(made), str(new))
        self.assertEqual(list(new.iterdir()), [])

    def test_a_damaged_backup_restores_nothing(self):
        self.fill()
        made = self.back_up()
        for name in ("nova_memory.db", ".nova-backups/{}.bak".format(CHANGE),
                     "nova_programs.json"):
            with self.subTest(name):
                path = made / name
                good = path.read_bytes()
                path.write_bytes(good[:-1] + b"\x07")
                self.restore(made, 2)
                self.assertIn("damaged", self.err)
                path.unlink()
                self.restore(made, 2)
                self.assertIn("missing", self.err)
                path.write_bytes(good)
        self.restore(made)

    def relist(self, made, change):
        found = json.loads((made / "backup.json").read_text())
        change(found)
        (made / "backup.json").write_text(json.dumps(found))

    def test_a_backup_changed_with_its_fingerprints_still_fails_the_check(self):
        self.use()
        made = self.back_up()
        db = sqlite3.connect(str(made / "nova_tasks.db"))
        with db:
            db.execute("UPDATE audit SET payload='{}' WHERE id=1")
        db.close()
        now = self.files(made)["nova_tasks.db"]
        self.relist(made, lambda found: found["files"].update({"nova_tasks.db": now}))
        with mock.patch.object(records, "PAUSE", 0):
            self.restore(made, 2)
        self.assertIn("hash chain breaks", self.err)

    def test_a_backup_can_not_write_anywhere_else(self):
        self.use()
        made = self.back_up()
        evil = b"evil"
        for name in ("../evil", "..\\evil", "C:/evil", "/evil", "evil.py", ".nova-backups/../evil",
                     "nova_tasks.db:evil", "nova_tasks.db/../../evil", "nova_tasks.db\n",
                     "nova_tasks.db.../x.audit-head", ".nova-backups/evil.bak"):
            with self.subTest(name):
                good = (made / "backup.json").read_bytes()
                self.relist(made, lambda found: found["files"].update(
                    {name: hashlib.sha256(evil).hexdigest()}))
                self.restore(made, 2)
                self.assertIn("backup.json is damaged", self.err)
                (made / "backup.json").write_bytes(good)

    def test_the_list_is_damaged_or_missing(self):
        self.use()
        made = self.back_up()
        for text in ("", "[]", "{}", '{"made": 1, "files": {}}', '{"made": "x", "files": '
                     '{"nova_tasks.db": "0"}}', '{"made": 1, "files": {"nova_tasks.db": 0}}',
                     '{"made": 1, "files": []}', "[" * 100000):
            with self.subTest(text[:40]):
                (made / "backup.json").write_text(text)
                self.restore(made, 2)
                self.assertIn("is damaged", self.err)
        (made / "backup.json").unlink()
        self.restore(made, 2)
        self.assertIn("not a finished NOVA backup", self.err)

    def test_they_take_no_request(self):
        self.use()
        self.assertEqual(self.run_nova("hi", "--backup", str(self.to), provider=Local()), 2)
        self.assertEqual(list(self.to.iterdir()), [])
        made = self.back_up()
        self.data = str(self.other / "new")
        self.assertEqual(self.run_nova("hi", "--restore", str(made), provider=Local()), 2)
        self.assertFalse(os.path.exists(self.data))
