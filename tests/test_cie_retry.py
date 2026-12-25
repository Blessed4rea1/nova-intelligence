"""Candidates left undecided by an interrupted cycle are tested in the next one."""
import os
import tempfile
import unittest
from unittest import mock

from nova_intelligence.cie.agent import KeywordNBAgent as A
from nova_intelligence.cie.engine import CIE

GOOD = {**A.DEFAULT, "lowercase": True, "strip_punct": True, "bigrams": False,
        "alpha": 1.5, "threshold": 0.3}


class Stopped(BaseException):
    """Stands in for the process ending: nothing in CIE handles it."""


class TestRetryAfterInterruption(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = os.path.join(tmp.name, "cie.db")

    def open(self, **kw):
        cie = CIE(self.db, **kw)
        self.addCleanup(cie.store.close)
        return cie

    def rows(self, cie, cid):
        return cie.store.q("SELECT * FROM proposals WHERE candidate_id=? ORDER BY id", (cid,))

    def undecided(self, cie):
        return [r["id"] for r in cie.store.q("SELECT id FROM configs WHERE status='candidate'")]

    def test_candidate_stopped_before_its_experiment_is_tested_next_time(self):
        cie = self.open()
        with mock.patch.object(cie.runner, "run", side_effect=Stopped):
            with self.assertRaises(Stopped):
                cie.run_cycle()
        left = self.undecided(cie)
        self.assertEqual(len(left), 1)
        cie.store.close()

        cie = self.open()
        cie.run_cycle()
        self.assertEqual(self.undecided(cie), [])
        self.assertEqual(len(cie.store.q("SELECT 1 FROM experiments WHERE candidate_id=?",
                                         (left[0],))), 1)
        self.assertTrue(self.rows(cie, left[0])[-1]["rationale"]
                        .startswith("retry after interruption: "))
        registered = [r for r in cie.store.q("SELECT payload FROM audit WHERE "
                                             "action='config_registered'")
                      if left[0] + '"' in r["payload"]]
        self.assertEqual(len(registered), 1)  # tested again, not registered again
        self.assertTrue(cie.guard.verify_audit())

    def test_winner_stopped_before_the_critic_can_still_be_promoted(self):
        cie = self.open()
        with mock.patch.object(cie.critic, "review", side_effect=Stopped):
            with self.assertRaises(Stopped):
                cie.run_cycle()
        winner = self.undecided(cie)
        self.assertEqual(len(winner), 1)
        cie.store.close()

        cie = self.open()
        with mock.patch.object(cie.proposer, "propose", return_value=[]):
            out = cie.run_cycle()
        self.assertEqual((out["candidate"], cie.reg.production(A.NAME)), (winner[0], winner[0]))
        self.assertEqual(cie.reg.status(winner[0]), "canary")

    def test_retry_gets_no_easier_checks(self):
        cie = self.open()
        bad = cie.reg.register(A.NAME, {**GOOD, "permissions": ["admin"]}, note="escalation")
        good = cie.reg.register(A.NAME, GOOD, note="good")
        failed = {"passed": False, "checks": {"significant": False}, "delta": 0, "ci95": [0, 0]}
        with mock.patch.object(cie.proposer, "propose", return_value=[]), \
                mock.patch.object(cie.critic, "review", return_value=failed):
            cie.run_cycle()
        self.assertEqual(cie.reg.status(bad), "rejected_guardian")
        self.assertEqual(cie.reg.status(good), "rejected_gate")
        self.assertEqual(cie.reg.production(A.NAME), cie.baseline_id)

    def test_retries_count_towards_the_cycle_limit(self):
        cie = self.open(candidates_per_cycle=2)
        left = [cie.reg.register(A.NAME, {**A.DEFAULT, "alpha": a}, note="n") for a in (4.0, 5.0, 6.0)]
        self.assertEqual(cie.run_cycle()["proposals"], 2)
        tested = [r["candidate_id"] for r in cie.store.q("SELECT candidate_id FROM proposals "
                                                         "ORDER BY id")]
        self.assertEqual(tested, left[:2])

    def test_decided_candidates_are_not_retried(self):
        cie = self.open()
        cie.run(2)
        self.assertEqual(self.undecided(cie), [])
        self.assertEqual(cie.store.q("SELECT 1 FROM proposals WHERE rationale LIKE 'retry%'"), [])


if __name__ == "__main__":
    unittest.main()
