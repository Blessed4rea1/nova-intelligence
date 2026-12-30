"""The router asks when unsure, runs nothing, and CIE can't teach it to guess."""
import contextlib
import io
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nova_intelligence import NovaRuntime
from nova_intelligence.alia import ALIAHTTPClient
from nova_intelligence.cie import __main__ as cli
from nova_intelligence.cie.agent import KeywordNBAgent
from nova_intelligence.cie.engine import CIE, MIN_REAL_OUTCOMES, CIEInspector
from nova_intelligence.cie.improve import Critic, Proposer
from nova_intelligence.providers import OllamaProvider, ProviderRouter
from nova_intelligence.routing import AgentRouter, TaskRouter
from nova_intelligence.routing import __main__ as routing_cli
from nova_intelligence.routing.examples import (AGENTS, HANDWRITTEN, PHRASES, UNCLEAR,
                                                RoutingData, _share)
from nova_intelligence.routing.router import measure

SECRET = "please fix the bug in my private Zanzibar script"


class TestExamples(unittest.TestCase):
    def texts(self, cases):
        return {c["text"].lower().strip(" .?!") for c in cases}

    def test_nothing_trains_or_tunes_on_the_handwritten_requests(self):
        test = self.texts(RoutingData.benchmark(None)) | {
            line.strip().lower() for line in UNCLEAR.strip().splitlines()}
        for source in (RoutingData.everything(), RoutingData.train(), RoutingData.dev(),
                       RoutingData.golden(), RoutingData.live(400, 1), RoutingData.fresh(400, 5)):
            self.assertEqual(test & self.texts(source), set())

    def test_training_tuning_and_checking_share_no_pattern(self):
        for patterns in PHRASES.values():
            parts = [{p for p, _ in _share(patterns, s)} for s in ("train", "dev", "check")]
            self.assertEqual(sum(map(len, parts)), len({p for p, _ in patterns}))

    def test_every_agent_has_the_same_number_of_handwritten_requests(self):
        self.assertEqual({len(t.strip().splitlines()) for t in HANDWRITTEN.values()}, {25})


class TestRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.router = TaskRouter()

    def test_quality_on_unseen_requests_has_not_dropped(self):
        rows = [(wanted, got) for wanted, got, _, _ in measure(self.router) if wanted]
        self.assertGreaterEqual(sum(w == g for w, g in rows), 92)
        self.assertLessEqual(sum(g not in (w, None) for w, g in rows), 15)

    def test_unknown_words_mean_ask(self):
        for text in ("zxqv blorp", "????", "Zanzibar"):
            found = self.router.route(text)
            self.assertIsNone(found.agent)
            self.assertAlmostEqual(found.confidence, 1 / len(AGENTS), places=2)
            self.assertEqual(sorted(found.options), sorted(AGENTS))

    def test_planner_is_never_suggested(self):
        self.assertEqual(set(AGENTS), {"coder", "debugger", "analyst", "reviewer", "writer",
                                       "assistant"})
        self.assertNotIn("planner", self.router.route("Split this job into steps").options)

    def test_code_that_fails_goes_to_the_debugger_and_data_to_the_analyst(self):
        for text, agent in (("I get a TypeError in this function", "debugger"),
                            ("Write a function that adds two numbers", "coder"),
                            ("Is this code correct?", "reviewer"),
                            ("What is the total of this column?", "analyst")):
            with self.subTest(text):
                self.assertEqual(self.router.route(text).agent, agent)

    def test_unknown_words_add_no_confidence(self):
        plain = self.router.route("review this code")
        self.assertEqual(plain.confidence,
                         self.router.route("zxqv review this code").confidence)

    def test_options_start_with_the_likeliest(self):
        found = self.router.route("Proofread this essay")
        self.assertEqual((found.agent, found.options[0]), ("writer", "writer"))
        self.assertGreaterEqual(found.confidence, 0.9)

    def test_bad_requests(self):
        for bad in (None, "", "  ", 5, ["x"]):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.router.route(bad)
        self.assertLess(self.router.route("review this code " * 50000).latency_ms, 1000)


class DatabaseBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "router.db")

    def create(self, agent=AgentRouter):
        cie = CIE(self.path, agent)
        cie.store.close()

    def sql(self, statement, args=()):
        con = sqlite3.connect(self.path)
        try:
            with con:
                return con.execute(statement, args).fetchall()
        finally:
            con.close()


class TestDatabase(DatabaseBase):
    def test_a_missing_or_foreign_database_is_refused(self):
        with self.assertRaises((OSError, RuntimeError, sqlite3.DatabaseError)):
            TaskRouter(self.path)
        self.assertFalse(os.path.exists(self.path))
        self.create(KeywordNBAgent)
        before = Path(self.path).read_bytes()
        with self.assertRaises(RuntimeError):
            TaskRouter(self.path)
        for accept in (False, True):  # accepting a policy change must not mix them either
            with self.assertRaisesRegex(RuntimeError, "another agent"):
                CIE(self.path, AgentRouter, accept_policy_change=accept)
        self.assertEqual(Path(self.path).read_bytes(), before)

    def test_a_tampered_database_is_refused(self):
        self.create()
        TaskRouter(self.path)
        self.sql("UPDATE audit SET payload='{}' WHERE id=1")
        with self.assertRaisesRegex(RuntimeError, "integrity"):
            TaskRouter(self.path)

    def test_settings_that_would_stop_it_asking_are_refused(self):
        self.create()
        self.sql("UPDATE configs SET body=replace(body, '0.9', '0.0')")
        with self.assertRaisesRegex(RuntimeError, "policy"):
            TaskRouter(self.path)

    def test_production_settings_are_used(self):
        self.create()
        self.sql("UPDATE configs SET body=replace(body, '\"alpha\":1.0', '\"alpha\":9.0')")
        text = "review this code"
        self.assertLess(TaskRouter(self.path).route(text).confidence,
                        TaskRouter().route(text).confidence)


class TestOutcomes(DatabaseBase):
    def setUp(self):
        super().setUp()
        self.create()
        self.runtime = self.build(self.path)

    def build(self, path=None, alia=None):
        return NovaRuntime(ProviderRouter({"ollama": OllamaProvider()}), alia,
                           task_router=TaskRouter(path))

    def test_the_outcome_is_kept_but_never_the_text(self):
        self.runtime.record_route(self.runtime.route(SECRET), "debugger", "t1")
        self.runtime.record_route(self.runtime.route("zxqv"), "llm", "t2")
        self.runtime.record_route(self.runtime.route("Proofread this essay"), "coder", "t3")
        self.assertEqual(
            self.sql("SELECT env,config_id,task_id,category,success,error FROM telemetry"),
            [("real", "task_router@v1", "t1", "debugger", 1, None),
             ("real", "task_router@v1", "t2", "assistant", 0, "abstain"),
             ("real", "task_router@v1", "t3", "coder", 0, None)])
        self.assertNotIn(b"Zanzibar", Path(self.path).read_bytes())

    def test_general_questions_go_to_alia_only_if_connected(self):
        client = ALIAHTTPClient("http://127.0.0.1:1", "test-password")
        for runtime, name in ((self.runtime, "llm"), (self.build(alia=client), "alia")):
            found = runtime.route("Tell me a joke")
            self.assertEqual((found.agent, found.options[0]), (name, name))
            self.assertTrue(set(found.options) <= set(runtime.agent_names))

    def test_bad_outcomes_are_refused(self):
        found = self.runtime.route(SECRET)
        for name in ("ghost", "planner"):
            with self.assertRaises(ValueError):
                self.runtime.record_route(found, name, "t")
        with self.assertRaises(ValueError):  # suggested by the built-in settings
            self.runtime.record_route(self.build().route(SECRET), "coder", "t")
        with self.assertRaises(RuntimeError):
            self.build().record_route(found, "coder", "t")

    def test_cie_acts_on_real_outcomes_once_there_are_enough(self):
        for wanted in (MIN_REAL_OUTCOMES - 1, MIN_REAL_OUTCOMES):
            while self.sql("SELECT COUNT(*) FROM telemetry WHERE env='real'")[0][0] < wanted:
                self.runtime.record_route(self.runtime.route("Proofread this essay"),
                                          "reviewer", "t")
            cie = CIE(self.path, AgentRouter)
            seen = []
            with mock.patch.object(Proposer, "propose",
                                   lambda self, base, weak, k, tried: seen.extend(weak) or []):
                out = cie.run_cycle()
            cie.store.close()
            self.assertEqual(out["real_outcomes"], {"n": wanted, "accuracy": 0.0})
            self.assertEqual({"kind": "accuracy_gap", "value": 0.0} in seen,
                             wanted == MIN_REAL_OUTCOMES)
        view = CIEInspector(self.path, AgentRouter)
        self.addCleanup(view.store.close)
        self.assertEqual(view.status()["real_outcomes"]["n"], MIN_REAL_OUTCOMES)
        self.assertTrue(view.guard.assess().ok)


class TestAskingIsProtected(DatabaseBase):
    def test_cie_cannot_change_the_threshold(self):
        self.assertNotIn("threshold", AgentRouter.SCHEMA)
        cie = CIE(self.path, AgentRouter)
        self.addCleanup(cie.store.close)
        lower = dict(AgentRouter.DEFAULT, threshold=0.0)
        self.assertFalse(cie.guard.check_config(AgentRouter.DEFAULT, lower).ok)

    def test_more_right_answers_do_not_excuse_more_wrong_ones(self):
        data = RoutingData
        guesses = dict(AgentRouter.DEFAULT, alpha=0.05)
        review = Critic(AgentRouter, data.train(), data.golden()).review(
            AgentRouter.DEFAULT, guesses)
        self.assertGreater(review["delta"], 0)
        self.assertFalse(review["checks"]["wrong"])
        self.assertFalse(review["passed"])

    def test_the_inquiry_router_is_reviewed_as_before(self):
        from nova_intelligence.cie.benchmark import InquiryData
        review = Critic(KeywordNBAgent, InquiryData.train(), InquiryData.golden()).review(
            KeywordNBAgent.DEFAULT, KeywordNBAgent.DEFAULT)
        self.assertNotIn("wrong", review["checks"])


class TestCommands(DatabaseBase):
    def run_main(self, main, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(list(args))
        return code, out.getvalue()

    def test_routing(self):
        self.assertEqual(self.run_main(routing_cli.main, "Proofread this essay")[1][:6], "writer")
        self.assertIn("unsure, so ask", self.run_main(routing_cli.main, "zxqv")[1])
        self.assertIn("(too vague)", self.run_main(routing_cli.main, "--measure")[1])
        self.assertEqual(self.run_main(routing_cli.main, "x", "--db", self.path)[0], 2)

    def test_each_agent_has_its_own_default_database(self):
        for agent, db in (("inquiry_router", "nova_cie.db"), ("task_router", "nova_router.db")):
            with mock.patch.object(cli, "inspect", return_value=0) as inspect:
                cli.main(["--agent", agent, "status"])
            self.assertEqual((inspect.call_args[0][1], inspect.call_args[0][2].NAME), (db, agent))

    def test_rollback(self):
        def serving():
            return self.sql("SELECT config_id FROM production ORDER BY seq DESC LIMIT 1")[0][0]
        out = self.run_main(cli.main, "--db", self.path, "cycle")[1]
        self.assertIn("promoted " + serving(), out)
        out = self.run_main(cli.main, "--db", self.path, "rollback", "--reason", "a test")[1]
        self.assertEqual(out, "now serving inquiry_router@v1\n")
        self.assertEqual(serving(), "inquiry_router@v1")

    def test_cycle_and_report(self):
        self.run_main(cli.main, "--db", self.path, "--agent", "task_router", "cycle")
        out = self.run_main(cli.main, "--db", self.path, "--agent", "task_router", "report")[1]
        self.assertIn('"benchmark_n": 150', out)


if __name__ == "__main__":
    unittest.main()
