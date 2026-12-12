"""Persistent performance telemetry."""
import time

from .benchmark import summarize


class Telemetry:
    def __init__(self, store):
        self.s = store

    def record(self, agent, config_id, env, rows):
        at = time.time()
        self.s.many(
            "INSERT INTO telemetry(agent,config_id,env,task_id,category,success,score,"
            "latency_ms,error,at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            [(agent, config_id, env, r["task_id"], r["category"], r["success"], r["score"],
              r["latency_ms"], r["error"], at) for r in rows])

    def window(self, agent, config_id, env="production", last=600):
        rows = self.s.q(
            "SELECT task_id,category,success,score,latency_ms,error FROM telemetry "
            "WHERE agent=? AND config_id=? AND env=? ORDER BY id DESC LIMIT ?",
            (agent, config_id, env, last))
        return rows[::-1]

    def metrics(self, agent, config_id, env="production", last=600):
        return summarize(self.window(agent, config_id, env, last))
