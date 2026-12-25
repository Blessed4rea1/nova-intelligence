"""The launcher must stop ALIA when anything changes a locked setting.

Small stand-in scripts run in real child processes. The real ALIA is not used.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from nova_intelligence.alia.launcher import EXIT_CODE
from nova_intelligence.alia.process import LAUNCHER
from nova_intelligence.alia.sandbox import SandboxPaths, build_sandbox_environment


class TestLauncher(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.alia = base / "alia"
        (base / "nova").mkdir()
        self.alia.mkdir()
        paths = SandboxPaths.create(base / "nova", self.alia, base / "nova" / ".sandbox")
        self.env = build_sandbox_environment(paths)

    def run_script(self, code, launcher=True):
        script = self.alia / "app.py"
        script.write_text(code, encoding="utf-8")
        command = [sys.executable] + ([str(LAUNCHER)] if launcher else []) + [str(script)]
        return subprocess.run(command, cwd=str(self.alia), env=self.env, capture_output=True,
                              text=True, timeout=60)

    def assert_stopped(self, code, name):
        done = self.run_script("import os\n" + code + "\nprint('REACHED')")
        self.assertEqual(done.returncode, EXIT_CODE, done.stderr)
        self.assertNotIn("REACHED", done.stdout)
        self.assertIn(name, done.stderr)
        self.assertNotIn("new-value", done.stderr)  # values may be secret

    def test_changing_a_locked_setting_stops_the_process(self):
        for name in ("ALIA_AI_PROVIDER", "ALIA_AI_BASE_URL", "ALIA_DB_PATH",
                     "ALIA_EXTRACTION_MODE", "GROQ_API_KEY", "HTTPS_PROXY",
                     "ALIA_LOGIN_MAX_ATTEMPTS"):
            with self.subTest(name=name):
                self.assert_stopped(f"os.environ[{name!r}] = 'new-value'", name)

    def test_every_way_of_changing_the_environment_is_covered(self):
        for code in ("os.environ.update(ALIA_HOST='new-value')",
                     "os.environ.setdefault('ALIA_NEW', 'new-value')",
                     "os.putenv('ALIA_HOST', 'new-value')",
                     "del os.environ['ALIA_HOST']",
                     "os.environ.pop('ALIA_HOST')",
                     "os.environ.clear()"):
            with self.subTest(code=code):
                self.assert_stopped(code, "ALIA_")

    def test_adding_a_setting_the_sandbox_did_not_set_is_refused(self):
        for name in ("ALIA_MEMORY_RECALL", "OTHER_API_KEY", "FTP_PROXY"):
            with self.subTest(name=name):
                self.assertNotIn(name, self.env)
                self.assert_stopped(f"os.environ[{name!r}] = 'new-value'", name)

    def test_the_script_cannot_catch_its_way_past_the_lock(self):
        self.assert_stopped("try:\n    os.environ['ALIA_HOST'] = 'new-value'\n"
                            "except BaseException:\n    pass", "ALIA_HOST")

    def test_settings_file_loader_that_overrides_is_stopped(self):
        """The same behaviour as ALIA's envfile.load(path, override=True)."""
        (self.alia / "fake.env").write_text("SAFE=1\nALIA_AI_PROVIDER=new-value\n",
                                            encoding="utf-8")
        self.assert_stopped(
            "for line in open('fake.env', encoding='utf-8').read().split():\n"
            "    key, value = line.split('=')\n    os.environ[key] = value", "ALIA_AI_PROVIDER")

    def test_harmless_changes_are_allowed(self):
        done = self.run_script(
            "import os\nos.environ['ALIA_HOST'] = os.environ['ALIA_HOST']\n"
            "os.environ['OTHER'] = '1'\ndel os.environ['OTHER']\nprint('REACHED')")
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "REACHED"), done.stderr)

    def test_script_runs_as_if_started_directly(self):
        (self.alia / "helper.py").write_text("NAME = 'local helper'", encoding="utf-8")
        code = ("import json, os, sys, helper\n"
                "print(json.dumps([__name__, os.path.abspath(__file__), sys.argv, sys.path[0],\n"
                "    os.getcwd(), helper.NAME, dict(os.environ)]))\nsys.exit(3)")
        direct, locked = self.run_script(code, launcher=False), self.run_script(code)
        self.assertEqual((direct.returncode, locked.returncode), (3, 3), locked.stderr)
        self.assertEqual(json.loads(locked.stdout), json.loads(direct.stdout))

    def test_script_in_a_subfolder_can_import_alia(self):
        """ALIA's password setup is run by path but imports from the main folder."""
        folder = self.alia / "alia" / "security"
        folder.mkdir(parents=True)
        for package in (self.alia / "alia", folder):
            (package / "__init__.py").write_text("", encoding="utf-8")
        (self.alia / "config.py").write_text("NAME = 'main folder'", encoding="utf-8")
        (folder / "auth.py").write_text("import config\nNAME = config.NAME", encoding="utf-8")
        script = folder / "setup_password.py"
        script.write_text("from alia.security.auth import NAME\nprint(NAME)", encoding="utf-8")
        before = sorted(self.alia.rglob("*"))
        done = subprocess.run([sys.executable, str(LAUNCHER), str(script)], cwd=str(self.alia),
                              env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "main folder"), done.stderr)
        self.assertEqual(sorted(self.alia.rglob("*")), before)  # no __pycache__ left behind

    def test_nova_modules_are_not_importable_by_accident(self):
        """NOVA's own folder must not shadow or leak into ALIA's imports."""
        done = self.run_script("import sys\nprint(any('nova_intelligence' in p for p in sys.path))")
        self.assertEqual(done.stdout.strip(), "False", done.stderr)


if __name__ == "__main__":
    unittest.main()
