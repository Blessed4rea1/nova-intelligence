"""A conversation with the sandbox copy of ALIA, which NOVA starts, repairs and ends.

A question goes to ALIA once. It is sent again only if ALIA refused it because the login
had expired, so ALIA never acted on it. If ALIA stops or gets stuck, NOVA starts it
again but leaves it to the person to repeat the question.
"""
import time
from pathlib import Path

from .client import ALIAHTTPClient
from .process import ALIAProcessManager
from .sandbox import DEFAULT_PORT, SandboxPaths

NOVA_ROOT = Path(__file__).resolve().parents[2]
SANDBOX = "first-start"
CHAT_TIMEOUT = ALIAHTTPClient.DEFAULT_TIMEOUT
CLOSE_TIMEOUT = 5.0  # a stuck ALIA must not hold up the end
ENDING_SECONDS = 1.0  # a crash cuts the connection just before Windows reports the end
STUCK = ("ALIA_TIMEOUT", "TASK_TIMEOUT")


def sandbox_manager(alia, python=None, name=SANDBOX, port=DEFAULT_PORT, root=NOVA_ROOT):
    """The manager of one sandbox copy. alia is the ALIA project folder."""
    alia = Path(alia).absolute()
    paths = SandboxPaths.create(root, alia, Path(root) / ".sandbox" / name)
    return ALIAProcessManager(paths, python or alia / ".venv313" / "Scripts" / "python.exe",
                              port=port, startup_timeout=60.0)


class ALIASession:
    def __init__(self, manager, timeout=CHAT_TIMEOUT):
        self.manager, self.timeout = manager, timeout
        self.client = None
        self.messages = []

    def start(self):
        self.manager.start()

    def login(self, password):
        """Raises ALIAAuthenticationError if the password is wrong."""
        client = ALIAHTTPClient("http://127.0.0.1:{}".format(self.manager.port), password,
                                timeout=self.timeout)
        client.login()
        self.client = client

    def _ended(self, result):
        """Whether ALIA stopped running, which may take a moment to show."""
        if result.error_code == "ALIA_REQUEST_FAILED":
            deadline = time.monotonic() + ENDING_SECONDS
            while self.manager.running and time.monotonic() < deadline:
                time.sleep(0.05)
        return not self.manager.running

    def ask(self, question, execute):
        """Return ``(result, restarted)``. ``execute(messages)`` runs one ALIA task."""
        messages = self.messages + [{"role": "user", "content": question}]
        result = execute(messages)
        if result.error_code == "ALIA_AUTHENTICATION_FAILED":
            self.client.login()
            result = execute(messages)
        if result.success:
            # ALIA refuses a longer message, and this one is only here as a reminder.
            answer = result.output["response"][:ALIAHTTPClient.MAX_MESSAGE_CHARS]
            messages.append({"role": "assistant", "content": answer})
            # Leaves room for the next question.
            self.messages = messages[-(ALIAHTTPClient.MAX_MESSAGES - 2):]
        restart = result.error_code in STUCK or (not result.success and self._ended(result))
        if restart:
            self.manager.stop()
            self.manager.start()
            self.client.login()
        return result, restart

    def close(self):
        """Log out if ALIA still answers, then end it."""
        try:
            if self.client is not None:
                self.client.timeout = CLOSE_TIMEOUT
                self.client.close()
        finally:
            self.manager.stop()
