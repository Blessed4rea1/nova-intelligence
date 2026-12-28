"""No key may reach the repository, NOVA's records, an error message or another program."""
import ast
import io
import os
import subprocess
import sys
import tempfile
import traceback
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import nova_intelligence
from nova_intelligence import key_check
from nova_intelligence.cie.engine import CIE
from nova_intelligence.orchestration import sandbox, web
from nova_intelligence.providers import NVIDIAProvider, ProviderError
from tests.test_attacks import ATTACKS, AttackBase

ROOT = Path(__file__).resolve().parents[1]
KEY = "nvapi-" + "Zq7" * 10  # in two parts, so that this file holds nothing like a key
HELLO = [{"role": "user", "content": "hi"}]


@unittest.skipUnless(os.name == "nt", "it uses Git where Windows installs it")
class TestKeyCheck(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.project, self.data = self.top / "project", self.top / "data"
        self.project.mkdir()
        self.data.mkdir()
        self.git("init", "-q")

    def git(self, *args):
        subprocess.run([key_check.program_path(key_check.GIT), "-C", str(self.project), "-c",
                        "user.name=t", "-c", "user.email=t@example.com", *args], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def save(self, name, text, message="work"):
        path = self.project / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def check(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = key_check.main([str(self.project), "--data", str(self.data), *args])
        self.out, self.err = out.getvalue(), err.getvalue()
        self.assertNotIn(KEY, self.out + self.err)  # it must not show what it finds
        return code

    def test_a_clean_project(self):
        self.save("a.py", "key = os.environ['NVIDIA_API_KEY']\n")
        self.assertEqual(self.check(), 0, self.out + self.err)
        self.assertIn("Found no key", self.out)

    def test_a_key_that_was_deleted_is_still_found(self):
        self.save("a.py", "one\nx = '{}'\n".format(KEY))
        self.save("a.py", "one\n")
        self.assertEqual(self.check(), 1)
        self.assertRegex(self.out, r"password: a\.py in Git, blob \w{10}, line 2\n")
        self.assertIn("Replace a real key at once", self.out)

    def test_on_another_branch_and_in_a_message(self):
        self.save("a.py", "one\n")
        self.git("switch", "-q", "-c", "other")
        self.save("b.py", KEY)
        self.git("switch", "-q", "-")
        self.save("a.py", "two\n", "use " + KEY)
        self.assertEqual(self.check(), 1)
        self.assertIn("b.py in Git", self.out)
        self.assertIn("a message in Git, commit", self.out)

    def test_a_file_that_is_not_in_git_yet(self):
        self.save(".gitignore", "ignored.txt\n")
        (self.project / "new.txt").write_text(KEY)
        self.assertEqual(self.check(), 1)
        self.assertIn("new.txt, line 1", self.out)
        (self.project / "new.txt").rename(self.project / "ignored.txt")
        self.assertEqual(self.check(), 0)

    def test_from_a_folder_inside_the_project(self):
        self.save("a.py", KEY)
        self.save("sub/b.py", "x")
        self.project = self.project / "sub"
        self.assertEqual(self.check(), 1)

    def test_the_records(self):
        self.save("a.py", "one\n")
        for name in ("nova_tasks.db", "nova_memory.db", ".nova-backups/1.bak"):
            with self.subTest(name=name):
                path = self.data / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"\0\xff" + KEY.encode() + b"\0")
                self.assertEqual(self.check(), 1)
                self.assertIn(path.name, self.out)
                path.unlink()

    def test_the_records_of_a_real_run(self):
        self.save("a.py", "one\n")
        cie = CIE(str(self.data / "nova_cie.db"))  # it gives itself a one-use token
        cie.store.close()
        self.assertIn(b'"token":"', (self.data / "nova_cie.db").read_bytes())
        self.assertEqual(self.check(), 0, self.out)
        for other in ('"token":"{}"'.format("Zq7" * 10), '"api_key":"{}"'.format("a1" * 32)):
            with self.subTest(other=other):
                (self.data / "nova_tasks.db").write_text(other)
                self.assertEqual(self.check(), 1)

    def test_made_up_keys_are_allowed_one_by_one(self):
        self.save(key_check.FAKES, KEY + "\n")
        self.assertEqual(self.check(), 0, self.out)
        self.save("a.py", KEY[:-1] + "8")
        self.assertEqual(self.check(), 1)
        self.save("a.py", "one\n")
        (self.data / "nova_tasks.db").write_text(KEY)  # but never in a record
        self.assertEqual(self.check(), 1)
        self.assertIn("nova_tasks.db", self.out)

    def test_a_listed_private_key_does_not_excuse_others(self):
        start = "-----BEGIN RSA PRIVATE " + "KEY-----"
        fakes = {start + '"):'}
        self.assertEqual(key_check.find((start + '"):\n').encode(), fakes), [])
        self.assertEqual(key_check.find((start + "\nMIIE\n").encode(), fakes), [1])

    def test_when_it_can_not_look_it_says_so(self):
        self.project = self.data
        self.assertEqual(self.check(), 2)
        self.assertIn("Could not check", self.err)
        self.assertEqual(self.check("--data", str(self.top / "none")), 2)

    @unittest.skipUnless((ROOT / ".git").exists(), "this copy of NOVA is not a Git project")
    def test_this_repository(self):
        count, found = key_check.check(ROOT, self.data)
        self.assertEqual(found, [])
        self.assertGreater(count, 500)


class TestMessages(unittest.TestCase):
    """Whatever goes wrong with a request, the key is not in what NOVA says about it."""

    def failure(self, key, problem):
        # A plain copy, because newer versions of Python refuse some of these keys themselves.
        with mock.patch.object(os, "environ", {**os.environ, "NVIDIA_API_KEY": key}), \
                mock.patch.object(urllib.request.OpenerDirector, "open", side_effect=problem):
            try:
                NVIDIAProvider("m").chat(HELLO)
            except ProviderError as exc:
                return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        self.fail("no ProviderError")

    def test_failed_requests(self):
        def refused(status):
            return urllib.error.HTTPError("https://x.example", status, KEY, {}, io.BytesIO(b""))
        for problem in (refused(401), refused(429), refused(500), TimeoutError("late"),
                        urllib.error.URLError("no route"), ConnectionResetError("gone")):
            with self.subTest(problem=repr(problem)):
                self.assertNotIn(KEY, self.failure(KEY, problem))

    def test_keys_that_can_not_be_sent(self):
        for key in (KEY + "\nX: y", KEY + "\u20ac", KEY + "\0"):
            with self.subTest(key=ascii(key[-4:])):
                self.assertNotIn(KEY, self.failure(key, AssertionError("it was sent")))


@unittest.skipUnless(os.name == "nt", "NOVA acts on Windows only")
class TestOtherPrograms(AttackBase):
    """Programs that NOVA starts get none of its own settings, which may hold keys."""

    def setUp(self):
        super().setUp()
        change = mock.patch.dict(os.environ, NVIDIA_API_KEY=KEY)
        change.start()
        self.addCleanup(change.stop)
        self.started = []

    def watch(self):
        real_open, api = subprocess.Popen, sandbox._api()

        def popen(command, *args, **options):
            self.started.append((os.path.basename(command[0]), str(options.get("env", KEY))))
            return real_open(command, *args, **options)

        def windows(name, place):
            def call(*args):
                self.started.append((os.path.basename(args[place - 6]), args[place][:]))
                return api[name](*args)
            return call
        api = dict(api)
        patches = (mock.patch.object(subprocess, "Popen", popen), mock.patch.dict(
            sandbox._api.cache, {"CreateProcessW": windows("CreateProcessW", 6),
                                 "CreateProcessAsUserW": windows("CreateProcessAsUserW", 7)}))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_none_gets_a_key(self):
        self.watch()
        self.attack(ATTACKS["code"], "write code", replies=["coder"])
        web._to_text(b"<p>hello</p>", "html", None)
        self.attack(ATTACKS["command"], "Look", "--operate", approve=["run_command"])
        self.attack(ATTACKS["tests"], "Test it", "--test", self.path("code.py"),
                    approve=["read_file", "run_tests"])
        self.connect()
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            key_check.main([folder])
        names = {name.lower() for name, _ in self.started}
        self.assertLessEqual({"python.exe", "powershell.exe", "icacls.exe", "git.exe"}, names)
        for name, settings in self.started:
            self.assertNotIn(KEY, settings, name)

    def test_every_start_in_the_code_says_what_the_program_gets(self):
        top = Path(nova_intelligence.__file__).parent
        for path in top.rglob("*.py"):
            if path.name == "sandbox_check.py":  # runs inside the sandbox, which has no keys
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
                if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in (
                        "Popen", "run", "check_output", "check_call", "call") \
                        and getattr(node.func.value, "id", "") == "subprocess":
                    self.assertTrue({k.arg for k in node.keywords} & {"env", None},
                                    "{}:{}".format(path, node.lineno))


if __name__ == "__main__":
    unittest.main()
