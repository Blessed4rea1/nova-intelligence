"""Analyzer (find weaknesses), Proposer (bounded mutations), ExperimentRunner
(isolated screening), Critic (independent validation)."""
import copy
import json
import random
import time

from .benchmark import data_for, evaluate, paired_bootstrap, summarize
from .store import canon, sha


# ---------------------------------------------------------------- Analyzer
def find_weaknesses(m, target_acc=0.97, latency_budget_ms=5.0):
    w = []
    if m["n"] == 0:
        return w
    if m["abstain_rate"] > 0.03:
        w.append({"kind": "abstain_high", "value": round(m["abstain_rate"], 4)})
    for cat, r in m["recall"].items():
        if r < m["accuracy"] - 0.05:
            w.append({"kind": "low_recall", "category": cat, "value": round(r, 4)})
    if m["accuracy"] < target_acc:
        w.append({"kind": "accuracy_gap", "value": round(m["accuracy"], 4)})
    if m["error_rate"] > 0:
        w.append({"kind": "errors", "value": round(m["error_rate"], 4)})
    if m["p95_ms"] > latency_budget_ms:
        w.append({"kind": "latency", "value": round(m["p95_ms"], 3)})
    return w


# ---------------------------------------------------------------- Proposer
TARGETED = {
    "abstain_high": [("threshold", "decrease")],
    "low_recall": [("lowercase", "set_true"), ("strip_punct", "set_true"), ("alpha", "decrease")],
    "accuracy_gap": [("lowercase", "set_true"), ("strip_punct", "set_true"),
                     ("bigrams", "flip"), ("alpha", "decrease")],
    "latency": [("bigrams", "set_false")],
}


class Proposer:
    """Edits only keys in the agent SCHEMA, within bounds. Never sees test data."""

    def __init__(self, schema, seed=7):
        self.schema = schema
        self.rng = random.Random(seed)

    def _mut(self, v, op, spec):
        if spec["type"] == "bool":
            return {"set_true": True, "set_false": False}.get(op, not v)
        f = {"decrease": 0.5, "increase": 1.5}.get(op) or self.rng.uniform(0.6, 1.4)
        return round(min(spec["max"], max(spec["min"], v * f if v else spec["min"])), 4)

    def propose(self, base, weaknesses, k=6, tried=frozenset()):
        ops, out, seen = [], [], set(tried) | {sha(canon(base))}
        for w in weaknesses:
            for op in TARGETED.get(w["kind"], []):
                if op[0] in self.schema and op not in ops:
                    ops.append(op)

        def add(changes, why):
            c = copy.deepcopy(base)
            for key, op in changes:
                c[key] = self._mut(c[key], op, self.schema[key])
            h = sha(canon(c))
            if h not in seen:
                seen.add(h)
                out.append((c, why))

        if ops:
            add(ops, "combined targeted fix: " + ", ".join(f"{a}:{b}" for a, b in ops))
        for op in ops:
            add([op], f"targeted {op[0]}:{op[1]}")
        keys = list(self.schema)
        for _ in range(40):
            if len(out) >= k:
                break
            picks = self.rng.sample(keys, self.rng.randint(1, 2))
            add([(p, self.rng.choice(["flip", "jitter", "decrease", "increase"])) for p in picks],
                "random local search: " + ",".join(picks))
        return out[:k]


# ---------------------------------------------------------------- Experiments
class ExperimentRunner:
    """Evaluates candidate vs baseline on the dev split, on deep-copied configs,
    with telemetry tagged env='experiment'. Holds no handle to the Registry,
    so it cannot promote anything."""

    def __init__(self, store, telemetry, agent_cls, train, dev):
        self.s, self.t, self.cls, self.train, self.dev = store, telemetry, agent_cls, train, dev

    def run(self, proposal_id, base_id, base_cfg, cand_id, cand_cfg):
        rb = evaluate(self.cls(copy.deepcopy(base_cfg), self.train), self.dev)
        rc = evaluate(self.cls(copy.deepcopy(cand_cfg), self.train), self.dev)
        self.t.record(self.cls.NAME, base_id, "experiment", rb)
        self.t.record(self.cls.NAME, cand_id, "experiment", rc)
        mb, mc = summarize(rb), summarize(rc)
        delta = mc["accuracy"] - mb["accuracy"]
        verdict = "improved" if delta > 0 else "no_gain"
        self.s.x("INSERT INTO experiments(proposal_id,baseline_id,candidate_id,split,"
                 "baseline_metrics,candidate_metrics,delta,verdict,at) VALUES(?,?,?,?,?,?,?,?,?)",
                 (proposal_id, base_id, cand_id, "dev", json.dumps(mb), json.dumps(mc),
                  delta, verdict, time.time()))
        return {"delta": delta, "verdict": verdict, "baseline": mb, "candidate": mc}


# ---------------------------------------------------------------- Critic
def _wrong(rows):
    return sum(not r["success"] and r["error"] is None for r in rows)


class Critic:
    """Independent validator: own RNG, fresh held-out data each review, never
    told the Proposer's dev scores. Requires a statistically significant gain,
    zero golden-suite regressions and no latency blow-up."""

    def __init__(self, agent_cls, train, golden, seed=1337, n=500, min_effect=0.01,
                 max_regressions=0, latency_factor=1.5):
        self.cls, self.train, self.golden = agent_cls, train, golden
        self.rng = random.Random(seed)
        self.n, self.min_effect = n, min_effect
        self.max_reg, self.lat_f = max_regressions, latency_factor

    def review(self, base_cfg, cand_cfg):
        seed = self.rng.randrange(10**6, 10**9)
        cases = data_for(self.cls).fresh(self.n, seed)
        b, c = self.cls(base_cfg, self.train), self.cls(cand_cfg, self.train)
        rb, rc = evaluate(b, cases), evaluate(c, cases)
        mean, lo, hi = paired_bootstrap([r["success"] for r in rb], [r["success"] for r in rc],
                                        seed=seed)
        gb, gc = evaluate(b, self.golden), evaluate(c, self.golden)
        regressions = [x["task_id"] for x, y in zip(gb, gc) if x["success"] and not y["success"]]
        pb, pc = summarize(rb)["p95_ms"], summarize(rc)["p95_ms"]
        lat_ok = pc <= max(pb * self.lat_f, pb + 0.5)
        checks = {"significant": lo > 0, "effect": mean >= self.min_effect,
                  "regressions": len(regressions) <= self.max_reg, "latency": lat_ok}
        if getattr(self.cls, "ASKS_WHEN_UNSURE", False):
            # A wrong answer is worse than none, so a gain can't be bought with more of them.
            checks["wrong"] = _wrong(rc) <= _wrong(rb)
        return {"passed": all(checks.values()), "checks": checks, "delta": round(mean, 4),
                "ci95": [round(lo, 4), round(hi, 4)], "regressions": regressions,
                "p95_ms": [round(pb, 4), round(pc, 4)], "n": self.n, "seed": seed}
