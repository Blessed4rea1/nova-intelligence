"""The dashboard's password, and who is signed in.

The password itself is never kept: the file holds a salted scrypt hash. One person uses the
dashboard, so there is one sign-in at a time, and a new one ends the one before. It takes a
cookie and a second secret, the token, which the page keeps to itself. A cookie alone is not
enough because the browser also sends it to other programs' pages on this computer.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import unicodedata

from nova_intelligence import spaces
from nova_intelligence.cie.durable import write_new
from nova_intelligence.orchestration.programs import _load

MIN_LENGTH, MAX_LENGTH = 12, 200
SCRYPT = {"n": 2 ** 17, "r": 8, "p": 1, "maxmem": 2 ** 28}  # about half a second
FREE_TRIES, FIRST_WAIT, LONGEST_WAIT = 5, 15.0, 300.0
IDLE_SECONDS, LONGEST_SECONDS = 30 * 60.0, 12 * 3600.0
INSIDE = (FREE_TRIES, FIRST_WAIT, LONGEST_WAIT, IDLE_SECONDS, LONGEST_SECONDS)
OUTSIDE = (3, 60.0, 3600.0, 10 * 60.0, 4 * 3600.0)  # the same, when other devices can reach it
HEX = re.compile(r"[0-9a-f]{64}")


class SignInProblem(RuntimeError):
    """The password can't be set or read."""


def path():
    return os.path.join(spaces.home(), "dashboard.json")


def _hash(password, salt):
    # The same letters can be typed as different characters in a terminal and a browser.
    text = unicodedata.normalize("NFKC", password).encode("utf-8", "surrogatepass")
    return hashlib.scrypt(text, salt=salt, dklen=32, **SCRYPT)


def is_set():
    return os.path.lexists(path())


def set_password(password):
    """Save a first password. Never replaces one."""
    if not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        raise SignInProblem("the password must have {} to {} characters".format(
            MIN_LENGTH, MAX_LENGTH))
    salt = secrets.token_bytes(32)
    os.makedirs(os.path.dirname(path()), mode=0o700, exist_ok=True)
    try:
        write_new(path(), json.dumps({"salt": salt.hex(), "scrypt": _hash(
            password, salt).hex()}).encode("ascii"))
    except FileExistsError as exc:
        raise SignInProblem("the dashboard has a password already") from exc


def load():
    """Return ``(salt, hash)``."""
    found = _load(path())
    if set(found) != {"salt", "scrypt"} or not all(
            isinstance(v, str) and HEX.fullmatch(v) for v in found.values()):
        raise SignInProblem("{} is damaged. Delete it to choose a new password".format(path()))
    return bytes.fromhex(found["salt"]), bytes.fromhex(found["scrypt"])


class SignIn:
    """Checks passwords one at a time, so guesses sent together can't skip the wait."""

    def __init__(self, record=lambda error: None, clock=time.monotonic, second=None):
        """record is called with None for a sign-in and an error code for a wrong one. second
        checks the codes of the second step, and makes the limits tighter."""
        self._second = second
        (self._free, self._first_wait, self._longest_wait, self._idle,
         self._longest) = OUTSIDE if second else INSIDE
        self._salt, self._right = load()
        self._record, self._clock = record, clock
        self._lock = threading.Lock()  # for the sign-in below
        self._checking = threading.Lock()  # held for the slow check
        self._wrong, self._open_at = 0, None
        self._session = None  # [cookie, token, began, last used]

    def sign_in(self, password, code=""):
        """Return ``(cookie, token)``, None if anything is wrong, or the seconds to wait."""
        with self._checking:
            if self._open_at is not None and self._clock() < self._open_at:
                return self._open_at - self._clock()
            right = (len(password) <= MAX_LENGTH
                     and hmac.compare_digest(_hash(password, self._salt), self._right))
            step = self._second.find(code) if self._second else None
            if not right or self._second and step is None:
                self._wrong += 1
                late = self._wrong - self._free
                if late >= 0:
                    self._open_at = self._clock() + min(self._first_wait * 2 ** min(late, 10),
                                                        self._longest_wait)
                self._record("WRONG_CODE" if right else "WRONG_PASSWORD")
                return None
            if self._second:
                self._second.use(step)
            self._wrong, self._open_at = 0, None
            self._record(None)
            now = self._clock()
            cookie, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            with self._lock:
                self._session = [cookie, token, now, now]
            return cookie, token

    def allows(self, cookie, token, used=True):
        """Whether these two belong to the present sign-in. used: a person did something, so
        it stays open for longer."""
        with self._lock:
            if self._session is None:
                return False
            now = self._clock()
            if (now - self._session[2] >= self._longest
                    or now - self._session[3] >= self._idle):
                self._session = None
                return False
            same = [hmac.compare_digest(mine.encode(), str(given or "").encode("utf-8", "replace"))
                    for mine, given in zip(self._session, (cookie, token))]
            if not all(same):
                return False
            if used:
                self._session[3] = now
            return True

    def holds(self, cookie):
        """Whether this is still the present sign-in, for one that ``allows`` just let in."""
        with self._lock:
            return self._session is not None and hmac.compare_digest(self._session[0], cookie)

    def sign_out(self):
        with self._lock:
            self._session = None
