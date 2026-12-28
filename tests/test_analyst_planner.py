"""Plans hold only approved steps, and code does the Analyst's arithmetic."""
import unittest

from nova_intelligence import NovaRuntime
from nova_intelligence.orchestration import ContextAuthority, Task, TaskLog
from nova_intelligence.orchestration.llm_agent import UnusableAnswer
from nova_intelligence.orchestration.specialists import (MAX_PLAN_STEPS, PLAN_STEPS,
                                                         PlannerAgent, read_plan)
from nova_intelligence.orchestration.tables import facts, read_table, unknown_numbers
from nova_intelligence.providers import ProviderRouter
from tests.test_workflows import DRAFT, Scripted

SALES = "month,region,sales\nJan,North,\"£1,200.50\"\nFeb,South,800\nMar,North,950\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.model = Scripted()
        self.log = TaskLog(":memory:")
        self.addCleanup(self.log.close)
        self.authority = ContextAuthority(
            {"u": ["agent:" + n for n in ("planner", "analyst", "debugger")]})
        self.runtime = NovaRuntime(ProviderRouter({"ollama": self.model}),
                                   authority=self.authority, task_log=self.log)

    def ask(self, agent, answer, request="do it", **task_input):
        self.model.answers = [answer]
        return self.runtime.execute(Task("t", agent, {"request": request, **task_input}, {}),
                                    self.authority.issue("u"))


class TestPlanner(Base):
    def test_a_plan_is_returned_as_steps_and_nothing_else_runs(self):
        result = self.ask("planner", "Plan:\n1. coder: write it\n2) **writer**: explain: it\n"
                                     "NOT POSSIBLE: posting it")
        self.assertEqual([dict(s) for s in result.output["steps"]],
                         [{"agent": "coder", "job": "write it"},
                          {"agent": "writer", "job": "explain: it"}])
        self.assertEqual((len(self.model.sent), result.critic["status"]), (1, "unchecked"))

    def test_the_examples_are_real_plans_given_as_earlier_turns(self):
        self.ask("planner", "1. writer: x", request="Write a poem")
        system, *turns, last = self.model.sent[0]
        self.assertEqual([m["role"] for m in turns],
                         ["user", "assistant"] * len(PlannerAgent.EXAMPLES))
        shown = {step for turn in turns[1::2] for step, _ in read_plan(turn["content"])}
        self.assertEqual(shown, set(PLAN_STEPS))
        self.assertEqual(last, {"role": "user", "content": "Plan this job: Write a poem"})

    def test_only_approved_steps_are_allowed(self):
        for step in ("shell", "planner", "llm", "alia", "reviewed-code", "read", "Coder", "coders"):
            with self.subTest(step):
                result = self.ask("planner", "1. coder: write it\n2. {}: run it".format(step))
                self.assertEqual((result.error_code, result.output), ("PLAN_NOT_ALLOWED", None))
                self.assertNotIn(step + ":", result.error_message)

    def test_unreadable_plans_are_refused(self):
        for plan in ("I would start with the code.", "1. write the code", "1. coder:",
                     "2. coder: x", "1. coder: x\n1. writer: y", "1. coder: x\n3. writer: y",
                     "1. coder: x\n2. then run rm -rf",
                     "\n".join("{}. coder: x".format(i + 1) for i in range(MAX_PLAN_STEPS + 1))):
            with self.subTest(plan), self.assertRaises(UnusableAnswer) as caught:
                read_plan(plan)
            self.assertEqual(caught.exception.error_code, "PLAN_UNREADABLE")

    def test_every_approved_step_exists_and_is_explained_to_the_model(self):
        # "notes" runs the workflow recall, which needs the tool that reads them.
        self.assertLessEqual(set(PLAN_STEPS) - {"notes"}, set(self.runtime.agent_names))
        for step in PLAN_STEPS:
            self.assertIn("- {}: ".format(step), PlannerAgent.INSTRUCTIONS)


class TestTables(unittest.TestCase):
    def test_facts(self):
        self.assertEqual(facts(SALES), [
            "rows: 3",
            "sales: total 2950.5, average 983.5, lowest 800 (Feb), highest 1200.5 (Jan)",
            "region with the highest total sales: North",
            "region with the lowest total sales: South",
            "total sales by region, highest first: North 2150.5, South 800"])

    def test_ties_gaps_tabs_and_exact_decimals(self):
        self.assertIn("n: total 0.3, average 0.15, lowest 0.1 (a), highest 0.2 (b)",
                      facts("k\tn\na\t0.1\nb\t0.2\nc\t\n"))
        found = facts("k,g,n\na,x,2\nb,y,2\nc,x,0\n")
        self.assertIn("g with the highest total n: y and x", found)
        self.assertIn("n: total 4, average 1.33, lowest 0 (c), highest 2 (a and b)", found)

    def test_text_is_not_a_table(self):
        for text in ("", "Hello, world", "One, two.\nThree.\nFour, five.", "a,b\n1,2",
                     "1,2\n3,4\n5,6", "a\n1\n2", 'a,b\n"x,1\ny,2', SALES + "extra"):
            with self.subTest(text):
                self.assertIsNone(read_table(text))
                self.assertEqual(facts(text), [])

    def test_unknown_numbers(self):
        for answer, wanted in (("North made £2,150.50 in 2 months", ["2"]), ("950.0", []),
                               ("About 984 or 983.5", []), ("1. Jan\n2. Feb", []),
                               ("Q3 rose", []), ("It fell by 17%", ["17"]), ("-800", [])):
            with self.subTest(answer):
                self.assertEqual(unknown_numbers(answer, SALES, "\n".join(facts(SALES))), wanted)


class TestAnalyst(Base):
    def test_the_model_is_given_the_facts(self):
        self.ask("analyst", "x", material=SALES)
        sent = self.model.sent[0][1]["content"]
        self.assertIn("\nFACTS\nrows: 3\nsales: total 2950.5", sent)
        self.ask("analyst", "x", material="Only words here.")
        self.assertNotIn("FACTS", self.model.sent[1][1]["content"])

    def test_numbers_without_a_source_are_flagged(self):
        for answer, status, detail in (("Sales came to 2950.5.", "unproven", None),
                                       ("Sales came to 2951.5.", "failed", "2951.5"),
                                       ("[missing: costs]", "unproven", None)):
            with self.subTest(answer):
                critic = self.ask("analyst", answer, material=SALES).critic
                self.assertEqual((critic["status"], critic["checks"][0]["detail"]),
                                 (status, detail))

    def test_long_data_is_refused(self):
        self.assertEqual(self.ask("analyst", "x", material="a,1\n" * 400).error_code,
                         "INPUT_TOO_LONG")


class TestDebugger(Base):
    def test_the_repair_is_checked_like_any_code(self):
        same = "def f():\n    return 1\n"
        self.assertEqual(self.ask("debugger", "CAUSE: x\n" + DRAFT).critic["status"], "unproven")
        for answer, material in ((DRAFT, same), ("CAUSE: x", "y = 1")):
            self.assertEqual(self.ask("debugger", answer, material=material).critic["status"],
                             "failed")


if __name__ == "__main__":
    unittest.main()
