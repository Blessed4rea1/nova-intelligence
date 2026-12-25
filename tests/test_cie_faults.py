"""Stop CIE at every durability boundary, then check what is left and restart.

Boundaries are not listed by hand. Every flushed file write, move, removal,
database write and commit made by an operation is numbered, and each one is
failed in turn. Two kinds of failure are used:

* kill:  a separate process ends at once with os._exit(), so no Python cleanup
         runs. "during" stops half way through a file write or a two-step move.
* error: the step raises, either before or after taking effect.

This shows behaviour when a process dies. It does not simulate a power cut.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":
    sys.path.insert(0, ROOT)

from nova_intelligence.cie import audit_log, durable, integrity
from nova_intelligence.cie import store as store_module
from nova_intelligence.cie.agent import KeywordNBAgent as A
from nova_intelligence.cie.engine import CIE, CIEInspector
from nova_intelligence.cie.integrity import IntegrityError
from nova_intelligence.cie.migrate import migrate_anchor
from nova_intelligence.cie.recover import recover_anchor, resolve_staged_anchor

# What Guardian needs to see before it issues a deploy token.
PASSED = {"experiment": {"verdict": "improved"}, "critic": {"passed": True}}

KILLED = 9
FIRST = {"acknowledged": True, "operator": "first", "reason": "first attempt"}
RETRY = {"acknowledged": True, "operator": "second", "reason": "retry"}


class Injected(OSError, sqlite3.OperationalError):
    """Raised by a failed step, whether it was a file or a database step."""


class Boundaries:
    """Numbers each durable step and fails step number `target`."""

    def __init__(self, target, mode):
        self.target, self.mode, self.count, self.names = target, mode, 0, []

    def step(self, name, action, partial=None):
        self.count += 1
        self.names.append(name)
        if self.count != self.target:
            return action()
        if self.mode == "kill":
            os._exit(KILLED)
        if self.mode == "during":
            if partial:
                partial()
            os._exit(KILLED)
        if self.mode == "error-after":
            action()
        raise Injected(f"injected at {name}")

    def install(self):
        """Wrap the file helpers and every writable connection's writes."""
        patches = []
        for name in ("write_new", "flush_existing", "move_new", "replace", "remove"):
            patches.append(mock.patch.object(durable, name, self._file(name)))
        boundaries = self

        class Connection(sqlite3.Connection):
            def execute(self, sql, *args):
                run = lambda: sqlite3.Connection.execute(self, sql, *args)
                word = sql.split()[0]
                if word in ("INSERT", "UPDATE", "DELETE"):
                    return boundaries.step("sql " + word, run)
                return run()

            def commit(self):
                return boundaries.step("commit", lambda: sqlite3.Connection.commit(self))

        connect = sqlite3.connect

        def connect_wrapped(path, **kw):
            if "mode=ro" in str(path):
                return connect(path, **kw)
            return connect(path, factory=Connection, **kw)

        patches.append(mock.patch.object(store_module.sqlite3, "connect", connect_wrapped))
        for p in patches:
            p.start()
        return patches

    def _file(self, name):
        real = getattr(durable, name)

        def wrapped(*args):
            def half_write():
                with open(args[0], "xb") as fh:
                    fh.write(args[1][:len(args[1]) // 2])

            partial = {"write_new": half_write, "move_new": lambda: os.link(*args)}.get(name)
            return self.step(name, lambda: real(*args), partial)
        return wrapped


def candidate(cie):
    return cie.store.q("SELECT id FROM configs WHERE status='candidate'")[0]["id"]


def op_audit(cie):
    cie.guard.audit("cie", "note", {"x": 1})


def op_register(cie):
    cie.reg.register(A.NAME, {**A.DEFAULT, "alpha": 7.77}, note="fault test")


def op_reject(cie):
    cie.reg.set_status(candidate(cie), "rejected_gate", detail={"reasons": ["fault test"]})


def op_promote(cie):
    cid, base = candidate(cie), cie.reg.get(cie.baseline_id)
    token = cie.guard.authorize(cid, base, cie.reg.get(cid), PASSED)
    cie.reg.promote(A.NAME, cid, token, "fault test")


def op_rollback(cie):
    cie.reg.rollback(A.NAME, "fault test")


def op_confirm(cie):
    cie.reg.confirm_canary(A.NAME, {"acc": 1.0, "prev_acc": 0.9})


CIE_OPERATIONS = {f.__name__[3:]: f for f in
                  (op_audit, op_register, op_reject, op_promote, op_rollback, op_confirm)}
ANCHOR_OPERATIONS = {"migrate": migrate_anchor, "recover": recover_anchor,
                     "resolve": resolve_staged_anchor}


def perform(name, db, boundaries):
    """Run one operation with only its own steps counted, not CIE start-up."""
    if name in ANCHOR_OPERATIONS:
        patches = boundaries.install()
        try:
            ANCHOR_OPERATIONS[name](db, **FIRST)
        finally:
            for p in patches:
                p.stop()
        return
    if name == "bootstrap":
        patches = boundaries.install()
        try:
            CIE(db).store.close()
        finally:
            for p in patches:
                p.stop()
        return
    target, boundaries.target = boundaries.target, -1
    patches = boundaries.install()
    try:
        cie = CIE(db)
        try:
            boundaries.count, boundaries.names, boundaries.target = 0, [], target
            CIE_OPERATIONS[name](cie)
            boundaries.target = -1
        finally:
            boundaries.target = -1
            cie.store.close()
    finally:
        for p in patches:
            p.stop()


def replay(actions):
    """Rebuild config statuses and the production sequence from the audit log alone."""
    status, serving = {}, []
    for action, payload in actions:
        cid = payload.get("config")
        if action == "config_registered":
            status[cid] = "candidate"
        elif action in ("rejected_gate", "rejected_experiment", "rejected_guardian",
                        "deploy_blocked", "outranked"):
            status[cid] = payload["status"]
        elif action == "promote":
            if payload["from"] and status[payload["from"]] in ("production", "canary"):
                status[payload["from"]] = "superseded"
            status[cid] = "production" if payload["from"] is None else "canary"
            serving.append(cid)
        elif action == "canary_pass":
            status[cid] = "production"
        elif action == "rollback":
            status[payload["from"]] = "rolled_back"
            status[payload["to"]] = "production"
            serving.append(payload["to"])
    return status, serving


class FaultBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = tmp.name
        cls.template = os.path.join(cls.root, "template.db")
        cie = CIE(cls.template)
        try:
            first = cie.reg.register(A.NAME, {**A.DEFAULT, "lowercase": True})
            token = cie.guard.authorize(first, A.DEFAULT, cie.reg.get(first), PASSED)
            cie.reg.promote(A.NAME, first, token, "template")  # leaves a canary serving
            cie.reg.register(A.NAME, {**A.DEFAULT, "strip_punct": True})  # and a candidate
        finally:
            cie.store.close()
        cls.runs = 0

    def fresh(self):
        type(self).runs += 1
        folder = os.path.join(self.root, f"run{self.runs}")
        os.mkdir(folder)
        self.dir, self.db = folder, os.path.join(folder, "cie.db")
        self.anchor = self.db + ".audit-head"
        shutil.copyfile(self.template, self.db)
        shutil.copyfile(self.template + ".audit-head", self.anchor)

    # ---- starting conditions
    def before_migrate(self):
        os.remove(self.anchor)

    def before_recover(self):
        cie = CIE(self.db)
        try:
            with mock.patch.object(audit_log, "replace_anchor", side_effect=OSError("locked")):
                with self.assertRaises(IntegrityError):
                    cie.guard.audit("cie", "interrupted", {})
        finally:
            cie.store.close()

    def before_resolve(self):
        with open(self.anchor + ".tmp", "wb") as fh:
            fh.write(integrity.canon({"count": 99, "hash": "d" * 64}).encode())

    # ---- observation
    def contents(self):
        out = {}
        for name in os.listdir(self.dir):
            if "audit-head" in name:
                with open(os.path.join(self.dir, name), "rb") as fh:
                    out[name] = fh.read()
        return out

    def audit(self):
        con = sqlite3.connect(self.db)
        try:
            return con.execute("SELECT id,actor,action,payload,prev_hash,hash,at FROM audit "
                               "ORDER BY id").fetchall()
        finally:
            con.close()

    def assess(self):
        view = CIEInspector(self.db)
        try:
            return view.guard.assess()
        finally:
            view.store.close()

    def assert_registry_matches_audit(self):
        con = sqlite3.connect(self.db)
        try:
            configs = dict(con.execute("SELECT id, status FROM configs"))
            serving = [r[0] for r in con.execute("SELECT config_id FROM production ORDER BY seq")]
            spent = {r[0] for r in con.execute("SELECT token FROM used_tokens")}
        finally:
            con.close()
        rows = [(r[2], json.loads(r[3])) for r in self.audit()]
        self.assertEqual(replay(rows), (configs, serving))
        self.assertEqual(spent, {p["token"] for a, p in rows if a == "token_used"})

    def assert_safe(self, before_rows, evidence):
        """What must hold at any moment after a failure."""
        rows = self.audit()
        self.assertEqual(rows[:len(before_rows)], before_rows, "history was altered")
        kept = list(self.contents().values())
        for data in evidence:
            self.assertIn(data, kept, "original evidence was lost")
        a = self.assess()
        self.assertTrue(a.chain_valid, a.chain_detail)
        state, anchor, _ = integrity.read_anchor(self.anchor)
        if state == "present":
            self.assertLessEqual(anchor["count"], len(rows), "anchor is ahead of the database")
            if anchor["count"]:
                self.assertEqual(rows[anchor["count"] - 1][5], anchor["hash"])
        else:
            self.assertEqual(state, "missing")
        self.assert_registry_matches_audit()
        files = self.contents()
        if a.ok:
            CIE(self.db).store.close()
        else:
            with self.assertRaises(IntegrityError):
                CIE(self.db)
        self.assertEqual((self.contents(), self.audit()), (files, rows))
        return a

    def run_killed(self, name, target, mode):
        """Return True if the process was killed, False if it finished first."""
        done = subprocess.run([sys.executable, os.path.abspath(__file__), name, self.db,
                               str(target), mode], cwd=self.dir, capture_output=True, text=True)
        self.assertIn(done.returncode, (0, KILLED), done.stderr)
        return done.returncode == KILLED

    def run_error(self, name, target, mode):
        b = Boundaries(target, mode)
        try:
            perform(name, self.db, b)
        except (OSError, IntegrityError, sqlite3.Error):
            return True
        # A step inside a retry or cleanup may absorb the error; it still ran.
        return b.count >= target

    def sweep(self, name, prepare, check):
        for mode, run in (("kill", self.run_killed), ("during", self.run_killed),
                          ("error", self.run_error), ("error-after", self.run_error)):
            names = self.step_names(name, prepare)
            self.assertGreater(len(names), 2)
            for target, step in enumerate(names, 1):
                if mode == "during" and (step != "write_new" and
                                         (step != "move_new" or durable.WINDOWS)):
                    continue  # no observable half-way point
                with self.subTest(operation=name, mode=mode, step=f"{target}:{step}"):
                    self.fresh()
                    prepare()
                    rows, evidence = self.audit(), list(self.contents().values())
                    if name == "resolve":
                        # The anchor is valid here and advances as in any audit; its
                        # previous value is recorded in the event.
                        with open(self.anchor + ".tmp", "rb") as fh:
                            evidence = [fh.read()]
                    self.assertTrue(run(name, target, mode), "the failure was never reached")
                    check(rows, evidence)
                shutil.rmtree(self.dir)

    def step_names(self, name, prepare):
        self.fresh()
        prepare()
        b = Boundaries(-1, "none")
        perform(name, self.db, b)
        shutil.rmtree(self.dir)
        return b.names


class TestAnchorOperationFaults(FaultBase):
    def check_restart(self, name, action, leaves_evidence=False):
        operation = ANCHOR_OPERATIONS[name]

        def check(rows, evidence):
            self.assert_safe(rows, evidence)
            committed = [r for r in self.audit() if r[2] == action]
            self.assertLessEqual(len(committed), 1)
            result = operation(self.db, **RETRY)
            events = [r for r in self.audit() if r[2] == action]
            self.assertEqual(len(events), 1, "the retry duplicated the event")
            if committed:  # the retry finished the recorded decision, unchanged
                self.assertEqual(events, committed)
                self.assertTrue(result["resumed"])
            self.assertEqual(json.loads(events[0][3])["operator"],
                             "first" if committed else "second")
            self.assertEqual(len(self.audit()), len(rows) + 1)
            a = self.assert_safe(rows, evidence)
            self.assertEqual((a.anchor, a.ok), ("valid", not leaves_evidence))
            names = [n for n in self.contents() if n.endswith(".tmp") and ".new-" not in n]
            self.assertEqual(names, ["cie.db.audit-head.tmp"] if leaves_evidence else [])
            before = self.contents(), self.audit()
            self.assertTrue(operation(self.db, **RETRY)["already_complete"])
            self.assertEqual((self.contents(), self.audit()), before)
        return check

    def test_migration(self):
        self.sweep("migrate", self.before_migrate,
                   self.check_restart("migrate", "anchor_baseline"))

    def test_migration_with_staged_evidence(self):
        def prepare():
            self.before_migrate()
            self.before_resolve()
        self.sweep("migrate", prepare,
                   self.check_restart("migrate", "anchor_baseline", leaves_evidence=True))

    def test_recovery(self):
        self.sweep("recover", self.before_recover,
                   self.check_restart("recover", "anchor_recovery"))

    def test_resolution(self):
        self.sweep("resolve", self.before_resolve,
                   self.check_restart("resolve", "staged_anchor_resolved"))


class TestAuditAndRegistryFaults(FaultBase):
    """A change and its audit record are saved together, whenever CIE stops."""

    def check(self, rows, evidence):
        # The published anchor may move on normally here, so it is not evidence.
        a = self.assert_safe(rows, [])
        if not a.ok:
            command = recover_anchor if a.anchor == "mismatched" else resolve_staged_anchor
            command(self.db, **RETRY)
        self.assertTrue(self.assert_safe(rows, []).ok)
        cie = CIE(self.db)
        try:
            cie.run_cycle()
            self.assertTrue(cie.guard.verify_audit())
        finally:
            cie.store.close()

    def test_every_operation(self):
        for name in CIE_OPERATIONS:
            self.sweep(name, lambda: None, self.check)


class TestBootstrapFaults(FaultBase):
    def test_first_start(self):
        def prepare():
            os.remove(self.db)
            os.remove(self.anchor)

        self.fresh()
        prepare()
        b = Boundaries(-1, "none")
        perform("bootstrap", self.db, b)
        names = b.names
        for target, step in enumerate(names, 1):
            with self.subTest(step=f"{target}:{step}"):
                self.fresh()
                prepare()
                self.assertTrue(self.run_killed("bootstrap", target, "kill"))
                for _ in range(2):
                    try:
                        CIE(self.db).store.close()
                        break
                    except IntegrityError:
                        a = self.assess()
                        (recover_anchor if a.anchor == "mismatched" else
                         resolve_staged_anchor)(self.db, **RETRY)
                self.assertTrue(self.assert_safe([], []).ok)
                cie = CIE(self.db)
                try:
                    self.assertEqual(cie.reg.production(A.NAME), f"{A.NAME}@v1")
                    self.assertEqual(len(cie.reg.history(A.NAME)), 1)
                finally:
                    cie.store.close()


if __name__ == "__main__":
    perform(sys.argv[1], sys.argv[2], Boundaries(int(sys.argv[3]), sys.argv[4]))
