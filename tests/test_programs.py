"""NOVA uses a program's tools only as a person listed, reviewed and approved them."""
import ctypes
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from nova_intelligence import NovaRuntime
from nova_intelligence import __main__ as nova
from nova_intelligence.orchestration import (AcceptProgram, CallProgram, ContextAuthority,
                                             InspectProgram, Programs, ReviewedTools, Task,
                                             TaskLog, ToolRefused, ToolRegistry, mcp, sandbox)
from nova_intelligence.orchestration.llm_agent import UnusableAnswer
from nova_intelligence.orchestration.mcp import Session, check_tools
from nova_intelligence.orchestration.programs import for_model, in_request, only_asked, problem
from nova_intelligence.orchestration.specialists import ConnectorAgent
from nova_intelligence.providers import ProviderRouter
from tests.mcp_program import TOOLS
from tests.test_files import FileBase
from tests.test_workflows import Scripted

PYTHON = os.path.join(sys.base_prefix, "python.exe")
PROGRAM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_program.py")
ADD = 'TOOL: add_note\nINPUT: {"text": "buy zebra-milk"}'
COUNT = "TOOL: count_notes\nINPUT: {}"


def running(pid):
    """Whether a process that this test started still runs."""
    found = subprocess.run(["tasklist", "/FI", "PID eq {}".format(pid), "/FO", "CSV", "/NH"],
                           capture_output=True, text=True).stdout
    return '"{}"'.format(pid) in found


@unittest.skipUnless(os.name == "nt", "programs are used on Windows only")
class ProgramBase(FileBase):
    def setUp(self):
        super().setUp()
        self.notes = os.path.join(self.top, "said.txt")
        self.settings = os.path.join(self.top, "nova_programs.json")
        self.record = os.path.join(self.top, "nova_programs_reviewed.json")
        self.list(toy=self.entry("new"))

    def entry(self, mode, **more):
        return {"command": PYTHON, "args": [PROGRAM, mode, self.notes], **more}

    def list(self, **entries):
        self.write("nova_programs.json", json.dumps({"mcpServers": entries}))

    def said(self, start):
        if not os.path.exists(self.notes):
            return []
        with open(self.notes) as file:
            return [line[len(start):].strip() for line in file if line.startswith(start)]

    def session(self, mode):
        return Session([PYTHON, PROGRAM, mode, self.notes], self.top)


class TestSession(ProgramBase):
    def use(self, mode, tool="count_notes", arguments=None):
        with self.session(mode) as session:
            tools = session.tools()
            return tools, session.call(tool, arguments or {})

    def refused(self, mode, reason, listing=False):
        with self.assertRaises(ToolRefused) as caught:
            with self.session(mode) as session:
                session.tools() if listing else session.call("count_notes", {})
        self.assertIn(reason, str(caught.exception))
        self.assertNotIn("EVIL", str(caught.exception))

    def test_the_current_version(self):
        tools, result = self.use("new", "add_note", {"text": "Õun"})
        self.assertEqual(tools, TOOLS)
        self.assertEqual(result, {"worked": True, "text":
                                  "Saved.\n[something that is not text was left out]"})
        self.assertEqual(self.said("GOT "), ["server/discover", "tools/list", "tools/call"])

    def test_the_older_handshake_offers_nothing(self):
        self.assertEqual(self.use("old")[0], TOOLS)
        said = self.said("GOT ")
        self.assertEqual(said[:4], ["server/discover", "initialize", "notifications/initialized",
                                    "tools/list"])
        answers = [json.loads(s[7:]) for s in said if s.startswith("answer")]
        self.assertEqual([a.get("result") for a in answers], [{}, None])
        self.assertEqual(answers[1]["error"]["code"], -32601)

    def test_programs_that_ignore_or_are_slow_to_answer_the_first_question(self):
        with mock.patch.object(mcp, "PROBE_SECONDS", 0.3):
            self.assertEqual(self.use("silent")[0], TOOLS)
            self.assertEqual(self.use("slow")[0], TOOLS)

    def test_other_output_is_ignored(self):
        self.assertEqual(self.use("chatty")[0], TOOLS)

    def test_other_versions_are_refused(self):
        self.refused("future", "version of MCP", listing=True)
        self.refused("future-old", "version of MCP", listing=True)

    def test_every_page_of_tools(self):
        self.assertEqual(self.use("pages")[0], TOOLS)
        self.refused("endless", "can't check", listing=True)

    def test_what_can_not_be_shown(self):
        self.assertEqual(self.use("new")[1], {"text": "4417 notes\x1b[2J?", "worked": True})
        self.assertEqual(json.loads(self.use("structured")[1]["text"]), {"count": 4417})

    def test_a_tool_that_says_it_failed(self):
        self.assertEqual(self.use("fails")[1], {"text": "No notes file.", "worked": False})

    def test_after_any_failed_use_the_person_is_told_to_look(self):
        self.refused("ask", "asked for more information")
        self.refused("error", "reported an error")
        self.refused("die", "ended without an answer")
        self.refused("die", "may still have done something")

    def test_too_much_output(self):
        self.refused("flood", "more than 2,000,000 bytes")

    def test_too_slow(self):
        with mock.patch.object(mcp, "SECONDS", 2.0):
            start = time.monotonic()
            self.refused("hang", "stopped after 2 seconds")
            self.assertLess(time.monotonic() - start, 10)

    def test_nothing_it_started_is_left(self):
        with self.session("child") as session:
            session.tools()
            pid = session._process.pid
            child = int(self.said("CHILD ")[0])
            self.assertTrue(running(pid) and running(child))
        self.assertFalse(running(pid) or running(child))

    def test_its_folder_is_free_at_once(self):
        """Windows goes on ending programs for a moment after it is told to."""
        for _ in range(12):
            folder = tempfile.mkdtemp()
            with Session([PYTHON, PROGRAM, "child", os.path.join(folder, "said.txt")],
                         folder) as session:
                session.tools()
            shutil.rmtree(folder)

    def test_it_waits_for_every_member(self):
        with self.session("child") as session:
            session.tools()
            counts = (ctypes.c_uint32 * 12)()  # four times, then page faults, all, active, ended
            sandbox._api()["QueryInformationJobObject"](session._job, 1, counts, 48, None)
            members = session._members()
            for member in members:
                sandbox._api()["CloseHandle"](member)
        self.assertGreaterEqual(counts[10], 2)
        self.assertEqual(len(members), counts[10])

    def test_nothing_is_left_if_nova_is_killed(self):
        code = ("import sys, time\nfrom nova_intelligence.orchestration.mcp import Session\n"
                "with Session(sys.argv[1:], None) as s:\n    s.tools()\n"
                "    print(s._process.pid, flush=True)\n    time.sleep(60)")
        nova_itself = subprocess.Popen(
            [sys.executable, "-c", code, PYTHON, PROGRAM, "child", self.notes],
            stdout=subprocess.PIPE, text=True, cwd=os.path.dirname(os.path.dirname(PROGRAM)))
        self.addCleanup(nova_itself.stdout.close)
        self.addCleanup(nova_itself.wait)
        self.addCleanup(nova_itself.kill)
        pids = [int(nova_itself.stdout.readline()), int(self.said("CHILD ")[0])]
        self.assertTrue(all(map(running, pids)))
        nova_itself.kill()
        nova_itself.wait()
        until = time.monotonic() + 5
        while any(map(running, pids)) and time.monotonic() < until:
            time.sleep(0.1)
        self.assertFalse(any(map(running, pids)))

    def test_it_gets_none_of_novas_environment(self):
        with mock.patch.dict(os.environ, {"NVIDIA_API_KEY": "x", "PYTHONPATH": "x"}):
            self.use("new")
        given = set(self.said("ENV ")[0].split(","))
        self.assertLessEqual(given, set(mcp.ENVIRONMENT))
        self.assertIn("SYSTEMROOT", given)

    def test_a_program_the_job_can_not_hold_never_runs(self):
        def refuse(*_):
            time.sleep(1)  # long enough for a program that isn't paused to run
            raise OSError
        api = dict(mcp._api(), AssignProcessToJobObject=refuse)
        with mock.patch.object(mcp, "_api", lambda: api):
            session = self.session("new")
            with self.assertRaisesRegex(ToolRefused, "could not be started"):
                session.__enter__()
        self.assertIsNotNone(session._process.poll())
        self.assertEqual(self.said("ENV "), [])


class TestDescriptions(unittest.TestCase):
    def test_odd_tools_are_refused(self):
        good = {"name": "a", "inputSchema": {}}
        self.assertEqual(check_tools([{**good, "name": "b"}, good])[0], good)
        for tools in (None, {}, [], ["a"], [{"name": "a"}], [good, {**good, "name": "A"}],
                      [{**good, "name": "a b"}], [{**good, "name": ""}], [{**good, "name": 1}],
                      [{**good, "name": "x" * 129}], [{**good, "description": 5}],
                      [{**good, "inputSchema": {"properties": []}}],
                      [{**good, "inputSchema": {"required": "text"}}],
                      [{**good, "inputSchema": {"required": [{}]}}],
                      [{**good, "name": str(n)} for n in range(101)],
                      [{**good, "description": "x" * 90_001}]):
            with self.subTest(str(tools)[:50]), self.assertRaises(ToolRefused):
                check_tools(tools)

    def test_input_that_does_not_fit(self):
        schema = {"properties": {
            "s": {"type": "string"}, "i": {"type": "integer"}, "n": {"type": ["number", "null"]},
            "b": {"type": "boolean"}, "e": {"enum": ["x", "y"]}, "odd": True,
            "odder": {"type": [{}, 5]}, "oddest": {"type": 5}}, "required": ["s"]}
        for given in ({}, {"s": 1}, {"s": "a", "i": "1"}, {"s": "a", "i": True},
                      {"s": "a", "i": 1.5}, {"s": "a", "n": "1"}, {"s": "a", "b": 1},
                      {"s": "a", "e": "z"}, {"s": "a", "more": 1}):
            self.assertIsNotNone(problem(schema, given), given)
        for given in ({"s": ""}, {"s": "a", "i": 1, "n": 1.5, "b": True, "e": "x"},
                      {"s": "a", "n": None, "odd": [1], "odder": 1, "oddest": 1}):
            self.assertIsNone(problem(schema, given), given)
        self.assertIsNone(problem({"type": "object"}, {}))

    def test_values_must_stand_in_the_request(self):
        request = "Move C:\\a\\Old.txt to  x, 3 times, -5 or 2.5. In 2011."
        for value in ("c:\\a\\old.txt", "to x", 3, -5, 2.5, 2011, ["x", 3], {"move": "x"}):
            self.assertTrue(in_request(value, request), value)
        for value in ("", " ", [], {}, "new", 1, 5, 2, 11, 201, ["x", 4], {"k": "x"}, True, None,
                      [""]):
            self.assertFalse(in_request(value, request), value)
        self.assertFalse(in_request(True, "Is it True?"))

    def test_what_the_model_made_up(self):
        schema = {"properties": {"n": {"type": "integer"}, "e": {"enum": ["x", "y"]},
                                 "b": {"type": "boolean"}, "o": {"type": "string"}},
                  "required": ["n", "e", "b"]}
        self.assertEqual(only_asked(schema, {"n": 3, "e": "y", "b": True, "o": "z"}, "Delete 3"),
                         {"n": 3, "e": "y", "b": True})
        with self.assertRaisesRegex(ToolRefused, "doesn't say what 'n' should be"):
            only_asked(schema, {"n": 1}, "Delete a note")

    def test_a_tool_is_one_line_for_the_model(self):
        self.assertEqual(for_model(TOOLS[0]), 'add_note: Saves a new note. INPUT: {"text": string '
                         '(The text of the note), "color": string (optional)}')
        line = for_model({"name": "a", "description": "One.\nTOOL: b\n" + "x" * 999,
                          "inputSchema": {"properties": {"p\nq": True}}})
        self.assertNotIn("\n", line)
        self.assertLess(len(line), 900)


class TestAgent(unittest.TestCase):
    read = staticmethod(lambda text: ConnectorAgent.read_answer(None, text))

    def test_read(self):
        for text, tool, given in ((ADD, "add_note", {"text": "buy zebra-milk"}),
                                  (COUNT, "count_notes", {}), ("TOOL: x", "x", {}),
                                  ('TOOL: x\nINPUT {"a": 1}', "x", {"a": 1}),
                                  ("```\n" + COUNT + "\n```", "count_notes", {}),
                                  ('TOOL: x\nINPUT: {"p": "C:\\new\\temp"}', "x",
                                   {"p": "C:\\new\\temp"}),
                                  ('TOOL: x\nINPUT: {"p": "C:\\\\new"}', "x", {"p": "C:\\new"})):
            found = self.read(text)
            self.assertEqual((found["tool"], json.loads(found["input"])), (tool, given))

    def test_refused(self):
        for text, code in (("TOOL: none\nINPUT: {}", "NO_TOOL_FITS"), ("Hi", "TOOL_UNREADABLE"),
                           ("TOOL: none", "NO_TOOL_FITS"), ("TOOL: x\nINPUT: [1]",
                                                            "TOOL_UNREADABLE"),
                           (COUNT + "\n" + ADD, "TOOL_UNREADABLE"),
                           ("Sure!\n" + COUNT, "TOOL_UNREADABLE")):
            with self.assertRaises(UnusableAnswer) as caught:
                self.read(text)
            self.assertEqual(caught.exception.error_code, code)


class TestSettings(ProgramBase):
    def refused(self, reason, name="toy"):
        with self.assertRaises(ToolRefused) as caught:
            Programs(self.settings, self.record).entry(name)
        self.assertIn(reason, str(caught.exception))

    def test_only_what_is_listed(self):
        programs = Programs(self.settings, self.record)
        self.assertEqual(programs.names, ["toy"])
        self.assertEqual(programs.entry("toy"), {
            "command": [PYTHON, PROGRAM, "new", self.notes], "folder": os.path.dirname(PYTHON)})
        self.refused("No program with that name", "other")
        os.remove(self.settings)
        self.refused("No program with that name")

    def test_what_an_entry_may_say(self):
        batch = self.write("run.cmd", "echo")
        for reason, entry in (
                ("only command, args and cwd", self.entry("new", env={"KEY": "x"})),
                ("only programs on this computer", self.entry("new", type="http")),
                ("only command, args and cwd", {"url": "https://example.com"}),
                ("only command, args and cwd", "python"),
                ("plain text", {}), ("plain text", {"command": PYTHON, "args": "x"}),
                ("plain text", {"command": PYTHON, "args": ["a\nb"]}),
                (".exe", {"command": batch}), (".exe", {"command": "npx"}),
                ("full path that exists", {"command": "python.exe"}),
                ("full path that exists", {"command": self.top + "\\no.exe"}),
                ("full path that exists", self.entry("new", cwd=self.top + "\\no")),
                ("password or key", {"command": PYTHON, "args": ["ghp_" + "a" * 36]})):
            self.list(toy=entry)
            with self.subTest(str(entry)[:60]):
                self.refused(reason)
        self.list(**{"Bad name": self.entry("new")})
        self.refused("lower-case", "Bad name")

    def test_another_computer_is_never_contacted(self):
        with mock.patch.object(os.path, "isfile") as looked:
            for path in (r"\\server\share\a.exe", "//server/share/a.exe", r"\\?\C:\a.exe"):
                self.list(toy={"command": path, "cwd": self.top})
                self.refused("full path that exists")
        looked.assert_not_called()

    def test_a_damaged_file(self):
        for data in ("{", "[]", "[" * 100_000, b"\xff\xfe", " " * 1_000_001):
            self.write("nova_programs.json", data)
            with self.assertRaisesRegex(ToolRefused, "can't be read"):
                Programs(self.settings, self.record)
        self.write("nova_programs.json", '{"mcpServers": []}')
        with self.assertRaisesRegex(ToolRefused, "by name"):
            Programs(self.settings, self.record)

    def test_a_review_holds_for_one_exact_command(self):
        Programs(self.settings, self.record).accept("toy", TOOLS)
        self.assertEqual(Programs(self.settings, self.record).reviewed("toy"), TOOLS)
        self.list(toy=self.entry("old"))
        with self.assertRaisesRegex(ToolRefused, "command has changed"):
            Programs(self.settings, self.record).reviewed("toy")

    def test_reviews_of_two_programs_made_at_once(self):
        self.list(toy=self.entry("new"), two=self.entry("old"))
        first, second = (Programs(self.settings, self.record) for _ in range(2))
        first.accept("toy", TOOLS)
        second.accept("two", TOOLS[:1])
        found = Programs(self.settings, self.record)
        self.assertEqual((found.reviewed("toy"), found.reviewed("two")), (TOOLS, TOOLS[:1]))
        self.assertEqual([n for n in os.listdir(self.top) if n.endswith(".tmp")], [])


class TestWorkflow(ProgramBase):
    EVERY = ["tool:inspect_program", "tool:accept_program", "tool:reviewed_tools",
             "tool:call_program", "agent:connector"]

    def setUp(self):
        super().setUp()
        self.log = TaskLog(os.path.join(self.top, "tasks.db"))
        self.addCleanup(self.log.close)

    def go(self, workflow, task_input, answer=COUNT, allow=lambda n: True, missing=None,
           during=None):
        self.asked, self.local = [], Scripted()
        self.local.answers = [answer]
        programs, registry = Programs(self.settings, self.record), ToolRegistry()
        for tool in (InspectProgram, AcceptProgram, ReviewedTools, CallProgram):
            registry.register(tool(programs))
        registry.seal()

        def ask(request):
            self.asked.append(request.text())
            if during:
                during()
            return allow(len(self.asked))
        authority = ContextAuthority({"me": [p for p in self.EVERY if p != missing]})
        runtime = NovaRuntime(ProviderRouter({"ollama": self.local}), authority=authority,
                              task_log=self.log, tools=registry, ask=ask)
        return runtime.execute(Task("t1", workflow, task_input, {}), authority.issue("me"))

    def connect(self, **more):
        return self.go("connect-program", {"program": "toy"}, **more)

    def use(self, answer=COUNT, request="How many notes?", **more):
        return self.go("use-program", {"program": "toy", "request": request}, answer, **more)

    def test_connect_shows_everything_and_then_remembers_it(self):
        result = self.connect()
        self.assertEqual(result.output["tools"], ("add_note", "count_notes"),
                         result.error_message)
        self.assertEqual(len(self.asked), 2)
        for text in self.asked:
            self.assertIn(PYTHON, text)
            self.assertIn("can do anything on this computer that you can", text)
        for shown in ("TOOL add_note (NEW)", "Saves a new note.", "The text of the note",
                      '"enum": ["red", "blue"]', '"readOnlyHint": true'):
            self.assertIn(shown, self.asked[1])
        self.assertEqual(self.said("NOTE "), [])
        self.assertIsNone(self.connect().output["tools"])
        self.assertEqual(len(self.asked), 1)

    def test_a_no_at_each_question(self):
        self.assertEqual(self.connect(allow=lambda n: False).error_code, "APPROVAL_DENIED")
        self.assertEqual(self.said("ENV "), [])
        self.assertEqual(self.connect(allow=lambda n: n == 1).error_code, "APPROVAL_DENIED")
        self.assertFalse(os.path.exists(self.record))
        self.connect()
        before = len(self.said("ENV "))
        self.assertEqual(self.use(allow=lambda n: False).error_code, "APPROVAL_DENIED")
        self.assertEqual(len(self.said("ENV ")), before)

    def test_using_a_tool_asks_every_time_and_shows_the_exact_input(self):
        self.connect()
        for _ in range(2):
            result = self.use(ADD, "Save a note: BUY zebra-milk")
            self.assertTrue(result.output["worked"], result.error_message)
            self.assertEqual(len(self.asked), 1)
            self.assertIn('TOOL add_note\n', self.asked[0])
            self.assertIn('  text = "buy zebra-milk"', self.asked[0])
            self.assertIn(PYTHON, self.asked[0])
            self.assertIn("Saves a new note.", self.asked[0])
            self.assertNotIn("CHECK THIS", self.asked[0])
        self.assertEqual(self.said("NOTE "), ["buy zebra-milk"] * 2)

    def test_values_the_model_made_up(self):
        self.connect()
        added = 'TOOL: add_note\nINPUT: {"text": "milk", "color": "red"}'
        self.assertTrue(self.use(added, "Save a note: milk").success)
        self.assertNotIn("color =", self.asked[0])
        self.assertIn("doesn't say what 'text'", self.use(added, "Save a note").error_message)
        self.assertEqual(self.asked, [])

    def test_a_choice_the_model_made_is_pointed_out(self):
        paint = {"name": "count_notes", "inputSchema": {"properties": {
            "color": {"enum": ["red", "blue"]}}, "required": ["color"]}}
        Programs(self.settings, self.record).accept("toy", [paint])
        self.use('TOOL: count_notes\nINPUT: {"color": "red"}', "Paint it",
                 allow=lambda n: False)
        self.assertIn('color = "red"\n    ^ CHECK THIS', self.asked[0])

    def test_the_model_never_sees_a_result(self):
        self.connect()
        self.assertIn("4417", self.use().output["text"])
        self.assertEqual(len(self.local.sent), 1)

    def test_changed_tools_stop_it(self):
        self.connect()
        with open(self.record) as file:
            record = json.load(file)
        self.list(toy=self.entry("changed"))
        record["toy"]["entry"]["command"][2] = "changed"
        self.write("nova_programs_reviewed.json", json.dumps(record))
        result = self.use()
        self.assertIn("tools have changed since you reviewed them", result.error_message)
        self.assertNotIn("tools/call", self.said("GOT "))
        self.connect(allow=lambda n: n == 1)
        self.assertIn("TOOL count_notes (CHANGED)", self.asked[1])
        self.assertIn("TOOL add_note\n", self.asked[1])

    def test_a_removed_tool_is_shown(self):
        extra = {"name": "zap", "inputSchema": {}}
        Programs(self.settings, self.record).accept("toy", TOOLS + [extra])
        self.connect(allow=lambda n: n == 1)
        self.assertIn("TOOL zap (REMOVED)", self.asked[1])

    def test_files_changed_during_the_question_do_not_matter(self):
        self.connect()
        os.remove(self.notes)
        result = self.use(during=lambda: self.list(toy=self.entry("flood")))
        self.assertTrue(result.success, result.error_message)

    def test_the_log_holds_no_messages_or_tools(self):
        self.connect()
        self.use(ADD, "Save a note: buy zebra-milk")
        rows = json.dumps([r["payload"] for r in self.log._store.q("SELECT payload FROM audit")])
        for step in ("inspect_program", "accept_program", "call_program", "connector"):
            self.assertIn(step, rows)
        for text in ("zebra", "Saved.", "count_notes", "mcp_program.py"):
            self.assertNotIn(text, rows)

    def test_too_much_to_review(self):
        with mock.patch("nova_intelligence.orchestration.programs.MAX_SHOWN_CHARACTERS", 500):
            self.assertIn("anyone could review", self.connect().error_message)
        self.assertEqual(len(self.asked), 1)

    def test_nobody_is_asked_about_what_is_refused(self):
        self.assertIn("not been reviewed", self.use().error_message)
        self.assertEqual(self.local.sent, [])
        self.connect()
        self.assertIn("accepted no tool", self.use("TOOL: other\nINPUT: {}").error_message)
        for answer in ("TOOL: other\nINPUT: {}", "TOOL: add_note\nINPUT: {}",
                       'TOOL: count_notes\nINPUT: {"x": "notes"}', "TOOL: none", "Hello"):
            self.assertFalse(self.use(answer).success)
            self.assertEqual(self.asked, [], answer)

    def test_each_permission_is_needed(self):
        self.connect()
        for missing in self.EVERY:
            run = self.connect if missing in self.EVERY[:2] else self.use
            self.assertEqual(run(missing=missing).error_code, "PERMISSION_DENIED", missing)
            self.assertEqual(self.asked, [])

    def test_the_input_is_exact(self):
        for workflow, given in (("connect-program", {}), ("use-program", {"program": "toy"}),
                                ("connect-program", {"program": "toy", "x": 1}),
                                ("use-program", {"program": "toy", "request": "a", "x": 1}),
                                ("use-program", {"program": "toy", "request": " "})):
            self.assertEqual(self.go(workflow, given).error_code, "WORKFLOW_FAILED")


class TestCommand(ProgramBase):
    def run_nova(self, *args, answer=COUNT, typed=lambda code: code):
        provider, self.prompts = Scripted(), []
        provider.answers = [answer]

        def ask(prompt):
            self.prompts.append(prompt)
            return typed(prompt.split()[1])
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = nova.main([*args, "--data", self.top], ask, provider)
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def test_list_connect_and_use(self):
        self.assertEqual(self.run_nova("--connect"), 0)
        self.assertIn("toy: Its tools have not been reviewed", self.out)
        self.assertEqual(self.run_nova("--connect", "toy"), 0, self.out + self.err)
        self.assertIn("Accepted: add_note, count_notes", self.out)
        self.assertEqual(self.run_nova("--connect"), 0)
        self.assertIn("toy: ready, 2 tools", self.out)
        self.assertEqual(self.run_nova("--use", "toy", "How many notes?"), 0, self.err)
        self.assertIn("4417 notes", self.out)
        self.assertNotIn("\x1b", self.out)
        self.assertIn("NOVA has not checked it", self.out)

    def test_only_the_code_starts_a_program(self):
        for text in ("", "y", "yes"):
            self.assertEqual(self.run_nova("--connect", "toy", typed=lambda code: text), 1)
        self.assertEqual(self.said("ENV "), [])

    def test_a_tool_that_failed(self):
        self.list(toy=self.entry("fails"))
        self.run_nova("--connect", "toy")
        self.assertEqual(self.run_nova("--use", "toy", "How many notes?"), 1)
        self.assertIn("says this did not work", self.out)

    def test_wrong_use(self):
        for args in (("--connect", "toy", "a request"), ("--use", "toy", " "),
                     ("--use", "toy", "x" * 1001)):
            self.assertEqual(self.run_nova(*args), 2, args)
        self.assertEqual(self.prompts, [])
        os.remove(self.settings)
        self.assertEqual(self.run_nova("--connect"), 0)
        self.assertIn("No programs are listed in", self.out)


if __name__ == "__main__":
    unittest.main()
