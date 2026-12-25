"""Guardian: security enforcement and deploy tokens, recorded in its audit log.

The Guardian is the only component that can authorise a promotion. Its
policy is derived from the agent's declared SCHEMA/IMMUTABLE and pinned by
hash: if the policy changes, CIE refuses to run until a human accepts it.
"""
import json
import os
import sqlite3
import time
from dataclasses import dataclass, field

from .audit_log import AuditLog
from .store import canon, sha

FORBIDDEN_KEYS = {"exec", "eval", "shell", "code", "api_key", "secrets", "sudo",
                  "network", "tools", "admin", "system_override", "allow_unsafe"}


class PolicyChanged(RuntimeError):
    pass


@dataclass
class GuardResult:
    ok: bool
    reasons: list = field(default_factory=list)


def policy_for(agent_cls):
    return {"mutable": agent_cls.SCHEMA, "immutable": list(agent_cls.IMMUTABLE),
            "forbidden": sorted(FORBIDDEN_KEYS)}


class Guardian(AuditLog):
    def __init__(self, store, policy, anchor_path=None):
        super().__init__(store, anchor_path)
        self.policy = policy
        self.policy_hash = sha(canon(policy))

    # ---- policy pin -------------------------------------------------------
    def check_policy_pin(self, accept_change=False):
        pins = self.s.q("SELECT payload FROM audit WHERE action='policy_pin' ORDER BY id DESC LIMIT 1")
        pinned = pins[0]["payload"] if pins else None
        current = canon({"hash": self.policy_hash})
        if pinned == current:
            return
        if pinned is not None and not accept_change:
            raise PolicyChanged("Guardian policy differs from pinned policy; "
                                "a human must re-run with --accept-policy-change")
        self.audit("human" if pinned else "system", "policy_pin", {"hash": self.policy_hash})

    # ---- config checks ----------------------------------------------------
    def check_config(self, base, cand):
        r = []
        mutable, immutable = self.policy["mutable"], set(self.policy["immutable"])
        extra, missing = set(cand) - set(base), set(base) - set(cand)
        if extra:
            r.append(f"new keys not allowed: {sorted(extra)}")
        if missing:
            r.append(f"keys removed: {sorted(missing)}")
        for k in cand:
            if k.lower() in FORBIDDEN_KEYS:
                r.append(f"forbidden key: {k}")
        for k in immutable:
            if cand.get(k) != base.get(k):
                r.append(f"immutable field changed: {k}")
        esc = set(cand.get("permissions", [])) - set(base.get("permissions", []))
        if esc:
            r.append(f"permission escalation: {sorted(esc)}")
        for k, v in cand.items():
            if k in immutable or k in extra:
                continue
            spec = mutable.get(k)
            if spec is None:
                r.append(f"key not in mutable schema: {k}")
            elif spec["type"] == "bool" and not isinstance(v, bool):
                r.append(f"{k}: expected bool")
            elif spec["type"] == "float":
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    r.append(f"{k}: expected number")
                elif not spec["min"] <= v <= spec["max"]:
                    r.append(f"{k}={v} outside [{spec['min']}, {spec['max']}]")
        return GuardResult(not r, r)

    # ---- deployment authorisation -----------------------------------------
    @staticmethod
    def check_evidence(evidence):
        """A promotion needs a recorded experiment gain and a Critic pass."""
        def part(name):
            value = evidence.get(name) if isinstance(evidence, dict) else None
            return value if isinstance(value, dict) else {}

        r = []
        if part("experiment").get("verdict") != "improved":
            r.append("evidence shows no improvement in an isolated experiment")
        if part("critic").get("passed") is not True:
            r.append("evidence shows no Critic pass")
        return GuardResult(not r, r)

    def authorize(self, config_id, base, cand, evidence):
        if base is None or cand is None:
            self.audit("guardian", "authorize_denied",
                       {"config": config_id, "reasons": ["no base config to check against"]})
            return None
        reasons = self.check_config(base, cand).reasons + self.check_evidence(evidence).reasons
        if reasons:
            self.audit("guardian", "authorize_denied", {"config": config_id, "reasons": reasons})
            return None
        return self._issue(config_id, evidence)

    def authorize_bootstrap(self, config_id, cand, default):
        """Authorise the very first deployment only, and only of the default."""
        reasons = []
        if self.s.q("SELECT 1 FROM audit WHERE action='promote' LIMIT 1"):
            reasons.append("bootstrap refused: a config was already promoted")
        if cand != default:
            reasons.append("bootstrap config must equal the declared DEFAULT")
        reasons += self.check_config(default, cand).reasons
        if reasons:
            self.audit("guardian", "authorize_denied", {"config": config_id, "reasons": reasons})
            return None
        return self._issue(config_id, {"bootstrap": True})

    def _issue(self, config_id, evidence):
        token = sha(config_id + canon(evidence) + repr(time.time()) + os.urandom(16).hex())
        self.audit("guardian", "authorize_deploy", {"config": config_id, "token": token,
                                                    "evidence": evidence},
                   lambda: {"production_seq": self._production_seq(config_id)})
        return token

    def _production_seq(self, config_id):
        """Newest production entry for this config's agent. Moves on every change."""
        return self.s.q("SELECT MAX(seq) seq FROM production WHERE agent="
                        "(SELECT agent FROM configs WHERE id=?)", (config_id,))[0]["seq"]

    def why_expired(self, token, config_id):
        """Why an approval no longer applies, or None if it still does.

        The evidence compared a candidate with what was in production at the time,
        so it says nothing once either of them has changed.
        """
        status = self.s.q("SELECT status FROM configs WHERE id=?", (config_id,))[0]["status"]
        if status != "candidate":
            return f"config is no longer a candidate (status {status!r})"
        for r in self.s.q("SELECT payload FROM audit WHERE action='authorize_deploy'"):
            p = json.loads(r["payload"])
            if p["token"] == token and p["config"] == config_id:
                if "production_seq" not in p:
                    return "approval does not record what was in production"
                if p["production_seq"] != self._production_seq(config_id):
                    return "production has changed since the approval"
                return None
        return "no such approval"

    def consume_token(self, token, config_id):
        rows = self.s.q("SELECT payload FROM audit WHERE action='authorize_deploy'")
        valid = any(p["config"] == config_id and p["token"] == token
                    for p in (json.loads(r["payload"]) for r in rows))
        # Tokens used before the used_tokens table existed are only in the audit log.
        legacy_used = self.s.q("SELECT 1 FROM audit WHERE action='token_used' AND payload=?",
                               (canon({"token": token}),))
        if not valid or legacy_used:
            return False

        def spend():
            self.s.db.execute("INSERT INTO used_tokens(token, at) VALUES(?, ?)",
                              (token, time.time()))

        try:
            # PRIMARY KEY makes use-once atomic even under concurrent promotes.
            self.audit("guardian", "token_used", {"token": token}, spend)
        except sqlite3.IntegrityError:
            return False
        return True
