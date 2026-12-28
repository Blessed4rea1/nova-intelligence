"""Tests for the isolated ALIA process manager."""

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from nova_intelligence.alia.process import (
    LAUNCHER,
    ALIAProcessError,
    ALIAProcessManager,
)
from nova_intelligence.alia.sandbox import SandboxPaths


class TestALIAProcessManager(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.nova = self.base / "nova"
        self.alia = self.base / "alia"
        self.runtime = self.nova / ".sandbox" / "alia"

        self.nova.mkdir()
        self.alia.mkdir()

        (self.alia / "alia" / "security").mkdir(parents=True)
        (self.alia / "app.py").write_text(
            "pass\n",
            encoding="utf-8",
        )
        (
            self.alia / "alia" / "security" / "setup_password.py"
        ).write_text(
            "pass\n",
            encoding="utf-8",
        )

        self.python = self.alia / ".venv" / "Scripts" / "python.exe"
        self.python.parent.mkdir(parents=True)
        self.python.write_bytes(b"test interpreter")

        self.paths = SandboxPaths.create(
            self.nova,
            self.alia,
            self.runtime,
        )

        self.manager = ALIAProcessManager(
            self.paths,
            self.python,
            port=5051,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_rejects_invalid_startup_timeout(self):
        original = self.manager.startup_timeout
        try:
            for timeout in (0, -1, float("inf"), float("nan"), True, 301):
                with self.subTest(timeout=timeout):
                    self.manager.startup_timeout = timeout
                    with self.assertRaises(ALIAProcessError):
                        self.manager._validate_configuration()
        finally:
            self.manager.startup_timeout = original

    def test_rejects_invalid_shutdown_timeout(self):
        original = self.manager.shutdown_timeout
        try:
            for timeout in (0, -1, float("inf"), float("nan"), True, 301):
                with self.subTest(timeout=timeout):
                    self.manager.shutdown_timeout = timeout
                    with self.assertRaises(ALIAProcessError):
                        self.manager._validate_configuration()
        finally:
            self.manager.shutdown_timeout = original

    def test_accepts_maximum_process_timeouts(self):
        original_startup = self.manager.startup_timeout
        original_shutdown = self.manager.shutdown_timeout
        try:
            self.manager.startup_timeout = 300
            self.manager.shutdown_timeout = 300
            self.manager._validate_configuration()
        finally:
            self.manager.startup_timeout = original_startup
            self.manager.shutdown_timeout = original_shutdown

    def create_database(self, configured=True):
        self.runtime.mkdir(parents=True, exist_ok=True)

        conn = sqlite3.connect(self.paths.database_path)
        try:
            conn.execute(
                """
                CREATE TABLE auth_credentials (
                    id INTEGER PRIMARY KEY,
                    password_hash TEXT NOT NULL
                )
                """
            )

            if configured:
                conn.execute(
                    """
                    INSERT INTO auth_credentials
                    (id, password_hash)
                    VALUES (1, 'test-hash')
                    """
                )
            conn.commit()
        finally:
            conn.close()

    def test_password_check_does_not_create_database(self):
        self.assertFalse(self.manager._password_is_configured())
        self.assertFalse(self.paths.database_path.exists())

    def test_incomplete_database_allows_password_setup(self):
        self.create_database(configured=False)

        self.assertFalse(self.manager._password_is_configured())

    def test_existing_password_is_detected(self):
        self.create_database(configured=True)

        self.assertTrue(self.manager._password_is_configured())

    def test_provision_refuses_existing_password(self):
        self.create_database(configured=True)

        with patch(
            "nova_intelligence.alia.process.subprocess.run"
        ) as run:
            with self.assertRaises(ALIAProcessError):
                self.manager.provision_password()

        run.assert_not_called()

    def test_provision_refuses_when_process_is_running(self):
        process = Mock()
        process.poll.return_value = None
        self.manager.process = process

        with patch(
            "nova_intelligence.alia.process.subprocess.run"
        ) as run:
            with self.assertRaises(ALIAProcessError):
                self.manager.provision_password()

        run.assert_not_called()

    def test_provision_uses_sandbox_environment(self):
        self.runtime.mkdir(parents=True)

        def fake_setup(*args, **kwargs):
            self.create_database(configured=True)
            return SimpleNamespace(returncode=0)

        with patch(
            "nova_intelligence.alia.process.subprocess.run",
            side_effect=fake_setup,
        ) as run:
            self.manager.provision_password()

        args, kwargs = run.call_args

        self.assertEqual(args[0][0], str(self.python))
        self.assertEqual(args[0][1:], [str(LAUNCHER), str(self.manager.setup_script)])
        self.assertEqual(kwargs["cwd"], str(self.alia))
        self.assertEqual(
            kwargs["env"]["ALIA_DB_PATH"],
            str(self.paths.database_path),
        )
        self.assertNotEqual(
            kwargs["env"]["ALIA_DB_PATH"],
            str(self.paths.production_database_path),
        )
        self.assertFalse(kwargs["check"])

    def test_failed_setup_raises_error(self):
        with patch(
            "nova_intelligence.alia.process.subprocess.run",
            return_value=SimpleNamespace(returncode=1),
        ):
            with self.assertRaises(ALIAProcessError):
                self.manager.provision_password()

    def test_success_without_credentials_is_rejected(self):
        def fake_setup(*args, **kwargs):
            self.create_database(configured=False)
            return SimpleNamespace(returncode=0)

        with patch(
            "nova_intelligence.alia.process.subprocess.run",
            side_effect=fake_setup,
        ):
            with self.assertRaises(ALIAProcessError):
                self.manager.provision_password()

    def test_healthcheck_accepts_expected_login_url(self):
        response = Mock()
        response.status = 200
        response.geturl.return_value = "http://127.0.0.1:5051/login"
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)

        opener = Mock()
        opener.open.return_value = response

        with patch(
            "nova_intelligence.alia.process.urllib.request.build_opener",
            return_value=opener,
        ):
            self.assertTrue(self.manager._healthy())

    def test_healthcheck_rejects_redirected_url(self):
        response = Mock()
        response.status = 200
        response.geturl.return_value = "http://127.0.0.1:5051/unexpected"
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)

        opener = Mock()
        opener.open.return_value = response

        with patch(
            "nova_intelligence.alia.process.urllib.request.build_opener",
            return_value=opener,
        ):
            self.assertFalse(self.manager._healthy())

    def test_healthcheck_does_not_follow_http_redirect(self):
        import urllib.error

        opener = Mock()
        opener.open.side_effect = urllib.error.HTTPError(
            "http://127.0.0.1:5051/login",
            302,
            "Found",
            {},
            None,
        )

        with patch(
            "nova_intelligence.alia.process.urllib.request.build_opener",
            return_value=opener,
        ):
            self.assertFalse(self.manager._healthy())

        opener.open.assert_called_once()

    def test_start_rejects_log_symlink_outside_sandbox(self):
        self.create_database(configured=True)

        target = self.base / "outside.log"
        target.write_text("do not modify", encoding="utf-8")

        link = self.manager.log_path
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("File symlink creation is unavailable.")

        with patch(
            "nova_intelligence.alia.process.subprocess.Popen"
        ) as popen:
            with self.assertRaises(ALIAProcessError):
                self.manager.start()

        popen.assert_not_called()
        self.assertEqual(
            target.read_text(encoding="utf-8"),
            "do not modify",
        )

    def test_start_rejects_hard_linked_log_outside_sandbox(self):
        self.create_database(configured=True)

        target = self.base / "outside.log"
        target.write_text("do not modify", encoding="utf-8")

        try:
            os.link(str(target), str(self.manager.log_path))
        except (OSError, NotImplementedError):
            self.skipTest("Hard-link creation is unavailable.")

        self.assertEqual(os.stat(str(self.manager.log_path)).st_nlink, 2)

        with patch(
            "nova_intelligence.alia.process.subprocess.Popen"
        ) as popen:
            with self.assertRaises(ALIAProcessError):
                self.manager.start()

        popen.assert_not_called()
        self.assertEqual(
            target.read_text(encoding="utf-8"),
            "do not modify",
        )

    def test_start_rejects_directory_as_log_path(self):
        self.create_database(configured=True)
        self.manager.log_path.mkdir()

        with patch(
            "nova_intelligence.alia.process.subprocess.Popen"
        ) as popen:
            with self.assertRaises(ALIAProcessError):
                self.manager.start()

        popen.assert_not_called()

    def test_start_requires_configured_password(self):
        with patch(
            "nova_intelligence.alia.process.subprocess.Popen"
        ) as popen:
            with self.assertRaises(ALIAProcessError):
                self.manager.start()

        popen.assert_not_called()

    def test_start_refuses_when_port_is_busy(self):
        self.create_database(configured=True)

        with patch.object(
            self.manager,
            "_port_available",
            return_value=False,
        ):
            with patch(
                "nova_intelligence.alia.process.subprocess.Popen"
            ) as popen:
                with self.assertRaises(ALIAProcessError):
                    self.manager.start()

        popen.assert_not_called()

    def test_start_uses_argument_list_without_shell(self):
        self.create_database(configured=True)

        process = Mock()
        process.poll.return_value = None

        with patch.object(
            self.manager,
            "_port_available",
            return_value=True,
        ), patch.object(
            self.manager,
            "_healthy",
            return_value=True,
        ), patch(
            "nova_intelligence.alia.process._start_tied_to_nova",
            return_value=(process, None),
        ) as popen:
            url = self.manager.start()

        args, kwargs = popen.call_args

        self.assertEqual(
            args[0],
            [str(self.python), str(LAUNCHER), str(self.manager.app_script)],
        )
        self.assertEqual(kwargs["cwd"], str(self.alia))
        self.assertEqual(
            kwargs["env"]["ALIA_DB_PATH"],
            str(self.paths.database_path),
        )
        self.assertEqual(kwargs["stdin"], -3)
        self.assertNotIn("shell", kwargs)
        self.assertEqual(url, "http://127.0.0.1:5051/login")

        self.manager.stop()

    def test_start_rejects_early_process_exit(self):
        self.create_database(configured=True)

        process = Mock()
        process.poll.return_value = 1
        process.returncode = 1

        with patch.object(
            self.manager,
            "_port_available",
            return_value=True,
        ), patch(
            "nova_intelligence.alia.process._start_tied_to_nova",
            return_value=(process, None),
        ):
            with self.assertRaises(ALIAProcessError):
                self.manager.start()

        process.terminate.assert_not_called()

    def test_stop_terminates_managed_process(self):
        process = Mock()
        process.poll.return_value = None
        self.manager.process = process

        self.manager.stop()

        process.terminate.assert_called_once()
        process.wait.assert_called_once()
        self.assertIsNone(self.manager.process)

    def test_stop_kills_after_termination_timeout(self):
        process = Mock()
        process.poll.return_value = None
        process.wait.side_effect = [
            __import__(
                "subprocess"
            ).TimeoutExpired("alia", 5),
            None,
        ]
        self.manager.process = process

        self.manager.stop()

        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual(process.wait.call_count, 2)

    def test_invalid_python_path_is_rejected(self):
        with self.assertRaises(ALIAProcessError):
            ALIAProcessManager(
                self.paths,
                self.base / "missing-python.exe",
            )

    def test_application_outside_alia_is_rejected(self):
        manager = object.__new__(ALIAProcessManager)
        manager.paths = self.paths

        with self.assertRaises(ALIAProcessError):
            manager._require_inside_alia(
                self.base / "outside.py",
                "Application",
            )

    def test_stop_retains_process_when_kill_times_out(self):
        import subprocess

        process = Mock()
        process.poll.return_value = None
        process.wait.side_effect = [
            subprocess.TimeoutExpired("alia", 5),
            subprocess.TimeoutExpired("alia", 5),
        ]
        self.manager.process = process
        log_handle = Mock()
        self.manager._log_handle = log_handle

        with self.assertRaises(subprocess.TimeoutExpired):
            self.manager.stop()

        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertIs(self.manager.process, process)
        self.assertIsNone(self.manager._log_handle)
        log_handle.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
