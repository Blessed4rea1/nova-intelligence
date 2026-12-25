"""Versioned, immutable agent configurations with production pointer + rollback.

Every change goes through Guardian.audit(), which checks the anchor first and
saves the change and its audit record in one SQLite transaction. There is no
way through this class to change a config without both.

* register() can only add an inert candidate. Candidates need no authorisation
  because nothing serves one until promote() accepts a Guardian token for it.
* set_status() can only mark a candidate as not promoted. It refuses any config that has ever
  been in production.
* Production changes only through promote() (single-use Guardian token),
  rollback() (back to a config that was promoted before) and confirm_canary().

This protects against mistakes and untrusted agents, not against other Python
code in this process, which could write to the store directly.
"""
import json
import time

from .store import canon, sha

# Why a candidate was not promoted. "outranked" means it did improve on production,
# but another candidate in the same cycle did at least as well.
NOT_PROMOTED = frozenset({"rejected_guardian", "rejected_experiment", "rejected_gate",
                          "outranked"})


class ApprovalExpired(PermissionError):
    """The candidate or production changed after Guardian approved the promotion."""


class Registry:
    def __init__(self, store, guardian):
        self.s = store
        self.g = guardian

    def register(self, agent, body, parent=None, status="candidate", note=""):
        if status != "candidate":
            raise PermissionError("configs can only be registered as candidates")
        self.g.require_anchor()
        h = sha(canon(body))
        hit = self.s.q("SELECT id FROM configs WHERE agent=? AND hash=?", (agent, h))
        if hit:
            return hit[0]["id"]

        def insert():
            v = (self.s.q("SELECT MAX(version) m FROM configs WHERE agent=?",
                          (agent,))[0]["m"] or 0) + 1
            cid = f"{agent}@v{v}"
            self.s.db.execute("INSERT INTO configs VALUES(?,?,?,?,?,?,?,?,?)",
                              (cid, agent, v, parent, canon(body), h, status, time.time(), note))
            return {"config": cid}

        self.g.audit("registry", "config_registered", {"hash": h, "parent": parent}, insert)
        return self.s.q("SELECT id FROM configs WHERE agent=? AND hash=?", (agent, h))[0]["id"]

    def get(self, cid):
        return json.loads(self.s.q("SELECT body FROM configs WHERE id=?", (cid,))[0]["body"])

    def status(self, cid):
        return self.s.q("SELECT status FROM configs WHERE id=?", (cid,))[0]["status"]

    def _write_status(self, cid, status):
        """Only call from a function passed to Guardian.audit()."""
        self.s.db.execute("UPDATE configs SET status=? WHERE id=?", (status, cid))

    def _write_production(self, agent, cid, reason):
        """Only call from a function passed to Guardian.audit()."""
        self.s.db.execute("INSERT INTO production(agent,config_id,at,reason) VALUES(?,?,?,?)",
                          (agent, cid, time.time(), reason))

    def set_status(self, cid, status, actor="cie", action=None, detail=None):
        """Mark a candidate as not promoted. Repeating the same status without detail does nothing."""
        if status not in NOT_PROMOTED:
            raise PermissionError(f"status {status!r} can only be set by promote, rollback or "
                                  "canary confirmation")
        self.g.require_anchor()
        if self.status(cid) == status and not detail:
            return

        def update():
            current = self.status(cid)
            if current != "candidate" and current not in NOT_PROMOTED:
                raise PermissionError(f"{cid} has been in production (status {current!r})")
            self._write_status(cid, status)
            return {"from": current}

        self.g.audit(actor, action or status,
                     {"config": cid, "status": status, **(detail or {})}, update)

    def hashes(self, agent):
        return {r["hash"] for r in self.s.q("SELECT hash FROM configs WHERE agent=?", (agent,))}

    def unfinished(self, agent):
        """Candidates with no decision, left by a cycle that was interrupted."""
        return [(json.loads(r["body"]), r["note"]) for r in self.s.q(
            "SELECT body, note FROM configs WHERE agent=? AND status='candidate' ORDER BY version",
            (agent,))]

    def production(self, agent):
        r = self.s.q("SELECT config_id FROM production WHERE agent=? ORDER BY seq DESC LIMIT 1", (agent,))
        return r[0]["config_id"] if r else None

    def history(self, agent):
        return self.s.q("SELECT * FROM production WHERE agent=? ORDER BY seq", (agent,))

    def promote(self, agent, cid, token, reason, status="canary"):
        """Only succeeds with a single-use Guardian token for exactly this config.

        The token expires if the config stops being a candidate, or if production
        changes, after the approval.
        """
        self.g.require_anchor()
        # Spending the token is its own step. If promotion then fails, the token is
        # gone and production is unchanged: a new authorisation is needed.
        if not self.g.consume_token(token, cid):
            self.g.audit("registry", "promote_denied", {"config": cid})
            raise PermissionError(f"no valid Guardian authorisation for {cid}")

        def switch():
            # Checked in the same transaction as the change, so neither can move in between.
            expired = self.g.why_expired(token, cid)
            if expired:
                raise ApprovalExpired(f"approval for {cid} has expired: {expired}")
            prev = self.production(agent)
            if prev and self.status(prev) in ("production", "canary"):
                self._write_status(prev, "superseded")
            self._write_production(agent, cid, reason)
            self._write_status(cid, status)
            return {"from": prev}

        try:
            self.g.audit("registry", "promote", {"agent": agent, "config": cid, "reason": reason},
                         switch)
        except ApprovalExpired as e:
            self.g.audit("registry", "promote_denied", {"config": cid, "reason": str(e)})
            raise

    def confirm_canary(self, agent, evidence):
        """Mark the serving canary as stable. Does not change which config serves."""
        def confirm():
            cid = self.production(agent)
            if cid is None or self.status(cid) != "canary":
                raise PermissionError("there is no canary to confirm")
            self._write_status(cid, "production")
            return {"config": cid}

        self.g.audit("gate", "canary_pass", dict(evidence), confirm)

    def previous(self, agent):
        """Most recent earlier production config that was not rolled back."""
        cur = self.production(agent)
        for r in reversed(self.history(agent)):
            cid = r["config_id"]
            if cid != cur and self.status(cid) != "rolled_back":
                return cid
        return None

    def rollback(self, agent, reason):
        self.g.require_anchor()

        def switch():
            cur, target = self.production(agent), self.previous(agent)
            if target is None:
                raise RuntimeError("nothing to roll back to")
            self._write_status(cur, "rolled_back")
            self._write_production(agent, target, "rollback: " + reason)
            self._write_status(target, "production")
            return {"from": cur, "to": target}

        self.g.audit("registry", "rollback", {"agent": agent, "reason": reason}, switch)
        return self.production(agent)
