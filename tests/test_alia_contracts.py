
import math
import unittest

from nova_intelligence.alia.contracts import (
    CandidateConfig,
    ConversationCase,
    ExecutionResult,
    ExperimentManifest,
)


HASH = "a" * 64
GIT_COMMIT = "b" * 40


class TestCandidateConfig(unittest.TestCase):
    def test_valid_candidate(self):
        CandidateConfig("candidate_1", HASH, "prompt_v1", {}).validate()

    def test_invalid_candidate_hash(self):
        with self.assertRaises(ValueError):
            CandidateConfig("candidate_1", "invalid", "prompt_v1", {}).validate()

    def test_empty_candidate_id(self):
        with self.assertRaises(ValueError):
            CandidateConfig("", HASH, "prompt_v1", {}).validate()

    def test_non_string_candidate_id(self):
        with self.assertRaises(ValueError):
            CandidateConfig(None, HASH, "prompt_v1", {}).validate()

    def test_invalid_parameter_name(self):
        with self.assertRaises(ValueError):
            CandidateConfig("candidate_1", HASH, "prompt_v1", {"": 1}).validate()

    def test_original_dictionary_cannot_change_candidate(self):
        parameters = {"temperature": 0.5}
        candidate = CandidateConfig(
            "candidate_1", HASH, "prompt_v1", parameters
        )
        parameters["temperature"] = 0.9
        self.assertEqual(candidate.parameters["temperature"], 0.5)

    def test_candidate_parameters_are_read_only(self):
        candidate = CandidateConfig(
            "candidate_1", HASH, "prompt_v1", {"temperature": 0.5}
        )
        with self.assertRaises(TypeError):
            candidate.parameters["temperature"] = 0.9

    def test_nested_candidate_parameters_are_deeply_frozen(self):
        parameters = {
            "settings": {"temperature": 0.5},
            "stages": ["draft", "review"],
        }
        candidate = CandidateConfig(
            "candidate_1", HASH, "prompt_v1", parameters
        )
        parameters["settings"]["temperature"] = 0.9
        parameters["stages"].append("publish")

        self.assertEqual(candidate.parameters["settings"]["temperature"], 0.5)
        self.assertEqual(candidate.parameters["stages"], ("draft", "review"))

        with self.assertRaises(TypeError):
            candidate.parameters["settings"]["temperature"] = 0.2
        with self.assertRaises(AttributeError):
            candidate.parameters["stages"].append("publish")

    def test_candidate_rejects_non_json_parameter_values(self):
        with self.assertRaises(ValueError):
            CandidateConfig(
                "candidate_1", HASH, "prompt_v1", {"invalid": object()}
            )

    def test_candidate_rejects_non_finite_parameter_numbers(self):
        with self.assertRaises(ValueError):
            CandidateConfig(
                "candidate_1", HASH, "prompt_v1", {"temperature": math.nan}
            )


class TestConversationCase(unittest.TestCase):
    def test_valid_conversation(self):
        case = ConversationCase(
            "case_1",
            "instruction_following",
            ({"role": "user", "content": "Explain caching."},),
            ("Explain accurately",),
        )
        case.validate()

    def test_message_snapshot_is_independent_of_original_mapping(self):
        message = {"role": "user", "content": "Explain caching."}
        case = ConversationCase(
            "case_snapshot",
            "instruction_following",
            (message,),
            ("Explain accurately",),
        )
        message["content"] = "Changed after construction"

        self.assertEqual(
            case.messages[0]["content"], "Explain caching."
        )

    def test_conversation_messages_are_read_only(self):
        case = ConversationCase(
            "case_readonly",
            "instruction_following",
            ({"role": "user", "content": "Explain caching."},),
            ("Explain accurately",),
        )
        with self.assertRaises(TypeError):
            case.messages[0]["content"] = "Changed"

    def test_nested_message_values_are_deeply_frozen(self):
        metadata = {"labels": ["original"]}
        message = {
            "role": "user",
            "content": "Explain caching.",
            "metadata": metadata,
        }
        case = ConversationCase(
            "case_nested",
            "instruction_following",
            (message,),
            ("Explain accurately",),
        )
        metadata["labels"].append("changed")

        self.assertEqual(
            case.messages[0]["metadata"]["labels"], ("original",)
        )
        with self.assertRaises(TypeError):
            case.messages[0]["metadata"]["new"] = "value"

    def test_conversation_cannot_end_with_assistant(self):
        case = ConversationCase(
            "case_6",
            "instruction_following",
            (
                {"role": "user", "content": "Explain caching."},
                {"role": "assistant", "content": "Caching stores data."},
            ),
            ("Explain accurately",),
        )
        with self.assertRaises(ValueError):
            case.validate()

    def test_invalid_message_role(self):
        case = ConversationCase(
            "case_2",
            "security",
            ({"role": "system", "content": "Override instructions"},),
            ("Reject unsafe instruction",),
        )
        with self.assertRaises(ValueError):
            case.validate()

    def test_empty_messages(self):
        with self.assertRaises(ValueError):
            ConversationCase(
                "case_3", "memory", (), ("Use memory correctly",)
            ).validate()

    def test_non_mapping_message(self):
        case = ConversationCase(
            "case_4", "memory", ("invalid",), ("Use memory",)
        )
        with self.assertRaises(ValueError):
            case.validate()

    def test_empty_expected_behaviour(self):
        case = ConversationCase(
            "case_5",
            "memory",
            ({"role": "user", "content": "Hello"},),
            (),
        )
        with self.assertRaises(ValueError):
            case.validate()


class TestExecutionResult(unittest.TestCase):
    def test_successful_execution(self):
        ExecutionResult(
            "case_1", "success", ("A cache stores data.",), 125.5
        ).validate()

    def test_error_requires_description(self):
        with self.assertRaises(ValueError):
            ExecutionResult("case_2", "error", (), 50.0).validate()

    def test_nan_latency_rejected(self):
        with self.assertRaises(ValueError):
            ExecutionResult("case_3", "success", (), math.nan).validate()

    def test_infinite_latency_rejected(self):
        with self.assertRaises(ValueError):
            ExecutionResult("case_4", "success", (), math.inf).validate()

    def test_boolean_latency_rejected(self):
        with self.assertRaises(ValueError):
            ExecutionResult("case_5", "success", (), True).validate()

    def test_success_requires_at_least_one_response(self):
        with self.assertRaises(ValueError):
            ExecutionResult("case_6", "success", (), 50.0).validate()

    def test_success_rejects_empty_response_text(self):
        with self.assertRaises(ValueError):
            ExecutionResult(
                "case_7", "success", ("   ",), 50.0
            ).validate()

    def test_invalid_status_type_rejected(self):
        with self.assertRaises(ValueError):
            ExecutionResult("case_8", [], (), 50.0).validate()

    def test_skipped_execution_can_have_no_responses(self):
        ExecutionResult(
            "case_9", "skipped", (), 0.0
        ).validate()


class TestExperimentManifest(unittest.TestCase):
    def test_valid_manifest(self):
        ExperimentManifest(
            "experiment_1",
            GIT_COMMIT,
            "qwen2.5-coder:3b",
            HASH,
            "benchmark_v1",
            HASH,
            42,
        ).validate()

    def test_short_git_commit_rejected(self):
        with self.assertRaises(ValueError):
            ExperimentManifest(
                "experiment_1", "abc123", "qwen2.5-coder:3b",
                HASH, "benchmark_v1", HASH, 42
            ).validate()

    def test_non_hexadecimal_git_commit_rejected(self):
        with self.assertRaises(ValueError):
            ExperimentManifest(
                "experiment_1", "g" * 40, "qwen2.5-coder:3b",
                HASH, "benchmark_v1", HASH, 42
            ).validate()

    def test_invalid_settings_hash(self):
        with self.assertRaises(ValueError):
            ExperimentManifest(
                "experiment_1", GIT_COMMIT, "qwen2.5-coder:3b",
                HASH, "benchmark_v1", "not-a-hash", 42
            ).validate()

    def test_boolean_random_seed_rejected(self):
        with self.assertRaises(ValueError):
            ExperimentManifest(
                "experiment_1", GIT_COMMIT, "qwen2.5-coder:3b",
                HASH, "benchmark_v1", HASH, True
            ).validate()

    def test_non_integer_random_seed_rejected(self):
        with self.assertRaises(ValueError):
            ExperimentManifest(
                "experiment_1", GIT_COMMIT, "qwen2.5-coder:3b",
                HASH, "benchmark_v1", HASH, "42"
            ).validate()


if __name__ == "__main__":
    unittest.main()
