"""--verify finds every kind of damage, tells it from normal use, and changes nothing."""
import hashlib
import json
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from unittest import mock

from nova_intelligence import __main__ as nova
from nova_intelligence import records
from nova_intelligence.cie.engine import CIE
from nova_intelligence.cie.migrate import migrate_anchor
from nova_intelligence.orchestration import Backups, TaskLog
from nova_intelligence.providers import ProviderTimeoutError
from tests.test_ask import CODE, DEBUG, SECRET, AskBase, Local

CIE_LINE = "CIE's records"
real_time = mock.patch.object(time, "sleep", time.sleep)  # AskBase takes the pauses out


class TestVerify(AskBase):
    def setUp(self):
        super().setUp()
        self.top = Path(self.data)

    def files(self):
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.top.rglob("*") if p.is_file()}

    def verify(self, *args):
        before = self.files()
        code = self.run_nova("--verify", *args, provider=Local())
        self.assertEqual(self.files(), before)
        self.assertEqual((self.prompts, self.provider.sent), ([], []))
        return code

    def line(self, name):
        return next(line for line in self.out.splitlines() if name + ":" in line)

    def problem(self, name, text=""):
        with mock.patch.object(records, "PAUSE", 0):
            self.assertEqual(self.verify(), 1, self.out)
        self.assertTrue(self.line(name).startswith("PROBLEM"), self.out)
        self.assertIn(text, self.line(name))
        self.assertIn("Something is wrong", self.out)
        self.assertNotIn("passed its check", self.out)

    def change(self, name, *queries):
        db = sqlite3.connect(str(self.top / name))
        with db:
            for query in queries:
                db.execute(*([query] if isinstance(query, str) else query))
        db.close()

    def use(self):
        """One answer, one timeout, one saved note."""
        self.run_nova(DEBUG, replies=["y"], provider=Local(CODE))
        self.run_nova(DEBUG, replies=["y"], provider=Local(ProviderTimeoutError(SECRET)))
        real = nova.ask_at_terminal
        with mock.patch.object(nova, "ask_at_terminal", lambda request, _read: real(
                request, lambda prompt: prompt.split()[1])):  # types the code it is shown
            self.assertEqual(self.run_nova("I like tea", "--remember", provider=Local()), 0)

    def make_cie(self, cycles=0):
        cie = CIE(str(self.top / "nova_cie.db"), live_batch=60)
        try:
            for _ in cie.run(cycles) if cycles else ():
                pass
        finally:
            cie.store.close()

    # ---- what is fine
    def test_an_empty_folder_is_not_called_fine(self):
        self.assertEqual(self.verify(), 1)
        self.assertIn("nothing to check", self.out)
        self.assertNotIn("passed", self.out)

    def test_everything_is_fine_and_summed_up(self):
        self.use()
        self.make_cie()
        path = self.top / "notes.txt"
        path.write_bytes(b"new")
        Backups(str(self.top / ".nova-backups")).save(
            "20260101-120000-abcdef", str(path), b"old", b"new")
        self.assertEqual(self.verify(), 0, self.out + self.err)
        for name in ("Task log", CIE_LINE, "The router's records", "Memory",
                     "Backups of changed files"):
            self.assertTrue(self.line(name).startswith("OK"), self.out)
        self.assertTrue(self.line("Reviewed programs").startswith("-"))
        self.assertIn("In use: inquiry_router@v1", self.line(CIE_LINE))
        self.assertIn("1 notes", self.line("Memory"))
        self.assertIn("Every record NOVA keeps here passed", self.out)
        self.assertNotIn(SECRET, self.out)
        self.assertNotIn("tea", self.out)

    def test_what_nova_did(self):
        self.use()
        self.verify()
        did = self.out[self.out.index("What NOVA did"):].splitlines()
        self.assertRegex(did[0], r"What NOVA did: 4 steps since 20\d\d-\d\d-\d\d \d\d:\d\d\. "
                                 r"3 done, 1 failed\.")
        self.assertIn("0 of them were for a cloud model. You approved 1.", did[1])
        self.assertRegex(did[2], r"save_memory, approved, done")
        self.assertRegex(did[4], r"debugger, failed: PROVIDER_TIMEOUT")
        self.assertRegex(did[5], r"debugger, done")

    def test_refused_and_unfinished_steps(self):
        did = records.runs([
            ("task_started", {"run": "a", "agent": "one"}, 1),
            ("task_refused", {"agent": "two", "error_code": "NO"}, 2),
            ("task_started", {"run": "b", "agent": "three", "approval": "given"}, 3),
            ("task_interrupted", {"run": "b"}, 4), ("task_late", {"run": "b"}, 5)])
        self.assertEqual([(r["name"], r["result"], r["approved"]) for r in did],
                         [("one", "not finished", False), ("two", "refused: NO", False),
                          ("three", "interrupted", True)])

    def test_what_was_for_a_cloud_model(self):
        did = records.runs([
            ("task_started", {"run": "a", "agent": "one", "provider": "ollama", "cloud": False}, 1),
            ("task_started", {"run": "b", "agent": "two", "provider": "groq", "cloud": True}, 2),
            ("task_started", {"run": "c", "agent": "old"}, 3)])
        self.assertEqual([r["cloud"] for r in did], [None, "groq", None])
        lines = records.summary(did)
        self.assertIn("1 of them were for a cloud model. You approved 0.", lines[1])
        self.assertIn("two, cloud model from groq, not finished", lines[3])
        self.assertNotIn("cloud", lines[2] + lines[4])

    def test_after_real_cycles_and_a_rollback(self):
        self.make_cie(3)
        self.assertEqual(self.verify(), 0, self.out)
        cie = CIE(str(self.top / "nova_cie.db"))
        try:
            if cie.reg.previous(cie.name):
                cie.reg.rollback(cie.name, "test")
        finally:
            cie.store.close()
        self.assertEqual(self.verify(), 0, self.out)

    @real_time
    def test_while_nova_is_running(self):
        stop, failed = threading.Event(), []

        def write():
            with TaskLog(str(self.top / "nova_tasks.db")) as log:
                while not stop.is_set():
                    log._write("task_refused", {"agent": "a", "error_code": "NO"})
                    time.sleep(0.05)
        writer = threading.Thread(target=write)
        writer.start()
        try:
            time.sleep(0.3)
            for _ in range(15):
                checks, _did = records.verify(self.data)
                failed += [c for c in checks if not c[1]]
        finally:
            stop.set()
            writer.join()
        self.assertEqual(failed, [])

    @real_time
    def test_a_slow_write_is_not_called_damage(self):
        self.use()
        staged = self.top / "nova_tasks.db.audit-head.tmp"
        staged.write_bytes(b"{}")
        finish = threading.Timer(1.5, staged.unlink)  # as when the disk is busy
        finish.start()
        try:
            checks, _did = records.verify(self.data)
        finally:
            finish.join()
        self.assertEqual([c for c in checks if not c[1]], [])

    def test_it_takes_no_request(self):
        self.assertEqual(self.verify("hello"), 2)

    # ---- the logs
    def test_a_changed_entry(self):
        self.use()
        self.change("nova_tasks.db", "UPDATE audit SET payload=replace(payload,'true','false')")
        self.problem("Task log", "hash chain breaks")
        self.assertNotIn("What NOVA did", self.out)  # it can't be believed
        self.assertTrue(self.line("Memory").startswith("OK"))

    def test_entries_removed_from_the_end(self):
        self.use()
        self.change("nova_tasks.db", "DELETE FROM audit WHERE id=(SELECT MAX(id) FROM audit)",
                    "UPDATE sqlite_sequence SET seq=seq-1")
        self.problem("Task log", "lost or removed")

    def test_a_log_or_its_anchor_is_gone(self):
        self.use()
        for gone, text in (("nova_tasks.db", "its database does not"),
                           ("nova_tasks.db.audit-head", "not found")):
            with self.subTest(gone):
                path = self.top / gone
                data = path.read_bytes()
                path.unlink()
                self.problem("Task log", text)
                path.write_bytes(data)

    def test_the_router_and_cie_are_checked_too(self):
        self.use()
        self.make_cie()
        for name, line in (("nova_router.db", "The router's records"), ("nova_cie.db", CIE_LINE)):
            with self.subTest(name):
                (self.top / name).write_bytes(b"not a database")
                self.problem(line, "cannot read")

    def test_an_entry_nova_does_not_write(self):
        with TaskLog(str(self.top / "nova_tasks.db")) as log:
            log._write("something", {})
        self.problem("Task log", "doesn't write: something")
        shutil.rmtree(self.data)
        os.mkdir(self.data)
        with TaskLog(str(self.top / "nova_tasks.db")) as log:
            log._write("task_started", {})
        self.problem("Task log", "holds something NOVA doesn't write")

    def test_a_write_that_never_finished(self):
        self.use()
        (self.top / "nova_tasks.db.audit-head.tmp").write_bytes(b"{}")
        self.problem("Task log", "staged anchor")

    # ---- CIE's tables, which the chain alone does not cover
    def test_settings_changed_behind_the_log(self):
        self.make_cie()
        original = (self.top / "nova_cie.db").read_bytes()
        body = json.dumps({"evil": 1})
        for queries, text in (
                ([("UPDATE configs SET body=?", (body,))], "settings differ"),
                ([("UPDATE configs SET body=?, hash=?", (body, records.sha(body)))],
                 "settings differ"),
                (["INSERT INTO configs SELECT 'inquiry_router@v9',agent,9,parent,body,hash,"
                  "status,created,note FROM configs"], "settings differ"),
                (["INSERT INTO configs SELECT 'inquiry_router@v0',agent,0,parent,body,hash,"
                  "status,created,note FROM configs"], "settings differ"),  # not an older one
                (["DELETE FROM configs"], "settings differ"),
                (["INSERT INTO production(agent,config_id,at,reason) SELECT agent,"
                  "'inquiry_router@v2',at,reason FROM production"], "settings in use"),
                (["DELETE FROM production"], "settings in use")):
            with self.subTest(queries=queries):
                self.change("nova_cie.db", *queries)
                self.problem(CIE_LINE, text)
                (self.top / "nova_cie.db").write_bytes(original)

    def older_cie(self):
        """A database from before CIE logged its settings, later given an anchor."""
        self.make_cie()
        path = str(self.top / "nova_cie.db")
        db = sqlite3.connect(path)
        rows = db.execute("SELECT id,actor,action,payload,at FROM audit WHERE "
                          "action<>'config_registered' ORDER BY id").fetchall()
        prev = "genesis"
        db.execute("DELETE FROM audit")
        for id, actor, action, payload, at in rows:
            h = records.sha(prev + actor + action + payload + repr(at))
            db.execute("INSERT INTO audit VALUES(?,?,?,?,?,?,?)",
                       (id, actor, action, payload, prev, h, at))
            prev = h
        db.commit()
        db.close()
        os.remove(path + ".audit-head")
        migrate_anchor(path, acknowledged=True, operator="t", reason="t")

    def test_older_settings_are_allowed_and_named(self):
        self.older_cie()
        self.assertEqual(self.verify(), 0, self.out)
        self.assertIn("1 settings, with the one in use, are older", self.line(CIE_LINE))
        cie = CIE(str(self.top / "nova_cie.db"))
        cie.reg.register(cie.name, {**cie.reg.get("inquiry_router@v1"), "note": "x"})
        cie.store.close()
        self.assertEqual(self.verify(), 0, self.out)
        # A new one that is not in the log is still a problem.
        self.change("nova_cie.db", "INSERT INTO configs SELECT 'inquiry_router@v9',agent,9,"
                                   "parent,body,hash,status,created,note FROM configs LIMIT 1")
        self.problem(CIE_LINE, "settings differ")

    # ---- the rest
    def test_memory(self):
        self.use()
        path = self.top / "nova_memory.db"
        original = path.read_bytes()
        path.write_bytes(original[:4096] + b"\xff" * 4096 + original[8192:])
        self.problem("Memory")
        # Still readable, but it miscounts its own free pages.
        path.write_bytes(original[:36] + b"\0\0\0\x09" + original[40:])
        self.problem("Memory", "damaged")
        path.write_bytes(original)
        self.change("nova_memory.db", "CREATE TABLE other(x)")
        self.problem("Memory", "not NOVA's memory")

    def test_backups(self):
        store = Backups(str(self.top / ".nova-backups"))
        change = "20260101-120000-abcdef"
        (self.top / "a.txt").write_bytes(b"new")
        store.save(change, str(self.top / "a.txt"), b"old", b"new")
        copy = self.top / ".nova-backups" / (change + ".bak")
        copy.write_bytes(b"other")
        self.problem("Backups of changed files", change)
        copy.unlink()
        self.problem("Backups of changed files", change)
        copy.with_suffix(".json").write_text("{}")
        copy.write_bytes(b"old")
        self.problem("Backups of changed files", change)

    def test_reviewed_programs(self):
        path = self.top / "nova_programs_reviewed.json"
        path.write_text('{"a": {}}')
        self.assertEqual(self.verify(), 0)
        self.assertIn("1 programs", self.line("Reviewed programs"))
        path.write_text("{")
        self.problem("Reviewed programs", "can't be read")

    def test_text_from_a_record_can_not_disturb_the_screen(self):
        with mock.patch.object(records, "verify", return_value=(
                [("Task log", False, "x\x1b[2J")], [{"at": 0, "name": "a\u202e", "approved": False,
                                                    "cloud": None, "result": "done"}])):
            self.run_nova("--verify", provider=Local())
        self.assertNotIn("\x1b", self.out)
        self.assertNotIn("\u202e", self.out)

