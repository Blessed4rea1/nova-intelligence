"""NOVA runs model-written tests only as approved, in the sandbox, and never calls them proof."""
import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from nova_intelligence import NovaRuntime
from nova_intelligence import __main__ as nova
from nova_intelligence.orchestration import (ContextAuthority, ReadFile, RunTests, Task,
                                             ToolRefused, ToolRegistry, testing)
from nova_intelligence.orchestration.sandbox import HERE, Outcome
from nova_intelligence.orchestration.testing import read_report
from nova_intelligence.providers import ProviderRouter
from tests.test_files import FileBase
from tests.test_sandbox import OpenSandbox
from tests.test_task_log import LogBase
from tests.test_workflows import Scripted

CODE = "def zebra_add(a, b):\n    return a + b\n"
TESTS = ("class T(unittest.TestCase):\n    def test_sum(self):\n"
         "        self.assertEqual(zebra_add(1, 2), 3)\n")
PASSED = {"status": "passed", "ran": 1, "passed": 1, "failures": [], "problem": None}
WINDOWS = unittest.skipUnless(os.name == "nt", "the sandbox is made by Windows")


def reply(tests=TESTS):
    return "```python\n" + tests + "```"


class TestReport(unittest.TestCase):
    """What comes out of the sandbox may have been written by the code itself."""

    def read(self, report, stopped=None):
        data = report if isinstance(report, bytes) else json.dumps(report).encode()
        return read_report(Outcome(data, 0, stopped))

    def test_statuses(self):
        self.assertEqual(self.read({"ran": 1, "passed": 1, "failures": []}), PASSED)
        fault = {"test": "t", "line": "x", "message": "m"}
        self.assertEqual(self.read({"ran": 2, "passed": 1, "failures": [fault]})["status"],
                         "failed")
        self.assertEqual(self.read({"ran": 2, "passed": 1, "failures": []})["status"], "failed")
        self.assertEqual(self.read({"ran": 1, "passed": 1, "failures": [fault]})["status"],
                         "failed")
        self.assertIn("No tests", self.read({"ran": 0, "passed": 0, "failures": []})["problem"])
        self.assertEqual(self.read({"problem": "bad"})["problem"], "bad")

    def test_anything_odd_is_no_result(self):
        good = {"ran": 1, "passed": 1, "failures": []}
        for report in (b"", b"\xff", b"[]", b"3", b"[" * 100000, {}, {"problem": 3},
                       {**good, "passed": 2}, {**good, "ran": True}, {**good, "ran": 1.0},
                       {**good, "ran": 10**6}, {**good, "passed": -1}, {**good, "failures": 3},
                       {**good, "failures": [3]}, {**good, "failures": [{}]},
                       json.dumps(good).encode() * 2):
            self.assertEqual(self.read(report)["status"], "not_run", report)

    def test_a_stopped_run_is_never_a_pass(self):
        for stopped in ("time", "output", "disk"):
            found = self.read({"ran": 1, "passed": 1, "failures": []}, stopped)
            self.assertEqual(found["status"], "not_run")
            self.assertIn("stopped", found["problem"])

    def test_long_text_is_cut(self):
        fault = {"test": "t" * 9999, "line": "x" * 9999, "message": "m" * 9999, "more": 1}
        found = self.read({"ran": 99, "passed": 0, "failures": [fault] * 99})
        self.assertEqual(len(found["failures"]), 20)
        self.assertLess(len(json.dumps(found)), 30000)


class TestRunner(OpenSandbox):
    def go(self, code=CODE, tests=TESTS):
        with open(os.path.join(HERE, "sandbox_tests.py"), "rb") as f:
            script = f.read()
        return read_report(self.box.run("run.py", {
            "run.py": script, "code.py": code.encode(), "tests.py": tests.encode()}))

    def problem(self, text, **kwargs):
        found = self.go(**kwargs)
        self.assertEqual(found["status"], "not_run")
        self.assertIn(text, found["problem"])

    def test_right_and_wrong_code(self):
        self.assertEqual(self.go(), PASSED)
        found = self.go(CODE.replace("+", "-"))
        self.assertEqual((found["status"], found["passed"]), ("failed", 0))
        self.assertEqual(found["failures"], [{
            "test": "test_sum", "line": "self.assertEqual(zebra_add(1, 2), 3)",
            "message": "AssertionError: -1 != 3"}])
        found = self.go("def zebra_add(a, b):\n    raise KeyError(a)\n")
        self.assertEqual(found["failures"][0]["message"], "KeyError: 1")

    def test_what_the_model_usually_adds(self):
        tests = ("import unittest\nfrom code_under_test import zebra_add\n\n" + TESTS
                 + "\nif __name__ == '__main__':\n    unittest.main()\n")
        self.assertEqual(self.go(tests=tests), PASSED)

    def test_printing_does_not_break_the_report(self):
        self.assertEqual(self.go("print('x' * 100000)\n" + CODE + "import os\nos.write(1, b'{}')\n"),
                         PASSED)

    def test_subtests_and_skips_are_not_passes(self):
        sub = TESTS.replace("        self", "        for n in (3, 4):\n            with "
                            "self.subTest(n=n):\n                self").replace(", 3)", ", n)")
        found = self.go(tests=sub)
        self.assertEqual((found["status"], len(found["failures"])), ("failed", 1))
        self.assertEqual(self.go(tests=TESTS.replace(
            "    def", "    @unittest.skip('x')\n    def"))["status"], "failed")

    def test_tests_that_prove_nothing_are_refused(self):
        self.problem("own copy of what they should test: zebra_add", tests=CODE + TESTS)
        self.problem("check nothing: test_sum",
                     tests=TESTS.replace("self.assertEqual(zebra_add(1, 2), 3)", "zebra_add(1, 2)"))
        self.problem("No tests", tests="x = 1\n")

    def test_broken_files(self):
        self.problem("file is not valid Python", code="def (")
        self.problem("tests are not valid Python", tests="def (")
        self.problem("file could not be loaded: ModuleNotFoundError", code="import nova_x\n" + CODE)
        self.problem("file could not be loaded: SystemExit", code="import sys\nsys.exit()\n")
        self.problem("tests could not be loaded", tests=TESTS + "nope()\n")
        self.problem("ended before", code="import os\nos._exit(0)\n")
        # Python itself crashes, or from 3.13.17 says that it's too complex.
        found = self.go(code="x = " + "-" * 100000 + "1\n")
        self.assertEqual(found["status"], "not_run")
        self.assertRegex(found["problem"], "ended before|file is not valid Python: MemoryError")


class TestTool(FileBase):
    def setUp(self):
        super().setUp()
        self.tool = RunTests(os.path.join(self.top, "box"))

    def test_shows_all_code_and_nothing_can_hide(self):
        code = CODE + "x = 1\r\ny = 2 \n# \u202e\x1b[2J\rz\u2028\n" + "a = 1\n" * 500
        lines = self.tool.preview({"code": code, "tests": TESTS})
        self.assertEqual(lines.count("  | a = 1"), 500)
        self.assertIn("  | y = 2 ", lines)
        self.assertIn("  | # \u202e\x1b[2J\rz\u2028", lines)  # the question shows these as codes
        self.assertEqual(lines[-4:], ["The tests:"] + ["  | " + x for x in TESTS.splitlines()])

    @WINDOWS
    def test_refuses_what_it_cannot_run(self):
        for code, reason in ((" ", "empty"), ("x" * 20001, "20,000"), ("'\ud800'", "characters")):
            with self.assertRaisesRegex(ToolRefused, reason):
                self.tool.check({"code": code, "tests": TESTS})
            with self.assertRaisesRegex(ToolRefused, reason):
                self.tool.check({"code": CODE, "tests": code})

    def test_other_systems(self):
        with mock.patch.object(testing.os, "name", "posix"):
            with self.assertRaisesRegex(ToolRefused, "Windows"):
                self.tool.check({"code": CODE, "tests": TESTS})


@WINDOWS
class TestWorkflow(LogBase, FileBase):
    def setUp(self):
        LogBase.setUp(self)
        self.log = self.open()
        FileBase.setUp(self)
        self.path = self.write("docs/a.py", "\ufeff" + CODE.replace("\n", "\r\n"))
        self.local, self.asked, self.ran = Scripted(), [], []
        every = ["tool:read_file", "agent:tester", "tool:run_tests"]
        self.authority = ContextAuthority({"all": every, **{
            "no " + p: [q for q in every if q != p] for p in every}})
        self.tool = RunTests(os.path.join(self.top, "box"))
        self.tool.run = lambda args: self.ran.append(args) or dict(PASSED)

    def go(self, *answers, allow=lambda n: True, who="all", **task_input):
        self.local.answers = list(answers or [reply()])
        registry = ToolRegistry()
        registry.register(ReadFile([self.folder]))
        registry.register(self.tool)
        registry.seal()

        def ask(request):
            self.asked.append(request)
            return allow(len(self.asked))
        runtime = NovaRuntime(ProviderRouter({"ollama": self.local}), authority=self.authority,
                              task_log=self.log, tools=registry, ask=ask)
        return runtime.execute(Task("t1", "test-code", task_input or {
            "request": "Test it.", "path": self.path}, {}), self.authority.issue(who))

    def test_runs_exactly_what_was_approved(self):
        result = self.go()
        self.assertTrue(result.success, result.error_message)
        self.assertEqual(self.ran, [{"code": CODE, "tests": TESTS}])
        self.assertEqual([r.tool for r in self.asked], ["tool:read_file", "tool:run_tests"])
        shown = self.asked[1].text()
        for line in (CODE + TESTS).splitlines():
            self.assertIn("  | " + line, shown)
        self.assertEqual(dict(result.output), {**PASSED, "failures": (), "tests": TESTS})
        self.assertEqual(result.critic["status"], "unchecked")

    def test_a_no_runs_nothing(self):
        for stop in (1, 2):
            self.asked = []
            self.assertEqual(self.go(allow=lambda n: n != stop).error_code, "APPROVAL_DENIED")
        self.assertEqual(self.ran, [])

    def test_every_permission_is_needed_before_anyone_is_asked(self):
        for missing in ("tool:read_file", "agent:tester", "tool:run_tests"):
            self.assertEqual(self.go(who="no " + missing).error_code, "PERMISSION_DENIED")
        self.assertEqual((self.asked, self.local.sent), ([], []))

    def test_unusable_answers_run_nothing(self):
        for answer in ("No.", reply() + "\n" + reply(), "```python\n\n```"):
            self.assertEqual(self.go(answer).error_code, "TESTS_UNREADABLE")
        self.assertEqual(self.ran, [])

    def test_the_input_is_exact(self):
        for task_input in ({"request": "x"}, {"request": " ", "path": self.path},
                           {"request": "x", "path": self.path, "tests": TESTS},
                           {"request": "x", "path": self.outside}):
            self.assertEqual(self.go(**task_input).error_code, "WORKFLOW_FAILED")
        self.assertEqual(self.asked, [])

    def test_the_log_holds_no_code(self):
        self.go()
        rows = json.dumps([r["payload"] for r in self.log._store.q("SELECT payload FROM audit")])
        self.assertIn("tool:run_tests", rows)
        self.assertNotIn("zebra", rows)


@WINDOWS
class TestCommand(FileBase):
    def run_nova(self, code=CODE, answer=reply(), typed=lambda code: code, name="docs/a.py",
                 outcome=None):
        path, provider, self.prompts = self.write(name, code), Scripted(), []
        provider.answers = [answer]

        def ask(prompt):
            self.prompts.append(prompt)
            return typed(prompt.split()[1])
        out, err = io.StringIO(), io.StringIO()
        fake = mock.patch.object(RunTests, "run", return_value=outcome)
        with redirect_stdout(out), redirect_stderr(err):
            if outcome:
                fake.start()
                self.addCleanup(fake.stop)
            result = nova.main(["--test", path, "--folder", self.folder, "--data", self.top],
                               ask, provider)
        self.out, self.err = out.getvalue(), err.getvalue()
        return result

    def test_for_real(self):
        self.assertEqual(self.run_nova(CODE.replace("+", "-")), 1, self.err)
        self.assertIn("0 of 1 tests passed", self.out)
        self.assertIn("test_sum: AssertionError: -1 != 3", self.out)
        self.assertIn("Either the code is wrong or the test", self.out)
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual(os.listdir(os.path.join(self.top, ".nova-sandbox")), [".gitignore"])

    def test_a_pass_is_not_called_proof(self):
        self.assertEqual(self.run_nova(outcome=PASSED), 0, self.err)
        self.assertIn("UNPROVEN", self.out)

    def test_no_result(self):
        self.assertEqual(self.run_nova(outcome={**PASSED, "status": "not_run",
                                                "problem": "stopped\x1b[2J"}), 1)
        self.assertIn("NO RESULT. stopped[2J", self.out)

    def test_anything_but_the_code_runs_nothing(self):
        for typed in ("", "y"):
            self.assertEqual(self.run_nova(typed=lambda c: typed), 1)
            self.assertFalse(os.path.exists(os.path.join(self.top, ".nova-sandbox")))

    def test_only_python(self):
        self.assertEqual(self.run_nova(name="docs/a.txt"), 2)
        self.assertEqual((self.prompts, "needs a Python file" in self.err), ([], True))


if __name__ == "__main__":
    unittest.main()
