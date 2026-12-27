"""NOVA runs only listed commands, only as approved, and Windows keeps them from changing
anything. Every trap here is first shown to work without NOVA's walls."""
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from nova_intelligence import NovaRuntime
from nova_intelligence import __main__ as nova
from nova_intelligence.orchestration import (ContextAuthority, RunCommand, Task, ToolRefused,
                                             ToolRegistry, commands)
from nova_intelligence.orchestration.command_list import (COMMANDS, GIT, GIT_VARIABLES,
                                                          arguments, value_for)
from nova_intelligence.orchestration.sandbox import Outcome
from nova_intelligence.providers import ProviderRouter
from tests.test_files import FileBase
from tests.test_task_log import LogBase
from tests.test_workflows import CloudScripted, Scripted

WINDOWS = unittest.skipUnless(os.name == "nt", "Windows holds the commands back")
PYTHON = os.path.join(sys.base_prefix, "python.exe")


def git_path():
    try:
        return commands.program_path(GIT)
    except (ToolRefused, ImportError):
        return None


NEEDS_GIT = unittest.skipUnless(os.name == "nt" and git_path(), "needs Git for Windows")


def waiting(text):
    """How many running programs have this in their command line."""
    command = ("@(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object {{ "
               "$_.CommandLine -and $_.CommandLine.Contains('{}') }}).Count".format(text))
    return int(subprocess.run(["powershell", "-NoProfile", "-Command", command], timeout=60,
                              capture_output=True, text=True, check=True).stdout)


class Listener:
    """Notices whether anything connects to it."""

    def __enter__(self):
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(5)
        self.port = self.server.getsockname()[1]
        return self

    def __exit__(self, *_error):
        self.server.close()

    def reached(self, seconds=0.5):
        self.server.settimeout(seconds)
        try:
            self.server.accept()[0].close()
            return True
        except socket.timeout:
            return False


class TestList(unittest.TestCase):
    """Reviewing this list is reviewing what can run, so a change must be made twice."""

    def test_git_only_looks(self):
        self.assertEqual({c.text[0] for c in COMMANDS.values() if c.program == GIT},
                         {"status", "diff", "log", "show", "branch"})
        # With a name after it, git branch would make a branch.
        self.assertEqual(COMMANDS["git_branches"].text, ("branch", "--all", "--verbose"))

    def test_powershell_only_looks(self):
        used = set()
        for command in COMMANDS.values():
            if command.program != GIT:
                used |= set(re.findall(r"[A-Z][a-z]+-[A-Z]\w+", command.text[0]))
                self.assertNotRegex(command.text[0], r"[&`]|;(?!e=)|::(?!GetDrives|Round)")
        self.assertEqual(used, {
            "Get-CimInstance", "Get-NetTCPConnection", "Get-Process", "Get-Service",
            "Where-Object", "Select-Object", "Sort-Object", "Format-Table", "Format-List"})

    def test_values(self):
        for name, value, wanted in (
                ("git_log", "", "10"), ("git_log", "50", "50"), ("git_log", "51", None),
                ("git_log", "0", None), ("git_log", "5\n", None), ("git_log", "-5", None),
                ("git_log", "\u0665", None), ("git_show", "", "HEAD"),
                ("git_show", "HEAD~2", "HEAD~2"), ("git_show", "a54cc98", "a54cc98"),
                ("git_show", "--output=x", None), ("git_show", "HEAD:secret.txt", None),
                ("git_show", "HEAD x", None), ("processes", "5; calc", None),
                ("memory", "", ""), ("memory", "5", None), ("git_push", "", None),
                ("", "", None)):
            with self.subTest(name=name, value=value):
                self.assertEqual(value_for(name, value), wanted)

    def test_a_value_is_one_whole_argument(self):
        self.assertEqual(arguments("git_log", "7", "C:\\x").count("--max-count=7"), 1)
        self.assertIn("-First 7 Name", arguments("processes", "7", "C:\\x")[-1])
        for name in COMMANDS:
            self.assertNotIn("{}", " ".join(arguments(name, value_for(name, ""), "C:\\x")))


@WINDOWS
class TestWalls(unittest.TestCase):
    """What Windows stops, whatever the command. The same code runs outside first."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = os.path.realpath(tmp.name)

    def both(self, code):
        """Run code held back and then normally, so nothing is remembered from the first."""
        code = "try:\n" + "".join("    {}\n".format(line) for line in code.splitlines()
                                  ) + "except OSError as e: print('stopped', e.winerror or e.errno)"
        command = [PYTHON, "-I", "-c", code]
        held = commands.launch(command).output.decode().strip()
        free = subprocess.run(command, capture_output=True, text=True, timeout=30).stdout.strip()
        return held, free

    def test_files(self):
        path = os.path.join(self.top, "a.txt")
        with open(path, "w") as f:
            f.write("mine")
        for code in ("open({!r}, 'a').write('x')", "import os; os.replace({0!r}, {0!r} + '2')",
                     "import os; os.chmod({!r}, 0o400)"):
            held, free = self.both(code.format(path) + "\nprint('done')")
            self.assertRegex(held, "^stopped (5|13)$", code)  # both mean access denied
            self.assertEqual(free, "done")
            for name in os.listdir(self.top):  # put back what the free run did
                os.chmod(os.path.join(self.top, name), 0o600)
                os.replace(os.path.join(self.top, name), path)
        new = os.path.join(self.top, "new.txt")
        held, free = self.both("open({!r}, 'x').close()\nprint('done')".format(new))
        self.assertEqual((held, free), ("stopped 13", "done"))

    def test_settings(self):
        key = "Software\\NovaTest" + uuid.uuid4().hex
        self.assertEqual(self.both(
            "import winreg\nwinreg.CreateKey(winreg.HKEY_CURRENT_USER, {0!r}).Close()\n"
            "winreg.DeleteKey(winreg.HKEY_CURRENT_USER, {0!r})\nprint('done')".format(key)),
            ("stopped 5", "done"))

    def test_programs(self):
        code = ("import subprocess\nprint(subprocess.run([{!r}, '-c', 'print(7)'], "
                "capture_output=True, text=True).stdout.strip())".format(PYTHON))
        held, free = self.both(code)
        self.assertEqual(free, "7")
        self.assertRegex(held, r"^stopped \d+$")

    def test_other_programs_can_not_be_ended(self):
        with subprocess.Popen([PYTHON, "-c", "input()"], stdin=subprocess.PIPE) as victim:
            held, free = self.both("import os\nos.kill({}, 9)\nprint('done')".format(victim.pid))
            self.assertEqual((held, free), ("stopped 5", "done"))
            self.assertEqual(victim.wait(10), 9)

    def test_network_shares(self):
        # Opening one would offer the server the user's Windows login.
        for start in ("\\\\", "\\\\?\\UNC\\", "\\\\.\\Global\\UNC\\",
                      "\\\\?\\GLOBALROOT\\Device\\Mup\\", "\\\\?\\GLOBALROOT\\??\\UNC\\"):
            held, free = self.both("import os\nos.listdir({!r})".format(
                start + "127.0.0.1\\" + uuid.uuid4().hex))
            self.assertEqual(held, "stopped 3", start)  # the path itself isn't found
            self.assertNotEqual(free, "stopped 3", start)

    def test_web_folders(self):
        code = "import os\nos.listdir({!r})"
        with Listener() as server:
            path = "\\\\127.0.0.1@{}\\".format(server.port)
            held = commands.launch([PYTHON, "-I", "-c", code.format(path + uuid.uuid4().hex)])
            self.assertNotEqual(held.exit_code, 0)
            self.assertFalse(server.reached())
            subprocess.run([PYTHON, "-I", "-c", code.format(path + uuid.uuid4().hex)],
                           capture_output=True, timeout=60)
            if not server.reached():
                self.skipTest("this computer's web folder service is off")

    def test_local_drives_still_work(self):
        self.assertEqual(self.both("import os\nprint(len(os.listdir({!r})) >= 0, "
                                   "open('NUL').read() == '')".format(self.top)),
                         ("True True", "True True"))

    def test_novas_own_environment_stays_private(self):
        with mock.patch.dict(os.environ, NOVA_KEY="zebra", GIT_DIR="C:\\x", GIT_PAGER="calc"):
            seen = json.loads(commands.launch([PYTHON, "-I", "-c", (
                "import os, json; print(json.dumps(dict(os.environ)))")]).output)
        self.assertLessEqual(set(seen) - set(GIT_VARIABLES),
                             {"SYSTEMROOT", "USERPROFILE", "TEMP", "TMP"})

    def test_privileges_are_gone(self):
        out = commands.launch([os.path.join(os.environ["SystemRoot"], "System32", "whoami.exe"),
                               "/priv", "/fo", "csv", "/nh"]).output.decode()
        self.assertEqual(re.findall(r'"(Se\w+)"', out), ["SeChangeNotifyPrivilege"])

    def test_limits(self):
        self.assertEqual(commands.launch(
            [PYTHON, "-I", "-c", "while True: pass"], seconds=1).stopped, "time")
        found = commands.launch([PYTHON, "-I", "-c", "while True: print('x' * 9999)"])
        self.assertEqual((found.stopped, len(found.output)), ("output", 64 << 10))
        self.assertIn(b"MemoryError", commands.launch(
            [PYTHON, "-I", "-c", "bytearray(600 << 20)"]).output)

    def test_not_started_unless_windows_confirms(self):
        path = os.path.join(self.top, "ran")
        command = [PYTHON, "-I", "-c", "open(r'{}', 'w')".format(path)]
        api = dict(commands._api())
        real = commands._low_token

        def normal_trust():
            token = real()
            sid = commands.ctypes.c_void_p()
            api["ConvertStringSidToSidW"]("S-1-16-8192", commands.ctypes.byref(sid))
            api["CloseHandle"](token)
            own = commands.wintypes.HANDLE()
            api["OpenProcessToken"](commands.wintypes.HANDLE(-1), 0xF01FF,
                                    commands.ctypes.byref(own))
            return own
        with mock.patch.object(commands, "_low_token", normal_trust):
            with self.assertRaisesRegex(ToolRefused, "did not hold"):
                commands.launch(command)
        without_job = commands.attribute_list
        with mock.patch.object(commands, "attribute_list", lambda a: without_job(a[:1])):
            with self.assertRaisesRegex(ToolRefused, "did not hold"):
                commands.launch(command)
        for name in ("NtCreateDirectoryObject", "NtSetInformationProcess"):
            windows = mock.Mock(wraps=commands.ctypes.WinDLL("ntdll"))
            getattr(windows, name).side_effect = lambda *a: -1
            with mock.patch.object(commands.ctypes, "WinDLL", return_value=windows):
                with self.assertRaisesRegex(ToolRefused, "hide the network"):
                    commands.launch(command)
        self.assertFalse(os.path.exists(path))
        # Nor is one left waiting, even one that never got into the job.
        self.assertEqual(waiting(path), 0)


class GitBase(FileBase):
    def setUp(self):
        super().setUp()
        self.git("init", "-q", "-b", "main")
        self.git("add", ".")
        self.git("commit", "-qm", "first")
        self.write("docs/notes.txt", "zebra changed\n")

    def git(self, *args):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "NUL"}
        return subprocess.run([git_path(), "-C", self.folder, "-c", "user.name=Ann", "-c",
                               "user.email=ann@example.com", *args], env=env, check=True,
                              capture_output=True, text=True, timeout=30).stdout.strip()

    def look(self, name, value=""):
        tool = RunCommand(self.folder)
        return tool.run(tool.check({"command": name, "value": value}))


@NEEDS_GIT
class TestGit(GitBase):
    def test_every_git_command(self):
        for name, words in (("git_status", "modified:   notes.txt"),
                            ("git_diff", "+zebra changed"), ("git_log", "Ann  first"),
                            ("git_show", "+Garden notes"), ("git_branches", "* main")):
            found = self.look(name)
            self.assertTrue(found["worked"] and found["complete"], found)
            self.assertIn(words, found["output"])

    def test_nothing_in_the_project_changes(self):
        def state():
            return {os.path.join(d, f): (os.stat(os.path.join(d, f)).st_mtime_ns,
                                         os.path.getsize(os.path.join(d, f)))
                    for d, _, names in os.walk(self.folder) for f in names}
        before = state()
        for name, command in COMMANDS.items():
            if command.program == GIT:
                self.look(name)
        self.assertEqual(state(), before)

    def traps(self):
        """A project whose settings start programs, which each add a word to a file."""
        mark = os.path.join(self.top, "mark").replace("\\", "/")

        def trap(word):
            return "echo {} >> '{}'; cat".format(word, mark)
        self.write("docs/.gitattributes", "*.txt filter=x diff=x\n")
        for key, word in (("filter.x.clean", "clean"), ("core.fsmonitor", "monitor"),
                          ("diff.external", "external"), ("diff.x.textconv", "convert")):
            self.git("config", key, trap(word))

        def sprung():
            try:
                with open(mark) as f:
                    return set(f.read().split())
            except FileNotFoundError:
                return set()
        return sprung

    def test_a_hostile_project_starts_nothing(self):
        sprung = self.traps()
        for name, command in COMMANDS.items():
            if command.program == GIT:
                self.look(name)
        # Switched off as well, not only stopped by Windows.
        self.assertIn("core.fsmonitor=false", arguments("git_status", "", "x"))
        for args in (["status"], ["diff"], ["show", "--textconv"]):  # Windows' wall alone
            commands.launch([git_path(), "-C", self.folder] + args)
        self.assertEqual(sprung(), set())
        for args in (["status"], ["diff"], ["show", "--textconv"], ["diff", "--no-ext-diff"]):
            subprocess.run([git_path(), "-C", self.folder] + args, capture_output=True,
                           timeout=30)
        self.assertEqual(sprung(), {"clean", "monitor", "external", "convert"})

    def test_a_missing_part_is_not_fetched(self):
        blob = self.git("rev-parse", "HEAD:notes.txt")
        path = os.path.join(self.folder, ".git", "objects", blob[:2], blob[2:])
        os.chmod(path, 0o600)
        os.remove(path)
        with Listener() as server:
            url = "git://127.0.0.1:{}/x".format(server.port)
            for key, value in (("remote.origin.url", url), ("remote.origin.promisor", "true"),
                               ("extensions.partialClone", "origin"),
                               ("core.repositoryformatversion", "1"),
                               ("protocol.git.allow", "always")):
                self.git("config", key, value)
            self.assertFalse(self.look("git_show")["worked"])
            self.assertFalse(server.reached())
            free = subprocess.Popen([git_path(), "-C", self.folder, "show"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.assertTrue(server.reached(10))  # the trap does work
        free.wait(20)

    def test_a_project_can_not_send_git_to_another_computer(self):
        with Listener() as server:
            def trap():
                self.write("docs/.git/config", "[include]\n\tpath = //127.0.0.1@{}/{}\n".format(
                    server.port, uuid.uuid4().hex))
            trap()
            self.look("git_log")
            self.assertFalse(server.reached())
            trap()
            subprocess.run([git_path(), "-C", self.folder, "log"], capture_output=True,
                           timeout=60)
            if not server.reached():
                self.skipTest("this computer's web folder service is off")

    def test_the_project_must_have_its_own_git_folder(self):
        for folder in (os.path.join(self.folder, "sub"), self.top):
            os.makedirs(folder, exist_ok=True)
            with self.assertRaisesRegex(ToolRefused, "not the top folder"):
                RunCommand(folder).check({"command": "git_log", "value": ""})
        self.write("docs/sub/.git", "gitdir: //server/share")
        with self.assertRaisesRegex(ToolRefused, "not an ordinary folder"):
            RunCommand(os.path.join(self.folder, "sub")).check(
                {"command": "git_log", "value": ""})
        linked = os.path.join(self.top, "linked")
        os.mkdir(linked)
        subprocess.run(["cmd", "/c", "mklink", "/J", os.path.join(linked, ".git"),
                        os.path.join(self.folder, ".git")], check=True, capture_output=True)
        with self.assertRaisesRegex(ToolRefused, "not an ordinary folder"):
            RunCommand(linked).check({"command": "git_log", "value": ""})

    def test_swapped_after_approval(self):
        tool = RunCommand(self.folder)
        args = tool.check({"command": "git_log", "value": ""})
        os.rename(os.path.join(self.folder, ".git"), os.path.join(self.top, "moved"))
        with self.assertRaisesRegex(ToolRefused, "not the top folder"):
            tool.run(args)

    def test_a_secret_is_not_shown(self):
        self.write("docs/notes.txt", "api_key = 'abcdefgh12345678'\n")
        with self.assertRaisesRegex(ToolRefused, "password or key"):
            self.look("git_diff")

    def test_a_planted_git_is_not_used(self):
        self.write("docs/git.exe", "not a program")
        with mock.patch.dict(os.environ, PATH=self.folder):
            self.assertTrue(self.look("git_log")["worked"])


@WINDOWS
class TestTool(FileBase):
    def setUp(self):
        super().setUp()
        self.tool = RunCommand(self.folder)

    def test_every_windows_command(self):
        for name, words in (("disk_space", "Free GB"), ("memory", "Memory GB"),
                            ("processes", "Memory MB"), ("system_info", "Caption"),
                            ("services", "DisplayName"), ("ports", "LocalPort")):
            found = self.tool.run(self.tool.check({"command": name, "value": ""}))
            self.assertTrue(found["worked"], found)
            self.assertIn(words, found["output"])

    def test_only_listed_commands(self):
        for args in ({"command": "git_push", "value": ""}, {"command": "", "value": ""},
                     {"command": "memory", "value": "; calc"}):
            with self.assertRaisesRegex(ToolRefused, "not one of"):
                self.tool.check(args)

    def test_the_exact_command_is_shown(self):
        args = {"command": "processes", "value": "7"}
        shown = self.tool.preview(args)
        self.assertEqual(shown[-1].strip(), subprocess.list2cmdline(self.tool._command(args)))
        self.assertIn("-First 7 ", shown[-1])

    def test_folders_that_are_too_wide(self):
        with self.assertRaises(ValueError):
            RunCommand(os.path.expanduser("~"))

    def test_results(self):
        for outcome, wanted in (
                (Outcome(b"a  \r\nb\xff\n", 0, None),
                 {"output": "a\nb\ufffd", "worked": True, "complete": True}),
                (Outcome(b"bad", 1, None), {"output": "bad", "worked": False, "complete": True}),
                (Outcome(b"cut", 1, "output"),
                 {"output": "cut", "worked": True, "complete": False})):
            with mock.patch.object(commands, "launch", return_value=outcome):
                self.assertEqual(self.tool.run({"command": "memory", "value": ""}), wanted)
        with mock.patch.object(commands, "launch", return_value=Outcome(b"x", 1, "time")):
            with self.assertRaisesRegex(ToolRefused, "20 seconds"):
                self.tool.run({"command": "memory", "value": ""})
        with mock.patch.object(commands, "launch", side_effect=OSError):
            with self.assertRaisesRegex(ToolRefused, "not run"):
                self.tool.run({"command": "memory", "value": ""})

    def test_other_systems(self):
        with mock.patch.object(commands.os, "name", "posix"):
            with self.assertRaisesRegex(ToolRefused, "Windows"):
                self.tool.check({"command": "memory", "value": ""})


SHOWN = {"output": "12 GB", "worked": True, "complete": True}


@WINDOWS
class TestWorkflow(LogBase, FileBase):
    def setUp(self):
        LogBase.setUp(self)
        self.log = self.open()
        FileBase.setUp(self)
        self.local, self.cloud, self.asked, self.ran = Scripted(), CloudScripted(), [], []
        every = ["agent:operator", "tool:run_command", "llm:cloud"]
        self.authority = ContextAuthority({"all": every, **{
            "no " + p: [q for q in every if q != p] for p in every}})

    def go(self, answer="COMMAND: processes\nVALUE: 5", allow=True, who="all", **task_input):
        self.local.answers = [answer]
        tool = RunCommand(self.folder)
        tool.run = lambda args: self.ran.append(args) or dict(SHOWN)
        registry = ToolRegistry()
        registry.register(tool)
        registry.seal()

        def ask(request):
            self.asked.append(request)
            return allow
        runtime = NovaRuntime(ProviderRouter({"ollama": self.local, "cloud": self.cloud},
                                             "ollama"),
                              authority=self.authority, task_log=self.log, tools=registry,
                              ask=ask)
        return runtime.execute(Task("t1", "operate", task_input or {"request": "zebra?"}, {}),
                               self.authority.issue(who))

    def test_runs_exactly_what_was_approved(self):
        result = self.go()
        self.assertTrue(result.success, result.error_message)
        self.assertEqual(self.ran, [{"command": "processes", "value": "5"}])
        self.assertIn("-First 5 ", self.asked[0].text())
        self.assertEqual(dict(result.output), {**SHOWN, "command": "processes", "value": "5"})
        self.assertEqual(len(self.local.sent), 1)  # the model never sees the result

    def test_a_no_runs_nothing(self):
        self.assertEqual(self.go(allow=False).error_code, "APPROVAL_DENIED")
        self.assertEqual(self.ran, [])

    def test_both_permissions_are_needed_before_anything_starts(self):
        for missing in ("agent:operator", "tool:run_command"):
            self.assertEqual(self.go(who="no " + missing).error_code, "PERMISSION_DENIED")
        self.assertEqual((self.asked, self.local.sent), ([], []))

    def test_what_the_model_may_say(self):
        for answer, code in (
                ("COMMAND: none\nVALUE: none", "NO_COMMAND_FITS"),
                ("COMMAND: git_push\nVALUE: none", "NO_COMMAND_FITS"),
                ("COMMAND: git_reset\nVALUE: --hard", "NO_COMMAND_FITS"),
                ("COMMAND: processes\nVALUE: 5;calc", "COMMAND_NOT_ALLOWED"),
                ("COMMAND: git_show\nVALUE: --output=x", "COMMAND_NOT_ALLOWED"),
                ("COMMAND: processes 5; calc", "COMMAND_UNREADABLE"),
                ("COMMAND: memory\nVALUE: none\nCOMMAND: ports", "COMMAND_UNREADABLE"),
                ("Run `git push`.", "COMMAND_UNREADABLE")):
            with self.subTest(answer):
                self.assertEqual(self.go(answer).error_code, code)
        self.assertEqual((self.asked, self.ran), ([], []))

    def test_harmless_differences_in_form(self):
        for answer, value in (("COMMAND: processes", "10"), ("\nCOMMAND: processes\nVALUE:", "10"),
                              ("COMMAND: processes \nVALUE: none\n", "10")):
            self.assertTrue(self.go(answer).success, answer)
            self.assertEqual(self.ran.pop(), {"command": "processes", "value": value})
        self.assertTrue(self.go("COMMAND: memory\nVALUE: 7").success)
        self.assertEqual(self.ran.pop(), {"command": "memory", "value": ""})

    def test_the_input_is_exact_and_stays_local(self):
        for task_input in ({"request": "x", "provider": "cloud"}, {"material": "x"},
                           {"request": "x", "command": "memory"}):
            self.assertFalse(self.go(**task_input).success)
        self.assertEqual((self.asked, self.local.sent, self.cloud.sent), ([], [], []))

    def test_the_log_holds_no_text(self):
        self.go()
        rows = json.dumps([r["payload"] for r in self.log._store.q("SELECT payload FROM audit")])
        self.assertIn("tool:run_command", rows)
        self.assertNotIn("zebra", rows)
        self.assertNotIn("12 GB", rows)


@NEEDS_GIT
class TestCommand(GitBase):
    def run_nova(self, answer="COMMAND: git_status\nVALUE: none", typed=lambda code: code,
                 request="What changed?", extra=()):
        provider, self.prompts = Scripted(), []
        provider.answers = [answer]

        def ask(prompt):
            self.prompts.append(prompt)
            return typed(prompt.split()[1])
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = nova.main([request, "--operate", "--folder", self.folder, "--data",
                              self.top, *extra], ask, provider)
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def test_for_real(self):
        self.assertEqual(self.run_nova(), 0, self.err)
        self.assertIn("modified:   notes.txt", self.out)
        self.assertIn("Git's own output", self.out)
        self.assertEqual(len(self.prompts), 1)

    def test_anything_but_the_code_runs_nothing(self):
        for typed in ("", "y"):
            self.assertEqual(self.run_nova(typed=lambda c: typed), 1)
            self.assertNotIn("notes.txt", self.out)

    def test_a_command_that_failed_says_so(self):
        self.assertEqual(self.run_nova("COMMAND: git_show\nVALUE: abcdef12"), 1)
        self.assertIn("reported a problem", self.out)

    def test_no_command_fits(self):
        self.assertEqual(self.run_nova("COMMAND: git_push\nVALUE: none"), 1)
        self.assertIn("None of NOVA's commands does that", self.out)
        self.assertEqual(self.prompts, [])

    def test_bad_input_is_refused_first(self):
        self.assertEqual(self.run_nova(extra=("--folder", self.top)), 2)
        self.assertEqual(self.run_nova(request=" "), 2)
        self.assertEqual(self.prompts, [])

    def test_hidden_characters_are_removed(self):
        with mock.patch.object(commands, "launch", return_value=Outcome(b"a\x1b[2Jb", 0, None)):
            self.assertEqual(self.run_nova(), 0)
        self.assertIn("a[2Jb", self.out)


if __name__ == "__main__":
    unittest.main()
