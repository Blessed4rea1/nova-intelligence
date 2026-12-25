"""Anchor lifecycle, explicit migration and read-only inspection.

Every database here lives in a temporary directory.
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from nova_intelligence.cie import durable, engine, integrity, migrate, recover
from nova_intelligence.cie.__main__ import main
from nova_intelligence.cie.agent import KeywordNBAgent as A
from nova_intelligence.cie.engine import CIE, CIEInspector
from nova_intelligence.cie.guardian import PolicyChanged, policy_for
from nova_intelligence.cie.integrity import (AnchorInvalid, AnchorMissing, AuditChainInvalid,
                                             IntegrityError, StagedEvidence)
from nova_intelligence.cie.migrate import AcknowledgementRequired, migrate_anchor
from nova_intelligence.cie.recover import recover_anchor, resolve_staged_anchor
from nova_intelligence.cie.store import SCHEMA, ReadOnlyStore, canon, sha

ACK = {"acknowledged": True, "operator": "tester", "reason": "legacy database"}


def run_cli(*args):
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            main(list(args))
        except SystemExit as e:
            code = e.code or 0
    return code, out.getvalue(), err.getvalue()


class TempBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.db = os.path.join(self.dir, "cie test.db")
        self.anchor = self.db + ".audit-head"

    def sql(self, *statements):
        con = sqlite3.connect(self.db)
        try:
            for s in statements:
                con.execute(*s) if isinstance(s, tuple) else con.execute(s)
            con.commit()
        finally:
            con.close()

    def rows(self, sql):
        con = sqlite3.connect(self.db)
        try:
            return con.execute(sql).fetchall()
        finally:
            con.close()

    def read(self, path):
        with open(path, "rb") as fh:
            return fh.read()

    def write_anchor(self, text):
        with open(self.anchor, "w", encoding="utf-8") as fh:
            fh.write(text)

    def files(self):
        """Every file except SQLite's journal while it is empty, which is inert."""
        journal = self.db + "-journal"
        empty = os.path.exists(journal) and os.path.getsize(journal) == 0
        return sorted(n for n in os.listdir(self.dir)
                      if not (empty and n == os.path.basename(journal)))

    def snapshot(self):
        """Everything that must not change, including stray sidecar files."""
        if not os.path.exists(self.db):
            return {"files": self.files()}
        return {
            "sha256": hashlib.sha256(self.read(self.db)).hexdigest(),
            "audit": self.rows("SELECT COUNT(*) FROM audit"),
            "head": self.rows("SELECT hash FROM audit ORDER BY id DESC LIMIT 1"),
            "production": self.rows("SELECT * FROM production ORDER BY seq"),
            "configs": self.rows("SELECT * FROM configs ORDER BY id"),
            "anchor": self.read(self.anchor) if os.path.exists(self.anchor) else None,
            "files": self.files(),
        }

    @contextlib.contextmanager
    def unchanged(self):
        before = self.snapshot()
        yield
        self.assertEqual(self.snapshot(), before)


class EstablishedBase(TempBase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.template = os.path.join(tmp.name, "template.db")
        cie = CIE(cls.template)
        try:
            cie.run(2)
        finally:
            cie.store.close()

    def setUp(self):
        super().setUp()
        shutil.copyfile(self.template, self.db)
        shutil.copyfile(self.template + ".audit-head", self.anchor)

    def rewrite_chain(self):
        prev, updates = "genesis", []
        for rid, actor, action, payload, at in self.rows(
                "SELECT id, actor, action, payload, at FROM audit ORDER BY id"):
            if rid == 1:
                payload = canon({"forged": True})
            h = sha(prev + actor + action + payload + repr(at))
            updates.append(("UPDATE audit SET payload=?, prev_hash=?, hash=? WHERE id=?",
                            (payload, prev, h, rid)))
            prev = h
        self.sql(*updates)

    def append_record(self):
        """A correctly chained record added without CIE."""
        prev = self.rows("SELECT hash FROM audit ORDER BY id DESC LIMIT 1")[0][0]
        self.sql(("INSERT INTO audit(actor,action,payload,prev_hash,hash,at) "
                  "VALUES('a','b','{}',?,?,1.0)", (prev, sha(prev + "ab{}1.0"))))

    def assert_refused(self, exc):
        with self.unchanged(), self.assertRaises(exc) as caught:
            CIE(self.db)
        return str(caught.exception)


class TestNewDatabase(TempBase):
    def open_and_check(self):
        cie = CIE(self.db)
        try:
            self.assertTrue(cie.guard.verify_audit())
            self.assertEqual(cie.reg.production(A.NAME), f"{A.NAME}@v1")
            self.assertEqual(cie.reg.get(cie.baseline_id), A.DEFAULT)
            self.assertEqual(json.loads(self.read(self.anchor)), cie.guard._head())
        finally:
            cie.store.close()

    def test_fresh_database_gets_anchor_and_bootstrap(self):
        self.open_and_check()
        self.assertFalse(os.path.exists(self.anchor + ".tmp"))

    def test_initialisation_interrupted_before_any_data_can_resume(self):
        self.sql(*[s for s in SCHEMA.split(";") if s.strip()])
        self.open_and_check()

    def test_initialisation_interrupted_after_genesis_anchor_can_resume(self):
        self.write_anchor(canon({"count": 0, "hash": "genesis"}))
        self.open_and_check()

    def test_absent_database_with_leftover_anchor_is_refused(self):
        self.write_anchor(canon({"count": 5, "hash": "a" * 64}))
        with self.unchanged(), self.assertRaises(AnchorInvalid):
            CIE(self.db)

    def test_unrelated_database_is_not_treated_as_new(self):
        self.sql("CREATE TABLE something_else(x)")
        before = self.read(self.db)
        with self.assertRaises(IntegrityError):
            CIE(self.db)
        self.assertEqual(self.read(self.db), before)
        self.assertFalse(os.path.exists(self.anchor))

    def test_in_memory_database_still_works(self):
        cie = CIE(":memory:")
        try:
            self.assertTrue(cie.guard.verify_audit())
        finally:
            cie.store.close()


class TestEstablishedDatabase(EstablishedBase):
    def test_valid_anchor_opens_and_keeps_working(self):
        cie = CIE(self.db)
        try:
            self.assertEqual(cie.guard.assess().anchor, "valid")
            cie.run(1)
            self.assertTrue(cie.guard.verify_audit())
        finally:
            cie.store.close()

    def test_missing_anchor_fails_closed_and_is_not_recreated(self):
        os.remove(self.anchor)
        self.assertIn("migrate-anchor", self.assert_refused(AnchorMissing))
        self.assertFalse(os.path.exists(self.anchor))

    def test_write_commands_cannot_bypass_missing_anchor(self):
        os.remove(self.anchor)
        for args in (["cycle"], ["rollback", "--reason", "x"],
                     ["--accept-policy-change", "cycle"]):
            with self.subTest(args=args), self.unchanged():
                code, _, err = run_cli("--db", self.db, *args)
                self.assertEqual(code, 2)
                self.assertIn("anchor not found", err)

    def test_malformed_anchors_are_rejected(self):
        for text in ("", "{not json", "[]", "null", '{"count": 1}',
                     '{"count": true, "hash": "genesis"}', '{"count": 3, "hash": "xyz"}'):
            with self.subTest(text=text):
                self.write_anchor(text)
                self.assertIn("malformed", self.assert_refused(AnchorInvalid))

    def test_mismatched_anchor_is_rejected(self):
        self.write_anchor(canon({"count": 1, "hash": "0" * 64}))
        self.assertIn("mismatched", self.assert_refused(AnchorInvalid))

    def test_record_after_anchored_head_is_rejected(self):
        old = self.read(self.anchor)
        cie = CIE(self.db)
        try:
            cie.guard.audit("cie", "note", {})
        finally:
            cie.store.close()
        self.write_anchor(old.decode())
        self.assertIn("1 record(s) follow", self.assert_refused(AnchorInvalid))

    def test_internal_tampering_is_detected(self):
        self.sql("UPDATE audit SET payload='{}' WHERE id=2")
        self.assertIn("audit id 2", self.assert_refused(AuditChainInvalid))

    def test_deleted_records_are_detected_without_an_anchor(self):
        os.remove(self.anchor)
        last = self.rows("SELECT MAX(id) FROM audit")[0][0]
        self.sql(f"DELETE FROM audit WHERE id={last}")
        self.assert_refused(AuditChainInvalid)

    def test_wiped_database_is_not_treated_as_new(self):
        os.remove(self.anchor)
        self.sql(*[f"DELETE FROM {t}" for t in
                   ("audit", "production", "configs", "telemetry", "proposals", "experiments",
                    "used_tokens")])
        self.assert_refused(AuditChainInvalid)

    def test_erased_sqlite_metadata_is_a_documented_limit(self):
        """is_new() is a heuristic: a complete wipe looks new. An anchor still catches it."""
        self.sql(*[f"DELETE FROM {t}" for t in
                   ("audit", "production", "configs", "telemetry", "proposals", "experiments",
                    "used_tokens", "sqlite_sequence")])
        store = ReadOnlyStore(self.db)
        try:
            self.assertTrue(integrity.is_new(store))
        finally:
            store.close()
        self.assertIn("not proof of provenance", integrity.is_new.__doc__)
        self.assert_refused(AnchorInvalid)

    def test_full_chain_rewrite_is_detected_by_anchor(self):
        self.rewrite_chain()
        self.assertIn("rewritten", self.assert_refused(AnchorInvalid))

    def test_anchor_lost_or_changed_while_open_stops_writes(self):
        cie = CIE(self.db)
        try:
            good = self.read(self.anchor).decode()
            for text in (None, "{bad", canon({"count": 1, "hash": "0" * 64})):
                with self.subTest(text=text):
                    os.remove(self.anchor) if text is None else self.write_anchor(text)
                    with self.unchanged():
                        for op in (cie.run_cycle, lambda: cie.reg.rollback(A.NAME, "x"),
                                   lambda: cie.guard.audit("a", "b", {}),
                                   lambda: cie.reg.promote(A.NAME, "x", "t", "r")):
                            with self.assertRaises(IntegrityError):
                                op()
                    self.write_anchor(good)
        finally:
            cie.store.close()

    def test_failed_anchor_staging_does_not_commit_the_record(self):
        cie = CIE(self.db)
        try:
            with self.unchanged(), mock.patch("nova_intelligence.cie.audit_log.stage_anchor",
                                              side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    cie.guard.audit("a", "b", {})
        finally:
            cie.store.close()

    def test_policy_pin_and_bootstrap_protections_still_apply(self):
        policy = {**policy_for(A), "forbidden": ["changed"]}
        with mock.patch.object(engine, "policy_for", return_value=policy):
            with self.unchanged(), self.assertRaises(PolicyChanged):
                CIE(self.db)
            CIE(self.db, accept_policy_change=True).store.close()
            cie = CIE(self.db)
        try:
            self.assertTrue(cie.guard.verify_audit())
            self.assertIsNone(cie.guard.authorize_bootstrap("x", dict(A.DEFAULT), A.DEFAULT))
        finally:
            cie.store.close()


class TestMigration(EstablishedBase):
    def setUp(self):
        super().setUp()
        os.remove(self.anchor)

    def test_requires_acknowledgement_operator_and_reason(self):
        for change in ({"acknowledged": False}, {"acknowledged": "yes"}, {"operator": " "},
                       {"reason": ""}):
            with self.subTest(change=change), self.unchanged():
                with self.assertRaises(AcknowledgementRequired):
                    migrate_anchor(self.db, **{**ACK, **change})

    def test_records_baseline_then_creates_anchor(self):
        history = self.rows("SELECT * FROM audit ORDER BY id")
        production = self.rows("SELECT * FROM production")
        seen = []

        real = durable.move_new

        def spy(source, path):
            if path == self.anchor:
                seen.append(self.rows("SELECT action FROM audit ORDER BY id DESC LIMIT 1")[0][0])
                self.assertFalse(os.path.exists(path))
            return real(source, path)

        with mock.patch.object(durable, "move_new", side_effect=spy):
            result = migrate_anchor(self.db, **ACK)
        self.assertEqual(seen, ["anchor_baseline"])  # committed before the anchor existed
        self.assertFalse(result["history_authenticated"])
        after = self.rows("SELECT * FROM audit ORDER BY id")
        self.assertEqual(after[:-1], history)
        self.assertEqual(self.rows("SELECT * FROM production"), production)
        event = json.loads(after[-1][3])
        self.assertEqual((event["baseline_records"], event["baseline_head"]),
                         (len(history), history[-1][5]))
        self.assertEqual((event["operator"], event["reason"]), ("tester", "legacy database"))
        self.assertIs(event["history_authenticated"], False)
        self.assertIn("does not prove", event["disclosure"])
        cie = CIE(self.db)
        try:
            cie.run(1)
            self.assertTrue(cie.guard.verify_audit())
        finally:
            cie.store.close()

    def test_refuses_invalid_chain(self):
        self.sql("UPDATE audit SET payload='{}' WHERE id=2")
        with self.unchanged(), self.assertRaises(AuditChainInvalid):
            migrate_anchor(self.db, **ACK)

    def test_never_overwrites_an_anchor(self):
        for text in (canon({"count": 1, "hash": "0" * 64}), "{bad", ""):
            with self.subTest(text=text):
                self.write_anchor(text)
                with self.unchanged(), self.assertRaises(AnchorInvalid):
                    migrate_anchor(self.db, **ACK)
        os.remove(self.anchor)
        shutil.copyfile(self.template + ".audit-head", self.anchor)  # valid, not from a migration
        with self.unchanged(), self.assertRaises(AnchorInvalid):
            migrate_anchor(self.db, **ACK)

    def test_completed_migration_is_recognised_and_not_repeated(self):
        first = migrate_anchor(self.db, **ACK)
        with self.unchanged():
            again = migrate_anchor(self.db, **{**ACK, "operator": "someone else"})
        self.assertEqual((first["already_complete"], again["already_complete"]), (False, True))
        self.assertEqual(again["operator"], "tester")  # who actually recorded it
        cie = CIE(self.db)
        cie.guard.audit("cie", "note", {})
        cie.store.close()
        with self.unchanged(), self.assertRaises(AnchorInvalid):  # later history: not a retry
            migrate_anchor(self.db, **ACK)

    def test_unexpected_migration_state_is_refused(self):
        pending = self.db + ".migration.audit-head.tmp"
        with mock.patch.object(durable, "move_new", side_effect=OSError("locked")):
            with self.assertRaises(OSError):
                migrate_anchor(self.db, **ACK)
        saved = self.read(pending)
        self.append_record()  # intent is no longer the last record
        with self.unchanged(), self.assertRaises(AnchorInvalid):
            migrate_anchor(self.db, **ACK)
        self.assertEqual(self.read(pending), saved)

    def test_lost_or_damaged_target_is_rebuilt_from_the_event(self):
        pending = self.db + ".migration.audit-head.tmp"
        for damage in (None, b"{part"):
            with self.subTest(damage=damage):
                shutil.copyfile(self.template, self.db)
                if os.path.exists(self.anchor):
                    os.remove(self.anchor)
                with mock.patch.object(durable, "move_new", side_effect=OSError("locked")):
                    with self.assertRaises(OSError):
                        migrate_anchor(self.db, **ACK)
                os.remove(pending)
                if damage:
                    with open(pending, "wb") as fh:
                        fh.write(damage)
                self.assertTrue(migrate_anchor(self.db, **ACK)["resumed"])
                self.assertEqual(self.rows("SELECT COUNT(*) FROM audit WHERE "
                                           "action='anchor_baseline'"), [(1,)])
                CIE(self.db).store.close()

    def test_half_finished_move_is_completed(self):
        """POSIX publishes with link + unlink, so both names can exist after a crash."""
        migrate_anchor(self.db, **ACK)
        shutil.copyfile(self.anchor, self.db + ".migration.audit-head.tmp")
        self.assertIn("migrate-anchor", self.assert_refused(StagedEvidence))
        with self.unchanged():
            code, out, _ = run_cli("--db", self.db, "verify")
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("ANCHOR OPERATION UNFINISHED"))
        self.assertIn("run 'migrate-anchor' again", out)
        self.assertNotIn("STAGED ANCHOR UNRESOLVED", out)
        self.assertTrue(migrate_anchor(self.db, **ACK)["already_complete"])
        CIE(self.db).store.close()

    def test_refused_while_a_recovery_is_unfinished(self):
        with open(self.db + ".recovery.audit-head.tmp", "wb") as fh:
            fh.write(b"x")
        with self.unchanged(), self.assertRaises(StagedEvidence):
            migrate_anchor(self.db, **ACK)

    def test_anchor_appearing_during_migration_is_not_overwritten(self):
        real = durable.move_new

        def racing(source, path):
            self.write_anchor("someone else's")
            return real(source, path)

        with mock.patch.object(durable, "move_new", side_effect=racing):
            with self.assertRaises(AnchorInvalid):
                migrate_anchor(self.db, **ACK)
        self.assertEqual(self.read(self.anchor), b"someone else's")

    def test_interrupted_migration_stays_closed_and_can_be_retried(self):
        with mock.patch.object(durable, "move_new", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                migrate_anchor(self.db, **ACK)
        first = self.rows("SELECT hash FROM audit ORDER BY id DESC LIMIT 1")[0][0]
        self.assert_refused(AnchorMissing)
        with self.unchanged(), self.assertRaises(AcknowledgementRequired):
            migrate_anchor(self.db, **{**ACK, "acknowledged": False})
        self.assertTrue(migrate_anchor(self.db, **ACK)["resumed"])
        self.assertEqual(self.rows("SELECT hash FROM audit ORDER BY id DESC LIMIT 1")[0][0], first)
        CIE(self.db).store.close()

    def test_new_migration_after_later_history_lists_the_earlier_one(self):
        first = migrate_anchor(self.db, **ACK)["baseline_event"]
        cie = CIE(self.db)
        cie.guard.audit("cie", "note", {})
        cie.store.close()
        os.remove(self.anchor)
        migrate_anchor(self.db, **ACK)
        event = json.loads(self.rows("SELECT payload FROM audit ORDER BY id DESC LIMIT 1")[0][0])
        self.assertEqual(event["earlier_baseline_events"], [first])

    def test_tampering_between_interruption_and_retry_is_refused(self):
        with mock.patch.object(durable, "move_new", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                migrate_anchor(self.db, **ACK)
        self.sql("UPDATE audit SET payload='{}' WHERE id=2")
        with self.unchanged(), self.assertRaises(AuditChainInvalid):
            migrate_anchor(self.db, **ACK)

    def test_database_changed_before_finalisation_blocks_the_anchor(self):
        real = migrate._finalise
        changes = {"append": self.append_record,
                   "tamper": lambda: self.sql("UPDATE audit SET payload='{}' WHERE id=2"),
                   "rewrite": self.rewrite_chain}
        for name, change in changes.items():
            with self.subTest(change=name):
                shutil.copyfile(self.template, self.db)
                pending = self.db + ".migration.audit-head.tmp"
                if os.path.exists(pending):
                    os.remove(pending)

                def racing(*args):
                    change()  # the baseline is committed and the lock is released here
                    return real(*args)

                with mock.patch.object(migrate, "_finalise", side_effect=racing):
                    with self.assertRaises(IntegrityError):
                        migrate_anchor(self.db, **ACK)
                self.assertFalse(os.path.exists(self.anchor))
                with self.assertRaises(IntegrityError):
                    CIE(self.db)

    def test_writers_are_locked_out_while_the_anchor_is_published(self):
        blocked = []

        real = durable.move_new

        def publish(source, path):
            for when in ("before", "after"):
                con = sqlite3.connect(self.db, timeout=0)
                try:
                    con.execute("INSERT INTO audit(actor) VALUES('intruder')")
                except sqlite3.OperationalError as e:
                    blocked.append(str(e))
                finally:
                    con.close()
                if when == "before":
                    real(source, path)

        with mock.patch.object(durable, "move_new", side_effect=publish):
            migrate_anchor(self.db, **ACK)
        self.assertEqual(blocked, ["database is locked"] * 2)
        CIE(self.db).store.close()

    def test_lock_held_by_another_writer_stops_finalisation(self):
        real = migrate._finalise

        def locked(store, *args):
            store.db.execute("PRAGMA busy_timeout=0")
            con = sqlite3.connect(self.db)
            try:
                con.execute("BEGIN IMMEDIATE")
                return real(store, *args)
            finally:
                con.close()

        with mock.patch.object(migrate, "_finalise", side_effect=locked):
            with self.assertRaises(IntegrityError):
                migrate_anchor(self.db, **ACK)
        self.assert_refused(AnchorMissing)
        migrate_anchor(self.db, **ACK)

    def test_failure_after_publication_is_not_accepted(self):
        def corrupting(source, path):
            os.remove(source)
            self.write_anchor(canon({"count": 1, "hash": "0" * 64}))

        with mock.patch.object(durable, "move_new", side_effect=corrupting):
            with self.assertRaises(AnchorInvalid):
                migrate_anchor(self.db, **ACK)
        self.assert_refused(AnchorInvalid)

    def test_staged_anchor_evidence_is_recorded_and_not_overwritten(self):
        staged = {"count": 9, "hash": "b" * 64}
        with open(self.anchor + ".tmp", "w", encoding="utf-8") as fh:
            fh.write(canon(staged))
        migrate_anchor(self.db, **ACK)
        event = json.loads(self.rows("SELECT payload FROM audit ORDER BY id DESC LIMIT 1")[0][0])
        self.assertEqual(event["staged_evidence"]["anchor"], staged)
        self.assertEqual(event["staged_evidence"]["classification"], "not_in_this_chain")
        self.assertEqual(self.read(os.path.join(self.dir, event["staged_evidence"]["copy"])),
                         canon(staged).encode())
        self.assertEqual(self.read(self.anchor + ".tmp"), canon(staged).encode())
        self.assert_refused(StagedEvidence)
        resolve_staged_anchor(self.db, **ACK)
        CIE(self.db).store.close()

    def test_absent_or_empty_database_is_refused(self):
        other = os.path.join(self.dir, "none.db")
        with self.assertRaises(FileNotFoundError):
            migrate_anchor(other, **ACK)
        self.assertFalse(os.path.exists(other))
        open(other, "w").close()
        with self.assertRaises(IntegrityError):
            migrate_anchor(other, **ACK)
        self.assertFalse(os.path.exists(other + ".audit-head"))

    def test_cli(self):
        args = ["migrate-anchor", "--operator", "tester", "--reason", "legacy"]
        with self.unchanged():
            code, _, err = run_cli("--db", self.db, *args)
            self.assertEqual(code, 2)
            self.assertIn("cannot be independently authenticated", err)
            code, _, err = run_cli(*args, "--acknowledge-unauthenticated-history")
            self.assertEqual(code, 2)
            self.assertIn("explicit --db", err)
        code, out, _ = run_cli("--db", self.db, *args, "--acknowledge-unauthenticated-history")
        self.assertEqual(code, 0)
        self.assertIn("does not prove", out)
        self.assertEqual(run_cli("--db", self.db, "verify")[0], 0)


class TestInterruptedWriteRecovery(EstablishedBase):
    def setUp(self):
        super().setUp()
        self.old_anchor = self.read(self.anchor)
        self.tmp = self.anchor + ".tmp"
        self.recovery_tmp = self.db + ".recovery.audit-head.tmp"

    def interrupt(self, error=PermissionError("locked")):
        """Fail a real audit write after its SQLite commit."""
        cie = CIE(self.db)
        try:
            before = len(self.rows("SELECT id FROM audit"))
            with mock.patch("nova_intelligence.cie.audit_log.replace_anchor", side_effect=error):
                with self.assertRaises((AnchorInvalid, KeyboardInterrupt)) as caught:
                    cie.guard.audit("cie", "note", {"x": 1})
            self.assertEqual(len(self.rows("SELECT id FROM audit")), before + 1)
            self.assertFalse(cie.guard.verify_audit())
            with self.unchanged(), self.assertRaises(AnchorInvalid):
                cie.guard.audit("cie", "next", {})  # the open session is stopped too
        finally:
            cie.store.close()
        return caught.exception

    def refuse_recovery(self, exc=AnchorInvalid):
        with self.unchanged(), self.assertRaises(exc):
            recover_anchor(self.db, **ACK)

    def actions(self):
        return [r[0] for r in self.rows("SELECT action FROM audit ORDER BY id")]

    def test_failed_replacement_is_reported_and_detected(self):
        self.assertIn("recover-anchor", str(self.interrupt()))
        self.assertEqual(self.read(self.anchor), self.old_anchor)
        self.assertIn("recover-anchor", self.assert_refused(AnchorInvalid))
        with self.unchanged():
            code, out, _ = run_cli("--db", self.db, "verify")
        self.assertEqual(code, 1)
        self.assertIn("1 record(s) follow", out)

    def test_recovery_preserves_anchor_and_records_event(self):
        for error in (PermissionError("locked"), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                shutil.copyfile(self.template, self.db)
                shutil.copyfile(self.template + ".audit-head", self.anchor)
                self.interrupt(error)
                history = self.rows("SELECT * FROM audit ORDER BY id")
                production = self.rows("SELECT * FROM production")
                staged = self.read(self.tmp)
                result = recover_anchor(self.db, **ACK)
                after = self.rows("SELECT * FROM audit ORDER BY id")
                self.assertEqual(after[:-1], history)
                self.assertEqual(self.rows("SELECT * FROM production"), production)
                event = json.loads(after[-1][3])
                self.assertEqual(after[-1][2], "anchor_recovery")
                self.assertEqual(event["previous_anchor"], json.loads(self.old_anchor))
                self.assertEqual(event["recovered_record"], history[-1][5])
                self.assertEqual((event["operator"], event["reason"]),
                                 ("tester", "legacy database"))
                self.assertEqual(self.read(result["previous_anchor_copy"]), self.old_anchor)
                self.assertEqual(self.read(result["staged_evidence_copy"]), staged)
                self.assertFalse(os.path.exists(self.tmp))
                self.assertFalse(os.path.exists(self.recovery_tmp))
                cie = CIE(self.db)
                try:
                    cie.run(1)
                    self.assertTrue(cie.guard.verify_audit())
                finally:
                    cie.store.close()
                os.remove(result["previous_anchor_copy"])

    def test_requires_acknowledgement_operator_and_reason(self):
        self.interrupt()
        for change in ({"acknowledged": False}, {"acknowledged": 1}, {"operator": ""},
                       {"reason": " "}):
            with self.subTest(change=change), self.unchanged():
                with self.assertRaises(AcknowledgementRequired):
                    recover_anchor(self.db, **{**ACK, **change})

    def test_refuses_when_there_is_nothing_to_recover(self):
        self.refuse_recovery(IntegrityError)

    def test_refuses_record_without_matching_staged_anchor(self):
        self.append_record()
        self.refuse_recovery()
        for text in ("{bad", canon({"count": 1, "hash": "c" * 64})):
            with self.subTest(text=text):
                with open(self.tmp, "w", encoding="utf-8") as fh:
                    fh.write(text)
                self.refuse_recovery()

    def test_refuses_extra_records_after_the_interrupted_write(self):
        self.interrupt()
        self.append_record()
        self.refuse_recovery()
        self.append_record()
        self.refuse_recovery()

    def test_refuses_tampered_or_rewritten_chain(self):
        self.interrupt()
        self.sql("UPDATE audit SET payload='{}' WHERE id=2")
        self.refuse_recovery(AuditChainInvalid)
        self.rewrite_chain()
        self.refuse_recovery()

    def test_refuses_missing_or_malformed_anchor(self):
        self.interrupt()
        self.write_anchor("{bad")
        self.refuse_recovery()
        os.remove(self.anchor)
        self.refuse_recovery(AnchorMissing)

    def test_migration_does_not_accept_an_interrupted_write(self):
        self.interrupt()
        with self.unchanged(), self.assertRaises(AnchorInvalid):
            migrate_anchor(self.db, **ACK)

    def test_repeated_recovery_is_recognised_and_changes_nothing(self):
        self.interrupt()
        recover_anchor(self.db, **ACK)
        with self.unchanged():
            again = recover_anchor(self.db, **{**ACK, "operator": "someone else"})
        self.assertTrue(again["already_complete"])
        self.assertEqual(again["operator"], "tester")
        cie = CIE(self.db)
        cie.guard.audit("cie", "note", {})
        cie.store.close()
        self.refuse_recovery(IntegrityError)  # later history: not a retry

    def test_anchor_ahead_is_never_treated_as_an_interrupted_write(self):
        self.interrupt()
        ahead = {"count": len(self.actions()) + 1, "hash": "a" * 64}
        self.write_anchor(canon(ahead))
        for operation in (recover_anchor, resolve_staged_anchor):
            with self.unchanged(), self.assertRaises(AnchorInvalid) as caught:
                operation(self.db, **ACK)
            self.assertIn("ahead of the database", str(caught.exception))
        self.assertIn("ahead of the database", self.assert_refused(AnchorInvalid))

    def test_interrupted_recovery_can_be_completed_without_a_second_event(self):
        self.interrupt()
        for _ in range(2):
            with mock.patch.object(recover, "replace_anchor", side_effect=OSError("locked")):
                with self.assertRaises(OSError):
                    recover_anchor(self.db, **ACK)
            self.assertEqual(self.read(self.anchor), self.old_anchor)
            self.assertIn("recover-anchor", self.assert_refused(AnchorInvalid))
        self.assertTrue(recover_anchor(self.db, **ACK)["resumed"])
        self.assertEqual(self.actions().count("anchor_recovery"), 1)
        CIE(self.db).store.close()

    def test_recovery_stopped_before_its_commit_can_be_repeated(self):
        self.interrupt()
        real = integrity.stage_anchor

        def crash(path, head):
            real(path, head)
            raise KeyboardInterrupt

        with mock.patch.object(recover, "stage_anchor", side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                recover_anchor(self.db, **ACK)
        self.assertNotIn("anchor_recovery", self.actions())
        abandoned = self.read(self.recovery_tmp)
        recover_anchor(self.db, **ACK)
        event = json.loads(self.rows("SELECT payload FROM audit ORDER BY id DESC LIMIT 1")[0][0])
        self.assertEqual(self.read(os.path.join(self.dir, event["abandoned_recovery_copy"])),
                         abandoned)
        CIE(self.db).store.close()

    def test_unfinished_recovery_with_foreign_record_is_refused(self):
        self.interrupt()
        real = recover._finalise

        def racing(store, path):
            self.append_record()
            return real(store, path)

        with mock.patch.object(recover, "_finalise", side_effect=racing):
            with self.assertRaises(AnchorInvalid):
                recover_anchor(self.db, **ACK)
        self.assertEqual(self.read(self.anchor), self.old_anchor)
        self.refuse_recovery()

    def test_conflicting_preserved_copy_is_not_overwritten(self):
        self.interrupt()
        a = json.loads(self.old_anchor)
        copy = f"{self.db}.before-recovery-{a['count']}-{a['hash'][:12]}.audit-head"
        with open(copy, "w", encoding="utf-8") as fh:
            fh.write("other")
        self.refuse_recovery()
        self.assertEqual(self.read(copy), b"other")

    def fail_cleanup(self):
        self.interrupt()
        with mock.patch.object(recover, "discard_staged", side_effect=OSError("locked")):
            with self.assertRaises(OSError):
                recover_anchor(self.db, **ACK)

    def test_failed_cleanup_is_finished_by_running_recovery_again(self):
        self.fail_cleanup()
        staged = self.read(self.tmp)
        self.assert_refused(StagedEvidence)
        with self.unchanged(), self.assertRaises(IntegrityError):
            resolve_staged_anchor(self.db, **ACK)  # belongs to the recovery
        result = recover_anchor(self.db, **ACK)
        self.assertEqual(self.read(result["staged_evidence_copy"]), staged)
        self.assertEqual(self.actions().count("anchor_recovery"), 1)
        CIE(self.db).store.close()

    def test_staged_evidence_is_not_removed_without_the_preserved_anchor(self):
        self.fail_cleanup()
        copy = [n for n in os.listdir(self.dir) if "before-recovery" in n][0]
        os.remove(os.path.join(self.dir, copy))
        self.refuse_recovery()

    def test_different_staged_file_after_recovery_is_refused(self):
        self.fail_cleanup()
        with open(self.tmp, "wb") as fh:
            fh.write(b"different")
        self.refuse_recovery(StagedEvidence)

    def test_cli(self):
        self.interrupt()
        args = ["recover-anchor", "--operator", "tester", "--reason", "crash"]
        with self.unchanged():
            code, _, err = run_cli("--db", self.db, *args)
            self.assertEqual(code, 2)
            self.assertIn("--acknowledge-interrupted-write", err)
            self.assertEqual(run_cli(*args, "--acknowledge-interrupted-write")[0], 2)
        code, out, _ = run_cli("--db", self.db, *args, "--acknowledge-interrupted-write")
        self.assertEqual((code, json.loads(out)["recovered"]), (0, True))
        self.assertEqual(run_cli("--db", self.db, "verify")[0], 0)


class TestStagedEvidence(EstablishedBase):
    def setUp(self):
        super().setUp()
        self.tmp = self.anchor + ".tmp"

    def abandon(self):
        """Fail a real audit after staging and before its SQLite commit."""
        cie = CIE(self.db)
        before = self.snapshot()
        real = integrity.stage_anchor

        def staged_then_failed(path, head):
            real(path, head)
            raise sqlite3.OperationalError("disk I/O error")

        try:
            with mock.patch("nova_intelligence.cie.audit_log.stage_anchor",
                            side_effect=staged_then_failed):
                with self.assertRaises(sqlite3.OperationalError):
                    cie.guard.audit("cie", "lost", {"x": 1})
        finally:
            cie.store.close()
        after = self.snapshot()
        self.assertEqual(after.pop("files"), sorted(before.pop("files") +
                                                    [os.path.basename(self.tmp)]))
        self.assertEqual(after, before)  # database and published anchor still agree
        return self.read(self.tmp)

    def put_staged(self, data):
        with open(self.tmp, "wb") as fh:
            fh.write(data)

    def test_next_audit_does_not_overwrite_evidence_or_commit(self):
        for data in (None, b"partial", b""):
            with self.subTest(data=data):
                cie = CIE(self.db)
                try:
                    if data is None:
                        data = self.abandon()
                    else:
                        self.put_staged(data)
                    with self.unchanged():
                        for op in (lambda: cie.guard.audit("a", "b", {}), cie.run_cycle,
                                   lambda: cie.reg.rollback(A.NAME, "x"),
                                   lambda: cie.reg.promote(A.NAME, "x", "t", "r")):
                            with self.assertRaises(StagedEvidence):
                                op()
                    self.assertEqual(self.read(self.tmp), data)
                finally:
                    cie.store.close()
                self.assert_refused(StagedEvidence)
                self.assertEqual(self.read(self.tmp), data)
                os.remove(self.tmp)

    def test_staged_file_is_only_discarded_after_an_identical_copy_exists(self):
        self.put_staged(b"evidence")
        integrity.discard_staged(self.anchor)
        copy = integrity.sibling(
            self.anchor, "staged-evidence-" + hashlib.sha256(b"evidence").hexdigest()[:12])
        self.assertEqual(self.read(copy), b"evidence")
        with open(copy, "wb") as fh:
            fh.write(b"conflict")
        self.put_staged(b"evidence")
        with self.unchanged(), self.assertRaises(AnchorInvalid):
            integrity.discard_staged(self.anchor)

    def test_file_appearing_after_the_check_is_not_overwritten(self):
        cie = CIE(self.db)
        real = integrity.stage_anchor

        def racing(path, head):
            self.put_staged(b"other")
            return real(path, head)

        try:
            before = self.rows("SELECT * FROM audit")
            with mock.patch("nova_intelligence.cie.audit_log.stage_anchor", side_effect=racing):
                with self.assertRaises(FileExistsError):
                    cie.guard.audit("a", "b", {})
        finally:
            cie.store.close()
        self.assertEqual(self.read(self.tmp), b"other")
        self.assertEqual(self.rows("SELECT * FROM audit"), before)

    def test_auditing_works_without_staged_evidence(self):
        cie = CIE(self.db)
        try:
            for _ in range(3):
                cie.guard.audit("cie", "note", {})
                self.assertFalse(os.path.exists(self.tmp))
            self.assertTrue(cie.guard.verify_audit())
        finally:
            cie.store.close()

    def test_inspection_reports_evidence_without_touching_it(self):
        self.abandon()
        with self.unchanged():
            code, out, _ = run_cli("--db", self.db, "verify")
            self.assertEqual(code, 1)
            self.assertIn("STAGED ANCHOR UNRESOLVED", out)
            self.assertIn("external anchor: valid", out)
            _, out, err = run_cli("--db", self.db, "status")
            self.assertTrue(json.loads(out)["integrity"]["staged_evidence"])
            self.assertIn("WARNING", err)

    def test_resolution_preserves_evidence_and_records_decision(self):
        for data in (None, b"partial"):
            with self.subTest(data=data):
                if data is None:
                    data = self.abandon()
                else:
                    self.put_staged(data)
                history = self.rows("SELECT * FROM audit ORDER BY id")
                result = resolve_staged_anchor(self.db, **ACK)
                after = self.rows("SELECT * FROM audit ORDER BY id")
                self.assertEqual(after[:-1], history)
                self.assertEqual(after[-1][2], "staged_anchor_resolved")
                event = json.loads(after[-1][3])
                self.assertEqual(event["staged_sha256"], hashlib.sha256(data).hexdigest())
                self.assertEqual(self.read(result["staged_evidence_copy"]), data)
                self.assertFalse(os.path.exists(self.tmp))
                cie = CIE(self.db)
                try:
                    cie.run(1)
                    self.assertTrue(cie.guard.verify_audit())
                finally:
                    cie.store.close()

    def test_resolution_refusals_change_nothing(self):
        with self.unchanged(), self.assertRaises(IntegrityError):
            resolve_staged_anchor(self.db, **ACK)  # nothing staged
        self.abandon()
        for change in ({"acknowledged": False}, {"operator": ""}, {"reason": ""}):
            with self.subTest(change=change), self.unchanged():
                with self.assertRaises(AcknowledgementRequired):
                    resolve_staged_anchor(self.db, **{**ACK, **change})
        good = self.read(self.anchor).decode()
        for text in ("{bad", canon({"count": 1, "hash": "0" * 64})):
            self.write_anchor(text)
            with self.subTest(text=text), self.unchanged(), self.assertRaises(AnchorInvalid):
                resolve_staged_anchor(self.db, **ACK)
        self.write_anchor(good)
        self.append_record()
        with self.unchanged(), self.assertRaises(AnchorInvalid):
            resolve_staged_anchor(self.db, **ACK)

    def test_resolution_interrupted_before_commit_can_be_repeated(self):
        data = self.abandon()
        real = integrity.supersede_staged
        for crash_after_swap in (False, True):
            def crash(path, head):
                if crash_after_swap:
                    real(path, head)
                raise KeyboardInterrupt

            with mock.patch.object(recover, "supersede_staged", side_effect=crash):
                with self.assertRaises(KeyboardInterrupt):
                    resolve_staged_anchor(self.db, **ACK)
            self.assert_refused(StagedEvidence)
        resolve_staged_anchor(self.db, **ACK)
        event = json.loads(self.rows("SELECT payload FROM audit ORDER BY id DESC LIMIT 1")[0][0])
        self.assertEqual(len(event["all_evidence_copies"]), 2)
        self.assertIn(data, [self.read(os.path.join(self.dir, n))
                             for n in event["all_evidence_copies"]])
        CIE(self.db).store.close()

    def test_resolution_interrupted_after_commit_is_finished_by_itself(self):
        self.abandon()
        with mock.patch.object(recover, "replace_anchor", side_effect=OSError("locked")):
            with self.assertRaises(OSError):
                resolve_staged_anchor(self.db, **ACK)
        self.assertIn("resolve-staged-anchor", self.assert_refused(AnchorInvalid))
        with self.unchanged(), self.assertRaises(IntegrityError):
            recover_anchor(self.db, **ACK)  # belongs to the resolution
        self.assertTrue(resolve_staged_anchor(self.db, **ACK)["resumed"])
        with self.unchanged():
            self.assertTrue(resolve_staged_anchor(self.db, **ACK)["already_complete"])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM audit WHERE "
                                   "action='staged_anchor_resolved'"), [(1,)])
        CIE(self.db).store.close()

    def test_first_audit_of_a_new_database_can_be_resolved(self):
        self.db = os.path.join(self.dir, "fresh.db")
        self.anchor, self.tmp = self.db + ".audit-head", self.db + ".audit-head.tmp"
        real = integrity.stage_anchor

        def crash(path, head):
            real(path, head)
            raise KeyboardInterrupt

        with mock.patch("nova_intelligence.cie.audit_log.stage_anchor", side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                CIE(self.db)
        self.assert_refused(StagedEvidence)
        resolve_staged_anchor(self.db, **ACK)
        cie = CIE(self.db)
        try:
            self.assertEqual(cie.reg.production(A.NAME), f"{A.NAME}@v1")
            self.assertTrue(cie.guard.verify_audit())
        finally:
            cie.store.close()

    def test_orphaned_staged_file_blocks_initialisation(self):
        self.db = os.path.join(self.dir, "none.db")
        self.anchor, self.tmp = self.db + ".audit-head", self.db + ".audit-head.tmp"
        self.put_staged(b"orphan")
        self.assert_refused(StagedEvidence)  # database absent
        self.sql(*[x for x in SCHEMA.split(";") if x.strip()])
        self.assert_refused(StagedEvidence)  # empty database, no anchor

    def test_cli(self):
        self.abandon()
        args = ["--db", self.db, "resolve-staged-anchor", "--operator", "t", "--reason", "crash"]
        with self.unchanged():
            code, _, err = run_cli(*args)
            self.assertEqual(code, 2)
            self.assertIn("--acknowledge-staged-evidence", err)
        self.assertEqual(run_cli(*args, "--acknowledge-staged-evidence")[0], 0)
        self.assertEqual(run_cli("--db", self.db, "verify")[0], 0)


class TestReadOnlyInspection(EstablishedBase):
    def test_commands_change_nothing_in_any_anchor_state(self):
        good = self.read(self.anchor).decode()
        states = {"valid": good, "missing": None, "malformed": "{bad",
                  "mismatched": canon({"count": 1, "hash": "0" * 64})}
        for state, text in states.items():
            if text is None:
                os.remove(self.anchor)
            else:
                self.write_anchor(text)
            for cmd in ("status", "report", "verify"):
                with self.subTest(state=state, cmd=cmd), self.unchanged():
                    code, out, err = run_cli("--db", self.db, cmd)
                    if cmd == "verify":
                        self.assertEqual(code, 0 if state == "valid" else 1)
                        self.assertIn(f"external anchor: {state}", out)
                        self.assertEqual("audit chain OK" in out, state == "valid")
                    else:
                        self.assertEqual(code, 0)
                        self.assertEqual(json.loads(out)["integrity"]["anchor"], state)
                        self.assertEqual("WARNING" in err, state != "valid")

    def test_verify_reports_internal_tampering(self):
        self.sql("UPDATE audit SET payload='{}' WHERE id=2")
        with self.unchanged():
            code, out, _ = run_cli("--db", self.db, "verify")
        self.assertEqual(code, 1)
        self.assertIn("AUDIT CHAIN TAMPERED", out)

    def test_changed_policy_is_not_pinned_by_inspection(self):
        policy = {**policy_for(A), "forbidden": ["changed"]}
        with mock.patch.object(engine, "policy_for", return_value=policy), self.unchanged():
            self.assertEqual(run_cli("--db", self.db, "status")[0], 0)
            self.assertEqual(run_cli("--db", self.db, "--accept-policy-change", "status")[0], 2)

    def test_unbootstrapped_database_is_not_bootstrapped(self):
        self.db = os.path.join(self.dir, "schema only.db")
        self.anchor = self.db + ".audit-head"
        self.sql(*[s for s in SCHEMA.split(";") if s.strip()])
        with self.unchanged():
            code, out, _ = run_cli("--db", self.db, "status")
            self.assertEqual((code, json.loads(out)["production"]), (0, None))
            self.assertEqual(run_cli("--db", self.db, "report")[0], 2)
            self.assertEqual(run_cli("--db", self.db, "verify")[0], 1)

    def test_absent_database_is_not_created(self):
        missing = os.path.join(self.dir, "absent.db")
        with self.unchanged():
            for cmd in ("status", "report", "verify"):
                with self.subTest(cmd=cmd):
                    code, _, err = run_cli("--db", missing, cmd)
                    self.assertEqual(code, 2)
                    self.assertIn("does not exist", err)

    def test_sqlite_rejects_writes_through_the_inspector(self):
        store = ReadOnlyStore(self.db)
        try:
            with self.unchanged(), self.assertRaises(sqlite3.OperationalError):
                store.x("DELETE FROM audit")
        finally:
            store.close()
        view = CIEInspector(self.db)
        try:
            with self.unchanged(), self.assertRaises(sqlite3.OperationalError):
                view.guard.audit("a", "b", {})
        finally:
            view.store.close()


if __name__ == "__main__":
    unittest.main()
