"""Every task leaves a record, no record holds message text, and a crash loses no history."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if __name__ == "__main__":  # child process, see TestKilled
    sys.path.insert(0, ROOT)

from nova_intelligence import NovaRuntime
from nova_intelligence.cie import audit_log
from nova_intelligence.cie.engine import CIE
from nova_intelligence.cie.integrity import AnchorInvalid, AuditChainInvalid, StagedEvidence
from nova_intelligence.cie.recover import recover_anchor, resolve_staged_anchor
from nova_intelligence.orchestration import (Agent, AgentRegistry, ContextAuthority,
                                             ExecutionContext, ExecutionResult, Orchestrator, Task,
                                             TaskLog, TaskLogUnavailable)
from nova_intelligence.providers import ChatProvider, ProviderRouter
from tests.test_cie_faults import KILLED, Boundaries

SECRET = "My private message: meet at 9, PIN 4821"
OPERATOR = {"acknowledged": True, "operator": "tester", "reason": "test"}


class ScriptedAgent(Agent):
    """Does whatever the test tells it to."""
    NAME = "scripted"
    REQUIRED_PERMISSIONS = frozenset({"test:run"})

    def __init__(self, action=None):
        self.action = action or (lambda task: self.result(task, True, output={"text": SECRET}))
        self.calls = 0

    @staticmethod
    def result(task, *args, **kw):
        return ExecutionResult(task.task_id, "scripted", *args, **kw)

    def execute(self, task, context):
        self.calls += 1
        return self.action(task)


def make_task(task_id="t1", agent="scripted"):
    return Task(task_id, agent, {"text": SECRET}, {"note": SECRET})


class LogBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder, self.path = tmp.name, os.path.join(tmp.name, "tasks.db")
        self.authority = ContextAuthority({"anfal": ["test:run"], "guest": []})

    def open(self):
        log = TaskLog(self.path)
        self.addCleanup(log.close)
        return log

    def orchestrator(self, log, agent):
        registry = AgentRegistry()
        registry.register(agent)
        registry.seal()
        return Orchestrator(registry, self.authority, log)

    def run_task(self, action=None, task=None, context=None):
        """Run one task against a fresh opening of the log."""
        self.agent = ScriptedAgent(action)
        with self.open() as log:
            return self.orchestrator(log, self.agent).execute(
                task or make_task(), context or self.authority.issue("anfal", "r1"))

    def records(self):
        con = sqlite3.connect(self.path)
        try:
            return [(a, json.loads(p)) for a, p in
                    con.execute("SELECT action, payload FROM audit ORDER BY id")]
        finally:
            con.close()

    def actions(self):
        return [action for action, _ in self.records()]


class TestOutcomes(LogBase):
    def test_success_records_start_and_finish(self):
        self.assertTrue(self.run_task().success)
        (first, start), (second, finish) = self.records()
        self.assertEqual((first, second), ("task_started", "task_finished"))
        run = start.pop("run")
        self.assertEqual(start, {
            "task_id": "t1", "request_id": "r1", "agent": "scripted", "principal": "anfal",
            "principal_verified": True, "permissions": ["test:run"], "time_limit_s": 60.0,
            "input_bytes": len(json.dumps({"text": SECRET}, separators=(",", ":")))})
        self.assertGreaterEqual(finish.pop("duration_ms"), 0)
        self.assertEqual(finish, {"run": run, "success": True, "error_code": None,
                                  "output_bytes": start["input_bytes"]})

    def test_the_start_is_saved_before_the_agent_runs(self):
        seen = []

        def look(task):
            seen.extend(self.actions())
            return ScriptedAgent.result(task, True)

        self.run_task(look)
        self.assertEqual(seen, ["task_started"])

    def test_every_failure_records_its_code(self):
        def crash(task):
            raise RuntimeError(SECRET)

        cases = {
            "AGENT_EXECUTION_FAILED": crash,
            "INVALID_AGENT_RESULT": lambda task: SECRET,
            "RESULT_IDENTITY_MISMATCH": lambda task: ExecutionResult("other", "scripted", True),
            "ITS_OWN_CODE": lambda task: ScriptedAgent.result(
                task, False, error_code="ITS_OWN_CODE", error_message=SECRET),
        }
        for code, action in cases.items():
            with self.subTest(code):
                self.assertEqual(self.run_task(action).error_code, code)
                action, finish = self.records()[-1]
                self.assertEqual((action, finish["success"], finish["error_code"]),
                                 ("task_finished", False, code))

    def test_refusals_are_recorded_and_never_run(self):
        issue = self.authority.issue
        forged = ExecutionContext("r1", "anfal", {"test:run"}, {})
        cases = (
            ("CONTEXT_NOT_ISSUED", make_task(), forged, False, []),
            ("AGENT_NOT_FOUND", make_task(agent="nobody"), issue("anfal"), True, []),
            ("PERMISSION_DENIED", make_task(), issue("guest"), True, ["test:run"]),
        )
        for code, task, context, verified, missing in cases:
            with self.subTest(code):
                result = self.run_task(task=task, context=context)
                self.assertEqual((result.error_code, self.agent.calls), (code, 0))
                self.assertNotIn("not recorded", result.error_message)
                action, record = self.records()[-1]
                self.assertEqual(action, "task_refused")
                self.assertEqual(
                    (record["error_code"], record["principal_verified"],
                     record["missing_permissions"]), (code, verified, missing))
        self.assertEqual(self.actions(), ["task_refused"] * 3)


class TestPrivacy(LogBase):
    def test_message_text_never_reaches_the_log(self):
        def leaky_code(task):
            return ScriptedAgent.result(task, False, error_code=SECRET, error_message=SECRET)

        def crash(task):
            raise RuntimeError(SECRET)

        everywhere = Task(SECRET, SECRET, {"text": SECRET}, {SECRET: SECRET})
        forged = ExecutionContext(SECRET, SECRET, {SECRET}, {SECRET: SECRET})
        issued = self.authority.issue("anfal", SECRET, {"note": SECRET})
        for action in (None, leaky_code, crash):
            self.run_task(action, make_task(SECRET), issued)
        self.run_task(task=everywhere, context=issued)
        self.run_task(task=everywhere, context=forged)

        def stop(task):
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.run_task(stop, make_task(SECRET), issued)
        self.assertEqual(len(self.open().interrupted), 1)

        self.assertEqual(set(self.actions()), {"task_started", "task_finished", "task_refused",
                                               "task_interrupted"})
        for name in os.listdir(self.folder):
            if name.endswith(".lock"):  # always empty, and held open by this test
                continue
            with open(os.path.join(self.folder, name), "rb") as fh:
                data = fh.read()
            for part in (b"private", b"4821", b"meet at"):
                self.assertNotIn(part, data, name)

    def test_text_replaced_by_a_fingerprint_still_matches_itself(self):
        for _ in range(2):
            self.run_task(task=make_task(SECRET))
        ids = [r["task_id"] for a, r in self.records() if a == "task_started"]
        self.assertRegex(ids[0], r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(ids[0], ids[1])

    def test_awkward_text_does_not_stop_a_task(self):
        odd = "\ud800 \u0645\u0631\u062d\u0628\u0627"
        task = Task(odd, "scripted", {"text": odd}, {})
        self.assertTrue(self.run_task(lambda t: ScriptedAgent.result(t, True, output=odd),
                                      task).success)


class TestNoRecordNoRun(LogBase):
    def test_runtime_without_a_log_runs_nothing(self):
        provider = mock.Mock(return_value="hi")
        chat = type("Fake", (ChatProvider,), {"REQUIRED_PERMISSIONS": frozenset(),
                                              "chat": lambda self, messages: provider()})
        authority = ContextAuthority({"anfal": ["llm:chat"]})
        router = ProviderRouter({"ollama": chat()}, default_provider="ollama")
        task = Task("t", "llm", {"messages": [{"role": "user", "content": "hi"}]}, {})
        result = NovaRuntime(router, authority=authority).execute(task, authority.issue("anfal"))
        self.assertEqual(result.error_code, "TASK_LOG_UNAVAILABLE")
        provider.assert_not_called()
        with self.assertRaises(TypeError):
            NovaRuntime(router, task_log=object())

    def test_unrecorded_start_does_not_run(self):
        agent = ScriptedAgent()
        log = self.open()
        orchestrator = self.orchestrator(log, agent)
        with mock.patch.object(audit_log, "stage_anchor", side_effect=OSError("disk full")):
            result = orchestrator.execute(make_task(), self.authority.issue("anfal"))
            refused = orchestrator.execute(make_task(), self.authority.issue("guest"))
        self.assertEqual((result.error_code, agent.calls), ("TASK_LOG_UNAVAILABLE", 0))
        self.assertEqual(refused.error_code, "PERMISSION_DENIED")
        self.assertIn("not recorded", refused.error_message)
        self.assertTrue(orchestrator.execute(make_task(), self.authority.issue("anfal")).success)
        log.close()
        result = orchestrator.execute(make_task(), self.authority.issue("anfal"))
        self.assertEqual((result.error_code, agent.calls), ("TASK_LOG_UNAVAILABLE", 1))

    def test_unrecorded_finish_is_not_reported_as_success(self):
        def break_log(task):
            patch = mock.patch.object(audit_log, "replace_anchor", side_effect=OSError("locked"))
            patch.start()
            self.addCleanup(patch.stop)
            return ScriptedAgent.result(task, True, output=SECRET)

        result = self.run_task(break_log)
        self.assertEqual((result.success, result.error_code, result.output),
                         (False, "TASK_RESULT_NOT_RECORDED", None))


class TestOpening(LogBase):
    def test_interrupted_task_is_reported_once(self):
        def stop(task):
            raise KeyboardInterrupt

        self.run_task()
        with self.assertRaises(KeyboardInterrupt):
            self.run_task(stop, make_task("t2"))
        with self.open() as log:
            (found,) = log.interrupted
            self.assertEqual((found["task_id"], found["agent"]), ("t2", "scripted"))
        with self.open() as log:
            self.assertEqual(log.interrupted, ())
        self.assertEqual(self.actions(), ["task_started", "task_finished", "task_started",
                                          "task_interrupted"])

    def test_second_opening_is_refused_while_a_task_runs(self):
        def reopen(task):
            with self.assertRaises(TaskLogUnavailable):
                TaskLog(self.path)
            code = "from nova_intelligence.orchestration import TaskLog; TaskLog({!r})"
            child = subprocess.run([sys.executable, "-c", code.format(self.path)], cwd=ROOT,
                                   stderr=subprocess.PIPE)
            self.assertIn(b"already open in another NOVA process", child.stderr)
            return ScriptedAgent.result(task, True)

        self.assertTrue(self.run_task(reopen).success)
        self.assertEqual(self.actions(), ["task_started", "task_finished"])

    def test_cie_database_is_refused_and_unchanged(self):
        CIE(self.path).store.close()
        with open(self.path, "rb") as fh:
            before = fh.read()
        with self.assertRaises(TaskLogUnavailable):
            TaskLog(self.path)
        with open(self.path, "rb") as fh:
            self.assertEqual(fh.read(), before)

    def test_edited_history_is_refused(self):
        self.run_task()
        con = sqlite3.connect(self.path)
        con.execute("UPDATE audit SET payload=replace(payload, 'anfal', 'guest')")
        con.commit()
        con.close()
        with self.assertRaises(AuditChainInvalid):
            TaskLog(self.path)

    def test_threads_can_share_a_log(self):
        orchestrator = self.orchestrator(self.open(), ScriptedAgent())
        results = []
        threads = [threading.Thread(target=lambda n=n: results.append(orchestrator.execute(
            make_task("t{}".format(n)), self.authority.issue("anfal")))) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([r.success for r in results], [True] * 8)
        records = self.records()
        started = {r["run"] for a, r in records if a == "task_started"}
        self.assertEqual(len(started), 8)
        self.assertEqual(started, {r["run"] for a, r in records if a == "task_finished"})


class TestKilled(LogBase):
    """Kill a real process at every write step of a task, then recover."""

    def child(self, target, mode):
        return subprocess.run([sys.executable, os.path.abspath(__file__), self.path, str(target),
                               mode], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_history_survives_a_kill_before_every_step(self):
        self.kill_at_every_step("kill", {"clean", "resolved", "recovered"})

    def test_history_survives_a_kill_during_every_step(self):
        self.kill_at_every_step("during", {"clean", "resolved", "recovered"})

    def kill_at_every_step(self, mode, expected):
        self.run_task()
        steps = self.child(-1, "none")
        self.assertEqual(steps.returncode, 0, steps.stderr)
        names = steps.stdout.decode().split(",")
        self.assertEqual([n.strip() for n in names],
                         ["sql INSERT", "write_new", "commit", "replace"] * 2)
        root = self.folder
        outcomes = set()
        for target in range(1, len(names) + 1):
            with self.subTest(step=target):
                self.path = os.path.join(root, "{}.db".format(target))
                self.run_task()
                before = self.records()
                killed = self.child(target, mode)
                self.assertEqual(killed.returncode, KILLED, killed.stderr)
                outcomes.add(self.recover(before, ran=b"ran" in killed.stdout))
        self.assertEqual(outcomes, expected)

    def recover(self, before, ran):
        try:
            self.open().close()
            outcome = "clean"
        except StagedEvidence:
            resolve_staged_anchor(self.path, **OPERATOR)
            outcome = "resolved"
        except AnchorInvalid:
            recover_anchor(self.path, **OPERATOR)
            outcome = "recovered"
        with self.open():
            pass
        records = self.records()
        self.assertEqual(records[:len(before)], before)
        new = [a for a, _ in records[len(before):] if a.startswith("task_")]
        self.assertIn(new, ([], ["task_started", "task_interrupted"],
                            ["task_started", "task_finished"]))
        if ran:
            self.assertTrue(new, "the agent ran but nothing was recorded")
        self.assertTrue(self.run_task().success)
        return outcome


def child_main(path, target, mode):
    boundaries = Boundaries(-1, mode)
    boundaries.install()

    def action(task):
        os.write(2 if target == -1 else 1, b"ran ")
        return ScriptedAgent.result(task, True)

    case = LogBase()
    case.authority = ContextAuthority({"anfal": ["test:run"]})
    log = TaskLog(path)
    orchestrator = case.orchestrator(log, ScriptedAgent(action))
    boundaries.count, boundaries.names, boundaries.target = 0, [], target
    result = orchestrator.execute(make_task("killed"), case.authority.issue("anfal"))
    assert result.success, result
    print(",".join(boundaries.names))


if __name__ == "__main__":
    if len(sys.argv) == 4:
        child_main(sys.argv[1], int(sys.argv[2]), sys.argv[3])
    else:
        unittest.main()
