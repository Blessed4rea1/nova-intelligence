"""No tool runs without permission and a fresh approval of that exact action."""
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

from nova_intelligence.orchestration import (AgentRegistry, ApprovalRequest, ContextAuthority,
                                             ExecutionContext, Orchestrator, RegistrySealedError,
                                             Task, TaskLog, Tool, ToolRefused, ToolRegistry,
                                             ToolRunner,
                                             ask_at_terminal)
from nova_intelligence.orchestration import tools

SECRET = "My private message: meet at 9, PIN 4821"


class Send(Tool):
    """Stands in for a tool that changes something: it only keeps what it was given."""
    NAME = "send"
    DESCRIPTION = "Sends a message"
    FIELDS = {"to": str, "count": int, "urgent": bool}

    def __init__(self, action=None):
        self.action, self.ran = action, []

    def run(self, args):
        self.ran.append(args)
        return self.action(args) if self.action else {"sent": args["to"]}


class Clock(Send):
    NAME = "clock"
    DESCRIPTION = "Tells the time"
    FIELDS = {}
    NEEDS_APPROVAL = False

    def run(self, args):
        self.ran.append(args)
        return self.action(args) if self.action else "noon"


INPUT = {"to": SECRET, "count": 2, "urgent": False}


def yes(request):
    return True


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "tasks.db")
        self.log = TaskLog(self.path)
        self.addCleanup(self.log.close)
        self.authority = ContextAuthority(
            {"owner": ["tool:send", "tool:clock"], "guest": ["tool:clock", "agent:coder"]})
        self.send, self.clock = Send(), Clock()

    def runner(self, ask=yes, *more):
        registry = ToolRegistry()
        for tool in (self.send, self.clock) + more:
            registry.register(tool)
        registry.seal()
        return ToolRunner(registry, self.authority, self.log, ask)

    def call(self, runner, name="tool:send", args=INPUT, who="owner", **kw):
        return runner.execute(Task("t1", name, args, {}, **kw), self.authority.issue(who))

    def records(self):
        db = sqlite3.connect(self.path)
        try:
            return [(a, json.loads(p)) for a, p in
                    db.execute("SELECT action, payload FROM audit ORDER BY id")]
        finally:
            db.close()

    def refused(self, result, code):
        """Refused with this code, recorded once, and the tool never ran."""
        self.assertEqual((result.success, result.error_code), (False, code))
        self.assertEqual([(a, p["error_code"]) for a, p in self.records()],
                         [("task_refused", code)])
        self.assertEqual(self.send.ran + self.clock.ran, [])


class TestPermission(Base):
    def test_each_tool_needs_its_own_permission(self):
        self.refused(self.call(self.runner(), who="guest"), "PERMISSION_DENIED")
        self.assertEqual(self.records()[0][1]["missing_permissions"], ["tool:send"])

    def test_a_person_without_permission_is_not_even_asked(self):
        ask = mock.Mock(return_value=True)
        self.call(self.runner(ask), who="guest")
        ask.assert_not_called()

    def test_a_forged_context_is_refused(self):
        forged = ExecutionContext("r", "owner", {"tool:send"}, {})
        self.refused(self.runner().execute(Task("t1", "tool:send", INPUT, {}), forged),
                     "CONTEXT_NOT_ISSUED")

    def test_unknown_tools_are_refused(self):
        for name in ("tool:format_disk", "send", "TOOL:send", "tool:send "):
            with self.subTest(name):
                result = self.call(self.runner(), name)
                self.assertEqual(result.error_code, "TOOL_NOT_FOUND")
        self.assertEqual(self.send.ran, [])

    def test_the_orchestrator_does_not_run_tools(self):
        registry = AgentRegistry()
        with self.assertRaises(TypeError):
            registry.register(self.send)
        registry.seal()
        result = Orchestrator(registry, self.authority, self.log).execute(
            Task("t1", "tool:send", INPUT, {}), self.authority.issue("owner"))
        self.refused(result, "AGENT_NOT_FOUND")


class TestInput(Base):
    def test_only_the_declared_fields_and_types_are_accepted(self):
        bad = ({}, {**INPUT, "extra": 1}, {"to": "x", "count": 2}, {**INPUT, "to": None},
               {**INPUT, "count": True}, {**INPUT, "count": "2"}, {**INPUT, "count": 2.0},
               {**INPUT, "urgent": 1}, {**INPUT, "to": ["x"]}, {**INPUT, "to": {"a": 1}},
               {**INPUT, "to": "x" * tools.MAX_INPUT_BYTES}, {**INPUT, "e" * 5000: 1})
        ask = mock.Mock(return_value=True)
        runner = self.runner(ask)
        for args in bad:
            with self.subTest(str(args)[:60]):
                self.assertEqual(self.call(runner, args=args).error_code, "TOOL_INPUT_INVALID")
        ask.assert_not_called()
        self.assertEqual(self.send.ran, [])


class TestApproval(Base):
    def test_the_approved_action_is_what_runs(self):
        seen = []
        result = self.call(self.runner(lambda r: seen.append(r) or True))
        self.assertTrue(result.success)
        self.assertEqual(self.send.ran, [INPUT])
        self.assertEqual((dict(seen[0].args), seen[0].tool, seen[0].principal,
                          seen[0].description, seen[0].task_id),
                         (INPUT, "tool:send", "owner", "Sends a message", "t1"))

    def test_only_true_approves(self):
        for answer in (False, None, 1, "yes", "True", [True], mock.Mock()):
            with self.subTest(repr(answer)):
                result = self.call(self.runner(lambda r: answer))
                self.assertEqual(result.error_code, "APPROVAL_DENIED")
        self.assertEqual(self.send.ran, [])

    def test_a_refusal_is_recorded(self):
        self.refused(self.call(self.runner(lambda r: False)), "APPROVAL_DENIED")

    def test_nobody_to_ask_means_no(self):
        self.refused(self.call(self.runner(None)), "APPROVAL_UNAVAILABLE")

    def test_a_question_that_fails_means_no(self):
        self.refused(self.call(self.runner(mock.Mock(side_effect=OSError))), "APPROVAL_FAILED")

    def test_ctrl_c_at_the_question_means_no(self):
        with self.assertRaises(KeyboardInterrupt):
            self.call(self.runner(mock.Mock(side_effect=KeyboardInterrupt)))
        self.assertEqual(self.records()[0][1]["error_code"], "APPROVAL_FAILED")
        self.assertEqual(self.send.ran, [])

    def test_a_late_yes_means_no(self):
        with mock.patch.object(tools, "APPROVAL_SECONDS", 0.05):
            self.refused(self.call(self.runner(lambda r: time.sleep(0.2) or True)),
                         "APPROVAL_EXPIRED")

    def test_the_same_action_is_asked_about_again(self):
        ask = mock.Mock(side_effect=[True, False])
        runner = self.runner(ask)
        self.assertTrue(self.call(runner).success)
        self.assertEqual(self.call(runner).error_code, "APPROVAL_DENIED")
        self.assertEqual(len(self.send.ran), 1)

    def test_the_action_cannot_be_changed_during_the_question(self):
        task = Task("t1", "tool:send", INPUT, {})

        def ask(request):
            with self.assertRaises(TypeError):
                request.args["to"] = "attacker"
            object.__setattr__(task, "input", {**INPUT, "to": "attacker"})
            object.__setattr__(task, "agent", "tool:clock")
            object.__setattr__(request, "args", {**INPUT, "to": "attacker"})
            self.send.NAME, self.send.run = "clock", lambda args: self.fail("replaced")
            return True

        result = self.runner(ask).execute(task, self.authority.issue("owner"))
        self.assertEqual((result.success, result.agent), (True, "tool:send"))
        self.assertEqual(self.send.ran, [INPUT])
        self.assertEqual(self.records()[0][1]["agent"], "tool:send")

    def test_two_questions_are_never_open_at_once(self):
        open_now, most = [], []

        def ask(request):
            open_now.append(1)
            most.append(len(open_now))
            time.sleep(0.05)
            open_now.pop()
            return True

        runner = self.runner(ask)
        threads = [threading.Thread(target=self.call, args=(runner,)) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual((max(most), len(self.send.ran)), (1, 4))

    def test_a_harmless_tool_is_not_asked_about(self):
        self.assertEqual(self.call(self.runner(None), "tool:clock", {}).output, "noon")
        self.assertEqual(self.records()[0][1]["approval"], "not_needed")

    def test_tools_need_approval_unless_they_say_otherwise(self):
        self.assertIs(Tool.NEEDS_APPROVAL, True)


class TestCheck(Base):
    """A tool may look at its input before anyone is asked."""

    def with_check(self, check):
        self.send.check = check
        seen = []
        return self.call(self.runner(lambda r: seen.append(dict(r.args)) or True)), seen

    def test_what_it_returns_is_what_is_shown_and_run(self):
        real = {**INPUT, "to": "the real name"}
        result, seen = self.with_check(lambda args: real)
        self.assertTrue(result.success)
        self.assertEqual((seen, self.send.ran), ([real], [real]))

    def test_a_refusal_gives_its_reason_and_nobody_is_asked(self):
        def check(args):
            raise ToolRefused("not that one")

        result, seen = self.with_check(check)
        self.assertEqual((result.error_message, seen), ("not that one", []))
        self.refused(result, "TOOL_REFUSED")

    def test_a_broken_check_stops_the_call(self):
        for check in (mock.Mock(side_effect=ValueError(SECRET)), lambda args: None,
                      lambda args: {"to": "x"}, lambda args: {**args, "count": "2"}):
            result, seen = self.with_check(check)
            self.assertEqual((result.error_code, seen), ("TOOL_INPUT_INVALID", []))
            self.assertNotIn(SECRET, result.error_message)
        self.assertEqual(self.send.ran, [])

    def test_a_refusal_while_running_gives_its_reason(self):
        self.send.action = mock.Mock(side_effect=ToolRefused("too big"))
        result = self.call(self.runner())
        self.assertEqual((result.error_code, result.error_message), ("TOOL_REFUSED", "too big"))


class TestTerminal(unittest.TestCase):
    def request(self, to="Sam"):
        return ApprovalRequest("tool:send", "Sends a message", {"to": to}, "owner", "t1")

    def ask(self, reply):
        """reply gets the code that was shown."""
        prompts = []

        def read(prompt):
            prompts.append(prompt)
            return reply(prompt.split()[1])

        shown = []
        return ask_at_terminal(self.request(), read, shown.append), shown

    def test_only_the_code_approves(self):
        self.assertIs(self.ask(lambda code: code)[0], True)
        for text in ("", "y", "yes", "approve"):
            self.assertIs(self.ask(lambda code: text)[0], False)
        self.assertIs(self.ask(lambda code: code + "1")[0], False)

    def test_the_code_changes(self):
        codes = set()
        for _ in range(20):
            self.ask(lambda code: codes.add(code) or "")
        self.assertGreater(len(codes), 10)

    def test_no_keyboard_means_no(self):
        self.assertIs(ask_at_terminal(self.request(), mock.Mock(side_effect=EOFError),
                                      lambda text: None), False)

    def test_everything_is_shown_and_nothing_can_disguise_itself(self):
        text = self.request("a\nto = 'Bob'\x1b[2K\u202eevil\u200b\r" + "x" * 5000 + "END").text()
        self.assertEqual(len(text.split("\n")), 4)
        self.assertIn("END", text)
        for char in "\x1b\u202e\u200b\r":
            self.assertNotIn(char, text)


class TestRunning(Base):
    def test_a_failing_tool_keeps_its_message_private(self):
        def fail(args):
            raise ValueError(SECRET)

        self.send.action = fail
        result = self.call(self.runner())
        self.assertEqual(result.error_code, "TOOL_FAILED")
        self.assertNotIn(SECRET, result.error_message)

    def test_a_tool_cannot_close_nova(self):
        self.send.action = lambda args: (_ for _ in ()).throw(SystemExit)
        self.assertEqual(self.call(self.runner()).error_code, "TOOL_FAILED")

    def test_unusable_results_are_refused(self):
        loop = []
        loop.append(loop)
        for output in (object(), float("nan"), loop, "x" * (tools.MAX_OUTPUT_BYTES + 1)):
            self.send.action = lambda args: output
            self.assertEqual(self.call(self.runner()).error_code, "TOOL_RESULT_INVALID")

    def test_a_timeout_blocks_that_tool_until_it_ends(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.send.action = lambda args: release.wait(20)
        ask = mock.Mock(return_value=True)
        runner = self.runner(ask)
        self.assertEqual(self.call(runner, time_limit=0.1).error_code, "TOOL_TIMEOUT")
        self.assertEqual(self.call(runner).error_code, "TOOL_BUSY")
        self.assertEqual((ask.call_count, len(self.send.ran)), (1, 1))
        self.assertTrue(self.call(runner, "tool:clock", {}).success)
        release.set()
        for _ in range(200):
            if any(a == "task_late" for a, _p in self.records()):
                break
            time.sleep(0.02)
        self.send.action = None
        for _ in range(200):
            result = self.call(runner)
            if result.error_code != "TOOL_BUSY":
                break
            time.sleep(0.02)
        self.assertTrue(result.success)

    def test_a_tool_that_became_busy_during_the_question_does_not_run(self):
        runner = self.runner(lambda r: runner._count_overdue("tool:send", 1) or True)
        self.refused(self.call(runner), "TOOL_BUSY")

    def test_a_task_can_only_shorten_the_limit(self):
        for asked, used in ((5, 5), (300, 30), (None, 30)):
            self.call(self.runner(), time_limit=asked)
            starts = [p for a, p in self.records() if a == "task_started"]
            self.assertEqual(starts[-1]["time_limit_s"], used)


class TestLog(Base):
    def test_records_the_call_but_not_its_contents(self):
        self.assertTrue(self.call(self.runner()).success)
        (first, start), (second, finish) = self.records()
        self.assertEqual((first, second), ("task_started", "task_finished"))
        self.assertEqual((start["agent"], start["principal"], start["approval"], start["run"]),
                         ("tool:send", "owner", "given", finish["run"]))
        self.assertNotIn(SECRET, json.dumps([start, finish]))
        self.assertTrue(self.log._audit.verify_audit())

    def test_an_unrecorded_call_does_not_run(self):
        runner = self.runner()
        self.log.close()
        self.assertEqual(self.call(runner).error_code, "TASK_LOG_UNAVAILABLE")
        self.assertEqual(self.send.ran, [])

    def test_a_lost_result_record_is_reported(self):
        self.send.action = lambda args: self.log.close()
        self.assertEqual(self.call(self.runner()).error_code, "TASK_RESULT_NOT_RECORDED")

    def test_a_call_cut_short_is_reported_when_the_log_reopens(self):
        with mock.patch.object(self.log, "finished", side_effect=OSError):
            self.call(self.runner())
        self.log.close()
        with TaskLog(self.path) as log:
            self.assertEqual([t["agent"] for t in log.interrupted], ["tool:send"])


class TestRegistry(unittest.TestCase):
    def test_nothing_is_added_after_sealing(self):
        registry = ToolRegistry()
        registry.register(Send())
        registry.seal()
        with self.assertRaises(RegistrySealedError):
            registry.register(Clock())
        self.assertEqual(registry.names, ("tool:send",))

    def test_bad_tools_are_refused(self):
        for changes in ({"NAME": None}, {"NAME": "Send"}, {"NAME": "a:b"}, {"NAME": "a\n"},
                        {"DESCRIPTION": " "}, {"DESCRIPTION": None}, {"FIELDS": {"x": list}},
                        {"FIELDS": {"x y": str}}, {"FIELDS": None}, {"NEEDS_APPROVAL": 0},
                        {"NEEDS_APPROVAL": None}, {"TIME_LIMIT": 0}):
            with self.subTest(changes), self.assertRaises(ValueError):
                ToolRegistry().register(type("Bad", (Send,), changes)())
        with self.assertRaises(TypeError):
            ToolRegistry().register(Send)
        registry = ToolRegistry()
        registry.register(Send())
        with self.assertRaises(ValueError):
            registry.register(Send())

    def test_settings_are_fixed_at_registration(self):
        tool, registry = Send(), ToolRegistry()
        tool.FIELDS = {"to": str}
        registry.register(tool)
        tool.NEEDS_APPROVAL = False
        tool.FIELDS["more"] = str
        entry = registry.get("tool:send")
        self.assertEqual((entry.needs_approval, entry.fields), (True, {"to": str}))

    def test_a_runner_cannot_be_built_without_its_controls(self):
        registry, authority = ToolRegistry(), ContextAuthority({})
        with TaskLog(":memory:") as log:
            with self.assertRaises(ValueError):
                ToolRunner(registry, authority, log)
            registry.seal()
            for args in ((None, authority, log), (registry, None, log),
                         (registry, authority, None), (registry, authority, log, "yes")):
                with self.assertRaises(TypeError):
                    ToolRunner(*args)


if __name__ == "__main__":
    unittest.main()
