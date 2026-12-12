import os
import sqlite3
import tempfile
import unittest

from nova_intelligence.cie.agent import KeywordNBAgent as A
from nova_intelligence.cie.engine import CIE
from nova_intelligence.cie.guardian import Guardian, PolicyChanged, policy_for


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
        if os.path.exists(self.db):
            os.remove(self.db)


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
        con.execute("UPDATE audit SET payload='{}' WHERE id=1")
        con.commit()
        self.assertFalse(self.cie.guard.verify_audit())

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
        tok = self.cie.guard.authorize(cid, self.base, self.cie.reg.get(cid), {"t": 1})
        self.cie.reg.promote(A.NAME, cid, tok, "ok")
        self.assertEqual(self.cie.reg.production(A.NAME), cid)
        with self.assertRaises(PermissionError):  # replay
            self.cie.reg.promote(A.NAME, cid, tok, "replay")

    def test_guardian_refuses_to_authorise_escalation(self):
        bad = {**self.base, "permissions": ["admin"]}
        cid = self.cie.reg.register(A.NAME, bad)
        self.assertIsNone(self.cie.guard.authorize(cid, self.base, bad, {}))

    def test_rollback(self):
        v1 = self.cie.reg.production(A.NAME)
        cid = self.cie.reg.register(A.NAME, {**self.base, "lowercase": True})
        tok = self.cie.guard.authorize(cid, self.base, self.cie.reg.get(cid), {})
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
        tok = self.cie.guard.authorize(cid, self.base, self.cie.reg.get(cid), {})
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

    def test_telemetry_persists_across_restart(self):
        self.cie.run(1)
        n = self.cie.store.q("SELECT COUNT(*) n FROM telemetry")[0]["n"]
        self.cie.store.close()
        again = CIE(self.db)
        self.assertEqual(again.store.q("SELECT COUNT(*) n FROM telemetry")[0]["n"], n)


if __name__ == "__main__":
    unittest.main()
