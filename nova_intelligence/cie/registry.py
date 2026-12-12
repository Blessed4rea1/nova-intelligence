"""Versioned, immutable agent configurations with production pointer + rollback."""
import json
import time

from .store import canon, sha


class Registry:
    def __init__(self, store, guardian):
        self.s = store
        self.g = guardian

    def register(self, agent, body, parent=None, status="candidate", note=""):
        h = sha(canon(body))
        hit = self.s.q("SELECT id FROM configs WHERE agent=? AND hash=?", (agent, h))
        if hit:
            return hit[0]["id"]
        v = (self.s.q("SELECT MAX(version) m FROM configs WHERE agent=?", (agent,))[0]["m"] or 0) + 1
        cid = f"{agent}@v{v}"
        self.s.x("INSERT INTO configs VALUES(?,?,?,?,?,?,?,?,?)",
                 (cid, agent, v, parent, canon(body), h, status, time.time(), note))
        return cid

    def get(self, cid):
        return json.loads(self.s.q("SELECT body FROM configs WHERE id=?", (cid,))[0]["body"])

    def status(self, cid):
        return self.s.q("SELECT status FROM configs WHERE id=?", (cid,))[0]["status"]

    def set_status(self, cid, status):
        self.s.x("UPDATE configs SET status=? WHERE id=?", (status, cid))

    def hashes(self, agent):
        return {r["hash"] for r in self.s.q("SELECT hash FROM configs WHERE agent=?", (agent,))}

    def production(self, agent):
        r = self.s.q("SELECT config_id FROM production WHERE agent=? ORDER BY seq DESC LIMIT 1", (agent,))
        return r[0]["config_id"] if r else None

    def history(self, agent):
        return self.s.q("SELECT * FROM production WHERE agent=? ORDER BY seq", (agent,))

    def promote(self, agent, cid, token, reason, status="canary"):
        """Only succeeds with a single-use Guardian token for exactly this config."""
        if not self.g.consume_token(token, cid):
            self.g.audit("registry", "promote_denied", {"config": cid})
            raise PermissionError(f"no valid Guardian authorisation for {cid}")
        prev = self.production(agent)
        if prev and self.status(prev) in ("production", "canary"):
            self.set_status(prev, "superseded")
        self.s.x("INSERT INTO production(agent,config_id,at,reason) VALUES(?,?,?,?)",
                 (agent, cid, time.time(), reason))
        self.set_status(cid, status)
        self.g.audit("registry", "promote", {"agent": agent, "config": cid, "from": prev,
                                             "reason": reason})

    def previous(self, agent):
        """Most recent earlier production config that was not rolled back."""
        cur = self.production(agent)
        for r in reversed(self.history(agent)):
            cid = r["config_id"]
            if cid != cur and self.status(cid) != "rolled_back":
                return cid
        return None

    def rollback(self, agent, reason):
        cur, target = self.production(agent), self.previous(agent)
        if target is None:
            raise RuntimeError("nothing to roll back to")
        self.set_status(cur, "rolled_back")
        self.s.x("INSERT INTO production(agent,config_id,at,reason) VALUES(?,?,?,?)",
                 (agent, target, time.time(), "rollback: " + reason))
        self.set_status(target, "production")
        self.g.audit("registry", "rollback", {"agent": agent, "from": cur, "to": target,
                                              "reason": reason})
        return target
