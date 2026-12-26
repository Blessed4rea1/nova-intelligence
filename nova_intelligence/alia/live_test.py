"""Live check of the real ALIA sandbox, run by hand by its owner.

    python -m nova_intelligence.alia.live_test --alia PATH_TO_ALIA

Starts the sandbox copy of ALIA, then checks login, CSRF, one chat through
NovaRuntime, logout, and what NOVA does while ALIA is off and after it returns.
It needs Ollama running. Your real ALIA database is never opened: only its size
and modified time are compared, to check that it did not change. Close your real
ALIA first.

The password is typed at a hidden prompt. It is never printed, saved or accepted
as an argument. Exit code: 0 all passed, 1 a check failed, 2 could not run.
"""
import argparse
import getpass
import json
import sys
import time
from pathlib import Path

from nova_intelligence import NovaRuntime
from nova_intelligence.orchestration import ContextAuthority, Task, TaskLog
from nova_intelligence.providers import OllamaProvider, ProviderRouter

from .client import ALIAAuthenticationError, ALIAHTTPClient
from .process import ALIAProcessError, ALIAProcessManager
from .sandbox import DEFAULT_MODEL, DEFAULT_PORT, SandboxPaths, SandboxSafetyError

NOVA_ROOT = Path(__file__).resolve().parents[2]
CHAT_TIMEOUT = 240.0  # ALIA gives the model 180 seconds
QUESTION = [{"role": "user", "content": "Reply with one short sentence: are you working?"}]


class CheckFailed(Exception):
    pass


def expect(condition, message):
    if not condition:
        raise CheckFailed(message)


def fingerprint(path):
    """Size and modified time. The file itself is never opened."""
    if not path.is_file():
        return "absent"
    info = path.stat()
    return info.st_size, info.st_mtime_ns


class LiveTest:
    def __init__(self, manager, password):
        self.manager, self.password = manager, password
        self.url = "http://127.0.0.1:{}".format(manager.port)
        self.authority = ContextAuthority({"tester": ["alia:chat"], "stranger": []})
        self.task_log = TaskLog(":memory:")  # these tasks are not kept
        self.client = self.old_session = None
        paths = manager.paths
        self.protected = [paths.production_database_path, paths.nova_root / "nova_cie.db"]
        self.before = [fingerprint(p) for p in self.protected]

    def new_client(self, password=None):
        return ALIAHTTPClient(self.url, password or self.password, timeout=CHAT_TIMEOUT)

    def ask(self, client, principal="tester"):
        router = ProviderRouter({"ollama": OllamaProvider(DEFAULT_MODEL)})
        runtime = NovaRuntime(router, alia_client=client, authority=self.authority,
                              task_log=self.task_log)
        return runtime.execute(Task("live", "alia", {"messages": QUESTION}, {}),
                               self.authority.issue(principal))

    def raw_chat(self, client):
        """Send a chat request without the CSRF token that chat() always adds."""
        body = json.dumps({"messages": QUESTION}).encode()
        return client._request("/api/chat", "POST", body, {"Content-Type": "application/json"})[0]

    def stop(self):
        """Stop ALIA and wait for its port. On Windows its real process can
        outlive the virtual environment's launcher for a moment."""
        self.manager.stop()
        deadline = time.monotonic() + 10
        while not self.manager._port_available():
            expect(time.monotonic() < deadline, "ALIA is still running after stop")
            time.sleep(0.1)

    # ---- checks, in order ---------------------------------------------------
    def starts(self):
        self.manager.start()

    def refuses_without_login(self):
        status = self.raw_chat(self.new_client())
        expect(status == 401, "expected HTTP 401, got {}".format(status))

    def refuses_wrong_password(self):
        try:
            self.new_client("not-the-password-" + "x" * 8).login()
        except ALIAAuthenticationError:
            return
        raise CheckFailed("a wrong password was accepted")

    def logs_in(self):
        self.client = self.new_client()
        self.client.login()

    def refuses_without_csrf(self):
        status = self.raw_chat(self.client)
        expect(status == 403, "expected HTTP 403, got {}".format(status))

    def refuses_without_permission(self):
        result = self.ask(self.client, "stranger")
        expect(result.error_code == "PERMISSION_DENIED", "got {}".format(result.error_code))

    def chats(self):
        started = time.monotonic()
        result = self.ask(self.client)
        expect(result.success, "{}: {}".format(result.error_code, result.error_message))
        return "{:.0f}s, ALIA said: {!r}".format(time.monotonic() - started,
                                                  result.output["response"][:120])

    def logs_out(self):
        self.old_session = self.new_client()
        for cookie in self.client._cookie_jar:
            self.old_session._cookie_jar.set_cookie(cookie)
        expect(self.old_session._request("/api/status")[0] == 200, "copied session did not work")
        self.client.close()
        status = self.old_session._request("/api/status")[0]
        expect(status == 401, "old session still works after logout (HTTP {})".format(status))

    def fails_cleanly_when_off(self):
        self.client = self.new_client()
        self.client.login()
        self.stop()
        result = self.ask(self.client)
        expect(result.error_code == "ALIA_REQUEST_FAILED", "got {}".format(result.error_code))

    def recovers(self):
        self.manager.start()
        self.client = self.new_client()
        self.client.login()
        self.client.close()

    def leaves_real_data_alone(self):
        self.stop()
        for path, before in zip(self.protected, self.before):
            expect(fingerprint(path) == before,
                   "{} changed during the test. If your real ALIA was open, close it and "
                   "run this again".format(path.name))

    def keeps_password_private(self):
        secret = self.password.encode()
        for path in self.manager.paths.runtime_dir.iterdir():
            if path.is_file():
                expect(secret not in path.read_bytes(), "password found in {}".format(path.name))

    CHECKS = (
        ("ALIA sandbox starts", starts),
        ("Chat without login is refused", refuses_without_login),
        ("Wrong password is refused", refuses_wrong_password),
        ("Login works", logs_in),
        ("Chat without CSRF token is refused", refuses_without_csrf),
        ("NOVA user without permission is refused", refuses_without_permission),
        ("Chat works through NOVA", chats),
        ("Logout ends the session", logs_out),
        ("NOVA fails cleanly when ALIA is off", fails_cleanly_when_off),
        ("ALIA comes back after a restart", recovers),
        ("Real ALIA and CIE databases unchanged", leaves_real_data_alone),
        ("Password is not in sandbox files", keeps_password_private),
    )

    def run(self):
        """Run every check in order. Stops at the first failure, as later ones build on it."""
        try:
            for number, (name, check) in enumerate(self.CHECKS, 1):
                print("[{:>2}/{}] {} ... ".format(number, len(self.CHECKS), name), end="", flush=True)
                try:
                    note = check(self)
                except Exception as exc:
                    print("FAIL\n        {}: {}".format(type(exc).__name__, exc))
                    print("\nStopped. The sandbox log is {}".format(self.manager.log_path))
                    return False
                print("PASS" + (" ({})".format(note) if note else ""))
            print("\nAll {} checks passed.".format(len(self.CHECKS)))
            return True
        finally:
            self.manager.stop()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m nova_intelligence.alia.live_test",
                                     description="Live check of the ALIA sandbox.")
    parser.add_argument("--alia", required=True, type=Path, help="your ALIA project folder")
    parser.add_argument("--python", type=Path, help="ALIA's Python (default: its .venv313)")
    parser.add_argument("--sandbox", default="first-start",
                        help="folder name inside .sandbox; a new name sets up a new password")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    python = args.python or args.alia / ".venv313" / "Scripts" / "python.exe"
    try:
        paths = SandboxPaths.create(NOVA_ROOT, args.alia, NOVA_ROOT / ".sandbox" / args.sandbox)
        manager = ALIAProcessManager(paths, python, port=args.port, startup_timeout=60.0)
        if not manager._password_is_configured():
            print("This sandbox has no password yet. Choose one (at least 12 characters).")
            manager.provision_password()
        password = getpass.getpass("Sandbox password (hidden): ")
        if not password:
            print("No password entered. Nothing was started.")
            return 2
    except (ALIAProcessError, SandboxSafetyError) as exc:
        print("Could not run: {}".format(exc))
        return 2
    return 0 if LiveTest(manager, password).run() else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nStopped by you.")
        sys.exit(2)
