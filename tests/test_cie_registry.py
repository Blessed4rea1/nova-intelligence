"""Registry changes need a valid anchor, and always leave an audit record."""
import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from nova_intelligence.cie.agent import KeywordNBAgent as A
from nova_intelligence.cie.engine import CIE
from nova_intelligence.cie.integrity import AnchorInvalid, AnchorMissing, StagedEvidence, canon

# What Guardian needs to see before it issues a deploy token.
PASSED = {"experiment": {"verdict": "improved"}, "critic": {"passed": True}}


class TestRegistryBoundary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = os.path.join(tmp.name, "cie.db")
        self.anchor = self.db + ".audit-head"
        self.cie = CIE(self.db)
        self.addCleanup(self.cie.store.close)
        self.reg = self.cie.reg
        self.v1 = self.reg.production(A.NAME)
        self.candidate = self.reg.register(A.NAME, {**A.DEFAULT, "lowercase": True}, note="n")

    def state(self):
        con = sqlite3.connect(self.db)
        try:
            return {t: con.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                    for t in ("configs", "production", "used_tokens", "audit")}
        finally:
            con.close()

    def events(self, action):
        return [json.loads(r[3]) for r in self.state()["audit"] if r[2] == action]

    def promote(self, cid):
        token = self.cie.guard.authorize(cid, A.DEFAULT, self.reg.get(cid), PASSED)
        self.reg.promote(A.NAME, cid, token, "test")

    def assert_refused(self, exc, operation):
        before = self.state()
        with self.assertRaises(exc):
            operation()
        self.assertEqual(self.state(), before)

    def test_registration_is_audited_once(self):
        event = self.events("config_registered")[-1]
        self.assertEqual(event["config"], self.candidate)
        before = self.state()
        self.assertEqual(self.reg.register(A.NAME, {**A.DEFAULT, "lowercase": True}),
                         self.candidate)
        self.assertEqual(self.state(), before)  # already known: no change, no event

    def test_register_cannot_create_a_live_status(self):
        for status in ("production", "canary", "superseded", "rejected_gate"):
            with self.subTest(status=status):
                self.assert_refused(PermissionError, lambda: self.reg.register(
                    A.NAME, {**A.DEFAULT, "alpha": 1.5}, status=status))

    def test_set_status_cannot_change_production_state(self):
        for status in ("production", "canary", "superseded", "rolled_back", "candidate", "x"):
            with self.subTest(status=status):
                self.assert_refused(PermissionError,
                                    lambda: self.reg.set_status(self.candidate, status))
        self.promote(self.candidate)
        for cid in (self.v1, self.candidate):  # superseded, canary
            self.assert_refused(PermissionError,
                                lambda: self.reg.set_status(cid, "rejected_gate"))
        self.reg.rollback(A.NAME, "test")
        for cid in (self.v1, self.candidate):  # production, rolled_back
            self.assert_refused(PermissionError,
                                lambda: self.reg.set_status(cid, "rejected_gate"))

    def test_rejection_is_audited_and_repeats_add_nothing(self):
        self.reg.set_status(self.candidate, "rejected_experiment")
        event = self.events("rejected_experiment")[0]
        self.assertEqual((event["config"], event["from"]), (self.candidate, "candidate"))
        before = self.state()
        self.reg.set_status(self.candidate, "rejected_experiment")
        self.assertEqual(self.state(), before)

    def test_unauthorised_promotion_changes_nothing_but_the_audit_log(self):
        before = self.state()
        with self.assertRaises(PermissionError):
            self.reg.promote(A.NAME, self.candidate, "forged", "x")
        after = self.state()
        self.assertEqual(after["audit"][:-1], before.pop("audit"))
        self.assertEqual(after.pop("audit")[-1][2], "promote_denied")
        self.assertEqual(after, before)

    def test_failed_promotion_leaves_production_unchanged_and_spends_the_token(self):
        token = self.cie.guard.authorize(self.candidate, A.DEFAULT, self.reg.get(self.candidate),
                                         PASSED)
        before = self.state()
        real = self.reg._write_status

        def fail(cid, status):
            if status == "canary":
                raise sqlite3.OperationalError("disk full")
            real(cid, status)

        with mock.patch.object(self.reg, "_write_status", side_effect=fail):
            with self.assertRaises(sqlite3.OperationalError):
                self.reg.promote(A.NAME, self.candidate, token, "x")
        after = self.state()
        self.assertEqual((after["configs"], after["production"]),
                         (before["configs"], before["production"]))
        self.assertEqual(self.events("promote")[-1]["config"], self.v1)
        with self.assertRaises(PermissionError):
            self.reg.promote(A.NAME, self.candidate, token, "replay")
        self.promote(self.candidate)  # a new authorisation works
        self.assertEqual(self.reg.production(A.NAME), self.candidate)
        self.assertTrue(self.cie.guard.verify_audit())

    def approve(self, cid):
        return self.cie.guard.authorize(cid, A.DEFAULT, self.reg.get(cid), PASSED)

    def assert_expired(self, cid, token, why):
        """Refused, recorded, and nothing but the token is used up."""
        before = self.state()
        with self.assertRaisesRegex(PermissionError, why):
            self.reg.promote(A.NAME, cid, token, "old approval")
        after = self.state()
        self.assertEqual((after["configs"], after["production"]),
                         (before["configs"], before["production"]))
        self.assertEqual([r[2] for r in after["audit"][len(before["audit"]):]],
                         ["token_used", "promote_denied"])
        self.assertRegex(self.events("promote_denied")[-1]["reason"], why)
        self.assertTrue(self.cie.guard.verify_audit())
        with self.assertRaises(PermissionError):
            self.reg.promote(A.NAME, cid, token, "again")

    def test_approval_expires_when_the_config_is_rejected(self):
        for status in ("rejected_gate", "rejected_experiment", "rejected_guardian", "outranked"):
            with self.subTest(status=status):
                cid = self.reg.register(A.NAME, {**A.DEFAULT, "alpha": 1.0 + len(status) / 10})
                token = self.approve(cid)
                self.reg.set_status(cid, status)
                self.assert_expired(cid, token, "no longer a candidate")

    def test_approval_expires_when_production_changes(self):
        spare = self.reg.register(A.NAME, {**A.DEFAULT, "alpha": 2.0})
        token = self.approve(spare)
        self.promote(self.candidate)
        self.assert_expired(spare, token, "production has changed")

    def test_approval_expires_even_if_production_returns_to_the_same_config(self):
        spare = self.reg.register(A.NAME, {**A.DEFAULT, "alpha": 2.0})
        token = self.approve(spare)
        self.promote(self.candidate)
        self.reg.rollback(A.NAME, "test")
        self.assertEqual(self.reg.production(A.NAME), self.v1)
        self.assert_expired(spare, token, "production has changed")

    def test_second_approval_expires_once_the_first_is_used(self):
        first, second = self.approve(self.candidate), self.approve(self.candidate)
        self.reg.promote(A.NAME, self.candidate, first, "x")
        self.assert_expired(self.candidate, second, "no longer a candidate")

    def test_approval_without_a_production_record_is_refused(self):
        self.cie.guard.audit("guardian", "authorize_deploy", {  # as written by older versions
            "config": self.candidate, "token": "old", "evidence": PASSED})
        self.assert_expired(self.candidate, "old", "does not record")

    def test_approval_survives_a_restart_while_nothing_has_changed(self):
        token = self.approve(self.candidate)
        again = CIE(self.db)
        self.addCleanup(again.store.close)
        again.reg.promote(A.NAME, self.candidate, token, "after restart")
        self.assertEqual(again.reg.production(A.NAME), self.candidate)

    def test_failed_rollback_changes_nothing(self):
        self.assert_refused(RuntimeError, lambda: self.reg.rollback(A.NAME, "no target"))
        self.promote(self.candidate)
        with mock.patch.object(self.reg, "_write_production",
                               side_effect=sqlite3.OperationalError("disk full")):
            self.assert_refused(sqlite3.OperationalError,
                                lambda: self.reg.rollback(A.NAME, "x"))
        self.assertEqual(self.reg.rollback(A.NAME, "works"), self.v1)
        self.assertEqual(self.events("rollback")[0]["from"], self.candidate)

    def test_canary_confirmation(self):
        self.assert_refused(PermissionError, lambda: self.reg.confirm_canary(A.NAME, {}))
        self.promote(self.candidate)
        self.reg.confirm_canary(A.NAME, {"acc": 1.0})
        self.assertEqual(self.reg.status(self.candidate), "production")
        self.assertEqual(self.events("canary_pass"), [{"acc": 1.0, "config": self.candidate}])

    def test_every_change_is_refused_without_a_valid_anchor(self):
        self.promote(self.candidate)
        spare = self.reg.register(A.NAME, {**A.DEFAULT, "alpha": 2.0})
        token = self.cie.guard.authorize(spare, A.DEFAULT, self.reg.get(spare), PASSED)
        with open(self.anchor, "rb") as fh:
            good = fh.read()
        operations = {
            "register": lambda: self.reg.register(A.NAME, {**A.DEFAULT, "alpha": 1.5}),
            "register known": lambda: self.reg.register(A.NAME, dict(A.DEFAULT)),
            "set_status": lambda: self.reg.set_status(spare, "rejected_gate"),
            "promote": lambda: self.reg.promote(A.NAME, spare, token, "x"),
            "rollback": lambda: self.reg.rollback(A.NAME, "x"),
            "confirm": lambda: self.reg.confirm_canary(A.NAME, {}),
        }
        cases = ((None, AnchorMissing), (b"{bad", AnchorInvalid),
                 (canon({"count": 1, "hash": "0" * 64}).encode(), AnchorInvalid),
                 ("staged", StagedEvidence))
        for data, exc in cases:
            os.remove(self.anchor)
            if data is not None:
                with open(self.anchor, "wb") as fh:
                    fh.write(good if data == "staged" else data)
            if data == "staged":
                with open(self.anchor + ".tmp", "wb") as fh:
                    fh.write(b"x")
            for name, operation in operations.items():
                with self.subTest(anchor=data, operation=name):
                    self.assert_refused(exc, operation)
            if data is None:
                with open(self.anchor, "wb") as fh:
                    fh.write(good)

    def test_outranked_is_only_for_candidates(self):
        self.reg.set_status(self.candidate, "outranked", detail={"outranked_by": "x"})
        event = self.events("outranked")[0]
        self.assertEqual((event["config"], event["from"], event["outranked_by"]),
                         (self.candidate, "candidate", "x"))
        self.assert_refused(PermissionError, lambda: self.reg.set_status(self.v1, "outranked"))
        self.assertEqual(self.reg.production(A.NAME), self.v1)

    def test_a_cycle_records_every_config_change(self):
        self.cie.run(3)
        registered = {e["config"] for e in self.events("config_registered")}
        self.assertEqual(registered, {r[0] for r in self.state()["configs"]})
        rejected = {r[0] for r in self.state()["configs"] if r[6].startswith("rejected") or r[6] == "outranked"}
        recorded = {e["config"] for a in ("rejected_experiment", "rejected_gate",
                                          "rejected_guardian", "deploy_blocked", "outranked")
                    for e in self.events(a)}
        self.assertTrue(rejected)
        self.assertEqual(rejected, recorded)


if __name__ == "__main__":
    unittest.main()
