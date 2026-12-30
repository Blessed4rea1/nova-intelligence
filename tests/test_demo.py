"""The demo shows what it says, cleans up, and doesn't claim what it didn't see."""
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from demo import __main__ as demo
from tests.running import TOP


@unittest.skipUnless(os.name == "nt", "NOVA acts on Windows only")
class TestDemo(unittest.TestCase):
    def setUp(self):
        top = tempfile.TemporaryDirectory()
        self.addCleanup(top.cleanup)
        self.top = os.path.realpath(top.name)

    def main(self, *args, all):
        out = io.StringIO()
        with mock.patch.object(demo.Demo, "all", all), \
                mock.patch.object(tempfile, "tempdir", self.top), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = demo.main(args)
        self.assertEqual(os.listdir(self.top), [])
        return code, out.getvalue()

    def test_the_whole_demo(self):
        # Its temporary folder and the person's own user folder are both looked at afterwards.
        temp, home = Path(self.top, "temp"), Path(self.top, "home")
        temp.mkdir()
        home.mkdir()
        env = {**os.environ, "TEMP": str(temp), "TMP": str(temp), "USERPROFILE": str(home),
               "HOME": str(home)}
        done = subprocess.run([sys.executable, "-m", "demo"], cwd=TOP, env=env, timeout=600,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT)
        out = done.stdout.decode("utf-8", "replace")
        self.assertEqual(done.returncode, 0, out)
        self.assertNotIn("Traceback", out)
        self.assertEqual(re.findall(r"(?m)^(\d+)\. .*\n=", out.replace("\r", "")),
                         [str(n) for n in range(1, 11)])
        for shown in ("Nothing was written", "NOVA noticed the changed entry",
                      "The broken version was tried on a copy of the data and refused",
                      "The notes from before and after the update are both there"):
            self.assertIn("[shown] " + shown, out)
        self.assertEqual((os.listdir(str(temp)), os.listdir(str(home))), ([], []))

    def test_it_stops_when_nova_does_not_do_what_it_says(self):
        code, out = self.main(all=lambda it: it.check("The file is back", False, model=True))
        self.assertEqual(code, 1)
        self.assertIn("This was not shown: The file is back", out)
        self.assertNotIn("[shown]", out)

    def test_a_real_model_that_falls_short_is_said_to(self):
        code, out = self.main("--real", all=lambda it: it.check("It answered", False, model=True))
        self.assertEqual(code, 0)
        self.assertIn("[not this time] It answered", out)
        self.assertIn("1 of the model's answers fell short", out)
        # What NOVA itself promises has to hold with any model.
        code, _ = self.main("--real", all=lambda it: it.check("Nothing was written", False))
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
