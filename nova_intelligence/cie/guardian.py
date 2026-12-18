"""Guardian: security enforcement, tamper-evident audit log, deploy tokens.

The Guardian is the only component that can authorise a promotion. Its
policy is derived from the agent's declared SCHEMA/IMMUTABLE and pinned by
hash: if the policy changes, CIE refuses to run until a human accepts it.
"""
import json
import os
import sqlite3
import time
from dataclasses import dataclass, field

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


class Guardian:
    def __init__(self, store, policy, anchor_path=None):
        self.s = store
        self.policy = policy
        self.policy_hash = sha(canon(policy))
        # The anchor file records the audit chain head outside SQLite, so
        # rewriting the whole chain inside the database is detected.
        self.anchor_path = anchor_path
        if anchor_path and not os.path.exists(anchor_path):
            self._write_anchor()

    # ---- audit anchor -----------------------------------------------------
    def _head(self):
        rows = self.s.q("SELECT COUNT(*) n FROM audit")
        last = self.s.q("SELECT hash FROM audit ORDER BY id DESC LIMIT 1")
        return {"count": rows[0]["n"], "hash": last[0]["hash"] if last else "genesis"}

    def _write_anchor(self):
        if not self.anchor_path:
            return
        tmp = self.anchor_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(canon(self._head()))
        os.replace(tmp, self.anchor_path)

    def anchor_matches(self):
        if not self.anchor_path:
            return True
        try:
            with open(self.anchor_path, encoding="utf-8") as fh:
                anchored = json.loads(fh.read())
        except (OSError, ValueError):
            return False
        return anchored == self._head()

    # ---- audit log (hash chain) -------------------------------------------
    def audit(self, actor, action, payload):
        last = self.s.q("SELECT hash FROM audit ORDER BY id DESC LIMIT 1")
        prev = last[0]["hash"] if last else "genesis"
        at = time.time()
        body = canon(payload)
        h = sha(prev + actor + action + body + repr(at))
        self.s.x("INSERT INTO audit(actor,action,payload,prev_hash,hash,at) VALUES(?,?,?,?,?,?)",
                 (actor, action, body, prev, h, at))
        self._write_anchor()
        return h

    def verify_audit(self):
        prev = "genesis"
        for r in self.s.q("SELECT * FROM audit ORDER BY id"):
            if r["prev_hash"] != prev:
                return False
            if sha(prev + r["actor"] + r["action"] + r["payload"] + repr(r["at"])) != r["hash"]:
                return False
            prev = r["hash"]
        return self.anchor_matches()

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
    def authorize(self, config_id, base, cand, evidence):
        if base is None or cand is None:
            self.audit("guardian", "authorize_denied",
                       {"config": config_id, "reasons": ["no base config to check against"]})
            return None
        g = self.check_config(base, cand)
        if not g.ok:
            self.audit("guardian", "authorize_denied", {"config": config_id, "reasons": g.reasons})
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
                                                    "evidence": evidence})
        return token

    def consume_token(self, token, config_id):
        rows = self.s.q("SELECT payload FROM audit WHERE action='authorize_deploy'")
        valid = any(p["config"] == config_id and p["token"] == token
                    for p in (json.loads(r["payload"]) for r in rows))
        # Tokens used before the used_tokens table existed are only in the audit log.
        legacy_used = self.s.q("SELECT 1 FROM audit WHERE action='token_used' AND payload=?",
                               (canon({"token": token}),))
        if not valid or legacy_used:
            return False
        try:
            # PRIMARY KEY makes use-once atomic even under concurrent promotes.
            self.s.x("INSERT INTO used_tokens(token, at) VALUES(?, ?)", (token, time.time()))
        except sqlite3.IntegrityError:
            return False
        self.audit("guardian", "token_used", {"token": token})
        return True
