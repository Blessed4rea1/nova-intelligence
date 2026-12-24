import tempfile
import unittest
from pathlib import Path

from nova_intelligence.alia.adapter_spec import (
    Candidate, Check, ConversationCase, EvaluationMetrics, ExecutionResult, Status,
    build_test_env, check_isolation, experiment_manifest, is_success)

C = Candidate("c1", "h", "prompt_v1", {"ALIA_RECALL_MAX_MEMORIES": 10})


class TestCandidate(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(C.violations(), [])

    def test_rejects(self):
        for params in ({"ALIA_SECRET_KEY": "x"}, {"ALIA_ENV": "production"},
                       {"ALIA_RECALL_MAX_MEMORIES": 999}, {"ALIA_MEMORY_RECALL": "everything"},
                       {"ALIA_PROMPT_MEMORY_LIMIT": "20"}):
            self.assertTrue(Candidate("c", "h", "prompt_v1", params).violations(), params)
        self.assertTrue(Candidate("c", "h", "prompt_v9", {}).violations())


class TestBenchmark(unittest.TestCase):
    def test_case_validation(self):
        ok = ConversationCase("k", "x", ({"role": "user", "content": "hi"},),
                              (Check("c", r"\bcache\b"),))
        self.assertEqual(ok.violations(), [])
        self.assertTrue(ConversationCase("k", "x", ({"role": "user", "content": "hi"},), ()).violations())
        self.assertTrue(ConversationCase("k", "x", ({"role": "user", "content": "hi"},),
                                         (Check("c", "("),)).violations())


class TestIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.alia = self.tmp / "personal-assistant"
        self.alia.mkdir()
        self.box = self.tmp / "sandbox"
        self.box.mkdir()
        self.parent = {"PATH": "/bin", "GROQ_API_KEY": "sk-x", "ALIA_SECRET_KEY": "s",
                       "ALIA_DB_PATH": str(self.alia / "alia_memory.db")}

    def test_clean_env_passes(self):
        env = build_test_env(C, self.box, "qwen2.5-coder:3b", self.parent)
        self.assertEqual(check_isolation(env, self.alia, self.box), [])
        self.assertNotIn("GROQ_API_KEY", env)
        self.assertNotIn(str(self.alia), env["ALIA_DB_PATH"])

    def test_inherited_env_fails_closed(self):
        v = check_isolation(dict(self.parent), self.alia, self.box)
        self.assertTrue(any("production database" in x for x in v))
        self.assertTrue(any("GROQ_API_KEY" in x for x in v))

    def test_missing_db_path_fails(self):
        env = build_test_env(C, self.box, "m", {})
        del env["ALIA_DB_PATH"]
        self.assertTrue(check_isolation(env, self.alia, self.box))

    def test_sandbox_inside_alia_fails(self):
        box = self.alia / "tmp"
        box.mkdir()
        env = build_test_env(C, box, "m", {})
        self.assertTrue(any("inside the ALIA" in x for x in check_isolation(env, self.alia, box)))

    def test_tampered_immutable_fails(self):
        env = build_test_env(C, self.box, "m", {})
        env["ALIA_EXTRACTION_MODE"] = "thread"
        self.assertTrue(check_isolation(env, self.alia, self.box))


    def test_network_settings_are_fixed(self):
        good = build_test_env(C, self.box, "m", {})
        for name, value in (("ALIA_AI_BASE_URL", "https://api.example.com"),
                            ("HTTPS_PROXY", "http://proxy.example:8080"), ("NO_PROXY", "*"),
                            ("ALIA_OLLAMA_URL", "http://192.0.2.1:11434")):
            v = check_isolation({**good, name: value}, self.alia, self.box)
            self.assertTrue(any(name in x for x in v), name)

    def test_invalid_candidate_cannot_build_an_environment(self):
        for params in ({"PATH": "/evil"}, {"ALIA_AI_PROVIDER": "groq"},
                       {"ALIA_DB_PATH": "x"}, {"ALIA_RECALL_MAX_CHARS": 10**6}):
            with self.assertRaises(ValueError):
                build_test_env(Candidate("c", "h", "prompt_v1", params), self.box, "m", {})

    def test_secrets_are_refused_unless_blank_or_declared_by_the_harness(self):
        env = build_test_env(C, self.box, "m", {})
        self.assertEqual(check_isolation({**env, "GROQ_API_KEY": ""}, self.alia, self.box), [])
        self.assertTrue(check_isolation({**env, "GROQ_API_KEY": "x"}, self.alia, self.box))
        generated = {**env, "ALIA_SECRET_KEY": "random"}
        self.assertTrue(check_isolation(generated, self.alia, self.box))
        self.assertEqual(check_isolation(generated, self.alia, self.box,
                                         harness_settings=("ALIA_SECRET_KEY",)), [])


class TestOutcomes(unittest.TestCase):
    def test_incomplete_is_never_success(self):
        r = [ExecutionResult("k", Status.SUCCESS, ["ok"], 10.0)]
        self.assertFalse(is_success(r, EvaluationMetrics()))  # default INCOMPLETE
        self.assertTrue(is_success(r, EvaluationMetrics(status=Status.SUCCESS)))
        self.assertFalse(is_success([ExecutionResult("k", Status.INCOMPLETE)],
                                    EvaluationMetrics(status=Status.SUCCESS)))

    def test_manifest_reproducible(self):
        env = build_test_env(C, Path("/a"), "m", {})
        env2 = build_test_env(C, Path("/b"), "m", {})
        self.assertEqual(experiment_manifest(C, [], "193fc7b", "m", env),
                         experiment_manifest(C, [], "193fc7b", "m", env2))


if __name__ == "__main__":
    unittest.main()
