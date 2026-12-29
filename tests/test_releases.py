"""A copy runs one fixed release, and changes only after a backup and a trial."""
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import nova_intelligence
from nova_intelligence import __main__ as nova
from nova_intelligence import backup, key_check, offsite, releases, spaces
from nova_intelligence.dashboard import server
from nova_intelligence.orchestration import Memories
from tests.test_ask import AskBase, Local

PACKAGE = Path(nova_intelligence.__file__).parent
BROKEN = "raise RuntimeError('made to fail')\n"


def commit(project, version, extra=""):
    path = project / "nova_intelligence" / "__init__.py"
    text = (PACKAGE / "__init__.py").read_text(encoding="utf-8")
    line, = [x for x in text.splitlines() if x.startswith("__version__")]
    path.write_text(text.replace(line, '__version__ = "{}"'.format(version)) + extra,
                    encoding="utf-8")
    key_check.git(project, "add", "-A")
    key_check.git(project, "-c", "user.name=t", "-c", "user.email=t@example.com",
                  "commit", "-q", "-m", "version " + version)


@unittest.skipUnless(os.name == "nt", "NOVA acts on Windows only")
class ReleaseBase(AskBase):
    @classmethod
    def setUpClass(cls):
        """A Git project like NOVA's, with three releases. 0.3.0 does not start."""
        super().setUpClass()
        top = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, top, True)
        cls.project, cls.user = Path(top, "project"), os.path.realpath(top)
        shutil.copytree(PACKAGE, cls.project / "nova_intelligence",
                        ignore=shutil.ignore_patterns("__pycache__"))
        key_check.git(top, "init", "-q", str(cls.project))
        with mock.patch.object(spaces, "FILE", os.path.join(cls.user, ".nova", "spaces.json")):
            for version, extra in (("0.1.0", ""), ("0.2.0", ""), ("0.3.0", BROKEN)):
                commit(cls.project, version, extra)
                releases.make(str(cls.project))

    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.user, ".nova")  # the class shares the releases
        self.addCleanup(self.clear)
        for patch in (mock.patch.object(spaces, "FILE", os.path.join(self.home, "spaces.json")),
                      mock.patch.dict(server.PORTS, dict.fromkeys(server.PORTS, 0))):
            patch.start()
            self.addCleanup(patch.stop)

    def clear(self):
        for path in Path(self.home).iterdir():
            if path.name != "releases":
                shutil.rmtree(path) if path.is_dir() else path.unlink()

    def to_spoil(self, version):
        """The folder of a release, which is put back after the test."""
        path = Path(self.home, "releases", version)
        good = Path(self.data, "good-" + version)
        shutil.copytree(path, good)
        self.addCleanup(shutil.copytree, good, path)
        self.addCleanup(shutil.rmtree, path)
        return path

    def releases(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = releases.main(args)
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def use(self, version, copy="testing", code=0):
        self.assertEqual(self.releases("use", version, "--env", copy), code, self.err)

    def back(self, *args, copy="testing", code=0):
        self.assertEqual(self.releases("back", "--env", copy, *args), code, self.err)

    def place(self, copy="testing"):
        return Path(self.home, copy, "data")

    def remember(self, text, copy="testing"):
        self.place(copy).mkdir(parents=True, exist_ok=True)
        Memories(str(self.place(copy) / "nova_memory.db")).add(text)

    def notes(self, folder):
        return [note["text"] for note in Memories(str(Path(folder) / "nova_memory.db")).all()]

    def state(self):
        """Everything but the logs of commands and the backups."""
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in Path(self.home).rglob("*") if p.is_file()
                and not {"backups", ".compiled"} & {*p.parts} and p.parent.name not in WITH_LOGS}

    def python(self, *args, cwd=None, module=None):
        """NOVA as a program of its own, for a user whose home is the test's."""
        env = {k: os.environ[k] for k in ("SystemRoot", "PATH", "TEMP", "TMP") if k in os.environ}
        env.update(USERPROFILE=self.user, HOME=self.user)
        done = subprocess.run([sys.executable, "-m", "nova_intelligence" + (
            "." + module if module else ""), *args],
                              cwd=cwd or PACKAGE.parent, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.out, self.err = (x.decode().replace("\r\n", "\n") for x in (done.stdout, done.stderr))
        return done.returncode


WITH_LOGS = (".nova", "testing", "production")


class TestMaking(ReleaseBase):
    def test_a_release_is_what_was_committed(self):
        path = Path(releases.checked("0.2.0"))
        found = json.loads((path / "release.json").read_text())
        listed = key_check.git(self.project, "ls-tree", "-r", "--name-only",
                               "HEAD").decode().split()
        self.assertEqual(sorted(found["files"]), sorted(listed))
        self.assertEqual(found["commit"], key_check.git(
            self.project, "rev-parse", "HEAD~1").decode().strip())
        for name in listed:
            self.assertEqual((path / name).read_bytes(), key_check.git(
                self.project, "show", "HEAD~1:" + name), name)

    def test_only_committed_code(self):
        path = self.project / "nova_intelligence" / "new.py"
        self.addCleanup(path.unlink)
        path.write_text("x = 1\n")
        with self.assertRaisesRegex(releases.ReleaseProblem, "not committed"):
            releases.make(str(self.project))

    def test_a_release_never_changes(self):
        before = self.state()
        with self.assertRaisesRegex(releases.ReleaseProblem, "0.3.0 was already made"):
            releases.make(str(self.project))
        self.assertEqual(self.state(), before)

    def test_the_number_must_be_one(self):
        start = key_check.git(self.project, "rev-parse", "HEAD").decode().strip()
        self.addCleanup(key_check.git, self.project, "reset", "-q", "--hard", start)
        for version in ("1.0", "../0.9.0", "1.0.0-x", "01.0.0", ""):
            commit(self.project, version)
            with self.subTest(version), self.assertRaisesRegex(
                    releases.ReleaseProblem, "must be a number"):
                releases.make(str(self.project))

    def test_not_from_a_folder_without_git(self):
        with self.assertRaisesRegex(releases.ReleaseProblem, "not NOVA's Git project"):
            releases.make(self.data)

    def test_the_list(self):
        self.use("0.1.0")
        (self.to_spoil("0.2.0") / "nova_intelligence" / "health.py").write_text("")
        self.assertEqual(self.releases("list"), 0)
        self.assertRegex(self.out, r"0\.1\.0 +made .* from commit \w{10}, used by testing\n")
        self.assertRegex(self.out, r"0\.2\.0 +DAMAGED\n")
        self.assertIn("The production copy has no release", self.out)


class TestFromGitHub(ReleaseBase):
    def setUp(self):
        super().setUp()
        self.set_main("HEAD~1")  # 0.2.0 is merged, 0.3.0 is not
        self.addCleanup(key_check.git, self.project, "checkout", "-q", "-f", self.branch)
        key_check.git(self.project, "checkout", "-q", "--detach", "HEAD~1")
        self.file = releases.pack(self.data, str(self.project))
        shutil.rmtree(self.to_spoil("0.2.0"))  # this computer doesn't have it yet
        self.addCleanup(Path(self.home, "releases", "0.2.0").mkdir, exist_ok=True)

    def set_main(self, commit):
        self.branch = key_check.git(self.project, "branch", "--show-current").decode().strip()
        key_check.git(self.project, "update-ref", "refs/remotes/origin/main", commit)

    def add(self, code=0, says=""):
        with mock.patch.object(releases, "_project", lambda given: str(self.project)):
            self.assertEqual(self.releases("add", self.file), code, self.err)
        self.assertIn(says, self.out + self.err)

    def pack(self, change=None, about=None, extra=()):
        """Write the packed file again, with something else in it."""
        with zipfile.ZipFile(self.file) as file:
            found = {name: file.read(name) for name in file.namelist()}
        found.update(change or {})
        listed = json.loads(found["release.json"])
        listed["files"].update({n: hashlib.sha256(d).hexdigest()
                                for n, d in (change or {}).items()})
        listed.update(about or {})
        found["release.json"] = json.dumps(listed).encode()
        self.file = os.path.join(self.data, "changed.zip")
        with zipfile.ZipFile(self.file, "w") as file, warnings.catch_warnings():
            warnings.simplefilter("ignore")  # about a name that is there twice
            for name, data in [*found.items(), *extra]:
                file.writestr(name, data)

    def test_a_download_becomes_a_release(self):
        self.assertEqual(os.path.basename(self.file), "nova-0.2.0.zip")
        self.add(says="Added version 0.2.0")
        path = Path(releases.checked("0.2.0"))
        listed = releases.about("0.2.0")
        self.assertEqual(listed["commit"], key_check.git(
            self.project, "rev-parse", "HEAD").decode().strip())
        for name in listed["files"]:
            self.assertEqual((path / name).read_bytes(),
                             key_check.git(self.project, "show", "HEAD:" + name))
        self.use("0.2.0")
        self.add(2, "was already made")

    def test_a_changed_file_is_refused(self):
        name = "nova_intelligence/health.py"
        for more in ({"change": {name: b"x = 1\n"}},  # with a fingerprint that fits
                     {"change": {"nova_intelligence/new.py": b""}},
                     {"change": {"../../evil.py": b""}},
                     {"about": {"version": "0.9.0"}}):
            with self.subTest(more):
                good = self.file
                self.pack(**more)
                self.add(2, "is not what commit")
                self.file = good
        self.pack(extra=[(name, b"x = 1\n")])
        self.add(2, "is not a release")
        self.assertFalse(Path(self.home, "releases", "0.2.0").exists())
        self.assertEqual(list(Path(self.home).parent.glob("evil.py")), [])

    def test_only_what_was_merged(self):
        self.set_main("HEAD~1")
        self.add(2, "Update it first")
        for commit in ("f" * 40, "HEAD", "--help", 5, None):
            self.pack(about={"commit": commit})
            self.add(2)

    def test_what_is_no_release_at_all(self):
        whole = Path(self.file).read_bytes()
        for data in (b"", b"hello", whole[:-100], whole[:200] + b"x" * 50 + whole[250:]):
            Path(self.file).write_bytes(data)
            self.add(2, "is not a release")
        with zipfile.ZipFile(self.file, "w") as file:
            file.writestr("a.txt", b"")
        self.add(2, "is not a release")
        with mock.patch.object(releases, "MAX_PACKED", 1000):
            Path(self.file).write_bytes(whole)
            self.add(2, "too large")
        self.file += "x"
        self.add(2)

    def test_a_number_is_published_once(self):
        key_check.git(self.project, "tag", "v0.2.0")
        self.addCleanup(key_check.git, self.project, "tag", "-d", "v0.2.0")
        with self.assertRaisesRegex(releases.ReleaseProblem, "already published"):
            releases.pack(self.home, str(self.project))
        self.assertEqual(list(Path(self.home).glob("*.zip")), [])


class TestTheWorkflows(unittest.TestCase):
    """What GitHub may do. Read as text, as Python has no YAML reader."""

    def setUp(self):
        folder = PACKAGE.parent / ".github" / "workflows"
        self.files = {path.name: path.read_text(encoding="utf-8") for path in folder.iterdir()}

    def test_every_action_has_an_exact_version(self):
        for name, text in self.files.items():
            for used in re.findall(r"uses:\s*(\S+)", text):
                self.assertRegex(used, r"^actions/[a-z-]+@[0-9a-f]{40}$", name)

    def test_only_publishing_may_write_and_it_runs_no_code_of_ours(self):
        self.assertEqual(set(self.files), {"tests.yml", "release.yml"})
        self.assertNotIn("write", self.files["tests.yml"].split("jobs:")[0])
        self.assertEqual(re.findall(r"^ +\w+: write", self.files["tests.yml"], re.M), [])
        before, publish = self.files["release.yml"].split("\n  publish:\n")
        self.assertEqual(re.findall(r"^ *\S+: write", before, re.M), [])
        self.assertEqual(re.findall(r"^ *(\S+): write", publish, re.M), ["contents"])
        self.assertNotIn("checkout", publish)
        self.assertNotIn("python", publish.split("--notes")[0])

    def test_a_release_starts_by_hand_from_main_after_the_tests(self):
        text = self.files["release.yml"]
        self.assertIn("\non:\n  workflow_dispatch:\n\npermissions:", text)
        self.assertIn("  build:\n    if: github.ref == 'refs/heads/main'\n", text)
        self.assertIn("    needs: build\n", text)
        steps = [text.index(step) for step in (
            "releases pack", "unittest discover", "releases add", "upload-artifact@",
            "gh release create")]
        self.assertEqual(steps, sorted(steps))
        self.assertNotIn("secrets.", text)


class TestUsing(ReleaseBase):
    def test_a_backup_and_a_trial_come_first(self):
        self.remember("I like tea")
        order = []
        for name in ("_closed", "_back_up", "_trial", "_install"):
            real = getattr(releases, name)
            patch = mock.patch.object(releases, name, lambda *a, _n=name, _r=real: (
                order.append(_n), _r(*a))[1])
            patch.start()
            self.addCleanup(patch.stop)
        before = self.state()
        self.use("0.1.0")
        self.assertEqual(order, ["_closed", "_back_up", "_trial", "_install"])
        self.assertEqual(self.state(), before)  # only the trial's copy was written to
        made, = releases.updates("testing")[0]["backups"].values()
        self.assertEqual(self.notes(made), ["I like tea"])
        self.assertIn(made, self.out)
        self.assertEqual(releases.installed("testing"), "0.1.0")
        self.assertEqual([(e.get("agent"), e.get("error_code")) for _, e in
                          self.log(os.path.join(self.home, "testing"))][0][0],
                         "command:release-use")

    def test_a_release_that_does_not_work_is_not_used(self):
        self.use("0.1.0")
        for fill in (False, True):
            if fill:
                self.remember("I like tea")
            before = self.state()
            self.use("0.3.0", code=2)
            self.assertIn("nothing was changed (RuntimeError: made to fail)", self.err)
            self.assertEqual(self.state(), before)
            self.assertEqual(releases.installed("testing"), "0.1.0")

    def test_production_takes_only_what_was_tested(self):
        self.use("0.1.0", "production", code=2)
        self.assertIn("not used in testing yet", self.err)
        self.use("0.1.0")
        self.use("0.2.0")
        self.use("0.1.0", "production")  # testing moved on, but it did use it
        self.back()  # so 0.2.0 was no good
        self.use("0.2.0", "production", code=2)
        self.assertEqual(releases.installed("production"), "0.1.0")

    def test_what_is_refused(self):
        self.use("0.1.0")
        self.use("0.1.0", code=2)
        self.assertIn("already runs", self.err)
        for version in ("9.9.9", "..", ".", "0.1", ""):
            self.use(version, code=2)
            self.assertIn("there is no release", self.err)
        self.back(code=2)
        self.assertIn("no earlier release", self.err)
        with self.assertRaises(SystemExit):
            self.releases("use", "0.1.0", "--env", "development")

    def test_damaged_data_stops_an_update(self):
        self.use("0.1.0")
        self.remember("I like tea")
        (self.place() / "nova_memory.db").write_bytes(b"x" * 5000)
        self.use("0.2.0", code=2)
        self.assertEqual(releases.installed("testing"), "0.1.0")

    def test_a_folder_without_records_is_no_problem(self):
        self.place().mkdir(parents=True)
        (self.place() / "nova_programs.json").write_text("{}")
        self.use("0.1.0")
        self.assertIn("There was no data to back up", self.out)

    def test_not_while_the_dashboard_is_open(self):
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            with mock.patch.dict(server.PORTS, testing=other.getsockname()[1]):
                self.use("0.1.0", code=2)
        self.assertIn("dashboard of the testing copy seems to be open", self.err)
        self.assertIsNone(releases.installed("testing"))

    def test_a_damaged_release_is_never_used(self):
        top = self.to_spoil("0.1.0")
        (top / "nova_intelligence" / "__pycache__").mkdir()
        (top / "nova_intelligence" / "__pycache__" / "x.pyc").write_text("x")
        releases.checked("0.1.0")  # Python may have put that there
        code = top / "nova_intelligence" / "health.py"
        good = code.read_bytes()
        for spoil, mend in (
                (lambda: code.write_bytes(good + b"\n"), lambda: code.write_bytes(good)),
                (code.unlink, lambda: code.write_bytes(good)),
                ((top / "nova_intelligence" / "json.py").touch,
                 (top / "nova_intelligence" / "json.py").unlink),
                (lambda: (top / "release.json").write_text("{"), lambda: None)):
            spoil()
            self.use("0.1.0", code=2)
            self.assertIn("release 0.1.0 is damaged", self.err)
            mend()

    def test_an_interrupted_update_can_be_repeated(self):
        with mock.patch.object(releases.durable, "replace", side_effect=OSError("cut off")):
            self.use("0.1.0", code=2)
        self.assertIsNone(releases.installed("testing"))
        self.use("0.1.0")


class TestGoingBack(ReleaseBase):
    def test_newer_notes_are_kept(self):
        self.use("0.1.0")
        self.use("0.2.0")
        self.remember("I like tea")
        self.back()
        self.assertEqual(releases.installed("testing"), "0.1.0")
        self.assertEqual(self.notes(self.place()), ["I like tea"])

    def test_the_older_one_is_tried_too(self):
        self.use("0.1.0")
        path = Path(self.home, "testing", "installed.json")
        path.write_text(path.read_text().replace("0.1.0", "0.3.0"))  # as if data moved on
        self.use("0.2.0")
        before = self.state()
        self.back(code=2)
        self.assertIn("made to fail", self.err)
        self.back("--restore-data", code=2)
        self.assertEqual(self.state(), before)

    def test_data_the_older_one_can_not_use(self):
        self.use("0.1.0")
        self.remember("I like tea")
        self.use("0.2.0")
        self.remember("I like coffee")
        good = (self.place() / "nova_memory.db").read_bytes()
        (self.place() / "nova_memory.db").write_bytes(b"x" * 5000)
        before = self.state()
        self.back(code=2)
        self.assertIn("add --restore-data", self.err)
        self.assertEqual(self.state(), before)
        self.back("--restore-data")
        self.assertEqual(releases.installed("testing"), "0.1.0")
        self.assertEqual(self.notes(self.place()), ["I like tea"])
        aside, = Path(self.home, "testing").glob("data.set-aside-*")
        self.assertIn(str(aside), self.out)
        (aside / "nova_memory.db").write_bytes(good)
        self.assertEqual(self.notes(aside), ["I like tea", "I like coffee"])

    def test_data_that_came_after_the_update(self):
        self.use("0.1.0")
        self.use("0.2.0")
        self.remember("I like tea")
        self.back("--restore-data")
        self.assertEqual(os.listdir(self.place()), [])
        aside, = Path(self.home, "testing").glob("data.set-aside-*")
        self.assertEqual(self.notes(aside), ["I like tea"])

    def test_if_putting_back_fails_nothing_changed(self):
        self.use("0.1.0")
        self.remember("I like tea")
        self.use("0.2.0")
        self.remember("I like coffee")
        before, real, calls = self.state(), backup.restore, []

        def restore(*args):
            calls.append(args)
            if len(calls) == 2:  # the first is the trial's
                raise OSError("disk full")
            return real(*args)
        with mock.patch.object(backup, "restore", restore):
            self.back("--restore-data", code=2)
        self.assertEqual(self.state(), before)
        with mock.patch.object(releases, "_install", side_effect=OSError("disk full")):
            self.back("--restore-data", code=2)
        self.assertEqual(self.state(), before)

    def test_each_space_goes_back_too(self):
        top = Path(self.data, "work")
        listed = {}
        for name in spaces.NAMES:
            for part in ("nova", "files"):
                (top / name / part).mkdir(parents=True)
            listed[name] = {"data": str(top / name / "nova"),
                            "folders": [str(top / name / "files")]}
        Path(self.home, "testing").mkdir()
        Path(self.home, "testing", "spaces.json").write_text(json.dumps(listed))
        self.use("0.1.0")
        memory = Memories(str(top / "personal" / "nova" / "nova_memory.db"))
        memory.add("I like tea")
        self.use("0.2.0")
        self.assertEqual(list(releases.updates("testing")[-1]["backups"]), ["personal"])
        memory.add("I like coffee")
        Memories(str(top / "commercial" / "nova" / "nova_memory.db")).add("an order")
        self.back("--restore-data")
        self.assertEqual(self.notes(top / "personal" / "nova"), ["I like tea"])
        self.assertEqual(os.listdir(top / "commercial" / "nova"), [])
        self.assertEqual(len(list(top.glob("*/nova.set-aside-*"))), 2)


class TestRunning(ReleaseBase):
    def test_a_copy_runs_its_release(self):
        self.use("0.1.0")
        self.remember("I like tea")
        self.assertEqual(self.python("--memories", "--env", "testing"), 0, self.err)
        self.assertIn("Copy: testing, version 0.1.0\n", self.out)
        self.assertIn("I like tea", self.out)
        self.use("0.2.0")
        self.assertEqual(self.python("--memories", "--env", "testing", cwd=os.path.join(
            self.home, "releases", "0.1.0")), 0, self.err)  # even from another release
        self.assertIn("version 0.2.0\n", self.out)
        self.assertEqual(self.python("--memories", "--env", "production"), 0, self.err)
        self.assertIn("Copy: production, with no release yet\n", self.out)
        self.assertEqual(list(Path(self.home, "releases", "0.2.0").rglob("__pycache__")), [])
        self.assertEqual(self.python("--alia", self.user, "hi", "--env", "testing"), 2)
        self.assertIn("ALIA works only from NOVA's project folder", self.err)

    def test_its_encrypted_backup_uses_the_release_too(self):
        self.use("0.1.0")
        with spaces.using("testing"):
            offsite.set_up("testing", self.data, "a long made-up one")
        command = ("run", "--env", "testing")
        self.assertEqual(self.python(*command, module="offsite"), 0, self.err)
        self.assertEqual(len(list(Path(self.data).glob("nova-testing-*"))), 1)
        (self.to_spoil("0.1.0") / "nova_intelligence" / "health.py").write_text("")
        self.assertEqual(self.python(*command, module="offsite"), 2)
        self.assertIn("release 0.1.0 is damaged", self.err)

    def test_never_other_code_instead(self):
        self.use("0.1.0")
        path = Path(self.home, "testing", "installed.json")
        good = path.read_text()
        for bad in ("{", "{}", '[{"version": "../x", "backups": {}}]', '[{"version": "0.1.0"}]',
                    '[{"version": "0.1.0", "backups": {"x": "y"}}]', "[" * 100000,
                    good.replace("0.1.0", "0.9.9")):
            path.write_text(bad)
            with mock.patch.object(nova, "run") as run, redirect_stderr(io.StringIO()) as err:
                self.assertEqual(nova.main(["--status", "--env", "testing"], provider=Local()), 2)
            run.assert_not_called()
            self.assertRegex(err.getvalue(), "is damaged|there is no release")
        path.write_text(good)
        (self.to_spoil("0.1.0") / "nova_intelligence" / "health.py").write_text("")
        self.assertEqual(self.python("--memories", "--env", "testing"), 2)
        self.assertIn("release 0.1.0 is damaged", self.err)
        self.assertEqual(self.out, "")

    def test_development_never_runs_a_release(self):
        Path(self.home, "installed.json").write_text("{")
        for args in ([], ["--env", "development"]):
            self.assertEqual(self.python("--memories", "--data", self.data, *args), 0, self.err)
        self.assertNotIn("version", self.out)

    def test_the_trial_can_not_reach_the_copies(self):
        self.use("0.1.0")
        real, seen = subprocess.run, []

        def watch(command, **more):
            seen.append(more["env"])
            return real(command, **more)
        with mock.patch.object(releases.subprocess, "run", watch), \
                mock.patch.dict(os.environ, SOME_KEY="private"):
            self.use("0.2.0")
        for env in filter(lambda e: "USERPROFILE" in e, seen):
            self.assertNotIn("SOME_KEY", env)
            self.assertNotEqual(env["USERPROFILE"], self.user)
        self.assertTrue([e for e in seen if "USERPROFILE" in e])


if __name__ == "__main__":
    unittest.main()
