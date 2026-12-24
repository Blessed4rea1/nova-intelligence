"""File and SQLite behaviour that anchor safety depends on, run on the real platform."""
import errno
import os
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

from nova_intelligence.cie import durable
from nova_intelligence.cie.engine import CIE
from nova_intelligence.cie.integrity import AnchorInvalid
from nova_intelligence.cie.recover import recover_anchor
from nova_intelligence.cie.store import ExistingStore, ReadOnlyStore, Store

windows_only = unittest.skipUnless(durable.WINDOWS, "Windows file-sharing behaviour")


class DurableBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.a, self.b = self.path("a file é.txt"), self.path("b.txt")

    def path(self, name):
        return os.path.join(self.dir, name)

    def put(self, path, data):
        with open(path, "wb") as fh:
            fh.write(data)

    def read(self, path):
        with open(path, "rb") as fh:
            return fh.read()


class TestFiles(DurableBase):
    def test_write_new_refuses_an_existing_file(self):
        durable.write_new(self.a, b"one")
        with self.assertRaises(FileExistsError):
            durable.write_new(self.a, b"two")
        self.assertEqual(self.read(self.a), b"one")

    def test_write_new_flushes_contents(self):
        with mock.patch.object(durable.os, "fsync", wraps=os.fsync) as fsync:
            durable.write_new(self.a, b"one")
        self.assertGreaterEqual(fsync.call_count, 1 if durable.WINDOWS else 2)

    def test_move_new_refuses_an_existing_target_without_retrying(self):
        self.put(self.a, b"new")
        self.put(self.b, b"old")
        with mock.patch.object(durable.time, "sleep") as sleep:
            with self.assertRaises(FileExistsError):
                durable.move_new(self.a, self.b)
        sleep.assert_not_called()
        self.assertEqual((self.read(self.a), self.read(self.b)), (b"new", b"old"))

    def test_moves(self):
        self.put(self.a, b"new")
        durable.move_new(self.a, self.b)
        self.assertEqual((os.path.exists(self.a), self.read(self.b)), (False, b"new"))
        self.put(self.a, b"newer")
        durable.replace(self.a, self.b)
        self.assertEqual((os.path.exists(self.a), self.read(self.b)), (False, b"newer"))
        with self.assertRaises(FileNotFoundError):
            durable.replace(self.a, self.b)
        self.assertEqual(self.read(self.b), b"newer")

    def test_retry_gives_up_with_the_original_error(self):
        operation = mock.Mock(side_effect=PermissionError(errno.EACCES, "held"))
        with mock.patch.object(durable.time, "sleep"):
            with self.assertRaises(PermissionError):
                durable.retry(operation)
        self.assertEqual(operation.call_count, durable.ATTEMPTS)
        operation = mock.Mock(side_effect=OSError(errno.ENOSPC, "full"))
        with self.assertRaises(OSError):
            durable.retry(operation)
        self.assertEqual(operation.call_count, 1)  # only sharing problems are retried


@windows_only
class TestWindowsSharing(DurableBase):
    def test_moves_are_write_through(self):
        for call, flags in ((durable.replace, 0x9), (durable.move_new, 0x8)):
            with mock.patch.object(durable, "_move_windows") as move:
                call(self.a, self.b)
            move.assert_called_once_with(self.a, self.b, flags)

    def test_replace_waits_for_a_reader_to_close(self):
        self.put(self.a, b"new")
        self.put(self.b, b"old")
        fh = open(self.b, "rb")
        timer = threading.Timer(0.15, fh.close)
        timer.start()
        durable.replace(self.a, self.b)
        timer.join()
        self.assertEqual(self.read(self.b), b"new")

    def test_file_held_open_is_left_intact(self):
        self.put(self.a, b"new")
        self.put(self.b, b"old")
        with mock.patch.object(durable, "DELAY", 0.001), open(self.b, "rb"):
            for operation in (lambda: durable.replace(self.a, self.b),
                              lambda: durable.remove(self.b)):
                with self.assertRaises(PermissionError):
                    operation()
        self.assertEqual((self.read(self.a), self.read(self.b)), (b"new", b"old"))

    def test_anchor_held_open_during_an_audit_is_recoverable(self):
        db = self.path("cie.db")
        cie = CIE(db)
        try:
            before = self.read(db + ".audit-head")
            with mock.patch.object(durable, "DELAY", 0.001), open(db + ".audit-head", "rb"):
                with self.assertRaises(AnchorInvalid):
                    cie.guard.audit("cie", "note", {})
            self.assertEqual(self.read(db + ".audit-head"), before)
        finally:
            cie.store.close()
        recover_anchor(db, acknowledged=True, operator="t", reason="held open")
        CIE(db).store.close()


class TestSQLite(DurableBase):
    def test_transaction_flushes_the_commit_and_then_releases_the_journal(self):
        db, journal = self.path("cie.db"), self.path("cie.db-journal")
        for cls in (Store, ExistingStore):
            store, other = cls(db), sqlite3.connect(db)
            try:
                self.assertEqual(store.q("PRAGMA synchronous")[0]["synchronous"], 3)
                with store.transaction():
                    self.assertEqual(store.q("PRAGMA journal_mode")[0]["journal_mode"],
                                     "truncate")
                    store.db.execute("INSERT INTO used_tokens VALUES(?, 1)", (cls.__name__,))
                self.assertFalse(os.path.exists(journal))
                # A connection with default settings can still commit (Windows).
                other.execute("INSERT INTO used_tokens VALUES(?, 1)", (cls.__name__ + "2",))
                other.commit()
                self.assertEqual(len(store.q("SELECT * FROM used_tokens")) % 2, 0)
            finally:
                other.close()
                store.close()
        with open(db, "rb") as fh:
            self.assertEqual(fh.read(20)[18:20], b"\x01\x01")  # not converted to WAL

    def test_transaction_rolls_back_on_any_error(self):
        store = Store(self.path("cie.db"))
        try:
            for exc in (ValueError, KeyboardInterrupt):
                with self.assertRaises(exc):
                    with store.transaction():
                        store.db.execute("INSERT INTO used_tokens VALUES('x', 1)")
                        raise exc
            self.assertEqual(store.q("SELECT * FROM used_tokens"), [])
            self.assertFalse(os.path.exists(self.path("cie.db-journal")))
        finally:
            store.close()

    def test_unfinished_transaction_is_rolled_back_when_the_connection_ends(self):
        db = self.path("cie.db")
        store = Store(db)
        store.db.execute("INSERT INTO used_tokens VALUES('x', 1)")
        store.close()
        store = ReadOnlyStore(db)
        try:
            self.assertEqual(store.q("SELECT * FROM used_tokens"), [])
        finally:
            store.close()

    def test_commit_blocked_by_a_reader_saves_nothing(self):
        db = self.path("cie.db")
        store, reader = Store(db), sqlite3.connect(db, isolation_level=None)
        try:
            store.db.execute("PRAGMA busy_timeout=0")
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM used_tokens").fetchall()
            with self.assertRaises(sqlite3.OperationalError):
                with store.transaction():
                    store.db.execute("INSERT INTO used_tokens VALUES('x', 1)")
            reader.execute("COMMIT")
            self.assertEqual(store.q("SELECT * FROM used_tokens"), [])
        finally:
            reader.close()
            store.close()


if __name__ == "__main__":
    unittest.main()
