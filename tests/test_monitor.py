"""NOVA looks after itself, and tells the user once about each problem."""
import io
import json
import os
import subprocess
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

from nova_intelligence import command_log, history, monitor, offsite, releases, spaces, timetable
from nova_intelligence.orchestration import Memories
from nova_intelligence.providers import ProviderConnectionError
from tests.test_ask import AskBase

DAY = 86400


class Model:
    model = "made-up"

    def __init__(self, error=None):
        self.error = error

    def check(self):
        if self.error:
            raise self.error
        return {}


@unittest.skipUnless(os.name == "nt", "NOVA acts on Windows only")
class MonitorBase(AskBase):
    def setUp(self):
        super().setUp()
        self.shown = []
        shows = mock.patch.object(monitor, "alert", lambda *words: self.shown.append(words))
        shows.start()
        self.addCleanup(shows.stop)
        self.place = Path(self.home, "production")
        self.model = Model()

    def monitor(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            got = monitor.main([*args, "--env", "production"], self.model)
        self.out, self.err = out.getvalue(), err.getvalue()
        self.assertEqual(got, code, self.out + self.err)

    def parts(self):
        with spaces.using("production"):
            return {p["name"]: (p["state"], p["text"])
                    for p in monitor.look("production", self.model)}

    def remember(self, folder, text="I like walnuts"):
        Path(folder).mkdir(parents=True, exist_ok=True)
        Memories(os.path.join(str(folder), "nova_memory.db")).add(text)

    def damage(self, folder):
        Path(folder, "nova_memory.db").write_bytes(b"x" * 5000)

    def command(self, name, code=0, error=None):
        with spaces.using("production"):
            if error:
                command_log.refused(name, None, error)
            else:
                command_log.recorded(name, None, lambda: code)

    def set_up_backups(self):
        with spaces.using("production"):
            offsite.set_up("production", self.data, "a long made-up one")


class TestLook(MonitorBase):
    def test_when_all_is_well(self):
        self.remember(self.place / "data")
        self.monitor("check")
        parts = self.parts()
        self.assertEqual(parts["Memory"][0], "ok")
        self.assertEqual(parts["Disk"][0], "ok")
        self.assertNotIn("problem", [state for state, _ in parts.values()])
        self.monitor("run")
        self.assertEqual(self.shown, [])

    def test_it_changes_nothing_it_looks_at(self):
        self.remember(self.place / "data")
        self.command("read")

        def files():
            return {str(p): p.read_bytes() for p in Path(self.home).rglob("*") if p.is_file()}
        before = files()
        self.monitor("check")
        self.assertEqual(files(), before)
        self.monitor("run")
        after = files()
        self.assertEqual(set(after) - set(before), {str(self.place / "monitor.json")})
        self.assertEqual({name: after[name] for name in before}, before)

    def test_both_spaces_are_looked_at(self):
        top = Path(self.data)
        listed = {n: {"data": str(top / n / "nova"), "folders": [str(top / n / "files")]}
                  for n in spaces.NAMES}
        for name in spaces.NAMES:
            self.remember(top / name / "nova")
        self.place.mkdir()
        (self.place / "spaces.json").write_text(json.dumps(listed))
        self.damage(top / "commercial" / "nova")
        parts = self.parts()
        self.assertEqual((parts["Memory (personal)"][0], parts["Memory (commercial)"][0]),
                         ("ok", "problem"))
        self.assertEqual(sum(name.startswith("Model") for name in parts), 1)

    def test_a_full_disk(self):
        (self.place / "data").mkdir(parents=True)
        with mock.patch.object(monitor.health.shutil, "disk_usage",
                               return_value=mock.Mock(free=10 ** 9, total=10 ** 12)):
            self.monitor("run", code=1)
        self.assertIn("Disk", self.shown[0][1])

    def test_a_model_that_is_off_is_shown_but_no_alert(self):
        self.remember(self.place / "data")
        self.model = Model(ProviderConnectionError("off"))
        self.monitor("run")
        self.assertIn("PROBLEM Model: ", self.out)
        self.assertEqual(self.shown, [])

    def test_a_changed_command_log(self):
        self.command("read")
        db = monitor.sqlite3.connect(str(self.place / "nova_tasks.db"))
        db.execute("UPDATE audit SET payload=replace(payload, 'read', 'x')")
        db.commit()
        db.close()
        parts = self.parts()
        self.assertEqual(parts["Log of commands"][0], "problem")
        self.assertNotIn("Sign-ins", parts)  # what it says can't be trusted

    def test_guessed_passwords(self):
        for _ in range(4):
            self.command("sign-in", error="WRONG_PASSWORD")
        self.command("sign-in", error="OTHER")
        self.assertEqual(self.parts()["Sign-ins"][0], "ok")
        self.command("sign-in", error="WRONG_PASSWORD")
        state, text = self.parts()["Sign-ins"]
        self.assertEqual((state, "typed 5 times" in text), ("problem", True))
        self.assertNotIn("the password was right", text)
        self.command("sign-in", error="WRONG_CODE")
        text = self.parts()["Sign-ins"][1]
        self.assertTrue("typed 6 times" in text and "the password was right" in text, text)
        with mock.patch.object(monitor.time, "time", return_value=time.time() + DAY + 60):
            self.assertEqual(self.parts()["Sign-ins"][0], "ok")

    def test_a_changed_release(self):
        with mock.patch.object(releases, "installed", return_value="0.1.0"), \
                mock.patch.object(releases, "checked") as checked:
            self.assertEqual(self.parts()["Release"][0], "ok")
            checked.side_effect = releases.ReleaseProblem("release 0.1.0 is damaged")
            self.assertEqual(self.parts()["Release"], ("problem", "release 0.1.0 is damaged"))
            # And it still looks, with the code that is here.
            with mock.patch.object(releases, "hand_over", side_effect=checked.side_effect):
                self.monitor("run", code=1)
        self.assertIn("not the release's own check", self.out)
        self.assertIn("Release", self.shown[0][1])

    def test_a_copy_that_cannot_be_read_is_a_problem_too(self):
        self.place.mkdir()
        (self.place / "spaces.json").write_text("{")
        self.monitor("run", code=1)
        self.assertIn("NOVA itself", self.shown[0][1])


class TestEncrypted(MonitorBase):
    def state(self, later=0.0, checked=None):
        """Its state some time from now, when the look before it was ``checked`` ago."""
        self.place.mkdir(exist_ok=True)
        now = time.time() + later
        (self.place / "monitor.json").write_text(json.dumps(
            {"checked": now - (3600 if checked is None else checked), "told": {}}))
        with mock.patch.object(monitor.time, "time", return_value=now):
            return self.parts()["Encrypted backup"]

    def test_its_states(self):
        self.assertEqual(self.state()[0], "nothing")
        self.set_up_backups()
        self.assertEqual(self.state()[0], "look")
        self.assertEqual(self.state(3 * DAY)[0], "problem")  # and none was ever made
        self.command("offsite-run")
        self.assertEqual(self.state()[0], "ok")
        self.assertEqual(self.state(1.9 * DAY)[0], "ok")
        state, text = self.state(2.1 * DAY)
        self.assertEqual((state, "over two days ago" in text), ("problem", True))
        # The computer was off, so the backup gets its chance first.
        self.assertEqual(self.state(9 * DAY, checked=8 * DAY)[0], "look")
        self.command("offsite-run", code=2)
        state, text = self.state()
        self.assertEqual((state, "last good one was made" in text), ("problem", True))
        self.command("offsite-check")
        self.assertEqual(self.state()[0], "problem")  # another command is no backup
        self.command("offsite-run")
        self.assertEqual(self.state()[0], "ok")

    def test_the_dashboard_shows_it(self):
        def shown():
            with spaces.using("production"):
                return {p["name"]: p["state"] for p in history.kept(self.data, None)["parts"]}
        found = shown()
        self.assertEqual((found["Encrypted backup"], found["Monitoring"]), ("nothing",) * 2)
        self.set_up_backups()
        self.command("offsite-run")
        self.monitor("run")
        found = shown()
        self.assertEqual((found["Encrypted backup"], found["Monitoring"]), ("ok", "ok"))
        with mock.patch.object(monitor.time, "time", return_value=time.time() + 3 * DAY):
            self.assertEqual(shown()["Monitoring"], "look")


class TestTell(MonitorBase):
    def tell(self, names, now):
        self.shown.clear()
        with spaces.using("production"):
            monitor.tell("production", [
                {"name": n, "state": "problem", "text": "secret text"} for n in names], now)
        return [text.split(". ")[0] for _title, text in self.shown]

    def test_once_for_each_problem_and_once_a_day(self):
        now = time.time()
        self.assertEqual(self.tell(["Disk"], now), ["Disk"])
        self.assertEqual(self.tell(["Disk"], now + 3600), [])
        self.assertEqual(self.tell(["Disk", "Memory"], now + 7200), ["Disk, Memory"])
        self.assertEqual(self.tell(["Disk", "Memory"], now + 9000), [])
        self.assertEqual(self.tell(["Disk", "Memory"], now + 7200 + DAY), ["Disk, Memory"])
        self.assertEqual(self.tell([], now + 8000 + DAY), [])
        self.assertEqual(self.tell(["Disk"], now + 9000 + DAY), ["Disk"])  # it came back
        self.assertEqual(self.tell(["Disk"], now), ["Disk"])  # the clock was put back

    def test_only_names_are_shown(self):
        self.tell(["Disk"], time.time())
        self.assertNotIn("secret", str(self.shown))

    def test_a_damaged_state_file_is_no_reason_to_be_silent(self):
        self.place.mkdir()
        for bad in ("", "[]", "{}", '{"checked": "x", "told": {}}', "[" * 9999,
                    '{"checked": 1, "told": {"Disk": "x"}}', '{"checked": 1, "told": 5}'):
            (self.place / "monitor.json").write_text(bad)
            self.assertEqual(self.tell(["Disk"], time.time()), ["Disk"])

    def test_if_it_could_not_tell_it_tries_again(self):
        self.remember(self.place / "data")
        self.damage(self.place / "data")
        with mock.patch.object(monitor, "alert", side_effect=monitor.MonitorProblem("no")):
            self.monitor("run", code=2)
        self.monitor("run", code=1)
        self.assertEqual(len(self.shown), 1)
        self.assertNotIn("walnuts", str(self.shown))


@unittest.skipUnless(os.name == "nt", "NOVA acts on Windows only")
class TestAlert(unittest.TestCase):
    def test_the_words_are_never_part_of_the_script(self):
        """The real PowerShell builds it, but it is not shown."""
        title, text = 'a "b" <c> \'d\'', "$(throw 'x'); `n & é </text>"
        top = ElementTree.fromstring(monitor.alert(title, text, show=False))
        self.assertEqual([tag.text for tag in top.iter("text")], [title, text])

    def test_what_windows_is_given(self):
        done = subprocess.CompletedProcess([], 0, b"", b"")
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "made up"}), \
                mock.patch.object(monitor.subprocess, "run", return_value=done) as run:
            monitor.alert("a", "b")
            (command,), more = run.call_args
            self.assertEqual(more["env"]["NOVA_SHOW"], "yes")
            self.assertNotIn("GROQ_API_KEY", more["env"])
            self.assertTrue(os.path.isabs(command[0]))
            for problem in ({"return_value": subprocess.CompletedProcess([], 1, b"", b"off")},
                            {"side_effect": subprocess.TimeoutExpired("x", 1)},
                            {"side_effect": OSError("x")}):
                run.configure_mock(**{"side_effect": None, **problem})
                with self.assertRaises(monitor.MonitorProblem):
                    monitor.alert("a", "b")


class TestSchedule(MonitorBase):
    def test_what_windows_is_told(self):
        seen = []

        def run(command, **_more):
            seen.append(command)
            if "/XML" in command:
                seen.append(Path(command[-1]).read_bytes().decode("utf-16"))
            return subprocess.CompletedProcess(command, 0, b"")
        with mock.patch.object(timetable.subprocess, "run", run):
            self.monitor("schedule", "--minutes", "30")
            self.monitor("unschedule")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(monitor.main(["schedule", "--data", self.data]), 0)
        create, text, delete, _create, other = seen
        name = "NOVA monitoring (production)"
        self.assertEqual(create[1:5], ["/Create", "/TN", name, "/XML"])
        self.assertEqual(delete[1:], ["/Delete", "/TN", name, "/F"])
        found = {t.tag.split("}")[1]: t.text for t in
                 ElementTree.fromstring(text.split("?>", 1)[1]).iter()}
        self.assertEqual((found["Interval"], found["Arguments"]),
                         ("PT30M", "-m nova_intelligence.monitor run --env production"))
        self.assertIn("PT60M", other)
        self.assertIn(os.path.abspath(self.data), other)  # Windows starts it somewhere else

    def test_what_is_refused(self):
        with mock.patch.object(timetable.subprocess, "run") as run:
            for more in (("--minutes", "14"), ("--minutes", "1441"), ("--data", self.data)):
                self.monitor("schedule", *more, code=2)
            with mock.patch.object(releases, "running", return_value="0.1.0"):
                self.monitor("schedule", code=2)
            run.assert_not_called()

    def test_try_alert(self):
        self.monitor("try-alert")
        self.assertEqual(len(self.shown), 1)

    @unittest.skipUnless(os.environ.get("CI"), "it changes Windows' schedule, so only on GitHub")
    def test_windows_accepts_it(self):
        self.monitor("schedule", "--minutes", "30")
        self.monitor("unschedule")


if __name__ == "__main__":
    unittest.main()
