"""Limits on requests, tokens and money, kept on disk so a restart doesn't reset them."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
from collections import namedtuple
from datetime import datetime, timezone

from .contracts import ProviderConfigurationError, ProviderLimitReached

SCHEMA = """CREATE TABLE IF NOT EXISTS usage(
  day TEXT, name TEXT, requests INTEGER, tokens INTEGER, PRIMARY KEY(day, name))"""
# cost is in billionths of a dollar. tokens_in and tokens_out are only what the provider said.
SPEND_SCHEMA = """CREATE TABLE IF NOT EXISTS spend(
  day TEXT, name TEXT, requests INTEGER, tokens_in INTEGER, tokens_out INTEGER, cost INTEGER,
  PRIMARY KEY(day, name))"""
DOLLAR = 10 ** 9


def _utc_day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class _Kept:
    """Counts in a file that several NOVA processes can share."""

    SCHEMA = None

    def __init__(self, path, name, limits, today):
        if not isinstance(name, str) or not name.strip():
            raise ProviderConfigurationError("A usage limit needs a provider name")
        for limit in limits:
            if type(limit) is not int or limit < 0:
                raise ProviderConfigurationError("Usage limits must be whole numbers")
        if str(path) == ":memory:":
            raise ProviderConfigurationError("Usage must be kept in a file")
        self._path, self._name = os.path.abspath(path), name  # wherever NOVA goes later
        self._today = today

    @contextlib.contextmanager
    def _change(self):
        # A connection for each change, because each task runs in its own thread.
        db = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        try:
            db.execute(self.SCHEMA)
            db.execute("BEGIN IMMEDIATE")  # one process at a time, from read to write
            yield db
            db.execute("COMMIT")
        finally:
            db.close()  # undoes anything not committed


class DailyLimit(_Kept):
    """Counts one provider's use and refuses a request that could pass the limit.

    The most a request could use is counted before it is sent, and corrected when
    the provider says what it did use. If that is never known, the larger figure
    stands. So NOVA can stop a little early, but not late.

    A day starts at midnight UTC. Several NOVA processes can share the file. It
    holds only counts. Deleting it resets them, so it is a guard against accidents
    and no replacement for a limit in the provider's own account.
    """

    SCHEMA = SCHEMA

    def __init__(self, path, name: str, requests: int, tokens: int, today=_utc_day):
        super().__init__(path, name, (requests, tokens), today)
        self.requests, self.tokens = requests, tokens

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


Held = namedtuple("Held", "day cost tokens")  # one request, counted before it was sent
Used = namedtuple("Used", "requests tokens_in tokens_out cost month")


def dollars(cost: int) -> str:
    return "${:.4f}".format(cost / DOLLAR)


class SpendLimit(_Kept):
    """Keeps one paid provider's use within limits on money, requests and tokens.

    Like DailyLimit, it counts the most a request could cost before it is sent. If what it
    did cost is never known, that figure stands. Money is in billionths of a dollar, so
    nothing is lost by rounding. Days and months are in UTC.

    A session is the life of this object. Its tokens are kept only in memory.

    It counts only requests made through the same file, so it doesn't replace a limit in the
    provider's own account.
    """

    SCHEMA = SPEND_SCHEMA
    WARN_AT = (80, 50)  # percent of the day's or the month's money

    def __init__(self, path, name: str, price_in: int, price_out: int, month: int, day: int,
                 requests: int, session_tokens: int, today=_utc_day):
        """price_in and price_out are for one token, month and day the most to spend."""
        super().__init__(path, name, (price_in, price_out, month, day, requests,
                                      session_tokens), today)
        if not price_in or not price_out:
            raise ProviderConfigurationError("A paid provider needs its prices")
        self.price_in, self.price_out = price_in, price_out
        self.month, self.day = month, day
        self.requests, self.session_tokens = requests, session_tokens
        self._session, self._lock = 0, threading.Lock()

    def cost(self, tokens_in: int, tokens_out: int) -> int:
        return tokens_in * self.price_in + tokens_out * self.price_out

    def _read(self, db, day):
        row = db.execute("SELECT requests, tokens_in, tokens_out, cost FROM spend "
                         "WHERE day=? AND name=?", (day, self._name)).fetchone()
        month, = db.execute("SELECT COALESCE(SUM(cost), 0) FROM spend WHERE name=? AND "
                            "substr(day, 1, 7)=?", (self._name, day[:7])).fetchone()
        return Used(*(row or (0, 0, 0, 0)), month)

    def _add(self, db, day, *changes):
        """Add to the day's requests, tokens in, tokens out and cost."""
        now = self._read(db, day)[:4]
        db.execute("INSERT OR REPLACE INTO spend VALUES(?,?,?,?,?,?)",
                   (day, self._name, *(max(a + b, 0) for a, b in zip(now, changes))))

    def used(self, day=None) -> Used:
        """What is counted today, and the cost counted this month."""
        try:
            with self._change() as db:
                return self._read(db, day or self._today())
        except sqlite3.Error as exc:
            raise ProviderLimitReached("The record of use can't be read") from exc

    def _refuse_if_over(self, used, cost, tokens):
        for over, limit in (
                (used.requests + 1 > self.requests, "{} requests a day".format(self.requests)),
                (used.cost + cost > self.day, dollars(self.day) + " a day"),
                (used.month + cost > self.month, dollars(self.month) + " a month"),
                (self._session + tokens > self.session_tokens,
                 "{} tokens a session".format(self.session_tokens))):
            if over:
                raise ProviderLimitReached("This request could pass NOVA's limit of {} for {}, "
                                           "so nothing was sent".format(limit, self._name))

    def check(self, tokens_in: int, tokens_out: int) -> None:
        """Raise ProviderLimitReached if such a request would be refused now."""
        with self._lock:
            self._refuse_if_over(self.used(), self.cost(tokens_in, tokens_out),
                                 tokens_in + tokens_out)

    def reserve(self, tokens_in: int, tokens_out: int) -> Held:
        """Count one request at its most, or raise ProviderLimitReached. Settle it later."""
        held = Held(self._today(), self.cost(tokens_in, tokens_out), tokens_in + tokens_out)
        with self._lock:
            try:
                with self._change() as db:
                    self._refuse_if_over(self._read(db, held.day), held.cost, held.tokens)
                    self._add(db, held.day, 1, 0, 0, held.cost)
            except sqlite3.Error as exc:
                raise ProviderLimitReached(
                    "The cost could not be recorded, so nothing was sent") from exc
            self._session += held.tokens
        return held

    def settle(self, held: Held, tokens_in: int, tokens_out: int, sent: bool = True) -> None:
        """Replace what was held with what was used. Never called if that isn't known."""
        with self._lock:
            # If this fails the larger figure stands, and the answer is still good.
            with contextlib.suppress(sqlite3.Error), self._change() as db:
                self._add(db, held.day, -(not sent), tokens_in, tokens_out,
                          self.cost(tokens_in, tokens_out) - held.cost)
                self._session += tokens_in + tokens_out - held.tokens

    def warnings(self, more: int = 0) -> list:
        """One line for the day and the month if that much of its money is used, or would be
        after ``more``."""
        used, found = self.used(), []
        for what, spent, limit in (("today", used.cost, self.day),
                                   ("this month", used.month, self.month)):
            part = next((p for p in self.WARN_AT if (spent + more) * 100 >= limit * p), None)
            if part:
                found.append("Warning: {}% or more of the {} for {} is used{}.".format(
                    part, dollars(limit), what, ", or could be after this" if more else ""))
        return found
