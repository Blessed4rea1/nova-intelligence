"""What the dashboard needs before your other devices may reach it: one address and a second
sign-in step.

NOVA itself still answers only this computer. A connection service that you run here, such as
Tailscale, brings the requests over an encrypted connection. The second step is the usual
6-digit code of an authenticator app (RFC 6238), so a stolen password is not enough.
"""
import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
import time

from nova_intelligence import crypt, spaces
from nova_intelligence.cie.durable import write_new
from nova_intelligence.orchestration.programs import _load

SECONDS, DIGITS = 30, 6
CODE = re.compile(r"[0-9]{6}")
# A full name with letters at its end, so never a number address or "localhost".
NAME = re.compile(r"(?=.{4,253}(?::|$))(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*"
                  r"[a-z0-9](?::([1-9][0-9]{0,4}))?")


class OutsideProblem(RuntimeError):
    """The dashboard was not opened to other devices."""


def name(text):
    """The address as a browser sends it in its Host header."""
    text = text.lower()
    found = NAME.fullmatch(text)
    if not found or int(found.group(1) or 1) > 65535:
        raise OutsideProblem("give --outside only the name your connection service shows, such "
                             "as my-pc.example.ts.net, without https:// or a path")
    return text[:-len(":443")] if text.endswith(":443") else text


def path():
    return os.path.join(spaces.home(), "second.json")


def code(key, step):
    """The code for one half minute, as RFC 4226 and RFC 6238 say."""
    made = hmac.new(key, step.to_bytes(8, "big"), hashlib.sha1).digest()
    start = made[-1] & 15
    number = int.from_bytes(made[start:start + 4], "big") & 0x7FFFFFFF
    return "{:0{}}".format(number % 10 ** DIGITS, DIGITS)


class Second:
    """Checks codes. Each is good once, and only near its own half minute."""

    def __init__(self, key, clock=time.time):
        self._key, self._clock = key, clock
        # So a code used just before the dashboard was started again is not good twice.
        self._last = self._now()

    def _now(self):
        return int(self._clock() // SECONDS)

    def find(self, given):
        """The half minute a code belongs to, or None. A clock may be half a minute off."""
        found = None
        for step in range(self._now() - 1, self._now() + 2):
            right = hmac.compare_digest(code(self._key, step).encode(),
                                        given.encode("utf-8", "replace"))
            if right and CODE.fullmatch(given) and step > self._last:
                found = step
        return found

    def use(self, step):
        self._last = step


def is_set():
    return os.path.lexists(path())


def new_key():
    return secrets.token_bytes(20)


def shown(key):
    """The key as you type it into the app."""
    text = base64.b32encode(key).decode("ascii")
    return " ".join(text[n:n + 4] for n in range(0, len(text), 4))


def save(key, given, clock=time.time):
    """Keep the key once the app has shown a right code for it. Never replaces one."""
    now = int(clock() // SECONDS)
    if not any(hmac.compare_digest(code(key, step), given) for step in (now - 1, now, now + 1)
               if CODE.fullmatch(given)):
        raise OutsideProblem("that is not the code for this key, so nothing was set up. Check "
                             "that the clocks of both devices are right, and start again")
    os.makedirs(os.path.dirname(path()), mode=0o700, exist_ok=True)
    write_new(path(), json.dumps({"key": base64.b64encode(
        crypt.protect(key)).decode("ascii")}).encode("ascii"))


def load():
    found = _load(path())
    try:
        if set(found) == {"key"}:
            key = crypt.unprotect(base64.b64decode(found["key"], validate=True))
            if len(key) == 20:
                return key
    except (TypeError, ValueError, binascii.Error, crypt.CryptProblem):
        pass
    raise OutsideProblem("{} can't be used. Delete it to set up the second step again".format(
        path()))
