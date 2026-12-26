"""CIE orchestrator: monitor -> canary -> analyse -> propose -> guard ->
experiment -> critic -> gate -> promote, plus baseline benchmark reporting."""
import json
import time

from .agent import KeywordNBAgent
from .benchmark import data_for, evaluate, paired_bootstrap, summarize
from .guardian import Guardian, policy_for
from .improve import Critic, ExperimentRunner, Proposer, find_weaknesses
from .integrity import anchor_path_for, preflight
from .registry import Registry
from .store import ReadOnlyStore, Store
from .telemetry import Telemetry


# Fewer real outcomes than this say too little to act on.
MIN_REAL_OUTCOMES = 20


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
            self.r.set_status(cand_id, "rejected_gate", actor="gate", action="deploy_blocked",
                              detail={"reasons": reasons})
            return False, reasons
        token = self.g.authorize(cand_id, self.r.get(base_id), self.r.get(cand_id), evidence)
        if token is None:
            self.r.set_status(cand_id, "rejected_guardian", actor="gate")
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
        self.r.confirm_canary(agent, {"acc": mc["accuracy"], "prev_acc": mp["accuracy"]})
        return "healthy"


class CIEInspector:
    """Read-only view of an existing CIE database.

    Opens SQLite in read-only mode and never creates files or schema, bootstraps,
    pins a policy, or writes an anchor. It still works when integrity checks
    fail, and says so in its output.
    """

    def __init__(self, db_path="nova_cie.db", agent_cls=KeywordNBAgent):
        self._wire(ReadOnlyStore(db_path), db_path, agent_cls)

    def _wire(self, store, db_path, agent_cls):
        self.cls, self.name, self.store = agent_cls, agent_cls.NAME, store
        self.tel = Telemetry(store)
        self.guard = Guardian(store, policy_for(agent_cls), anchor_path=anchor_path_for(db_path))
        self.reg = Registry(store, self.guard)
        self.data = data_for(agent_cls)
        self.train, self.golden = self.data.train(), self.data.golden()

    @property
    def baseline_id(self):
        return self.reg.history(self.name)[0]["config_id"]

    def report(self, n=1000):
        """Baseline vs current production on the fixed benchmark split, which
        no Proposer, experiment or Critic ever sees."""
        if self.reg.production(self.name) is None:
            raise RuntimeError("no production config: this database was never bootstrapped")
        cases = self.data.benchmark(n)
        integrity = self.guard.assess()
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
                            "significant": lo > 0, "benchmark_n": len(cases)},
            "production_history": [(h["config_id"], h["reason"]) for h in self.reg.history(self.name)],
            "experiments": self.store.q("SELECT COUNT(*) n FROM experiments")[0]["n"],
            "audit_chain_valid": integrity.ok,
            "integrity": integrity.as_dict(),
        }

    def status(self):
        cid = self.reg.production(self.name)
        real = self.tel.metrics(self.name, cid, env="real")
        return {"production": cid, "status": self.reg.status(cid) if cid else None,
                **({"real_outcomes": real} if real["n"] else {}),
                "config": self.reg.get(cid) if cid else None,
                "live_metrics": self.tel.metrics(self.name, cid),
                "configs": self.store.q("SELECT id,status,note FROM configs ORDER BY version"),
                "integrity": self.guard.assess().as_dict()}


class CIE(CIEInspector):
    def __init__(self, db_path="nova_cie.db", agent_cls=KeywordNBAgent, live_batch=300,
                 candidates_per_cycle=6, accept_policy_change=False, proposer_seed=7,
                 critic_seed=1337):
        # Checked read-only first, so a refused database is left untouched.
        needs_anchor = str(db_path) != ":memory:" and preflight(db_path)
        self._wire(Store(db_path), db_path, agent_cls)
        try:
            others = self.store.q("SELECT 1 FROM configs WHERE agent<>? LIMIT 1", (self.name,))
            if others:
                raise RuntimeError("this database belongs to another agent")
            if needs_anchor:
                self.guard.create_initial_anchor()
            self.guard.check_policy_pin(accept_policy_change)
        except BaseException:
            self.store.close()
            raise
        self.runner = ExperimentRunner(self.store, self.tel, agent_cls, self.train,
                                       self.data.dev())
        # Move both seeds on with history. Otherwise every new process repeats the same
        # proposals, and reviews them on the same "fresh" data. Still reproducible.
        done = self.cycle_no() - 1
        self.proposer = Proposer(agent_cls.SCHEMA, seed=proposer_seed + done)
        self.critic = Critic(agent_cls, self.train, self.golden, seed=critic_seed + done)
        self.gate = DeploymentGate(self.reg, self.guard, self.tel)
        self.live_batch, self.k = live_batch, candidates_per_cycle
        if self.reg.production(self.name) is None:
            cid = self.reg.register(self.name, agent_cls.DEFAULT, note="baseline")
            tok = self.guard.authorize_bootstrap(cid, self.reg.get(cid), agent_cls.DEFAULT)
            self.reg.promote(self.name, cid, tok, "bootstrap baseline", status="production")

    def cycle_no(self):
        return self.store.q("SELECT COUNT(*) n FROM audit WHERE action='cycle_end'")[0]["n"] + 1

    def monitor(self, cycle):
        cid = self.reg.production(self.name)
        rows = evaluate(self.cls(self.reg.get(cid), self.train),
                        self.data.live(self.live_batch, cycle))
        self.tel.record(self.name, cid, "production", rows)
        return cid, summarize(rows)

    def run_cycle(self):
        self.guard.require_anchor()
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
        real = self.tel.metrics(self.name, base_id, env="real")
        if real["n"]:
            out["real_outcomes"] = {"n": real["n"], "accuracy": round(real["accuracy"], 4)}
        if real["n"] >= MIN_REAL_OUTCOMES:
            weak = find_weaknesses(real) + weak  # real use comes first
        out["weaknesses"] = [w["kind"] + (":" + w["category"] if "category" in w else "") for w in weak]
        if not weak:
            out["action"] = "no weaknesses found"
            return self._end(out)
        best = None
        # The Proposer skips every config already registered, so without this a candidate
        # from an interrupted cycle would never be tested. It gets the same checks as any other.
        retry = [(cfg, f"retry after interruption: {why}")
                 for cfg, why in self.reg.unfinished(self.name)[:self.k]]
        for cfg, why in retry + self.proposer.propose(base, weak, self.k - len(retry),
                                                      self.reg.hashes(self.name)):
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
                    self._proposal(best[3], best[0], "outranked", outranked_by=cid)
                best = (cid, cfg, exp, pid, g)
            elif exp["verdict"] == "improved":
                self._proposal(pid, cid, "outranked", outranked_by=best[0])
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

    def _proposal(self, pid, cid, status, reasons=None, outranked_by=None):
        """Record what happened to a candidate. Purely descriptive: the choice was
        already made, and no later decision reads these statuses."""
        self.store.x("UPDATE proposals SET status=? WHERE id=?", (status, pid))
        detail = {"reasons": reasons} if reasons else {}
        if outranked_by:
            detail["outranked_by"] = outranked_by
        if status == "outranked" or status.startswith("rejected"):
            self.reg.set_status(cid, status, detail=detail)

    def _end(self, out):
        self.guard.audit("cie", "cycle_end", out)
        return out

    def run(self, cycles):
        return [self.run_cycle() for _ in range(cycles)]


def dumps(obj):
    return json.dumps(obj, indent=2, default=str)
