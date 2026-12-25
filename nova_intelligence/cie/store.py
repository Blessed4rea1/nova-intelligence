"""Persistent SQLite store shared by every CIE component."""
import contextlib
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path
from urllib.parse import quote

AUDIT_SCHEMA = """CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT, action TEXT, payload TEXT,
  prev_hash TEXT, hash TEXT, at REAL);
"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS configs(
  id TEXT PRIMARY KEY, agent TEXT, version INTEGER, parent TEXT,
  body TEXT, hash TEXT, status TEXT, created REAL, note TEXT);
CREATE TABLE IF NOT EXISTS production(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, config_id TEXT, at REAL, reason TEXT);
CREATE TABLE IF NOT EXISTS telemetry(
  id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, config_id TEXT, env TEXT,
  task_id TEXT, category TEXT, success INTEGER, score REAL, latency_ms REAL,
  error TEXT, at REAL);
CREATE INDEX IF NOT EXISTS ix_tel ON telemetry(agent, config_id, env, id);
CREATE TABLE IF NOT EXISTS proposals(
  id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, cycle INTEGER, base_id TEXT,
  candidate_id TEXT, rationale TEXT, status TEXT, at REAL);
CREATE TABLE IF NOT EXISTS experiments(
  id INTEGER PRIMARY KEY AUTOINCREMENT, proposal_id INTEGER, baseline_id TEXT,
  candidate_id TEXT, split TEXT, baseline_metrics TEXT, candidate_metrics TEXT,
  delta REAL, verdict TEXT, at REAL);
""" + AUDIT_SCHEMA + """CREATE TABLE IF NOT EXISTS used_tokens(
  token TEXT PRIMARY KEY, at REAL);
"""
TABLES = frozenset(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", SCHEMA))


def canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Store:
    SCHEMA = SCHEMA

    def __init__(self, path, any_thread=False):
        """any_thread: the caller makes sure only one thread uses it at a time."""
        self.path = path
        self.db = sqlite3.connect(path, check_same_thread=not any_thread)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA synchronous=EXTRA")
        self.db.executescript(self.SCHEMA)

    def x(self, sql, args=()):
        with self.db:  # commits, or rolls back if the statement fails
            return self.db.execute(sql, args)

    def many(self, sql, rows):
        with self.db:
            self.db.executemany(sql, rows)

    def q(self, sql, args=()):
        return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    @contextlib.contextmanager
    def transaction(self):
        """Write transaction whose commit survives a power cut. Rolls back on any error.

        By default SQLite commits by deleting its rollback journal. If a power cut
        loses that deletion, the journal reappears and undoes the commit, which
        could leave a published anchor ahead of the database. TRUNCATE empties
        and flushes the journal instead. It is used only for the transaction,
        because on Windows it keeps the journal open, and that stops connections
        with default settings from committing. Neither setting is stored in the
        database, and an empty journal left behind is harmless.
        """
        durable = self.db.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        if durable:
            self.db.execute("PRAGMA journal_mode=TRUNCATE")
        try:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
        finally:
            if durable:
                # The outcome is already decided, so failing to tidy up must not change it.
                with contextlib.suppress(sqlite3.OperationalError):
                    self.db.execute("PRAGMA journal_mode=DELETE")

    def close(self):
        self.db.close()


class ExistingStore(Store):
    """Opens a database that must already exist. Never creates a file or schema."""
    MODE = "rw"

    def __init__(self, path):
        if not os.path.isfile(path):
            raise FileNotFoundError(f"CIE database does not exist: {path}")
        self.path = path
        p = Path(path).resolve().as_posix()
        uri = "file://" + ("" if p.startswith("/") else "/") + quote(p) + "?mode=" + self.MODE
        self.db = sqlite3.connect(uri, uri=True)
        self.db.row_factory = sqlite3.Row
        if self.MODE == "rw":
            self.db.execute("PRAGMA synchronous=EXTRA")


class ReadOnlyStore(ExistingStore):
    """For inspection: SQLite itself rejects every write on this connection."""
    MODE = "ro"
