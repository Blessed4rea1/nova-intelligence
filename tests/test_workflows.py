"""Workflows keep to their steps, add no permissions and can be followed in the log."""
import threading
import unittest

from nova_intelligence import NovaRuntime
from nova_intelligence.orchestration import (AgentRegistry, ContextAuthority, ExecutionContext,
                                             ExecutionResult, Orchestrator, Task, Workflow)
from nova_intelligence.providers import (ChatProvider, ProviderRouter, ProviderTimeoutError)
from tests.test_task_log import SECRET, LogBase, ScriptedAgent

DRAFT = "```python\ndef f():\n    return 1\n```"
FIXED = "```python\ndef f():\n    return 2\n```"
OK = "VERDICT: OK\nLINE: none\nWHY: fine"
PROBLEM = "VERDICT: PROBLEM\nLINE: 2\nWHY: wrong number"
BOTH = ["agent:coder", "agent:reviewer"]


class Scripted(ChatProvider):
    REQUIRED_PERMISSIONS = frozenset()

    def __init__(self):
        self.answers, self.sent = [], []

    def chat(self, messages):
        self.sent.append(messages)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer() if callable(answer) else answer


class CloudScripted(Scripted):
    REQUIRED_PERMISSIONS = frozenset({"llm:cloud"})


class WorkflowBase(LogBase):
    def setUp(self):
        super().setUp()
        self.local, self.cloud = Scripted(), CloudScripted()
        self.authority = ContextAuthority({
            "both": BOTH, "coder": BOTH[:1], "reviewer": BOTH[1:],
            "cloud": BOTH + ["llm:cloud"]})
        self.log = self.open()
        self.runtime = self.build()

    def build(self, **limits):
        return NovaRuntime(ProviderRouter({"ollama": self.local, "nvidia": self.cloud}),
                           authority=self.authority, task_log=self.log, time_limits=limits)

    def go(self, *answers, principal="both", time_limit=None, context=None, **task_input):
        self.local.answers = list(answers)
        task = Task("t1", "reviewed-code", task_input or {"request": "REQ"}, {}, time_limit)
        return self.runtime.execute(task, context or self.authority.issue(principal))


class TestReviewedCode(WorkflowBase):
    def test_no_problem_means_no_revision(self):
        result = self.go(DRAFT, OK)
        self.assertEqual(dict(result.output), {
            "response": DRAFT, "review": OK, "verdict": "OK", "suggestion": None,
            "replaced": None})
        self.assertEqual((result.agent, len(self.local.sent)), ("reviewed-code", 2))

    def test_a_reported_problem_adds_a_suggestion_and_never_replaces_the_answer(self):
        result = self.go(DRAFT, PROBLEM, FIXED)
        self.assertEqual(dict(result.output), {
            "response": DRAFT, "review": PROBLEM, "verdict": "PROBLEM", "suggestion": FIXED,
            "replaced": None})
        _, review, revision = [m[1]["content"] for m in self.local.sent]
        self.assertIn("REQ", review)
        self.assertIn("1| def f():\n2|     return 1", review)
        for part in ("REQ", "return 1", "wrong number", "may be wrong"):
            self.assertIn(part, revision)

    def test_an_unclear_review_changes_nothing_and_is_not_an_ok(self):
        for review in ("Looks good!", "VERDICT: OK or PROBLEM", OK + "\n" + PROBLEM):
            with self.subTest(review):
                output = self.go(DRAFT, review).output
                self.assertEqual((output["verdict"], output["response"], output["suggestion"]),
                                 (None, DRAFT, None))

    def test_a_revision_without_code_is_not_suggested(self):
        for answer in ("The code is fine.", "```\n\n```", FIXED + "\n" + FIXED):
            with self.subTest(answer):
                output = self.go(DRAFT, PROBLEM, answer).output
                self.assertEqual((output["response"], output["suggestion"]), (DRAFT, None))

    def test_a_draft_without_one_code_block_stops_before_the_review(self):
        for draft in ("Sorry, no.", "```\n \n```", DRAFT + "\n" + DRAFT):
            with self.subTest(draft):
                self.local.sent.clear()
                self.assertEqual(self.go(draft, OK).error_code, "STEP_ANSWER_UNUSABLE")
                self.assertEqual(len(self.local.sent), 1)

    def test_material_reaches_the_first_step(self):
        self.go(DRAFT, OK, request="REQ", material="OLD")
        self.assertIn("\nOLD\n", self.local.sent[0][1]["content"])

    def test_bad_input_is_refused_by_the_first_step(self):
        self.assertEqual(self.go(DRAFT, OK, request="x", system="y").error_code,
                         "INVALID_TASK_INPUT")
        self.assertEqual(self.local.sent, [])


class TestPermissions(WorkflowBase):
    def test_nothing_runs_without_the_permissions_of_every_step(self):
        for principal, missing in (("coder", BOTH[1:]), ("reviewer", BOTH[:1])):
            with self.subTest(principal):
                result = self.go(DRAFT, OK, principal=principal)
                self.assertEqual((result.error_code, self.local.sent), ("PERMISSION_DENIED", []))
                action, record = self.records()[-1]
                self.assertEqual((action, record["missing_permissions"]),
                                 ("task_refused", missing))

    def test_a_hand_built_context_is_refused(self):
        forged = ExecutionContext("r", "both", frozenset(BOTH), {})
        self.assertEqual(self.go(DRAFT, OK, context=forged).error_code, "CONTEXT_NOT_ISSUED")
        self.assertEqual(self.local.sent, [])

    def test_cloud_needs_its_permission_and_every_step_uses_the_chosen_provider(self):
        chosen = {"request": "REQ", "provider": "nvidia"}
        self.assertEqual(self.go(**chosen).error_code, "PROVIDER_PERMISSION_DENIED")
        self.assertEqual(self.cloud.sent, [])
        self.cloud.answers = [DRAFT, PROBLEM, FIXED]
        self.assertTrue(self.go(principal="cloud", **chosen).success)
        self.assertEqual((len(self.cloud.sent), len(self.local.sent)), (3, 0))


class TestFailures(WorkflowBase):
    def test_a_failed_step_ends_the_workflow_with_its_code(self):
        slow = ProviderTimeoutError("slow")
        for answers, step in (((slow,), "Step 1 (coder)"), ((DRAFT, slow), "Step 2 (reviewer)"),
                              ((DRAFT, PROBLEM, slow), "Step 3 (coder)")):
            with self.subTest(step):
                self.local.sent.clear()
                result = self.go(*answers, FIXED, FIXED)
                self.assertEqual((result.error_code, result.output, len(self.local.sent)),
                                 ("PROVIDER_TIMEOUT", None, len(answers)))
                self.assertIn(step, result.error_message)

    def test_the_time_limit_covers_the_whole_workflow(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def slow(answer, seconds):
            return lambda: release.wait(seconds) or answer

        # Each step is within 0.6 s, but together they are not.
        result = self.go(slow(DRAFT, 0.4), slow(OK, 0.4), time_limit=0.6)
        self.assertEqual(result.error_code, "TASK_TIMEOUT")
        self.assertLess(result.duration_ms, 2000)

    def test_an_agent_that_timed_out_is_busy_until_it_ends(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.assertEqual(self.go(lambda: release.wait(60) and DRAFT, time_limit=0.3).error_code,
                         "TASK_TIMEOUT")
        self.assertEqual(self.go(DRAFT, OK).error_code, "AGENT_BUSY")

    def test_very_long_agent_limits_still_work(self):
        self.runtime = self.build(coder=3600, reviewer=3600)
        self.assertTrue(self.go(DRAFT, OK).success)


class TestLog(WorkflowBase):
    def test_steps_are_linked_to_their_workflow(self):
        self.go(DRAFT.replace("1", repr(SECRET)), PROBLEM + SECRET, FIXED, request=SECRET)
        records = self.records()
        starts = [r for a, r in records if a == "task_started"]
        self.assertEqual([a for a, _ in records],
                         ["task_started"] + ["task_started", "task_finished"] * 3
                         + ["task_finished"])
        parent = starts[0]["run"]
        self.assertEqual([(r["agent"], r.get("workflow_run"), r.get("step")) for r in starts],
                         [("reviewed-code", None, None), ("coder", parent, 1),
                          ("reviewer", parent, 2), ("coder", parent, 3)])
        self.assertEqual((starts[0]["time_limit_s"], records[-1][1]["run"]), (450, parent))
        self.assertEqual({(r["principal"], tuple(r["permissions"]), r["request_id"])
                          for r in starts}, {("both", tuple(BOTH), starts[0]["request_id"])})
        self.assertNotIn(SECRET, repr(records))

    def test_a_refused_step_is_linked_too(self):
        self.go(lambda: self.block_reviewer() or DRAFT, OK)
        action, record = self.records()[-2]
        self.assertEqual((action, record["agent"], record["step"], record["error_code"]),
                         ("task_refused", "reviewer", 2, "AGENT_BUSY"))
        self.assertEqual(record["workflow_run"], self.records()[0][1]["run"])

    def block_reviewer(self):
        self.runtime.orchestrator._count_overdue("reviewer", 1)

    def test_a_workflow_cut_off_between_steps_is_reported(self):
        def interrupt():
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.go(DRAFT, interrupt)
        self.log.close()
        self.assertEqual([t["agent"] for t in self.open().interrupted],
                         ["reviewed-code", "reviewer"])

    def test_an_unrecorded_workflow_does_not_run(self):
        self.log.close()
        self.assertEqual(self.go(DRAFT, OK).error_code, "TASK_LOG_UNAVAILABLE")
        self.assertEqual(self.local.sent, [])


class Other(ScriptedAgent):
    NAME = "other"
    REQUIRED_PERMISSIONS = frozenset()

    def execute(self, task, context):
        self.calls += 1
        return ExecutionResult(task.task_id, "other", True, "x")


class TestRules(LogBase):
    """The orchestrator enforces the rules, whatever a workflow tries."""

    def build(self, steps, agents=("other",), name="flow"):
        self.other, self.scripted = Other(), ScriptedAgent()
        registry = AgentRegistry()
        registry.register(self.other)
        registry.register(self.scripted)
        flow = type("Flow", (Workflow,), {"NAME": name, "AGENTS": agents,
                                          "steps": lambda self, task_input: steps()})()
        return Orchestrator(registry, self.authority, None, [flow])

    def go(self, steps, agents=("other",)):
        return self.build(steps, agents).execute(Task("t", "flow", {}, {}),
                                                 self.authority.issue("guest"))

    def test_a_step_outside_the_list_never_runs(self):
        def undeclared():
            yield "scripted", {}

        def one_too_many():
            yield "other", {}
            yield "other", {}

        def crash():
            yield "other", {}
            raise RuntimeError(SECRET)

        def bad_output():
            yield "other", {}
            return object()

        for steps, calls in ((undeclared, 0), (one_too_many, 1), (crash, 1), (bad_output, 1)):
            with self.subTest(steps.__name__):
                result = self.go(steps)
                self.assertEqual((result.error_code, self.other.calls, self.scripted.calls),
                                 ("WORKFLOW_FAILED", calls, 0))
                self.assertNotIn(SECRET, result.error_message)

    def test_wrong_order_never_runs(self):
        def swapped():
            yield "scripted", {}

        orchestrator = self.build(swapped, ("other", "scripted"))
        result = orchestrator.execute(Task("t", "flow", {}, {}), self.authority.issue("owner"))
        self.assertEqual((result.error_code, self.scripted.calls), ("WORKFLOW_FAILED", 0))

    def test_bad_workflows_are_rejected_at_the_start(self):
        for agents, name in ((("ghost",), "flow"), ((), "flow"), (("other",), "scripted")):
            with self.subTest(agents=agents, name=name), self.assertRaises(ValueError):
                self.build(None, agents, name)

    def test_runtime_offers_the_workflow(self):
        runtime = NovaRuntime(ProviderRouter({"ollama": Scripted()}))
        self.assertEqual(runtime.workflow_names, ("reviewed-code",))


if __name__ == "__main__":
    unittest.main()
