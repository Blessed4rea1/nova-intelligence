"""The dashboard's pages about the past only read, show nothing that fails its check, and keep
the two spaces apart. CIE runs here on made-up databases only."""
import hashlib
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from nova_intelligence import command_log, history, records
from nova_intelligence.cie.engine import CIE
from nova_intelligence.orchestration import ContextAuthority, ExecutionResult, Task, TaskLog
from nova_intelligence.providers import ProviderTimeoutError
from tests.test_ask import CODE, DEBUG, AskBase, Local

PRIVATE = "words nobody should see"


def prints(*folders):
    return {str(path): (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
            for folder in folders for path in Path(folder).rglob("*") if path.is_file()}


class Base(AskBase):
    def write(self, *runs, folder=None):
        """Record made-up runs, each ``(name, error or None, approved, cloud)``."""
        context = ContextAuthority({"u": []}).issue("u")
        with TaskLog(os.path.join(folder or self.data, "nova_tasks.db")) as log:
            for name, error, approved, cloud in runs:
                run = log.started(Task("t", name, {}, {}), context, True, 1,
                                  {"approval": "given"} if approved else None,
                                  (cloud, True) if cloud else None)
                log.finished(run, ExecutionResult("t", name, error is None, error_code=error,
                                                  error_message=error and PRIVATE))

    def damage(self, folder, name="nova_tasks.db", query="UPDATE audit SET payload="
               "replace(payload, 'coder', 'other')"):
        db = sqlite3.connect(os.path.join(folder, name))
        with db:
            self.assertGreater(db.execute(query).rowcount, 0)
        db.close()

    def seen(self, show="all", skip=0, space=None):
        return history.activity(self.data, space, show, skip)


class TestActivity(Base):
    def test_what_each_choice_shows(self):
        self.write(("coder", None, False, None), ("tool:read_file", None, True, None),
                   ("writer", "PROVIDER_TIMEOUT", False, None), ("llm", None, False, "groq"))
        found = self.seen()
        self.assertEqual([(r["what"], r["result"], r["approved"], r["cloud"])
                          for r in found["runs"]],
                         [("llm", "done", False, "groq"),
                          ("writer", "failed: PROVIDER_TIMEOUT", False, None),
                          ("Action: read file", "done", True, None),
                          ("coder", "done", False, None)])
        self.assertEqual(found["counts"], {"all": 4, "approved": 1, "problems": 1, "cloud": 1})
        for show, name in (("approved", "Action: read file"), ("problems", "writer"),
                           ("cloud", "llm")):
            found = self.seen(show)
            self.assertEqual(([r["what"] for r in found["runs"]], found["count"]), ([name], 1))
            self.assertNotIn(PRIVATE, str(found))

    def test_pages(self):
        self.write(*[("a{}".format(n), None, False, None) for n in range(history.PAGE + 3)])
        first, second = self.seen(), self.seen(skip=history.PAGE)
        self.assertEqual((len(first["runs"]), len(second["runs"])), (history.PAGE, 3))
        self.assertEqual((first["count"], first["runs"][0]["what"]), (53, "a52"))
        self.assertEqual([r["what"] for r in second["runs"]], ["a2", "a1", "a0"])
        self.assertEqual(self.seen(skip=999)["runs"], [])

    def test_nothing_yet(self):
        self.assertEqual(self.seen(), {"problems": [], "count": 0, "skip": 0, "runs": [],
                                       "counts": dict.fromkeys(history.SHOWS, 0)})

    def test_commands_come_from_the_log_beside_the_spaces(self):
        self.write(("coder", None, False, None))
        command_log.recorded("backup", None, lambda: 0)
        command_log.refused("sign-in", None, "WRONG_PASSWORD")
        self.assertEqual([(r["what"], r["result"]) for r in self.seen()["runs"]],
                         [("Command: sign-in", "refused: WRONG_PASSWORD"),
                          ("Command: backup", "done"), ("coder", "done")])
        self.data = self.home  # that log itself: each entry once
        self.assertEqual(self.seen()["count"], 2)

    def test_the_spaces_stay_apart(self):
        for space in (None, "personal", "commercial"):
            command_log.recorded("backup", space, lambda: 0)
            command_log.refused("read" + (space or "none"), space)
        for space in (None, "personal", "commercial"):
            with self.subTest(space):
                self.assertEqual([r["what"] for r in self.seen(space=space)["runs"]],
                                 ["Command: read" + (space or "none"), "Command: backup"])

    def test_a_damaged_log_is_named_and_not_shown(self):
        self.write(("coder", None, False, None))
        command_log.recorded("backup", None, lambda: 0)
        self.damage(self.data)
        found = self.seen()
        self.assertEqual([r["what"] for r in found["runs"]], ["Command: backup"])
        self.assertEqual(len(found["problems"]), 1)
        self.assertTrue(found["problems"][0].startswith("Task log: "))
        self.damage(self.home, query="UPDATE audit SET payload=replace(payload, 'backup', 'x')")
        found = self.seen()
        self.assertEqual((found["runs"], len(found["problems"])), ([], 2))

    def test_hidden_characters_show_as_codes(self):
        run = {"at": 1, "name": "tool:x\u202e", "result": "failed: \x1b", "approved": False,
               "cloud": "g\u200b"}
        with mock.patch.object(records, "tasks", return_value=("", [run])):
            shown = history.activity(self.data, None, "all", 0)["runs"][0]
        self.assertEqual((shown["what"], shown["result"], shown["cloud"]),
                         ("Action: x<U+202E>", "failed: <U+001B>", "g<U+200B>"))


class TestKept(Base):
    def parts(self, space=None):
        return {p["name"]: (p["state"], p["text"])
                for p in history.kept(self.data, space)["parts"]}

    def test_every_record_has_a_line(self):
        self.run_nova(DEBUG, replies=["y"], provider=Local(CODE))
        parts = self.parts()
        self.assertEqual(list(parts), [
            "Task log", "CIE's records", "The router's records", "Memory",
            "Backups of changed files", "Reviewed programs", history.COMMANDS, "Last backup",
            "Encrypted backup", "Monitoring"])
        self.assertEqual([parts[n][0] for n in ("Task log", "The router's records", "Memory",
                                                history.COMMANDS)],
                         ["ok", "ok", "nothing", "nothing"])
        self.damage(self.data, query="DELETE FROM audit WHERE id=1")
        self.assertEqual(self.parts()["Task log"][0], "problem")

    def test_the_last_backup(self):
        self.assertEqual(self.parts()["Last backup"][0], "look")
        with self.assertRaises(ValueError):
            command_log.recorded("backup", None, lambda: int("x"))
        self.assertEqual(self.parts()["Last backup"][0], "look")  # it failed
        command_log.recorded("backup", "commercial", lambda: 0)
        self.assertEqual(self.parts()["Last backup"][0], "look")
        self.assertEqual(self.parts("personal")["Last backup"][0], "look")
        state, text = self.parts("commercial")["Last backup"]
        self.assertEqual((state, "which folder" in text), ("ok", False))
        command_log.recorded("backup", None, lambda: 0)
        state, text = self.parts()["Last backup"]
        self.assertEqual((state, "doesn't say of which folder" in text), ("ok", True))
        self.assertIn(time.strftime("%Y"), text)
        with mock.patch.object(history.time, "time", return_value=time.time() + 31 * 86400):
            state, text = self.parts()["Last backup"]
        self.assertEqual((state, "over 30 days ago" in text), ("look", True))
        self.data = self.home
        self.assertEqual(self.parts()["Last backup"][0], "ok")

    def test_a_damaged_command_log(self):
        command_log.recorded("backup", None, lambda: 0)
        self.damage(self.home, query="UPDATE audit SET payload=replace(payload, 'backup', 'x')")
        parts = self.parts()
        self.assertEqual((parts[history.COMMANDS][0], parts["Last backup"][0]),
                         ("problem", "problem"))


class TestCie(Base):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, folder, True)
        cls.made = folder
        cie = CIE(os.path.join(folder, "nova_cie.db"), live_batch=60)
        try:
            for _ in range(6):
                cie.run_cycle()
                if len(cie.reg.history(cie.name)) > 1:
                    break
            cls.report = cie.report()
        finally:
            cie.store.close()

    def setUp(self):
        super().setUp()
        history._reports.clear()
        for name in os.listdir(self.made):
            shutil.copy2(os.path.join(self.made, name), self.data)

    def test_the_first_version_against_the_one_in_use(self):
        one, two = history.cie(self.data)["parts"]
        report, right = one["report"], self.report
        self.assertEqual(report["baseline"]["version"], "inquiry_router@v1")
        self.assertNotEqual(report["current"]["version"], "inquiry_router@v1")
        for key in ("baseline", "current"):
            self.assertEqual((report[key]["version"], report[key]["right"], report[key]["unsure"]),
                             tuple(right[key][k] for k in ("config", "accuracy", "abstain_rate")))
        self.assertEqual((report["gain"], report["range"], report["proven"], report["questions"]),
                         (right["improvement"]["accuracy_delta"], right["improvement"]["ci95"],
                          True, 1000))
        self.assertTrue(report["trial"])
        self.assertEqual([h["version"] for h in report["history"]],
                         [report["current"]["version"], "inquiry_router@v1"])
        self.assertEqual(sum(report["tried"].values()), right["experiments"] - 1)
        self.assertEqual((two["name"], two["state"], "report" in two),
                         ("Task router", "nothing", False))

    def test_the_router(self):
        CIE(os.path.join(self.data, "nova_router.db"), history.AgentRouter).store.close()
        two = history.cie(self.data)["parts"][1]["report"]
        self.assertEqual(two["baseline"], two["current"])
        self.assertEqual((two["gain"], two["proven"], two["trial"]), (0, False, False))

    def test_it_compares_again_only_after_a_change(self):
        with mock.patch.object(history, "_compare", return_value={"n": 1}) as compare:
            history.cie(self.data)
            history.cie(self.data)
            self.assertEqual(compare.call_count, 1)
            path = os.path.join(self.data, "nova_cie.db")
            os.utime(path, (1, 1))
            history.cie(self.data)
            self.assertEqual(compare.call_count, 2)

    def test_settings_changed_behind_the_log_are_not_shown(self):
        history.cie(self.data)  # even if a good report is remembered
        self.damage(self.data, "nova_cie.db", "UPDATE configs SET body='{}' WHERE version=1")
        one = history.cie(self.data)["parts"][0]
        self.assertEqual((one["state"], "report" in one), ("problem", False))
        self.assertIn("differ", one["text"])

    def test_a_report_that_fails_is_a_problem(self):
        with mock.patch.object(history, "_compare", side_effect=RuntimeError("no\u202e")):
            one = history.cie(self.data)["parts"][0]
        self.assertEqual((one["state"], one["text"], "report" in one), ("problem", "no<U+202E>",
                                                                        False))

    def test_nothing_is_written_anywhere(self):
        self.run_nova(DEBUG, replies=["y"], provider=Local(ProviderTimeoutError("x")))
        command_log.recorded("backup", None, lambda: 0)
        before = prints(self.data, self.home)
        self.assertGreater(len(before), 6)
        opened, connect = [], sqlite3.connect

        def watch(path, *args, **kwargs):
            opened.append(str(path))
            return connect(path, *args, **kwargs)
        with mock.patch.object(sqlite3, "connect", watch):
            for show in history.SHOWS:
                history.activity(self.data, None, show, 0)
            history.kept(self.data, None)
            history.cie(self.data)
        self.assertEqual(prints(self.data, self.home), before)
        self.assertGreater(len(opened), 5)
        self.assertEqual([p for p in opened if not p.endswith("?mode=ro")], [])


if __name__ == "__main__":
    unittest.main()
