"""Development, testing and production: no copy of NOVA can open what belongs to another."""
import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from nova_intelligence import __main__ as nova
from nova_intelligence import command_log, spaces
from nova_intelligence.dashboard import server, signin, work
from tests.test_ask import CODE, DEBUG, Local
from tests.test_dashboard import PASSWORD, PRIVATE, ServerBase
from tests.test_spaces import SpaceBase
from tests.test_work import WorkBase

WORDS = {"development": "marmalade", "testing": "turbine", "production": "walnut"}


class CopyBase(SpaceBase):
    def setUp(self):
        super().setUp()
        self.file.unlink()  # no spaces unless a test makes some

    def in_copy(self, name, *args, **more):
        where = ["--data", self.plain] if name == "development" else []
        return self.nova(*args, "--env", name, *where, **more)

    def place(self, name):
        return Path(self.plain if name == "development" else
                    os.path.join(self.home, name, "data"))

    def fill(self):
        for name, word in WORDS.items():
            self.assertEqual(self.in_copy(name, "I like " + word, "--remember"), 0, self.err)

    def refused(self, says, *args):
        before = self.files(self.home)
        self.assertEqual(self.nova(*args), 2, self.out)
        self.assertIn(says, self.err)
        self.assertEqual((self.prompts, self.provider.sent, self.out), ([], [], ""))
        after = self.files(self.home)
        self.assertEqual([p for p in {*before, *after} if before.get(p) != after.get(p)
                          and not os.path.basename(p).startswith("nova_tasks.db")], [])


class TestCopies(CopyBase):
    def test_each_has_its_own_notes_and_records(self):
        self.fill()
        for name, word in WORDS.items():
            others = [str(self.place(other)) for other in WORDS if other != name]
            before = [self.files(other) for other in others]
            for args, more in ((["--memories"], {}), (["--verify"], {}), (["--status"], {}),
                               ([DEBUG], {"replies": ["y"], "provider": Local(CODE)})):
                with self.subTest(name, args=args):
                    self.assertEqual(self.in_copy(name, *args, **more), 0, self.err)
                    self.assertTrue(self.out.startswith("Copy: " + name))
                    self.assertEqual([p for p in self.touched for other in others
                                      if other in p], [])
                    if args == ["--memories"]:
                        self.assertEqual([w for w in WORDS.values() if w in self.out], [word])
            self.assertEqual([self.files(other) for other in others], before)
            self.assertTrue((self.place(name) / "nova_tasks.db").exists())
            logged = self.log(os.path.join(self.home, "" if name == "development" else name))
            self.assertEqual([e["agent"] for a, e in logged if a == "task_started"],
                             ["command:verify"])

    def test_without_a_copy_it_is_development(self):
        self.fill()
        self.assertEqual(self.nova("--memories", "--data", self.plain), 0, self.err)
        self.assertIn("marmalade", self.out)
        self.assertNotIn("Copy:", self.out)

    def test_nothing_of_another_copy_can_be_opened(self):
        self.fill()
        word = self.place("production") / "note.txt"
        word.write_text("walnut")
        home = os.path.join(self.home, "production")
        for args in (["--memories", "--data", str(self.place("production"))],
                     ["--status", "--data", home],
                     ["x", "--file", str(word)],
                     ["x", "--read", str(word), "--folder", str(self.place("production"))],
                     ["--defend", home],
                     ["--backup", home, "--data", self.plain],
                     ["--restore", home, "--data", str(self.top / "new")],
                     ["--restore", str(self.top), "--data", os.path.join(home, "new")]):
            for copy in ([], ["--env", "development"]):
                with self.subTest(args, copy=copy):
                    self.refused("belongs to the production copy of NOVA. Only --env production",
                                 *args, *copy)
        for args in (["x", "--file", str(word)], ["--backup", home]):
            self.refused("belongs to the production copy", *args, "--env", "testing")
        self.refused("belongs to the testing copy", "x", "--file",
                     os.path.join(self.home, "testing", "data", "a"), "--env", "production")

    def test_a_link_into_another_copy(self):
        self.fill()
        link = self.top / "link"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.place("production"))],
                       check=True, stdout=subprocess.DEVNULL,
                       env={"SystemRoot": os.environ["SystemRoot"], "PATH": os.environ["PATH"]})
        self.addCleanup(os.rmdir, link)
        self.refused("belongs to the production copy", "--memories", "--data", str(link))

    def test_a_folder_that_holds_another_copy(self):
        args = ["x", "--read", "a.txt", "--folder", self.home, "--data", self.plain]
        self.nova(*args)
        self.assertNotIn("copy of NOVA", self.err)  # there is no other copy yet
        self.fill()
        self.refused("holds a folder of the testing copy of NOVA", *args)
        self.refused("holds a folder of the testing copy", "--defend", self.home, "--env",
                     "production")

    def test_a_network_path_could_lead_to_another_copy(self):
        args = ["--memories", "--data", r"\\nowhere.invalid\share"]
        self.fill()
        real = os.path.realpath
        with mock.patch.object(spaces.os.path, "realpath", side_effect=lambda path: (
                self.fail("it was contacted") if "nowhere" in path else real(path))):
            self.refused("a network path could lead", *args)

    def test_only_development_takes_a_data_folder(self):
        for name in ("testing", "production"):
            self.refused("has its own data folder", "--memories", "--env", name, "--data",
                         self.plain)
            self.assertFalse(self.place(name).exists())

    def test_a_copy_is_only_for_the_command_that_names_it(self):
        self.in_copy("production", "--memories")
        self.assertEqual(spaces.copy(), "development")
        with mock.patch.object(nova.spaces, "choose", side_effect=KeyboardInterrupt):
            self.in_copy("production", "--memories")
        self.assertEqual(spaces.copy(), "development")


class TestSpacesOfACopy(CopyBase):
    def list_in(self, name, folder):
        path = Path(spaces.file(name))
        path.parent.mkdir(exist_ok=True)
        for part in ("nova", "files"):
            (folder / part).mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"commercial": {"data": str(folder / "nova"),
                                                   "folders": [str(folder / "files")]}}))

    def test_each_copy_has_spaces_of_its_own(self):
        real, trial = self.top / "real", self.top / "trial"
        self.list_in("production", real)
        self.list_in("development", trial)
        space = ("--space", "commercial")
        self.assertEqual(self.nova("I like walnut", "--remember", "--env", "production", *space),
                         0, self.err)
        self.assertTrue(self.out.startswith("Copy: production, with no release yet\nSpace: commercial\n"))
        self.assertTrue((real / "nova" / "nova_memory.db").exists())
        self.assertFalse(self.place("production").exists())
        self.assertEqual(self.nova("--memories", *space), 0, self.err)
        self.assertNotIn("walnut", self.out)
        for args in (["--memories", "--data", str(real / "nova")],
                     ["x", "--file", str(real / "files" / "a.txt"), "--data", self.plain]):
            self.refused("belongs to the production copy", *args)
        self.refused("holds a folder of the production copy", "--defend", str(real))
        self.refused("belongs to the development copy", "x", "--file",
                     str(trial / "files" / "a.txt"), "--env", "production")
        self.refused("the commercial space is not set up", "--memories", "--env", "testing",
                     *space)

    def test_two_copies_can_not_list_the_same_folder(self):
        for name in ("production", "testing"):
            self.list_in(name, self.top / "one")
        self.refused("belongs to the production copy", "--memories", "--env", "testing",
                     "--space", "commercial")

    def test_a_list_nova_can_not_read_stops_every_copy(self):
        self.list_in("production", self.top / "one")
        Path(spaces.file("production")).write_text("{")
        for args in (["--data", self.plain], ["--env", "testing"], ["--env", "production"]):
            self.assertEqual(self.nova("--memories", *args), 2)
            self.assertIn(os.path.join("production", "spaces.json"), self.err)


class TestMovingBackups(CopyBase):
    def test_what_may_go_where(self):
        self.fill()
        made = {}
        for name in WORDS:
            to = self.top / ("to-" + name)
            to.mkdir()
            self.assertEqual(self.in_copy(name, "--backup", str(to)), 0, self.err)
            made[name], = to.iterdir()
        for name in WORDS:
            for into in WORDS:
                with self.subTest(made_in=name, into=into):
                    shutil.rmtree(self.place(into), True)
                    code = self.in_copy(into, "--restore", str(made[name]))
                    if name in ("development", into):
                        self.assertEqual(code, 0, self.err)
                        self.assertIn("--data" if into == "development" else "--env " + into,
                                      self.out.split("To use it")[1])
                        self.in_copy(into, "--memories")
                        self.assertIn(WORDS[name], self.out)
                    else:
                        self.assertEqual(code, 2)
                        self.assertIn("belongs to the {} copy of NOVA".format(name), self.err)
                        self.assertFalse(self.place(into).exists())
        self.assertEqual(self.in_copy("production", "--restore", str(made["production"])), 2)

    def test_the_first_thing_a_new_copy_does_is_a_restore(self):
        self.assertEqual(self.nova("I like tea", "--remember", "--data", self.plain), 0)
        self.assertEqual(self.nova("--backup", str(self.top), "--data", self.plain), 0, self.err)
        made, = self.top.glob("nova-backup-*")
        listed = json.loads((made / "backup.json").read_text())
        for copy, code in (("elsewhere", 2), ([], 2), (None, 0)):  # None: from before copies
            found = {**listed, "copy": copy}
            if copy is None:
                del found["copy"]
            (made / "backup.json").write_text(json.dumps(found))
            self.assertEqual(self.nova("--restore", str(made), "--env", "production"), code)
            self.assertEqual("backup.json is damaged" in self.err, code == 2, self.err)
        self.assertEqual(self.in_copy("production", "--memories"), 0)
        self.assertIn("tea", self.out)


class TestDashboards(ServerBase):
    def make(self, name, **more):
        with spaces.using(name):
            if not signin.is_set():
                signin.set_password(PASSWORD + name)
            made = server.Dashboard(self.provider, self.data, port=0, **more)
        self.addCleanup(made.server_close)
        return made

    def test_a_password_and_a_cookie_for_each(self):
        for name in ("testing", "production"):
            made = self.make(name)
            self.assertEqual(made.cookie, "nova_dashboard_" + name)
            self.assertIsNone(made.signin.sign_in(PASSWORD))  # development's
        self.assertTrue(self.enter()["Cookie"].startswith("nova_dashboard_development="))
        mine = self.enter()
        both = "nova_dashboard_production=x; " + mine["Cookie"]  # as a browser sends them
        self.assertEqual(self.send("GET", "/api/health", **{**mine, "Cookie": both})[0], 200)
        other = mine["Cookie"].replace("development", "production")
        self.assertEqual(self.send("GET", "/api/health", **{**mine, "Cookie": other})[0], 401)

    def test_the_page_says_which_one_it_is(self):
        for name in spaces.COPIES:
            page = self.make(name).files["/"][0].decode()
            self.assertEqual(re.findall(r'<span class="copy">(\w+)</span>', page), [name] * 2)

    def test_the_command_opens_the_right_one(self):
        for name, port in server.PORTS.items():
            with mock.patch.object(server, "Dashboard", side_effect=OSError) as made, \
                    mock.patch.object(nova.getpass, "getpass", return_value=PASSWORD):
                self.data = None
                self.run_nova("--dashboard", "--env", name, provider=Local())
            self.assertEqual(made.call_args.kwargs["port"], port)
            self.assertIn("127.0.0.1:{}. ".format(port), self.err)
            with spaces.using(name):
                self.assertTrue(signin.is_set())
                self.assertEqual(command_log.folder(), os.path.dirname(signin.path()))


class TestWorkOfACopy(WorkBase):
    def test_what_the_page_starts_stays_in_its_copy(self):
        data = Path(self.home, "production", "data")
        data.mkdir(parents=True)
        secret = Path(self.home, "testing", "data")
        secret.mkdir(parents=True)
        (secret / "a.txt").write_text(PRIVATE)
        chosen = spaces.using("production")
        chosen.__enter__()
        self.addCleanup(chosen.__exit__, None, None, None)
        self.server.desk = work.Desk(self.provider, str(data), None, [self.data])
        self.start("", "memories")
        self.assertIn("nothing", self.end().lower())
        self.start("What?", "read", str(secret / "a.txt"))
        self.assertIn("not in a folder NOVA may read", self.end())
        self.assertEqual(self.provider.sent, [])
        self.assertTrue((data / "nova_tasks.db").exists())
        self.assertFalse((Path(self.data) / "nova_tasks.db").exists())
        self.assertEqual(spaces.copy(), "production")  # work must not change it for the rest


if __name__ == "__main__":
    unittest.main()
