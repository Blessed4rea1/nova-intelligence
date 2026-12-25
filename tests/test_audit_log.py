"""AuditLog works on its own, without a Guardian, policy or agent."""
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from nova_intelligence.cie import audit_log
from nova_intelligence.cie.audit_log import AuditLog
from nova_intelligence.cie.guardian import Guardian
from nova_intelligence.cie.integrity import (AnchorInvalid, AnchorMissing, AuditChainInvalid,
                                             StagedEvidence, anchor_path_for, preflight)
from nova_intelligence.cie.recover import recover_anchor, resolve_staged_anchor
from nova_intelligence.cie.store import Store

OPERATOR = {"acknowledged": True, "operator": "tester", "reason": "test"}


class TestAuditLog(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = os.path.join(tmp.name, "tasks.db")
        self.log = self.open()
        self.log.audit("orchestrator", "first", {"n": 1})

    def open(self):
        new = preflight(self.db)
        store = Store(self.db)
        self.addCleanup(store.close)
        log = AuditLog(store, anchor_path_for(self.db))
        if new:
            log.create_initial_anchor()
        return log

    def actions(self):
        return [r["action"] for r in self.log.s.q("SELECT action FROM audit ORDER BY id")]

    def edit(self, sql):
        con = sqlite3.connect(self.db)
        try:
            con.execute(sql)
            con.commit()
        finally:
            con.close()

    def test_records_are_chained_anchored_and_survive_reopening(self):
        self.log.s.close()
        self.log = self.open()
        self.log.audit("orchestrator", "second", {})
        a = self.log.assess()
        self.assertEqual((a.ok, a.anchor, a.records), (True, "valid", 2))
        self.assertEqual(self.actions(), ["first", "second"])

    def test_change_and_record_are_saved_together_or_not_at_all(self):
        def fail():
            self.log.s.db.execute("INSERT INTO used_tokens VALUES('t', 0)")
            raise ValueError("stop")

        with self.assertRaises(ValueError):
            self.log.audit("orchestrator", "second", {}, fail)
        self.assertEqual(self.log.s.q("SELECT * FROM used_tokens"), [])
        self.assertEqual(self.actions(), ["first"])
        self.assertTrue(self.log.verify_audit())

    def test_edited_history_stops_further_records(self):
        self.edit("UPDATE audit SET payload='{}' WHERE id=1")
        self.assertFalse(self.log.verify_audit())
        with self.assertRaises(AuditChainInvalid):
            self.open()

    def test_missing_anchor_is_not_recreated(self):
        os.remove(self.log.anchor_path)
        with self.assertRaises(AnchorMissing):
            self.log.audit("orchestrator", "second", {})
        with self.assertRaises(AnchorMissing):
            self.log.create_initial_anchor()
        self.assertEqual(self.actions(), ["first"])

    def test_interrupted_writes_use_the_existing_recovery_commands(self):
        with mock.patch.object(audit_log, "replace_anchor", side_effect=OSError("locked")):
            with self.assertRaises(AnchorInvalid):
                self.log.audit("orchestrator", "second", {})
        with self.assertRaises(AnchorInvalid):
            self.log.audit("orchestrator", "third", {})
        recover_anchor(self.db, **OPERATOR)
        self.assertEqual(self.actions(), ["first", "second", "anchor_recovery"])

        with open(self.log.anchor_path + ".tmp", "wb") as fh:
            fh.write(b"left over")
        with self.assertRaises(StagedEvidence):
            self.log.audit("orchestrator", "third", {})
        resolve_staged_anchor(self.db, **OPERATOR)
        self.log.audit("orchestrator", "third", {})
        self.assertTrue(self.log.verify_audit())

    def test_guardian_keeps_no_second_copy_of_the_audit_code(self):
        self.assertTrue(issubclass(Guardian, AuditLog))
        for name in vars(AuditLog):
            if callable(getattr(AuditLog, name)) and not name.startswith("__"):
                self.assertIs(getattr(Guardian, name), getattr(AuditLog, name), name)


if __name__ == "__main__":
    unittest.main()
