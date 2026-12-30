"""Regression tests for ALIA sandbox path and environment isolation."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from nova_intelligence.alia import sandbox
from nova_intelligence.alia.adapter_spec import IMMUTABLE, LOCAL_ONLY
from nova_intelligence.alia.sandbox import (
    BLANKED_SECRETS,
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    SandboxPaths,
    SandboxSafetyError,
    build_sandbox_environment,
)


class TestSandboxPaths(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.nova = self.base / "nova"
        self.alia = self.base / "alia"
        self.runtime = self.nova / ".sandbox" / "alia"

        self.nova.mkdir()
        self.alia.mkdir()

        self.paths = SandboxPaths.create(
            self.nova,
            self.alia,
            self.runtime,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_creates_separate_database_path(self):
        self.assertEqual(
            self.paths.database_path,
            self.runtime / "alia_sandbox.db",
        )
        self.assertNotEqual(
            self.paths.database_path,
            self.paths.production_database_path,
        )

    def test_rejects_runtime_outside_nova(self):
        outside = self.base / "outside"
        with self.assertRaises(SandboxSafetyError):
            SandboxPaths.create(self.nova, self.alia, outside)

    def test_rejects_nova_root_as_runtime(self):
        with self.assertRaises(SandboxSafetyError):
            SandboxPaths.create(self.nova, self.alia, self.nova)

    def test_rejects_runtime_inside_alia(self):
        inside_alia = self.alia / ".sandbox"
        with self.assertRaises(SandboxSafetyError):
            SandboxPaths.create(self.nova, self.alia, inside_alia)

    def test_rejects_missing_project_directories(self):
        with self.assertRaises(SandboxSafetyError):
            SandboxPaths.create(
                self.base / "missing-nova",
                self.alia,
                self.runtime,
            )

    def test_rejects_production_database_path(self):
        unsafe = replace(
            self.paths,
            database_path=self.paths.production_database_path,
        )
        with self.assertRaises(SandboxSafetyError):
            unsafe.validate()

    def test_rejects_database_inside_alia(self):
        unsafe = replace(
            self.paths,
            database_path=self.alia / "other.db",
        )
        with self.assertRaises(SandboxSafetyError):
            unsafe.validate()

    def test_rejects_nova_cie_database_path(self):
        unsafe = replace(
            self.paths,
            database_path=self.nova / "nova_cie.db",
        )
        with self.assertRaises(SandboxSafetyError):
            unsafe.validate()

    def test_rejects_runtime_changed_outside_nova(self):
        unsafe = replace(
            self.paths,
            runtime_dir=self.base / "outside",
        )
        with self.assertRaises(SandboxSafetyError):
            unsafe.validate()

    def _create_junction(self, link, target):
        target.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        is_junction = (
            link.exists()
            and bool(getattr(link.lstat(), "st_file_attributes", 0) & 0x400)
        )
        if result.returncode != 0 or not is_junction:
            self.skipTest("Windows directory junction creation is unavailable.")

    def test_rejects_runtime_junction(self):
        link = self.runtime
        target = self.base / "outside-runtime"
        link.parent.mkdir(parents=True, exist_ok=True)
        self._create_junction(link, target)

        with self.assertRaises(SandboxSafetyError):
            SandboxPaths.create(self.nova, self.alia, link)

    def test_rejects_junction_in_runtime_parent(self):
        link = self.nova / ".sandbox"
        target = self.base / "outside-parent"
        self._create_junction(link, target)

        with self.assertRaises(SandboxSafetyError):
            SandboxPaths.create(
                self.nova,
                self.alia,
                link / "alia",
            )

    def refused(self, reason, action, *args):
        with self.assertRaisesRegex(SandboxSafetyError, reason):
            action(*args)

    def test_rejects_a_path_that_climbs_out(self):
        self.refused("parent traversal", SandboxPaths.create, self.nova, self.alia,
                     self.nova / "x" / ".." / ".sandbox")

    def test_rejects_a_runtime_inside_an_alia_that_is_inside_nova(self):
        inner = self.nova / "alia"
        inner.mkdir()
        self.refused("inside ALIA", SandboxPaths.create, self.nova, inner, inner / "run")
        self.refused("runtime entered the ALIA project",
                     replace(self.paths, alia_root=self.nova / ".sandbox").validate)

    def test_rejects_a_file_in_place_of_the_runtime(self):
        self.runtime.parent.mkdir(parents=True)
        self.runtime.write_text("x")
        self.refused("must be a directory", SandboxPaths.create, self.nova, self.alia,
                     self.runtime)
        self.refused("not a directory", self.paths.validate)

    def test_rejects_a_folder_in_place_of_the_database(self):
        self.paths.database_path.mkdir(parents=True)
        self.refused("must be a file", SandboxPaths.create, self.nova, self.alia, self.runtime)
        self.refused("not a file", self.paths.validate)

    def test_rejects_what_it_cannot_look_at(self):
        with patch.object(Path, "lstat", side_effect=PermissionError("no")):
            self.refused("Cannot safely inspect", SandboxPaths.create, self.nova, self.alia,
                         self.runtime)
            self.refused("Cannot safely inspect", self.paths.validate)
            self.refused("Cannot safely inspect", sandbox._reject_hard_links,
                         self.paths.database_path, "Sandbox database")

    def test_validate_rejects_junction_added_after_creation(self):
        link = self.runtime
        target = self.base / "late-junction-target"
        link.parent.mkdir(parents=True, exist_ok=True)
        self._create_junction(link, target)

        with self.assertRaises(SandboxSafetyError):
            self.paths.validate()

    def test_create_rejects_hard_linked_database(self):
        self.runtime.mkdir(parents=True, exist_ok=True)
        target = self.base / "outside-sandbox.db"
        target.write_text("protected database", encoding="utf-8")
        database = self.runtime / "alia_sandbox.db"

        try:
            os.link(str(target), str(database))
        except (OSError, NotImplementedError):
            self.skipTest("Hard-link creation is unavailable.")

        self.assertEqual(os.stat(str(database)).st_nlink, 2)

        with self.assertRaises(SandboxSafetyError):
            SandboxPaths.create(self.nova, self.alia, self.runtime)

        self.assertEqual(
            target.read_text(encoding="utf-8"),
            "protected database",
        )

    def test_validate_rejects_hard_linked_database(self):
        self.runtime.mkdir(parents=True, exist_ok=True)
        target = self.base / "outside-sandbox.db"
        target.write_text("protected database", encoding="utf-8")

        try:
            os.link(str(target), str(self.paths.database_path))
        except (OSError, NotImplementedError):
            self.skipTest("Hard-link creation is unavailable.")

        self.assertEqual(os.stat(str(self.paths.database_path)).st_nlink, 2)

        with self.assertRaises(SandboxSafetyError):
            self.paths.validate()

        self.assertEqual(
            target.read_text(encoding="utf-8"),
            "protected database",
        )

    def test_rejects_database_symlink_to_production_database(self):
        target = self.alia / "alia_memory.db"
        target.touch()
        link = self.runtime / "alia_sandbox.db"
        self.runtime.mkdir(parents=True, exist_ok=True)

        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("Symlink creation is unavailable.")

        unsafe = replace(self.paths, database_path=link)
        with self.assertRaises(SandboxSafetyError):
            unsafe.validate()


class TestSandboxEnvironment(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.nova = self.base / "nova"
        self.alia = self.base / "alia"
        self.runtime = self.nova / ".sandbox" / "alia"

        self.nova.mkdir()
        self.alia.mkdir()

        self.paths = SandboxPaths.create(
            self.nova,
            self.alia,
            self.runtime,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_builds_isolated_environment(self):
        inherited = {
            "PATH": "C:\\Windows\\System32",
            "ALIA_DB_PATH": "C:\\production\\alia_memory.db",
            "ALIA_SECRET_KEY": "production-secret",
            "PYTHONPATH": "C:\\untrusted\\modules",
            "OLLAMA_HOST": "remote.example",
            "CUSTOM_SECRET": "must-not-leak",
        }

        with patch.dict(os.environ, inherited, clear=True):
            env = build_sandbox_environment(self.paths)

        self.assertEqual(env["ALIA_DB_PATH"], str(self.paths.database_path))
        self.assertEqual(env["ALIA_HOST"], "127.0.0.1")
        self.assertEqual(env["ALIA_PORT"], "5051")
        self.assertEqual(env["ALIA_OLLAMA_URL"], DEFAULT_OLLAMA_URL)
        self.assertEqual(env["ALIA_MODEL"], DEFAULT_MODEL)
        self.assertEqual(env["PYTHONNOUSERSITE"], "1")
        self.assertEqual(env["PYTHONUTF8"], "1")
        self.assertNotEqual(env["ALIA_SECRET_KEY"], "production-secret")
        self.assertNotIn("PYTHONPATH", env)
        self.assertNotIn("OLLAMA_HOST", env)
        self.assertNotIn("CUSTOM_SECRET", env)

    def test_environment_satisfies_every_stage_one_rule(self):
        with patch.dict(os.environ, {}, clear=True):
            env = build_sandbox_environment(self.paths)
        for rules in (IMMUTABLE, LOCAL_ONLY):
            for name, value in rules.items():
                self.assertEqual(env[name], value, name)

    def test_alia_resolves_only_local_settings(self):
        """Apply the precedence in ALIA's config.py, with a personal settings
        file that fills in whatever is not already set."""
        personal = {
            "ALIA_AI_PROVIDER": "groq", "ALIA_CHAT_PROVIDER": "groq",
            "ALIA_AI_MODEL": "cloud-model", "ALIA_NVIDIA_MODEL": "cloud-model",
            "ALIA_EXTRACTION_MODEL": "cloud-model", "ALIA_EXTRACTION_MODE": "thread",
            "ALIA_AI_BASE_URL": "https://api.example.com", "ALIA_ENV": "production",
            "ALIA_HOST": "0.0.0.0", "ALIA_HOST_ROLE": "laptop",
            "ALIA_DB_PATH": "C:\\real\\alia_memory.db", "ALIA_SECRET_KEY": "real",
            "ALIA_OWNER_PASSWORD_HASH": "real", "ALIA_TRUSTED_PROXY_HOPS": "1",
            "GROQ_API_KEY": "real", "MISTRAL_API_KEY": "real", "NVIDIA_API_KEY": "real",
            "ALIA_NVIDIA_API_KEY": "real",
            "ALIA_LOGIN_MAX_ATTEMPTS": "9999", "ALIA_CHAT_RATE_PER_MINUTE": "9999",
        }
        with patch.dict(os.environ, personal, clear=True):
            env = build_sandbox_environment(self.paths, model="local-model")
        self.assertFalse({"real", "groq", "cloud-model"} & set(env.values()))
        seen = {**personal, **env}

        def first(*names):
            return next((seen[n] for n in names if seen.get(n)), "")

        self.assertEqual(first("ALIA_AI_PROVIDER", "ALIA_CHAT_PROVIDER"), "ollama")
        self.assertEqual(first("ALIA_AI_MODEL", "ALIA_MODEL"), "local-model")
        self.assertEqual(first("ALIA_EXTRACTION_MODEL"), "local-model")
        self.assertEqual(first("ALIA_AI_BASE_URL", "ALIA_OLLAMA_URL"), DEFAULT_OLLAMA_URL)
        self.assertEqual(seen["ALIA_EXTRACTION_MODE"], "off")
        self.assertEqual(seen["ALIA_ENV"], "development")
        self.assertEqual(seen["ALIA_HOST"], "127.0.0.1")
        self.assertEqual(seen["ALIA_DB_PATH"], str(self.paths.database_path))
        for name in BLANKED_SECRETS:
            self.assertEqual(seen[name], "", name)
        self.assertEqual(seen["ALIA_LOGIN_MAX_ATTEMPTS"], "5")
        self.assertEqual(seen["ALIA_CHAT_RATE_PER_MINUTE"], "20")

    def test_refuses_to_build_if_a_rule_is_broken(self):
        for name, value in (("ALIA_AI_PROVIDER", "groq"), ("ALIA_EXTRACTION_MODE", "thread"),
                            ("ALIA_HOST", "0.0.0.0")):
            with self.subTest(name=name):
                with patch.object(sandbox, "IMMUTABLE", {**IMMUTABLE, name: value}):
                    with self.assertRaisesRegex(SandboxSafetyError, name):
                        build_sandbox_environment(self.paths)

    def test_child_process_has_no_route_except_loopback(self):
        """Runs a real child process. Nothing is sent to any other computer."""
        script = (
            "import json, urllib.request as r\n"
            "try:\n"
            "    r.urlopen('http://sandbox-test.invalid/', timeout=5); reached = True\n"
            "except OSError:\n"
            "    reached = False\n"
            "print(json.dumps({'proxies': r.getproxies(), 'reached': reached,\n"
            "    'loopback_direct': bool(r.proxy_bypass('127.0.0.1')),\n"
            "    'other_direct': bool(r.proxy_bypass('sandbox-test.invalid'))}))\n")
        with patch.dict(os.environ, {"HTTP_PROXY": "http://real-proxy.invalid:8080"}):
            env = build_sandbox_environment(self.paths)
        done = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        seen = json.loads(done.stdout)
        self.assertEqual({seen["proxies"][k] for k in ("http", "https", "all")},
                         {"http://127.0.0.1:9"})
        self.assertEqual((seen["reached"], seen["loopback_direct"], seen["other_direct"]),
                         (False, True, False))

    def test_generates_new_secret_for_each_environment(self):
        with patch.dict(os.environ, {}, clear=True):
            first = build_sandbox_environment(self.paths)
            second = build_sandbox_environment(self.paths)

        self.assertNotEqual(
            first["ALIA_SECRET_KEY"],
            second["ALIA_SECRET_KEY"],
        )

    def test_creates_runtime_directory(self):
        self.assertFalse(self.runtime.exists())

        with patch.dict(os.environ, {}, clear=True):
            build_sandbox_environment(self.paths)

        self.assertTrue(self.runtime.is_dir())

    def test_does_not_create_database(self):
        with patch.dict(os.environ, {}, clear=True):
            build_sandbox_environment(self.paths)

        self.assertFalse(self.paths.database_path.exists())

    def test_rejects_boolean_port(self):
        with self.assertRaises(SandboxSafetyError):
            build_sandbox_environment(self.paths, port=True)

    def test_rejects_out_of_range_port(self):
        for port in (1023, 65536, 0, -1):
            with self.subTest(port=port):
                with self.assertRaises(SandboxSafetyError):
                    build_sandbox_environment(self.paths, port=port)

    def test_rejects_non_integer_port(self):
        with self.assertRaises(SandboxSafetyError):
            build_sandbox_environment(self.paths, port="5051")

    def test_rejects_empty_model(self):
        with self.assertRaises(SandboxSafetyError):
            build_sandbox_environment(self.paths, model=" ")

    def test_rejects_non_string_model(self):
        with self.assertRaises(SandboxSafetyError):
            build_sandbox_environment(self.paths, model=None)

    def test_rejects_non_local_ollama_endpoint(self):
        with self.assertRaises(SandboxSafetyError):
            build_sandbox_environment(
                self.paths,
                ollama_url="https://example.com",
            )

    def test_rejects_unsafe_paths_before_building_environment(self):
        unsafe = replace(
            self.paths,
            database_path=self.paths.production_database_path,
        )

        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(SandboxSafetyError):
                build_sandbox_environment(unsafe)

        self.assertFalse(self.runtime.exists())


if __name__ == "__main__":
    unittest.main()
