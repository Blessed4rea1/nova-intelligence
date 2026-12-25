import os
import sqlite3
import tempfile
import unittest

from nova_intelligence.cie.agent import KeywordNBAgent as A
from nova_intelligence.cie.engine import CIE
from nova_intelligence.cie.guardian import Guardian, PolicyChanged, policy_for

# What Guardian needs to see before it issues a deploy token.
PASSED = {"experiment": {"verdict": "improved"}, "critic": {"passed": True}}


def tmpdb():
    fd, p = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.remove(p)
    return p


class Base(unittest.TestCase):
    def setUp(self):
        self.db = tmpdb()
        self.cie = CIE(self.db)
        self.base = dict(A.DEFAULT)

    def tearDown(self):
        self.cie.store.close()
        for path in (self.db, self.db + ".audit-head"):
            if os.path.exists(path):
                os.remove(path)


class TestGuardian(Base):
    def check(self, **ch):
        return self.cie.guard.check_config(self.base, {**self.base, **ch})

    def test_valid_mutation_ok(self):
        self.assertTrue(self.check(lowercase=True, alpha=1.0).ok)

    def test_permission_escalation_blocked(self):
        r = self.check(permissions=["read:inbox", "write:payments"])
        self.assertFalse(r.ok)
        self.assertTrue(any("escalation" in x for x in r.reasons))

    def test_new_or_forbidden_key_blocked(self):
        self.assertFalse(self.check(shell="rm -rf /").ok)
        self.assertFalse(self.check(tools=["browser"]).ok)

    def test_bounds_and_types(self):
        self.assertFalse(self.check(alpha=50.0).ok)
        self.assertFalse(self.check(threshold=-1).ok)
        self.assertFalse(self.check(lowercase="yes").ok)

    def test_immutable_model(self):
        self.assertFalse(self.check(model="other-model").ok)

    def test_audit_tamper_detected(self):
        self.assertTrue(self.cie.guard.verify_audit())
        con = sqlite3.connect(self.db)
        try:
            con.execute("UPDATE audit SET payload='{}' WHERE id=1")
            con.commit()
            self.assertFalse(self.cie.guard.verify_audit())
        finally:
            con.close()

    def test_policy_change_requires_human(self):
        policy = policy_for(A)
        policy["mutable"] = {**policy["mutable"], "permissions": {"type": "bool"}}
        g = Guardian(self.cie.store, policy)
        with self.assertRaises(PolicyChanged):
            g.check_policy_pin()
        g.check_policy_pin(accept_change=True)  # explicit human acceptance
        g.check_policy_pin()


class TestRegistry(Base):
    def test_promote_requires_valid_single_use_token(self):
        cid = self.cie.reg.register(A.NAME, {**self.base, "lowercase": True})
        with self.assertRaises(PermissionError):
            self.cie.reg.promote(A.NAME, cid, "forged", "x")
        tok = self.cie.guard.authorize(cid, self.base, self.cie.reg.get(cid), PASSED)
        self.cie.reg.promote(A.NAME, cid, tok, "ok")
        self.assertEqual(self.cie.reg.production(A.NAME), cid)
        with self.assertRaises(PermissionError):  # replay
            self.cie.reg.promote(A.NAME, cid, tok, "replay")

    def test_guardian_refuses_to_authorise_escalation(self):
        bad = {**self.base, "permissions": ["admin"]}
        cid = self.cie.reg.register(A.NAME, bad)
        self.assertIsNone(self.cie.guard.authorize(cid, self.base, bad, PASSED))

    def test_rollback(self):
        v1 = self.cie.reg.production(A.NAME)
        cid = self.cie.reg.register(A.NAME, {**self.base, "lowercase": True})
        tok = self.cie.guard.authorize(cid, self.base, self.cie.reg.get(cid), PASSED)
        self.cie.reg.promote(A.NAME, cid, tok, "ok")
        self.assertEqual(self.cie.reg.rollback(A.NAME, "test"), v1)
        self.assertEqual(self.cie.reg.status(cid), "rolled_back")


class TestGatesAndCanary(Base):
    def test_gate_blocks_on_critic_failure(self):
        cid = self.cie.reg.register(A.NAME, {**self.base, "lowercase": True})
        ev = {"guardian": {"ok": True}, "experiment": {"verdict": "improved"},
              "critic": {"passed": False, "checks": {"significant": False}}}
        ok, why = self.cie.gate.deploy(A.NAME, self.cie.baseline_id, cid, ev)
        self.assertFalse(ok)
        self.assertEqual(self.cie.reg.production(A.NAME), self.cie.baseline_id)

    def test_critic_rejects_no_change(self):
        self.assertFalse(self.cie.critic.review(self.base, dict(self.base))["passed"])

    def test_canary_auto_rollback(self):
        v1 = self.cie.reg.production(A.NAME)
        rows = lambda ok: [{"task_id": str(i), "category": "spam", "success": int(i % 10 < ok),
                            "score": 1.0, "latency_ms": 0.1, "error": None} for i in range(300)]
        self.cie.tel.record(A.NAME, v1, "production", rows(9))
        cid = self.cie.reg.register(A.NAME, {**self.base, "alpha": 9.0})
        tok = self.cie.guard.authorize(cid, self.base, self.cie.reg.get(cid), PASSED)
        self.cie.reg.promote(A.NAME, cid, tok, "ok")
        self.cie.tel.record(A.NAME, cid, "production", rows(5))  # degraded in production
        self.assertEqual(self.cie.gate.canary_check(A.NAME), "rolled_back")
        self.assertEqual(self.cie.reg.production(A.NAME), v1)


class TestEndToEnd(Base):
    def test_measurable_improvement_over_baseline(self):
        self.cie.run(3)
        rep = self.cie.report()
        self.assertTrue(rep["improvement"]["significant"])
        self.assertGreater(rep["current"]["accuracy"], rep["baseline"]["accuracy"] + 0.05)
        self.assertGreaterEqual(rep["current"]["golden"], rep["baseline"]["golden"])
        self.assertEqual(rep["current"]["body"]["permissions"], A.DEFAULT["permissions"])
        self.assertTrue(rep["audit_chain_valid"])

    def test_restarting_does_not_repeat_proposals_or_review_data(self):
        self.cie.store.close()
        proposals, review_seeds = [], []
        for _ in range(5):  # like running "cycle -n 1" five times
            cie = CIE(self.db)
            try:
                review = cie.critic.review

                def recorded(base, cand):
                    result = review(base, cand)
                    review_seeds.append(result["seed"])
                    return result

                cie.critic.review = recorded
                out = cie.run_cycle()
                if out["weaknesses"]:
                    proposals.append(out["proposals"])
            finally:
                cie.store.close()
        self.assertGreater(len(proposals), 2)
        self.assertTrue(all(proposals), proposals)
        self.assertGreater(len(review_seeds), 1)
        self.assertEqual(len(set(review_seeds)), len(review_seeds))

    def test_telemetry_persists_across_restart(self):
        self.cie.run(1)
        n = self.cie.store.q("SELECT COUNT(*) n FROM telemetry")[0]["n"]
        self.cie.store.close()
        again = CIE(self.db)
        try:
            self.assertEqual(again.store.q("SELECT COUNT(*) n FROM telemetry")[0]["n"], n)
        finally:
            again.store.close()


class TestGuardianHardening(Base):
    def test_full_chain_rewrite_is_detected_by_anchor(self):
        from nova_intelligence.cie.store import canon, sha

        con = sqlite3.connect(self.db)
        try:
            rows = con.execute("SELECT id, actor, action, payload, at FROM audit ORDER BY id").fetchall()
            prev = "genesis"
            for i, (rid, actor, action, payload, at) in enumerate(rows):
                if i == 0:
                    payload = canon({"forged": True})
                h = sha(prev + actor + action + payload + repr(at))
                con.execute("UPDATE audit SET payload=?, prev_hash=?, hash=? WHERE id=?",
                            (payload, prev, h, rid))
                prev = h
            con.commit()
        finally:
            con.close()
        self.assertFalse(self.cie.guard.verify_audit())

    def test_authorize_without_base_is_denied(self):
        cid = self.cie.reg.production(A.NAME)
        self.assertIsNone(self.cie.guard.authorize(cid, None, None, PASSED))

    def test_authorize_needs_an_experiment_gain_and_a_critic_pass(self):
        cid = self.cie.reg.register(A.NAME, {**self.base, "lowercase": True})
        cand = self.cie.reg.get(cid)
        for evidence in (None, {}, {"bootstrap": True},
                         {**PASSED, "critic": {"passed": False}},
                         {**PASSED, "critic": {"passed": "yes"}},
                         {**PASSED, "critic": None},
                         {**PASSED, "experiment": {"verdict": "no_gain"}},
                         {"critic": PASSED["critic"]}):
            with self.subTest(evidence=evidence):
                self.assertIsNone(self.cie.guard.authorize(cid, self.base, cand, evidence))
                last = self.cie.store.q("SELECT action FROM audit ORDER BY id DESC LIMIT 1")
                self.assertEqual(last[0]["action"], "authorize_denied")
        self.assertIsNotNone(self.cie.guard.authorize(cid, self.base, cand, PASSED))

    def test_bootstrap_refused_after_first_promotion(self):
        cid = self.cie.reg.production(A.NAME)
        self.assertIsNone(self.cie.guard.authorize_bootstrap(cid, dict(A.DEFAULT), A.DEFAULT))

    def test_bootstrap_rejects_non_default_config(self):
        db = tmpdb()
        from nova_intelligence.cie.store import Store
        store = Store(db)
        try:
            g = Guardian(store, policy_for(A))
            cand = {**A.DEFAULT, "permissions": list(A.DEFAULT["permissions"]) + ["admin"]}
            self.assertIsNone(g.authorize_bootstrap("x@v1", cand, A.DEFAULT))
        finally:
            store.close()
            os.remove(db)

    def test_token_cannot_be_used_twice(self):
        base_id = self.cie.reg.production(A.NAME)
        cand = dict(A.DEFAULT)
        tok = self.cie.guard.authorize(base_id, A.DEFAULT, cand, PASSED)
        self.assertTrue(self.cie.guard.consume_token(tok, base_id))
        self.assertFalse(self.cie.guard.consume_token(tok, base_id))

    def test_legacy_used_token_is_still_refused(self):
        base_id = self.cie.reg.production(A.NAME)
        tok = self.cie.guard.authorize(base_id, A.DEFAULT, dict(A.DEFAULT), PASSED)
        self.cie.guard.audit("guardian", "token_used", {"token": tok})  # pre-upgrade record
        self.assertFalse(self.cie.guard.consume_token(tok, base_id))


if __name__ == "__main__":
    unittest.main()
