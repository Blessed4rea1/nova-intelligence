"""Persistent SQLite store shared by every CIE component."""
import hashlib
import json
import sqlite3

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
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT, action TEXT, payload TEXT,
  prev_hash TEXT, hash TEXT, at REAL);
CREATE TABLE IF NOT EXISTS used_tokens(
  token TEXT PRIMARY KEY, at REAL);
"""


def canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Store:
    def __init__(self, path):
        self.path = path
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def x(self, sql, args=()):
        cur = self.db.execute(sql, args)
        self.db.commit()
        return cur

    def many(self, sql, rows):
        self.db.executemany(sql, rows)
        self.db.commit()

    def q(self, sql, args=()):
        return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def close(self):
        self.db.close()
