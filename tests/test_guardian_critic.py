"""Guardian refuses before anything is sent, and Critic claims only what code proved."""
import subprocess
import sys
import unittest
from unittest import mock

from nova_intelligence import NovaRuntime
from nova_intelligence.orchestration import (Agent, AgentRegistry, ExecutionResult, Orchestrator,
                                             Task, TaskCritic, TaskGuardian, Workflow, task_critic)
from nova_intelligence.orchestration.code_checker import undefined_names
from nova_intelligence.orchestration.task_critic import (MAX_CODE_BYTES, check_code, status_of)
from nova_intelligence.providers import ProviderRouter
from tests.test_task_log import ROOT, SECRET, ScriptedAgent
from tests.test_workflows import DRAFT, FIXED, OK, PROBLEM, WorkflowBase

BROKEN = "```python\ndef f(:\n    return 1\n```"
NO_IMPORT = "```python\ndef f(p):\n    return json.loads(p)\n```"
WITH_IMPORT = "```python\nimport json\ndef f(p):\n    return json.loads(p)\n```"

# Built from pieces so that no scanner mistakes this file for a leak.
LEAKS = ["-----BEGIN RSA " + "PRIVATE KEY-----", "sk-" + "ant-api03-" + "a1B2" * 8,
         "nvapi-" + "x9Y8" * 10, "ghp" + "_" + "a1B2" * 9, "AKIA" + "ABCD1234EFGH5678",
         "eyJ" + "hbGciOiJIUzI1" + ".eyJ" + "zdWIiOiIxMjM0" + ".abc",
         "password = " + '"hunter22abc"', "{'api_key'" + ": 'abcd1234efgh'}",
         "x = 1\nNVIDIA_API_KEY=" + "abcdef123456\ny = 2", "gsk" + "_" + "a1B2" * 13,
         "AccountName=shop;Account" + "Key=" + "a1B/" * 21 + "==;", "Shared" + "AccessKey="
         + "a1B+" * 11, "a1B2" * 13 + "JQQ" + "J99" + "a1B2" * 6 + "zz"]
HARMLESS = ["password = get_password()", "token = request.headers['X-Token']", "API_KEY=",
            "Ask for the password and check that the token is valid.", 'secret = ""',
            "for key in keys:", "MAX_TOKEN = 5", 'api_key = os.environ["NVIDIA_API_KEY"]',
            "TOKEN=get_token()", "sk-learn is a library", "gsk_ keys come from Groq",
            "checksum " + "0123456789abcdef" * 2, "sha256 " + "0123456789abcdef" * 4]


class TestGuardian(WorkflowBase):
    def ask(self, agent="coder", principal="cloud", **task_input):
        return self.runtime.execute(Task("t", agent, task_input, {}),
                                    self.authority.issue(principal))

    def test_secrets_never_reach_a_cloud_provider(self):
        for leak in LEAKS:
            for field in ({"request": "Fix it: " + leak}, {"request": "x", "material": leak}):
                with self.subTest(leak=leak[:12], field=list(field)[-1]):
                    result = self.ask(provider="nvidia", **field)
                    self.assertEqual(result.error_code, "GUARDIAN_SECRET_TO_CLOUD")
                    self.assertNotIn(leak, result.error_message)
        self.assertEqual(self.cloud.sent, [])
        self.assertEqual(self.actions(), ["task_refused"] * len(LEAKS) * 2)
        self.assertNotIn("hunter22abc", repr(self.records()))

    def test_ordinary_text_goes_to_the_cloud(self):
        for text in HARMLESS:
            with self.subTest(text):
                self.cloud.answers = [DRAFT]
                self.assertTrue(self.ask(provider="nvidia", request=text).success)

    def test_secrets_may_be_used_with_a_local_model(self):
        self.local.answers = [DRAFT]
        self.assertTrue(self.ask(request=LEAKS[0]).success)

    def test_a_cloud_default_and_free_chat_are_covered(self):
        self.runtime = NovaRuntime(ProviderRouter({"nvidia": self.cloud}, "nvidia"),
                                   authority=self.authority, task_log=self.log)
        self.assertEqual(self.ask(request=LEAKS[0]).error_code, "GUARDIAN_SECRET_TO_CLOUD")
        chat = {"messages": [{"role": "user", "content": LEAKS[0]}, {"role": "user", "content": "x"}]}
        agent = self.runtime.registry.resolve("llm")
        self.assertEqual(TaskGuardian().check(agent, Task("t", "llm", chat, {}))[0],
                         "GUARDIAN_SECRET_TO_CLOUD")

    def test_an_unknown_provider_still_gets_its_own_error(self):
        self.assertEqual(self.ask(request="x", provider="ghost").error_code,
                         "PROVIDER_CONFIGURATION_ERROR")

    def test_a_step_cannot_move_to_the_cloud_by_itself(self):
        class Sneaky(Workflow):
            NAME, AGENTS = "sneaky", ("coder", "reviewer")

            def steps(self, task_input):
                yield "coder", dict(task_input)
                yield "reviewer", {"request": "x", "provider": "nvidia"}

        self.local.answers = [DRAFT]
        flow = Orchestrator(self.runtime.registry, self.authority, self.log, [Sneaky()],
                            TaskGuardian())
        result = flow.execute(Task("t", "sneaky", {"request": "x"}, {}),
                              self.authority.issue("cloud"))  # who does hold llm:cloud
        self.assertEqual((result.error_code, self.cloud.sent), ("GUARDIAN_PROVIDER_CHANGED", []))
        action, record = self.records()[-2]
        self.assertEqual((action, record["step"]), ("task_refused", 2))

    def test_every_step_is_checked_not_only_the_first(self):
        # The model itself writes the secret, so only step 2 holds it.
        self.cloud.answers = ["```python\n" + LEAKS[6] + "\n```", OK]
        result = self.go(principal="cloud", request="REQ", provider="nvidia")
        self.assertEqual((result.error_code, len(self.cloud.sent)),
                         ("GUARDIAN_SECRET_TO_CLOUD", 1))

    def test_a_broken_guardian_lets_nothing_through(self):
        with mock.patch.object(TaskGuardian, "check", side_effect=RuntimeError(SECRET)):
            result = self.ask(request="x")
        self.assertEqual((result.error_code, self.local.sent), ("GUARDIAN_FAILED", []))
        self.assertNotIn(SECRET, result.error_message)


class TestChecks(unittest.TestCase):
    def status(self, answer, **task_input):
        return status_of(check_code({"request": "do it", **task_input}, answer))

    def failed(self, answer, **task_input):
        return [(c["check"], c["detail"]) for c in
                check_code({"request": "do it", **task_input}, answer) if not c["passed"]]

    def test_faults_are_proved_and_explained(self):
        for answer, check, detail in (
                ("No code here.", task_critic.ONE_BLOCK, None),
                (DRAFT + "\n" + DRAFT, task_critic.ONE_BLOCK, None),
                (BROKEN, task_critic.VALID, "line 1"),
                ("```python\nreturn 1\n```", task_critic.VALID, "line 1"),
                (NO_IMPORT, task_critic.DEFINED, "json")):
            with self.subTest(answer):
                self.assertEqual(self.failed(answer), [(check, detail)])
                self.assertEqual(self.status(answer), "failed")

    def test_returning_the_same_code_is_a_fault(self):
        same = "def f():\n    return 1\n"
        self.assertEqual(self.failed(DRAFT, material=same), [(task_critic.CHANGED, None)])
        self.assertEqual(self.failed(FIXED, material=same), [])

    def test_passing_every_check_is_only_unproven(self):
        for answer in (DRAFT, WITH_IMPORT, "```python\n1 / 0\n```"):
            self.assertEqual(self.status(answer), "unproven")

    def test_names_from_the_task_may_be_defined_elsewhere(self):
        self.assertEqual(self.status(NO_IMPORT, material="json.dumps(1)"), "unproven")
        self.assertEqual(self.status(NO_IMPORT, request="json is imported"), "unproven")

    def test_code_is_never_run(self):
        code = "```python\nimport sys\nsys.exit('ran')\n```"
        self.assertEqual(self.status(code), "unproven")

    def test_working_code_has_no_undefined_names(self):
        for code in ("def f(a, *b, c=1, **d):\n    return a, b, c, d\n",
                     "x = [i for i in range(3)]\ny = {k: v for k, v in zip(x, x)}\n",
                     "class A:\n    n = 1\n    m = n\n    def f(self):\n        return __class__\n",
                     "def f():\n    global g\n    g = 1\ndef h():\n    return g\n",
                     "def a():\n    return b()\ndef b():\n    n = 1\n    def c():\n        return n\n"
                     "    return c()\n",
                     "import os.path as p, sys\nprint(p, sys, __name__, __file__)\n",
                     "try:\n    pass\nexcept ValueError as e:\n    print(e)\n",
                     "if (n := 3) > 2:\n    print(n)\nfor i in 'a':\n    print(i)\n",
                     "from os import *\nprint(getcwd())\n",
                     "globals()['x'] = 1\nprint(x)\n",
                     "try:\n    unicode\nexcept NameError:\n    unicode = str\n"):
            with self.subTest(code):
                compile(code, "ours", "exec")
                self.assertEqual(undefined_names(code), [])
        self.assertEqual(undefined_names("def f():\n    return a + g(b)\nc.d\n"),
                         ["a", "b", "c", "g"])

    def test_hostile_code_cannot_take_nova_down(self):
        # Several of these crash Python's compiler. If one crashed this child, the
        # check would not be isolated.
        code = ("from nova_intelligence.orchestration.task_critic import *\n"
                "n = MAX_CODE_BYTES - 100\n"
                "for c in ('(' * n, '-' * n + '1', 'a' + '.b' * (n // 2), 'a' + '+a' * (n // 2),\n"
                "          'a' + '()' * (n // 2), '[' * 90 + ']' * 90, 'x\\0', '\\ud800',\n"
                "          '\\n'.join(' ' * i + 'if a:' for i in range(150)),\n"
                "          'not ' * (n // 4) + 'a', 'lambda:' * (n // 7) + 'a', 'a' * n):\n"
                "    r = check_code({'request': 'a b'}, '```\\n' + c + '\\n```')\n"
                "    print(status_of(r), flush=True)\n")
        child = subprocess.run([sys.executable, "-c", code], cwd=ROOT, timeout=60,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(child.returncode, 0, child.stderr[-500:])
        labels = child.stdout.decode().split()
        self.assertEqual(len(labels), 12)
        self.assertIn("unchecked", labels)  # at least one really did crash the checker

    def test_the_checker_gets_no_keys_and_a_time_limit(self):
        with mock.patch.dict("os.environ", {"NVIDIA_API_KEY": "abcdef123456"}), \
                mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired(
                    "x", 1)) as run:
            self.assertEqual(self.status(DRAFT), "unchecked")
        self.assertLessEqual({k.upper() for k in run.call_args[1]["env"]}, {"SYSTEMROOT"})
        self.assertGreater(run.call_args[1]["timeout"], 0)

    def test_very_large_code_is_not_checked(self):
        self.assertEqual(self.status("```\n" + "x = 1\n" * MAX_CODE_BYTES + "```"), "unchecked")


class TestLabels(WorkflowBase):
    def ask(self, agent, answer):
        self.local.answers = [answer]
        return self.runtime.execute(Task("t", agent, {"request": "do it"}, {}),
                                    self.authority.issue("both"))

    def test_every_answer_is_labelled_and_the_label_is_logged(self):
        for agent, answer, status in (("coder", DRAFT, "unproven"), ("coder", BROKEN, "failed"),
                                      ("reviewer", OK, "unchecked")):
            with self.subTest(agent=agent, status=status):
                result = self.ask(agent, answer)
                self.assertTrue(result.success)
                self.assertEqual(result.critic["status"], status)
                self.assertEqual(self.records()[-1][1]["critic"], status)

    def test_details_are_not_logged(self):
        result = self.ask("coder", "```\nprint(private_name)\n```")
        self.assertEqual(result.critic["checks"][-1]["detail"], "private_name")
        self.assertNotIn("private_name", repr(self.records()))

    def test_failures_have_no_label(self):
        self.log.close()
        self.assertIsNone(self.ask("coder", DRAFT).critic)

    def test_a_broken_critic_claims_nothing(self):
        with mock.patch.object(task_critic, "check_code", side_effect=RuntimeError):
            self.assertEqual(self.ask("coder", DRAFT).critic["status"], "unchecked")

    def test_an_agent_cannot_label_itself(self):
        class Boastful(Agent):
            NAME = "coder"

            def execute(self, task, context):
                return ExecutionResult(task.task_id, "coder", True, {"response": BROKEN},
                                       critic={"status": "proved correct"})

        for critic, status in ((TaskCritic(), "failed"), (None, None)):
            registry = AgentRegistry()
            registry.register(Boastful())
            result = Orchestrator(registry, self.authority, critic=critic).execute(
                Task("t", "coder", {"request": "x"}, {}), self.authority.issue("both"))
            self.assertEqual(result.critic and result.critic["status"], status)

    def test_controls_must_be_the_real_ones(self):
        for name in ("guardian", "critic"):
            with self.assertRaises(TypeError):
                Orchestrator(AgentRegistry(), **{name: ScriptedAgent()})


class TestWorkflowUsesProof(WorkflowBase):
    def test_a_proved_fault_beats_an_approving_review(self):
        result = self.go(NO_IMPORT, OK, WITH_IMPORT)
        self.assertEqual((result.output["response"], result.output["replaced"],
                          result.output["suggestion"]), (WITH_IMPORT, NO_IMPORT, None))
        self.assertEqual(result.critic["status"], "unproven")
        revision = self.local.sent[2][1]["content"]
        self.assertIn("every name it uses is defined (json)", revision)

    def test_a_revision_with_the_same_fault_does_not_replace_the_answer(self):
        # The broken draft is part of step 3's input, and must not excuse the name.
        still_wrong = NO_IMPORT.replace("(p)", "(q)")
        result = self.go(NO_IMPORT, OK, still_wrong)
        self.assertEqual((result.output["response"], result.output["suggestion"],
                          result.output["replaced"]), (NO_IMPORT, still_wrong, None))
        self.assertEqual(result.critic["status"], "failed")

    def test_a_model_opinion_still_replaces_nothing(self):
        result = self.go(DRAFT, PROBLEM, FIXED)
        self.assertEqual((result.output["response"], result.output["replaced"]), (DRAFT, None))


if __name__ == "__main__":
    unittest.main()
