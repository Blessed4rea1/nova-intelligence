"""The "outranked" status describes a decision. It must never influence one."""
import json
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from nova_intelligence.cie import benchmark
from nova_intelligence.cie.agent import KeywordNBAgent as A
from nova_intelligence.cie.engine import CIE


class OldLabels(CIE):
    """Labels as they were before: improved but beaten was rejected_experiment."""

    def _proposal(self, pid, cid, status, reasons=None, outranked_by=None):
        super()._proposal(pid, cid, "rejected_experiment" if outranked_by else status, reasons)


class ScriptedExperiments:
    """Gives candidates fixed development gains, in order."""

    def __init__(self, store, deltas):
        self.store, self.deltas = store, list(deltas)

    def run(self, pid, base_id, base, cid, cfg):
        delta = self.deltas.pop(0)
        verdict = "improved" if delta > 0 else "no_gain"
        self.store.x("INSERT INTO experiments(proposal_id,candidate_id,delta,verdict) "
                     "VALUES(?,?,?,?)", (pid, cid, delta, verdict))
        return {"delta": delta, "verdict": verdict}


class TestOutranked(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def open(self, name, cls=CIE):
        cie = cls(os.path.join(self.dir, name))
        self.addCleanup(cie.store.close)
        return cie

    def scripted(self, name, deltas):
        """One cycle where the Critic blocks the winner, so production stays put."""
        cie = self.open(name)
        cie.runner = ScriptedExperiments(cie.store, deltas)
        cie.critic.review = lambda base, cand: {
            "passed": False, "checks": {"significant": False}, "delta": 0, "ci95": [0, 0]}
        out = cie.run_cycle()
        rows = cie.store.q("SELECT p.candidate_id id, p.status proposal, c.status config FROM "
                           "proposals p JOIN configs c ON c.id=p.candidate_id ORDER BY p.id")
        return cie, out, rows

    def test_labels_do_not_depend_on_the_order_of_candidates(self):
        for deltas in ([.1, .3, 0, .2, -.1, .3], [.3, .2, .1, .3, 0, -.1],
                       [-.1, 0, .1, .2, .25, .3]):
            with self.subTest(deltas=deltas):
                cie, out, rows = self.scripted(f"{abs(hash(tuple(deltas)))}.db", deltas)
                winner = deltas.index(max(deltas))
                expected = ["rejected_gate" if i == winner else
                            "outranked" if d > 0 else "rejected_experiment"
                            for i, d in enumerate(deltas)]
                self.assertEqual([r["config"] for r in rows], expected)
                self.assertEqual([r["proposal"] for r in rows], expected)
                self.assertEqual(out["candidate"], rows[winner]["id"])
                gain = {r["id"]: d for r, d in zip(rows, deltas)}
                events = cie.store.q("SELECT payload FROM audit WHERE action='outranked'")
                self.assertEqual(len(events), expected.count("outranked"))
                for event in (json.loads(e["payload"]) for e in events):
                    self.assertGreaterEqual(gain[event["outranked_by"]], gain[event["config"]])
                self.assertTrue(cie.guard.verify_audit())

    def test_every_decision_matches_the_old_labels(self):
        """Real cycles, new and old labels side by side, including restarts.

        The Critic also compares speed, using the real clock, so two runs of the same
        code can differ on a busy computer. The clock is fixed to compare only labels.
        """
        clock = SimpleNamespace(perf_counter=lambda: 0.0)
        patcher = mock.patch.object(benchmark, "time", clock)
        patcher.start()
        self.addCleanup(patcher.stop)

        def history(name, cls):
            out = []
            for cycles in (3, 1, 2):
                cie = cls(os.path.join(self.dir, name))
                try:
                    out += cie.run(cycles)
                finally:
                    cie.store.close()
            con = sqlite3.connect(os.path.join(self.dir, name))
            try:
                return {
                    "cycles": out,
                    "configs": con.execute("SELECT id,parent,body FROM configs ORDER BY version")
                    .fetchall(),
                    "production": con.execute("SELECT config_id,reason FROM production")
                    .fetchall(),
                    "experiments": con.execute("SELECT candidate_id,delta,verdict FROM "
                                               "experiments ORDER BY id").fetchall(),
                }, con.execute("SELECT id,status FROM configs ORDER BY version").fetchall()
            finally:
                con.close()

        new, new_labels = history("new.db", CIE)
        old, old_labels = history("old.db", OldLabels)
        self.assertEqual(new, old)
        changed = {(o, n) for (_, n), (_, o) in zip(new_labels, old_labels) if n != o}
        self.assertEqual(changed, {("rejected_experiment", "outranked")})

    def test_existing_records_are_not_rewritten(self):
        path = os.path.join(self.dir, "history.db")
        cie = OldLabels(path)
        cie.run(2)
        cie.store.close()

        def read(limit=-1):
            con = sqlite3.connect(path)
            try:
                return [con.execute(f"SELECT * FROM {t} ORDER BY {k} LIMIT ?", (limit,)).fetchall()
                        for t, k in (("audit", "id"), ("proposals", "id"))]
            finally:
                con.close()

        before = read()
        cie = CIE(path)
        try:
            cie.run(2)
            self.assertTrue(cie.guard.verify_audit())
        finally:
            cie.store.close()
        after = read()
        for old, new in zip(before, after):
            self.assertGreater(len(new), len(old))
            self.assertEqual(new[:len(old)], old)

    def test_outranked_candidate_is_not_proposed_again(self):
        cie, _, rows = self.scripted("again.db", [.1, .3, 0, 0, 0, 0])
        cid = rows[0]["id"]
        self.assertEqual(cie.reg.status(cid), "outranked")
        digest = cie.store.q("SELECT hash FROM configs WHERE id=?", (cid,))[0]["hash"]
        self.assertIn(digest, cie.reg.hashes(A.NAME))


if __name__ == "__main__":
    unittest.main()
