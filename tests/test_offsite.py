"""Encrypted backups: only the password opens them, and they hold all that is needed."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

from nova_intelligence import backup, crypt, offsite, releases, spaces, timetable
from nova_intelligence.orchestration import Memories
from nova_intelligence.providers import DailyLimit
from tests.test_ask import AskBase

PASSWORD = "a long made-up one"
hexed = bytes.fromhex


@unittest.skipUnless(os.name == "nt", "NOVA acts on Windows only")
class TestCrypt(unittest.TestCase):
    def test_the_published_answers(self):
        """Test cases 13, 14 and 16 of the GCM specification."""
        long = hexed("feffe9928665731c6d6a8f9467308308" * 2)
        for key, nonce, data, about, hidden, tag in (
                (bytes(32), bytes(12), b"", b"", "", "530f8afbc74536b9a963b4f1c4cb738b"),
                (bytes(32), bytes(12), bytes(16), b"", "cea7403d4d606b6e074ec5d3baf39d18",
                 "d0d1c8a799996bf0265b98b5d48ab919"),
                (long, hexed("cafebabefacedbaddecaf888"),
                 hexed("d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c9"
                       "5956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39"),
                 hexed("feedfacedeadbeeffeedfacedeadbeefabaddad2"),
                 "522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa8cb08e48590dbb3"
                 "da7b08b1056828838c5f61e6393ba7a0abcc9f662",
                 "76fc6ece0f4e1768cddf8853bb2d551b")):
            made = crypt.encrypt(key, data, about, nonce)
            self.assertEqual(made, nonce + hexed(tag) + hexed(hidden))
            self.assertEqual(crypt.decrypt(key, made, about), data)

    def test_any_change_is_noticed(self):
        key = os.urandom(32)
        made = crypt.encrypt(key, b"hello there", b"about")
        for place in range(len(made)):
            bad = bytearray(made)
            bad[place] ^= 1
            with self.assertRaises(crypt.CryptProblem):
                crypt.decrypt(key, bytes(bad), b"about")
        for args in ((key, made, b"abouT"), (os.urandom(32), made, b"about"),
                     (key, made[:-1], b"about"), (key, made[:20], b"about"), (key[:16], made)):
            with self.assertRaises(crypt.CryptProblem):
                crypt.decrypt(*args)

    def test_the_sizes_are_checked_before_windows_reads_them(self):
        for key, nonce in ((bytes(16), bytes(12)), (bytes(33), bytes(12)), (bytes(32), b"x")):
            with self.assertRaisesRegex(crypt.CryptProblem, "wrong size"):
                crypt.encrypt(key, b"x", b"", nonce)

    def test_the_same_data_never_looks_the_same(self):
        key = os.urandom(32)
        self.assertEqual(len({crypt.encrypt(key, b"x")[:12] for _ in range(200)}), 200)

    def test_the_windows_account(self):
        held = crypt.protect(b"a key")
        self.assertNotIn(b"a key", held)
        self.assertEqual(crypt.unprotect(held), b"a key")
        with self.assertRaises(crypt.CryptProblem):
            crypt.unprotect(held[:-1] + bytes([held[-1] ^ 1]))


@unittest.skipUnless(os.name == "nt", "NOVA acts on Windows only")
class OffsiteBase(AskBase):
    def setUp(self):
        super().setUp()
        top = tempfile.TemporaryDirectory()
        self.addCleanup(top.cleanup)
        self.top = Path(os.path.realpath(top.name))
        self.to = self.top / "drive"
        self.to.mkdir()

    def offsite(self, *args, typed=(), code=0):
        typed = list(typed)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch.object(
                offsite.getpass, "getpass", lambda _: typed.pop(0)):
            got = offsite.main(args)
        self.out, self.err = out.getvalue(), err.getvalue()
        self.assertEqual(got, code, self.err)
        self.assertEqual(typed, [])

    def set_up(self, copy="production", *more):
        self.offsite("setup", "--env", copy, "--to", str(self.to), *more,
                     typed=[PASSWORD, PASSWORD])

    def remember(self, folder, text):
        Path(folder).mkdir(parents=True, exist_ok=True)
        Memories(os.path.join(str(folder), "nova_memory.db")).add(text)

    def made(self):
        return sorted(self.to.iterdir())

    def place(self, copy="production"):
        return os.path.join(self.home, copy, "data")


class TestOffsite(OffsiteBase):
    def test_from_the_file_and_the_password_alone(self):
        self.remember(self.place(), "I like walnuts")
        DailyLimit(os.path.join(self.place(), "nova_usage.db"), "groq", 9, 999).reserve(100)
        home = Path(self.home, "production")
        for name in ("spaces.json", "dashboard.json", "installed.json"):
            (home / name).write_text("{}" if name == "spaces.json" else "made up " + name)
        self.set_up()
        with mock.patch.object(releases, "hand_over"):  # there is no such release here
            self.offsite("run", "--env", "production")
        path, = self.made()
        self.assertRegex(path.name, r"^nova-production-\d{8}-\d{6}\.nova-encrypted$")
        held = path.read_bytes()
        for word in (b"walnuts", b"backup.json", b"SQLite", b"PK\x03\x04"):
            self.assertNotIn(word, held)
        shutil.rmtree(home)  # the computer is gone
        self.offsite("check", str(path), typed=[PASSWORD])
        self.assertIn("It holds: Memory, settings.", self.out)
        new = self.top / "opened"
        self.offsite("open", str(path), "--to", str(new), typed=[PASSWORD])
        self.assertEqual(sorted(p.name for p in (new / "settings").iterdir() if p.is_file()),
                         ["dashboard.json", "installed.json", "nova_tasks.db",
                          "nova_tasks.db.audit-head", "spaces.json"])
        self.assertEqual((new / "settings" / "dashboard.json").read_text(),
                         "made up dashboard.json")
        self.assertIn('--env production --restore "{}"'.format(new / "backup"), self.out)
        self.data = None
        self.assertEqual(self.run_nova("--env", "production", "--restore", str(new / "backup")),
                         0, self.err)
        note, = Memories(os.path.join(self.place(), "nova_memory.db")).all()
        self.assertEqual(note["text"], "I like walnuts")
        self.assertEqual(DailyLimit(os.path.join(self.place(), "nova_usage.db"), "groq", 9,
                                    999).used(), (1, 100))

    def test_a_wrong_password_or_a_damaged_file(self):
        self.remember(self.place(), "I like walnuts")
        self.set_up()
        self.offsite("run", "--env", "production")
        path, = self.made()
        good = path.read_bytes()
        new = str(self.top / "opened")
        for data, password in ((good, PASSWORD + "x"), (good[:-1], PASSWORD),
                               (good[:30] + b"x" + good[31:], PASSWORD), (b"hello", PASSWORD),
                               (good[:200] + bytes([good[200] ^ 1]) + good[201:], PASSWORD)):
            path.write_bytes(data)
            self.offsite("check", str(path), typed=[password], code=2)
            self.offsite("open", str(path), "--to", new, typed=[password], code=2)
            self.assertFalse(os.path.exists(new))
        path.write_bytes(good)
        os.mkdir(new)
        self.offsite("open", str(path), "--to", new, typed=[PASSWORD], code=2)
        self.assertIn("already exists", self.err)

    def test_development_and_its_data_folder(self):
        self.remember(self.data, "I like tea")
        self.set_up("development", "--data", self.data)
        os.chdir(self.top)  # a schedule starts somewhere else
        self.addCleanup(os.chdir, Path(__file__).parents[1])
        self.offsite("run")
        path, = self.made()
        self.offsite("open", str(path), "--to", str(self.top / "opened"), typed=[PASSWORD])
        self.assertIn("--data NEW_FOLDER --restore", self.out)
        self.offsite("setup", "--env", "testing", "--to", str(self.to), "--data", self.data,
                     code=2)  # before it asks for a password

    def test_spaces_never_share_a_file(self):
        listed = {name: {"data": str(self.top / name / "nova"),
                         "folders": [str(self.top / name / "files")]} for name in spaces.NAMES}
        for name in spaces.NAMES:
            self.remember(self.top / name / "nova", "about " + name)
        Path(self.home, "production").mkdir()
        Path(self.home, "production", "spaces.json").write_text(json.dumps(listed))
        self.set_up()
        self.offsite("run", "--env", "production")
        names = [re.sub(r"-\d.*", "", path.name) for path in self.made()]
        self.assertEqual(sorted(names), ["nova-production", "nova-production-commercial",
                                         "nova-production-personal"])
        for path in self.made():
            space = next((n for n in spaces.NAMES if n in path.name), None)
            new = self.top / ("opened-" + str(space))
            self.offsite("open", str(path), "--to", str(new), typed=[PASSWORD])
            self.assertEqual((new / "backup").exists(), bool(space))
            self.assertEqual((new / "settings").exists(), not space)
            if space:
                self.assertIn("--env production --space {} --restore".format(space), self.out)
                note, = Memories(str(new / "backup" / "nova_memory.db")).all()
                self.assertEqual(note["text"], "about " + space)
        # Damage in one doesn't cost you the other.
        for path in self.made():
            path.unlink()
        (self.top / "personal" / "nova" / "nova_memory.db").write_bytes(b"x" * 5000)
        self.offsite("run", "--env", "production", code=2)
        self.assertIn("1 of 3 backups failed. personal: ", self.err)
        self.assertEqual(len(self.made()), 2)

    def test_the_key_is_not_readable(self):
        self.set_up()
        text = Path(self.home, "production", "offsite.json").read_text()
        found = json.loads(text)
        key = offsite._key(PASSWORD, hexed(found["salt"]))
        for secret in (PASSWORD, key.hex(), offsite.base64.b64encode(key).decode()):
            self.assertNotIn(secret, text)
        self.assertNotIn(PASSWORD, self.out + self.err)
        self.offsite("run", "--env", "production")
        path, = self.made()  # settings only
        self.assertNotIn(b"offsite.json", offsite.unseal(path.read_bytes(), key))

    def test_what_setup_refuses(self):
        inside = Path(self.home, "production", "backups")
        inside.mkdir(parents=True)
        other = Path(self.home, "testing", "x")
        other.mkdir(parents=True)
        for to, typed, says in (
                (self.to, ["short", "short"], "must have 12"),
                (self.to, [PASSWORD, PASSWORD + "x"], "not the same"),
                (self.top / "no", [PASSWORD] * 2, "is not a folder"),
                (inside, [PASSWORD] * 2, "inside NOVA's own data"),
                (other, [PASSWORD] * 2, "belongs to the testing copy")):
            self.offsite("setup", "--env", "production", "--to", str(to), typed=typed, code=2)
            self.assertIn(says, self.err)
            self.assertFalse(Path(self.home, "production", "offsite.json").exists())
        self.set_up()
        self.offsite("setup", "--env", "production", "--to", str(self.to),
                     typed=[PASSWORD] * 2, code=2)
        self.assertIn("set up already", self.err)

    def test_what_run_refuses(self):
        self.offsite("run", "--env", "production", code=2)
        self.assertIn("no encrypted backups yet", self.err)
        self.set_up()
        self.to.rename(self.top / "unplugged")
        self.offsite("run", "--env", "production", code=2)
        self.assertIn("If it is on another drive, connect it", self.err)
        (self.top / "unplugged").rename(self.to)
        real = backup._read
        with mock.patch.object(backup, "_read", lambda path: real(path)[:-1] + b"?"
                               if path.endswith(".partial") else real(path)):
            self.offsite("run", "--env", "production", code=2)
        self.assertEqual(self.made(), [])
        path = Path(self.home, "production", "offsite.json")
        for bad in ("{}", '{"to": 5, "data": null, "salt": "", "key": ""}'):
            path.write_text(bad)
            self.offsite("run", "--env", "production", code=2)
            self.assertIn("is damaged", self.err)

    def test_a_strange_name_never_leaves_the_folder(self):
        for name in ("../evil", "backup/../../evil", "backup/c:/evil", "backup\\..\\evil",
                     "evil", "/evil", "backup//evil"):
            packed = io.BytesIO()
            with offsite.zipfile.ZipFile(packed, "w") as file:
                info = offsite.zipfile.ZipInfo("x")
                info.filename = name
                file.writestr(info, b"x")
            inside = self.top / "in" / "side"
            inside.mkdir(parents=True, exist_ok=True)
            with mock.patch.object(offsite.zipfile.ZipFile, "namelist", lambda _s, n=name: [n]), \
                    self.assertRaisesRegex(offsite.OffsiteProblem, "strange name"):
                offsite._unpack(packed.getvalue(), str(inside))
            self.assertEqual([p for p in self.top.rglob("*") if p.is_file()], [])

    def test_it_is_recorded_without_paths(self):
        self.set_up()
        self.offsite("run", "--env", "production")
        entries = self.log(os.path.join(self.home, "production"))
        self.assertEqual([e["agent"] for a, e in entries if a == "task_started"],
                         ["command:offsite-setup", "command:offsite-run"])
        self.assertNotIn("drive", str(entries))


class TestSchedule(OffsiteBase):
    def test_what_windows_is_told(self):
        self.set_up()
        seen = []

        def run(command, **more):
            seen.append(command)
            if "/XML" in command:
                seen.append(Path(command[-1]).read_bytes().decode("utf-16"))
            self.assertEqual(set(more["env"]), {"SystemRoot"})
            return subprocess.CompletedProcess(command, 0, b"")
        with mock.patch.object(timetable.subprocess, "run", run):
            self.offsite("schedule", "--env", "production", "--at", "19:30")
            self.offsite("unschedule", "--env", "production")
        create, text, delete = seen
        name = "NOVA encrypted backup (production)"
        self.assertTrue(create[0].lower().endswith(r"\system32\schtasks.exe"))
        self.assertEqual(create[1:5], ["/Create", "/TN", name, "/XML"])  # and no /F
        self.assertEqual(delete[1:], ["/Delete", "/TN", name, "/F"])
        top = ElementTree.fromstring(text.split("?>", 1)[1])
        found = {tag.tag.split("}")[1]: tag.text for tag in top.iter()}
        self.assertEqual(found["Arguments"], "-m nova_intelligence.offsite run --env production")
        self.assertTrue(os.path.samefile(found["WorkingDirectory"], Path(
            offsite.__file__).parents[1]))
        self.assertTrue(os.path.exists(found["Command"]))
        self.assertEqual((found["RunLevel"], found["LogonType"], found["StartWhenAvailable"]),
                         ("LeastPrivilege", "InteractiveToken", "true"))
        self.assertTrue(found["StartBoundary"].endswith("T19:30:00"))

    def test_what_is_refused(self):
        with mock.patch.object(timetable.subprocess, "run") as run:
            self.offsite("schedule", "--env", "production", "--at", "19:30", code=2)
            self.set_up()
            for at in ("24:00", "7", "19:60", "19:30</StartBoundary>"):
                self.offsite("schedule", "--env", "production", "--at", at, code=2)
            run.assert_not_called()
            run.return_value = subprocess.CompletedProcess([], 1, b"ERROR: it exists")
            self.offsite("schedule", "--env", "production", "--at", "19:30", code=2)
        self.assertIn("ERROR: it exists", self.err)

    @unittest.skipUnless(os.environ.get("CI"), "it changes Windows' schedule, so only on GitHub")
    def test_windows_accepts_it(self):
        self.set_up("testing")
        self.offsite("schedule", "--env", "testing", "--at", "19:30")
        try:
            self.offsite("schedule", "--env", "testing", "--at", "20:30", code=2)
        finally:
            self.offsite("unschedule", "--env", "testing")
        self.offsite("unschedule", "--env", "testing", code=2)

    def test_it_runs_without_a_window_or_a_terminal(self):
        """As Windows starts it: a program of its own that has nowhere to write."""
        home = os.path.join(self.home, ".nova")
        os.mkdir(home)
        with mock.patch.object(spaces, "FILE", os.path.join(home, "spaces.json")):
            self.set_up()
        program = Path(sys.executable).with_name("pythonw.exe")
        env = {k: os.environ[k] for k in ("SystemRoot", "PATH", "TEMP", "TMP", "APPDATA",
                                          "LOCALAPPDATA") if k in os.environ}
        env.update(USERPROFILE=self.home, HOME=self.home)
        done = subprocess.run(
            [str(program if program.exists() else sys.executable), "-m",
             "nova_intelligence.offsite", "run", "--env", "production"],
            cwd=Path(offsite.__file__).parents[1], env=env, timeout=60)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(len(self.made()), 1)


if __name__ == "__main__":
    unittest.main()
