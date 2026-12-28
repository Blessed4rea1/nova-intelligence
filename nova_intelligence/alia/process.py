"""Lifecycle management for a separately configured ALIA subprocess.

The process runs as the current user. See sandbox.py for what that does and
does not isolate.
"""

from __future__ import annotations

import math
import os
import socket
import sqlite3
import stat
from contextlib import closing
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

from ..providers.transport import MAX_TIMEOUT_SECONDS

from .sandbox import (
    DEFAULT_PORT,
    SandboxPaths,
    SandboxSafetyError,
    _reject_reparse_points,
    build_sandbox_environment,
)


LAUNCHER = Path(__file__).resolve().with_name("launcher.py")


class ALIAProcessError(RuntimeError):
    """Raised when the isolated ALIA process cannot be managed safely."""


def _start_tied_to_nova(command, **options):
    """Start a program that Windows ends, with everything it started, when NOVA ends.

    Returns ``(process, job)``. Closing the job ends the program. It is held still until it
    is in the job, so it can't start anything outside it.
    """
    if os.name != "nt":
        return subprocess.Popen(command, **options), None
    import ctypes

    # Imported here because the orchestration package imports this one.
    from ..orchestration.mcp import END_WITH_NOVA, SUSPENDED
    from ..orchestration.sandbox import _api, _JobLimits

    api = _api()
    job = api["CreateJobObjectW"](None, None)
    process = None
    try:
        limits = _JobLimits(flags=END_WITH_NOVA)
        api["SetInformationJobObject"](job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
        process = subprocess.Popen(command, creationflags=SUSPENDED, **options)
        handle = int(process._handle)
        api["AssignProcessToJobObject"](job, handle)
        if ctypes.WinDLL("ntdll").NtResumeProcess(ctypes.c_void_p(handle)) != 0:
            raise OSError("ALIA could not be started")
        return process, job
    except BaseException:
        if process is not None:
            process.kill()
        api["CloseHandle"](job)
        raise


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevent health checks from following HTTP redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ALIAProcessManager:
    """Provision, launch, monitor and stop an isolated ALIA subprocess."""

    def __init__(
        self,
        paths: SandboxPaths,
        python_executable: Path,
        *,
        port: int = DEFAULT_PORT,
        startup_timeout: float = 20.0,
        shutdown_timeout: float = 5.0,
    ):
        self.paths = paths
        self.python_executable = Path(python_executable).resolve()
        self.port = port
        self.startup_timeout = startup_timeout
        self.shutdown_timeout = shutdown_timeout

        self.process: Optional[subprocess.Popen] = None
        self._job = None
        self.log_path = self.paths.runtime_dir / "alia.log"
        self._log_handle = None

        self.app_script = self.paths.alia_root / "app.py"
        self.setup_script = (
            self.paths.alia_root
            / "alia"
            / "security"
            / "setup_password.py"
        )

        self._validate_configuration()

    def _require_inside_alia(self, path: Path, label: str) -> None:
        resolved = path.resolve()
        if not resolved.is_relative_to(self.paths.alia_root):
            raise ALIAProcessError(
                "{} must be inside the ALIA project.".format(label)
            )

    def _validate_configuration(self) -> None:
        self.paths.validate()

        if not self.python_executable.is_file():
            raise ALIAProcessError("ALIA Python interpreter does not exist.")

        self._require_inside_alia(
            self.python_executable,
            "Python interpreter",
        )
        self._require_inside_alia(self.app_script, "ALIA application")
        self._require_inside_alia(self.setup_script, "Password setup script")

        if not self.app_script.is_file():
            raise ALIAProcessError("ALIA application script does not exist.")

        if not self.setup_script.is_file():
            raise ALIAProcessError("Password setup script does not exist.")

        if (
            not isinstance(self.port, int)
            or isinstance(self.port, bool)
            or not 1024 <= self.port <= 65535
        ):
            raise ALIAProcessError("Invalid ALIA sandbox port.")

        if (
            not isinstance(self.startup_timeout, (int, float))
            or isinstance(self.startup_timeout, bool)
            or not math.isfinite(self.startup_timeout)
            or self.startup_timeout <= 0
            or self.startup_timeout > MAX_TIMEOUT_SECONDS
        ):
            raise ALIAProcessError("Invalid startup timeout.")

        if (
            not isinstance(self.shutdown_timeout, (int, float))
            or isinstance(self.shutdown_timeout, bool)
            or not math.isfinite(self.shutdown_timeout)
            or self.shutdown_timeout <= 0
            or self.shutdown_timeout > MAX_TIMEOUT_SECONDS
        ):
            raise ALIAProcessError("Invalid shutdown timeout.")

    def _validate_log_path(self) -> None:
        """Reject unsafe log paths before opening the sandbox log."""
        try:
            self.paths.validate()
            _reject_reparse_points(self.log_path, "Sandbox log")

            runtime = self.paths.runtime_dir.resolve()
            if self.log_path.parent.resolve() != runtime:
                raise ALIAProcessError(
                    "Sandbox log must be directly inside the runtime directory."
                )

            try:
                info = self.log_path.lstat()
            except FileNotFoundError:
                return

            if not stat.S_ISREG(info.st_mode):
                raise ALIAProcessError(
                    "Sandbox log path must be a regular file."
                )

        except SandboxSafetyError as exc:
            raise ALIAProcessError(
                "Unsafe sandbox log path."
            ) from exc
        except OSError as exc:
            raise ALIAProcessError(
                "Could not safely inspect the sandbox log path."
            ) from exc

    def _open_log_safely(self):
        """Open the log and verify the actual file handle before use."""
        self._validate_log_path()

        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        flags |= getattr(os, "O_BINARY", 0)

        descriptor = os.open(self.log_path, flags, 0o600)

        try:
            opened = os.fstat(descriptor)
            current = self.log_path.lstat()

            if not stat.S_ISREG(opened.st_mode):
                raise ALIAProcessError(
                    "Opened sandbox log is not a regular file."
                )

            if not stat.S_ISREG(current.st_mode):
                raise ALIAProcessError(
                    "Sandbox log path changed during opening."
                )

            reparse_flag = getattr(
                stat,
                "FILE_ATTRIBUTE_REPARSE_POINT",
                0x400,
            )

            if (
                getattr(opened, "st_file_attributes", 0) & reparse_flag
                or getattr(current, "st_file_attributes", 0) & reparse_flag
            ):
                raise ALIAProcessError(
                    "Sandbox log cannot be a reparse point."
                )

            if (
                opened.st_dev != current.st_dev
                or opened.st_ino != current.st_ino
            ):
                raise ALIAProcessError(
                    "Sandbox log changed while it was being opened."
                )

            if opened.st_nlink != 1 or current.st_nlink != 1:
                raise ALIAProcessError(
                    "Sandbox log must not have additional hard links."
                )

            # Recheck the directory and path after opening. Popen will use
            # this verified handle, not reopen the pathname.
            self._validate_log_path()

            return os.fdopen(
                descriptor,
                "a",
                encoding="utf-8",
            )

        except Exception:
            os.close(descriptor)
            raise

    def _environment(self):
        self._validate_configuration()
        return build_sandbox_environment(
            self.paths,
            port=self.port,
        )

    def _command(self, script: Path) -> list:
        """Run an ALIA script through the launcher that locks its settings."""
        if not LAUNCHER.is_file():
            raise ALIAProcessError("The sandbox settings lock is missing.")
        return [str(self.python_executable), str(LAUNCHER), str(script)]

    def _password_is_configured(self) -> bool:
        """Inspect the sandbox credentials without creating or changing data."""
        database = self.paths.database_path

        if not database.is_file():
            return False

        self.paths.validate()
        uri = database.resolve().as_uri() + "?mode=ro"

        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn:
                table = conn.execute(
                    """
                    SELECT 1
                    FROM sqlite_master
                    WHERE type = 'table' AND name = 'auth_credentials'
                    """
                ).fetchone()

                if table is None:
                    return False

                row = conn.execute(
                    "SELECT 1 FROM auth_credentials WHERE id = 1"
                ).fetchone()

                return row is not None

        except sqlite3.Error as exc:
            raise ALIAProcessError(
                "Could not safely inspect the sandbox database."
            ) from exc

    def _port_available(self) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", self.port))
            except OSError:
                return False
        return True

    def provision_password(self) -> None:
        """Run ALIA's existing interactive, one-time password setup."""
        if self.process is not None and self.process.poll() is None:
            raise ALIAProcessError(
                "Stop the sandbox process before provisioning its password."
            )

        self._validate_configuration()

        if self._password_is_configured():
            raise ALIAProcessError(
                "Sandbox owner password already exists. "
                "Refusing to overwrite it."
            )

        env = self._environment()

        result = subprocess.run(
            self._command(self.setup_script),
            cwd=str(self.paths.alia_root),
            env=env,
            check=False,
        )

        if result.returncode != 0:
            raise ALIAProcessError(
                "Sandbox password setup failed with exit code {}.".format(
                    result.returncode
                )
            )

        self.paths.validate()

        if not self._password_is_configured():
            raise ALIAProcessError(
                "Setup returned success but no sandbox owner password exists."
            )

    def _healthy(self) -> bool:
        url = "http://127.0.0.1:{}/login".format(self.port)
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "NOVA-ALIA-Sandbox-Healthcheck"},
        )

        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),  # never through a system proxy
                _NoRedirectHandler(),
            )
            with opener.open(request, timeout=1.5) as response:
                return response.status == 200 and response.geturl() == url
        except (urllib.error.URLError, TimeoutError, OSError):
            return False

    def start(self) -> str:
        """Start ALIA and wait until its local login page responds."""
        if self.process is not None and self.process.poll() is None:
            raise ALIAProcessError("ALIA sandbox is already running.")

        self._validate_configuration()

        if not self._password_is_configured():
            raise ALIAProcessError(
                "A sandbox owner password is required. "
                "Run provision_password() first."
            )

        if not self._port_available():
            raise ALIAProcessError(
                "Port {} is already in use.".format(self.port)
            )

        env = self._environment()
        self._log_handle = self._open_log_safely()

        try:
            self.process, self._job = _start_tied_to_nova(
                self._command(self.app_script),
                cwd=str(self.paths.alia_root),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=self._log_handle,
                stderr=subprocess.STDOUT,
            )
        except Exception:
            self._close_log()
            self.process = None
            raise

        deadline = time.monotonic() + self.startup_timeout

        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                exit_code = self.process.returncode
                self.stop()
                raise ALIAProcessError(
                    "ALIA exited during startup with code {}.".format(
                        exit_code
                    )
                )

            if self._healthy():
                return "http://127.0.0.1:{}/login".format(self.port)

            time.sleep(0.25)

        self.stop()
        raise ALIAProcessError(
            "ALIA did not become healthy before the startup timeout."
        )

    def _close_log(self) -> None:
        if self._log_handle is not None:
            try:
                self._log_handle.close()
            finally:
                self._log_handle = None

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def _close_job(self) -> None:
        """End whatever ALIA started that is still running."""
        job, self._job = self._job, None
        if job is not None:
            from ..orchestration.sandbox import _api
            _api()["CloseHandle"](job)

    def _wait_for_port(self) -> None:
        deadline = time.monotonic() + self.shutdown_timeout
        while not self._port_available():
            if time.monotonic() > deadline:
                raise ALIAProcessError("ALIA is still running after it was stopped.")
            time.sleep(0.1)

    def stop(self) -> None:
        """Stop the process this instance started, and wait until its port is free."""
        process = self.process

        try:
            if process is not None and process.poll() is None:
                process.terminate()

                try:
                    process.wait(timeout=self.shutdown_timeout)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=self.shutdown_timeout)

            self.process = None
        finally:
            self._close_job()
            self._close_log()
        if process is not None:
            self._wait_for_port()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.stop()
        return False

