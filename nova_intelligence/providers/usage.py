"""A daily limit on requests and tokens, kept on disk so a restart doesn't reset it."""

from __future__ import annotations

import contextlib
import os
import sqlite3
from datetime import datetime, timezone

from .contracts import ProviderConfigurationError, ProviderLimitReached

SCHEMA = """CREATE TABLE IF NOT EXISTS usage(
  day TEXT, name TEXT, requests INTEGER, tokens INTEGER, PRIMARY KEY(day, name))"""


def _utc_day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class DailyLimit:
    """Counts one provider's use and refuses a request that could pass the limit.

    The most a request could use is counted before it is sent, and corrected when
    the provider says what it did use. If that is never known, the larger figure
    stands. So NOVA can stop a little early, but not late.

    A day starts at midnight UTC. Several NOVA processes can share the file. It
    holds only counts. Deleting it resets them, so it is a guard against accidents
    and no replacement for a limit in the provider's own account.
    """

    def __init__(self, path, name: str, requests: int, tokens: int, today=_utc_day):
        if not isinstance(name, str) or not name.strip():
            raise ProviderConfigurationError("A usage limit needs a provider name")
        for limit in (requests, tokens):
            if type(limit) is not int or limit < 0:
                raise ProviderConfigurationError("Usage limits must be whole numbers")
        if str(path) == ":memory:":
            raise ProviderConfigurationError("Usage must be kept in a file")
        self._path, self._name = os.path.abspath(path), name  # wherever NOVA goes later
        self.requests, self.tokens = requests, tokens
        self._today = today

    @contextlib.contextmanager
    def _change(self):
        # A connection for each change, because each task runs in its own thread.
        db = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        try:
            db.execute(SCHEMA)
            db.execute("BEGIN IMMEDIATE")  # one process at a time, from read to write
            yield db
            db.execute("COMMIT")
        finally:
            db.close()  # undoes anything not committed

    def used(self, day=None) -> tuple:
        """Return the requests and tokens counted today."""
        with self._change() as db:
            return self._read(db, day or self._today())

    def _read(self, db, day):
        return db.execute("SELECT requests, tokens FROM usage WHERE day=? AND name=?",
                          (day, self._name)).fetchone() or (0, 0)

    def _write(self, db, day, requests, tokens):
        db.execute("INSERT OR REPLACE INTO usage VALUES(?,?,?,?)",
                   (day, self._name, max(requests, 0), max(tokens, 0)))

    def reserve(self, tokens: int) -> str:
        """Count one request of at most this many tokens, or raise ProviderLimitReached.

        Returns the day it was counted on, for ``correct``.
        """
        day = self._today()
        try:
            with self._change() as db:
                requests, used = self._read(db, day)
                if requests + 1 > self.requests:
                    raise ProviderLimitReached(
                        "NOVA's limit of {} {} requests a day is reached".format(
                            self.requests, self._name))
                if used + tokens > self.tokens:
                    raise ProviderLimitReached(
                        "This request could pass NOVA's limit of {} {} tokens a day".format(
                            self.tokens, self._name))
                self._write(db, day, requests + 1, used + tokens)
        except sqlite3.Error as exc:
            raise ProviderLimitReached(
                "Usage could not be recorded, so nothing was sent") from exc
        return day

    def correct(self, day: str, reserved: int, used: int, sent: bool = True) -> None:
        """Replace a reserved amount with what was used."""
        # If this fails the larger figure stands, and the answer is still good.
        with contextlib.suppress(sqlite3.Error), self._change() as db:
            requests, tokens = self._read(db, day)
            self._write(db, day, requests - (not sent), tokens - reserved + used)
