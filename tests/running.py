"""NOVA in a program of its own, and the person who types into it. The tests and the demo use it."""
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

from tests.fake_ollama import MODEL

TOP = str(Path(__file__).resolve().parent.parent)
SECONDS = 60
# The command as you type it, apart from where Ollama is.
START = ("import sys; from nova_intelligence import __main__ as nova; "
         "from nova_intelligence.providers import OllamaProvider; "
         "sys.exit(nova.main(sys.argv[2:], provider=OllamaProvider({!r}, sys.argv[1], "
         "temperature=0)))".format(MODEL))
APPROVE = re.compile(r"Type (\d{4}) to allow this once, or anything else to refuse: $")
PROMPT = re.compile(r": $")


def with_model(address, *args):
    """NOVA's command, answered by the model at this address."""
    return ["-c", START, address, *args]


class Running:
    """One command in a program of its own, and the person who types into it."""

    def __init__(self, command, folder, home, code=TOP, seconds=SECONDS):
        self.seconds = seconds
        env = {k: os.environ[k] for k in ("SystemRoot", "PATH", "TEMP", "TMP", "LOCALAPPDATA")
               if k in os.environ}
        env.update(USERPROFILE=home, HOME=home, PYTHONPATH=code)
        self.process = subprocess.Popen([sys.executable, *command], cwd=folder, env=env,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT)
        self.out, self._read, self._ended = "", 0, False
        self._more = threading.Condition()
        self._reader = threading.Thread(target=self._listen, daemon=True)
        self._reader.start()

    def _listen(self):
        while True:
            data = os.read(self.process.stdout.fileno(), 65536)
            with self._more:
                self.out += data.decode("utf-8", "replace").replace("\r\n", "\n")
                self._ended = not data
                self._more.notify_all()
            if not data:
                return

    def wait(self, pattern):
        """Wait for a prompt that has not been answered yet, or for the end. Return the prompt,
        or None, and what was said since the last one."""
        with self._more:
            found = self._more.wait_for(
                lambda: pattern.search(self.out[self._read:]) or self._ended, self.seconds)
            if not found:
                raise AssertionError("it took too long. It said:\n" + self.out)
            said, self._read = self.out[self._read:], len(self.out)
            return (found if hasattr(found, "group") else None), said

    def until(self, pattern):
        """Wait for a prompt that has to come."""
        found, asked = self.wait(pattern)
        if not found:
            raise AssertionError("it never asked. It said:\n" + self.out)
        return found, asked

    def type(self, text):
        self.process.stdin.write(text.encode("ascii") + b"\n")
        self.process.stdin.flush()

    def answer(self, text):
        self.until(PROMPT)
        self.type(text)

    def approve(self, tool, yes=True):
        found, asked = self.until(APPROVE)
        if "'tool:{}'".format(tool) not in asked:
            raise AssertionError("not {}:\n{}".format(tool, asked))
        self.type(found.group(1) if yes else "yes")
        return asked

    def end(self):
        code = self.process.wait(self.seconds)
        self._reader.join(self.seconds)
        return code

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        self._reader.join(self.seconds)
        self.process.stdin.close()
        self.process.stdout.close()
