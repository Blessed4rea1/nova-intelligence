"""CIE orchestrator: monitor -> canary -> analyse -> propose -> guard ->
experiment -> critic -> gate -> promote, plus baseline benchmark reporting."""
import json
import time

from .agent import KeywordNBAgent
from .benchmark import SEEDS, evaluate, generate, golden, paired_bootstrap, summarize
from .guardian import Guardian, policy_for
from .improve import Critic, ExperimentRunner, Proposer, find_weaknesses
from .registry import Registry
from .store import Store
from .telemetry import Telemetry


class DeploymentGate:
    def __init__(self, registry, guardian, telemetry, canary_drop=0.05, canary_min_n=200):
        self.r, self.g, self.t = registry, guardian, telemetry
        self.drop, self.min_n = canary_drop, canary_min_n

    def deploy(self, agent, base_id, cand_id, evidence):
        reasons = []
        if not evidence["guardian"]["ok"]:
            reasons.append("guardian check failed")
        if evidence["experiment"]["verdict"] != "improved":
            reasons.append("no improvement in isolated experiment")
        if not evidence["critic"]["passed"]:
            failed = [k for k, v in evidence["critic"]["checks"].items() if not v]
            reasons.append("critic rejected: " + ",".join(failed))
        if reasons:
            self.r.set_status(cand_id, "rejected_gate")
            self.g.audit("gate", "deploy_blocked", {"config": cand_id, "reasons": reasons})
            return False, reasons
        token = self.g.authorize(cand_id, self.r.get(base_id), self.r.get(cand_id), evidence)
        if token is None:
            self.r.set_status(cand_id, "rejected_guardian")
            return False, ["guardian refused authorisation"]
        self.r.promote(agent, cand_id, token, reason=f"gate pass vs {base_id}")
        return True, []

    def canary_check(self, agent):
        cur = self.r.production(agent)
        if self.r.status(cur) != "canary":
            return "n/a"
        prev = self.r.previous(agent)
        mc = self.t.metrics(agent, cur)
        mp = self.t.metrics(agent, prev) if prev else None
        if mc["n"] < self.min_n or not mp or mp["n"] == 0:
            return "pending"
        if mp["accuracy"] - mc["accuracy"] > self.drop or mc["error_rate"] > 0.01:
            self.r.rollback(agent, f"canary regression {mp['accuracy']:.3f}->{mc['accuracy']:.3f}")
            return "rolled_back"
        self.r.set_status(cur, "production")
        self.g.audit("gate", "canary_pass", {"config": cur, "acc": mc["accuracy"],
                                             "prev_acc": mp["accuracy"]})
        return "healthy"


class CIE:
    def __init__(self, db_path="nova_cie.db", agent_cls=KeywordNBAgent, live_batch=300,
                 candidates_per_cycle=6, accept_policy_change=False, proposer_seed=7,
                 critic_seed=1337):
        self.cls, self.name = agent_cls, agent_cls.NAME
        self.store = Store(db_path)
        self.tel = Telemetry(self.store)
        anchor = None if db_path == ":memory:" else str(db_path) + ".audit-head"
        self.guard = Guardian(self.store, policy_for(agent_cls), anchor_path=anchor)
        self.guard.check_policy_pin(accept_policy_change)
        self.reg = Registry(self.store, self.guard)
        self.train = generate(400, SEEDS["train"])
        self.golden = golden()
        self.runner = ExperimentRunner(self.store, self.tel, agent_cls, self.train,
                                       generate(300, SEEDS["dev"]))
        self.proposer = Proposer(agent_cls.SCHEMA, seed=proposer_seed)
        self.critic = Critic(agent_cls, self.train, self.golden, seed=critic_seed)
        self.gate = DeploymentGate(self.reg, self.guard, self.tel)
        self.live_batch, self.k = live_batch, candidates_per_cycle
        if self.reg.production(self.name) is None:
            cid = self.reg.register(self.name, agent_cls.DEFAULT, note="baseline")
            tok = self.guard.authorize_bootstrap(cid, self.reg.get(cid), agent_cls.DEFAULT)
            self.reg.promote(self.name, cid, tok, "bootstrap baseline", status="production")

    @property
    def baseline_id(self):
        return self.reg.history(self.name)[0]["config_id"]

    def cycle_no(self):
        return self.store.q("SELECT COUNT(*) n FROM audit WHERE action='cycle_end'")[0]["n"] + 1

    def monitor(self, cycle):
        cid = self.reg.production(self.name)
        rows = evaluate(self.cls(self.reg.get(cid), self.train),
                        generate(self.live_batch, SEEDS["live"] + cycle))
        self.tel.record(self.name, cid, "production", rows)
        return cid, summarize(rows)

    def run_cycle(self):
        n = self.cycle_no()
        out = {"cycle": n}
        prod_id, live = self.monitor(n)
        out["production"], out["live_accuracy"] = prod_id, round(live["accuracy"], 4)
        out["canary"] = self.gate.canary_check(self.name)
        if out["canary"] in ("pending", "rolled_back"):
            out["action"] = "waiting on canary" if out["canary"] == "pending" else "rolled back"
            return self._end(out)
        base_id = self.reg.production(self.name)
        base = self.reg.get(base_id)
        weak = find_weaknesses(self.tel.metrics(self.name, base_id))
        out["weaknesses"] = [w["kind"] + (":" + w["category"] if "category" in w else "") for w in weak]
        if not weak:
            out["action"] = "no weaknesses found"
            return self._end(out)
        best = None
        for cfg, why in self.proposer.propose(base, weak, self.k, self.reg.hashes(self.name)):
            cid = self.reg.register(self.name, cfg, parent=base_id, note=why)
            pid = self.store.x("INSERT INTO proposals(agent,cycle,base_id,candidate_id,rationale,"
                               "status,at) VALUES(?,?,?,?,?,?,?)",
                               (self.name, n, base_id, cid, why, "proposed", time.time())).lastrowid
            g = self.guard.check_config(base, cfg)
            if not g.ok:
                self._proposal(pid, cid, "rejected_guardian", g.reasons)
                continue
            exp = self.runner.run(pid, base_id, base, cid, cfg)
            if exp["verdict"] == "improved" and (best is None or exp["delta"] > best[2]["delta"]):
                if best:
                    self._proposal(best[3], best[0], "outranked")
                best = (cid, cfg, exp, pid, g)
            else:
                self._proposal(pid, cid, "rejected_experiment")
        out["proposals"] = self.store.q("SELECT COUNT(*) n FROM proposals WHERE cycle=?", (n,))[0]["n"]
        if best is None:
            out["action"] = "no candidate beat baseline"
            return self._end(out)
        cid, cfg, exp, pid, g = best
        crit = self.critic.review(base, cfg)
        evidence = {"guardian": {"ok": g.ok, "reasons": g.reasons},
                    "experiment": {"verdict": exp["verdict"], "dev_delta": round(exp["delta"], 4)},
                    "critic": crit}
        ok, reasons = self.gate.deploy(self.name, base_id, cid, evidence)
        self._proposal(pid, cid, "deployed" if ok else "rejected_gate", reasons)
        out.update({"candidate": cid, "dev_delta": round(exp["delta"], 4),
                    "critic_delta": crit["delta"], "critic_ci95": crit["ci95"],
                    "action": f"promoted {cid} (canary)" if ok else "blocked: " + "; ".join(reasons)})
        return self._end(out)

    def _proposal(self, pid, cid, status, reasons=None):
        self.store.x("UPDATE proposals SET status=? WHERE id=?", (status, pid))
        if status.startswith("rejected"):
            self.reg.set_status(cid, status)
        if reasons:
            self.guard.audit("cie", status, {"config": cid, "reasons": reasons})

    def _end(self, out):
        self.guard.audit("cie", "cycle_end", out)
        return out

    def run(self, cycles):
        return [self.run_cycle() for _ in range(cycles)]

    def report(self, n=1000):
        """Baseline vs current production on the fixed benchmark split, which
        no Proposer, experiment or Critic ever sees."""
        cases = generate(n, SEEDS["benchmark"])
        base_id, cur_id = self.baseline_id, self.reg.production(self.name)
        rb = evaluate(self.cls(self.reg.get(base_id), self.train), cases)
        rc = evaluate(self.cls(self.reg.get(cur_id), self.train), cases)
        mean, lo, hi = paired_bootstrap([r["success"] for r in rb], [r["success"] for r in rc])
        mb, mc = summarize(rb), summarize(rc)
        return {
            "baseline": {"config": base_id, **{k: mb[k] for k in ("accuracy", "abstain_rate", "p95_ms")},
                         "golden": summarize(evaluate(self.cls(self.reg.get(base_id), self.train),
                                                      self.golden))["accuracy"]},
            "current": {"config": cur_id, "status": self.reg.status(cur_id),
                        **{k: mc[k] for k in ("accuracy", "abstain_rate", "p95_ms")},
                        "golden": summarize(evaluate(self.cls(self.reg.get(cur_id), self.train),
                                                     self.golden))["accuracy"],
                        "body": self.reg.get(cur_id)},
            "improvement": {"accuracy_delta": round(mean, 4), "ci95": [round(lo, 4), round(hi, 4)],
                            "significant": lo > 0, "benchmark_n": n},
            "production_history": [(h["config_id"], h["reason"]) for h in self.reg.history(self.name)],
            "experiments": self.store.q("SELECT COUNT(*) n FROM experiments")[0]["n"],
            "audit_chain_valid": self.guard.verify_audit(),
        }

    def status(self):
        cid = self.reg.production(self.name)
        return {"production": cid, "status": self.reg.status(cid), "config": self.reg.get(cid),
                "live_metrics": self.tel.metrics(self.name, cid),
                "configs": self.store.q("SELECT id,status,note FROM configs ORDER BY version")}


def dumps(obj):
    return json.dumps(obj, indent=2, default=str)
