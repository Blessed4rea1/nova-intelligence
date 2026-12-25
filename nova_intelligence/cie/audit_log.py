"""Tamper-evident audit log: a hash chain in SQLite with an anchor file outside it.

Knows nothing about CIE's policy or configs, so other parts of NOVA can keep a
log of their own. Each log needs its own database and anchor. See integrity.py
for the checks and docs/CIE_ANCHOR_PROTOCOL.md for the full protocol.
"""
import os

from .integrity import (GENESIS, AnchorInvalid, AnchorMissing, append_event, assess, create_anchor,
                        is_new, read_anchor, replace_anchor, stage_anchor, staged_path)


class AuditLog:
    def __init__(self, store, anchor_path=None):
        self.s = store
        # The anchor file records the audit chain head outside SQLite, so
        # rewriting the whole chain inside the database is detected. It is only
        # ever created by create_initial_anchor() or an explicit migration.
        self.anchor_path = anchor_path

    # ---- audit anchor -----------------------------------------------------
    def _head(self):
        rows = self.s.q("SELECT COUNT(*) n FROM audit")
        last = self.s.q("SELECT hash FROM audit ORDER BY id DESC LIMIT 1")
        return {"count": rows[0]["n"], "hash": last[0]["hash"] if last else GENESIS}

    def create_initial_anchor(self):
        """First anchor for a database that has never held data."""
        with self.s.transaction():  # no writer can slip in before the anchor exists
            if not is_new(self.s):
                raise AnchorMissing("refusing to create an initial anchor for a database "
                                    "with history")
            create_anchor(self.anchor_path, self._head())

    def anchor_matches(self):
        return self.anchor_path is None or read_anchor(self.anchor_path)[1] == self._head()

    def require_anchor(self):
        """Stop before any state change if the anchor no longer matches, or if an
        earlier write left staged evidence that nobody has resolved."""
        if not self.anchor_matches() or (
                self.anchor_path and os.path.lexists(staged_path(self.anchor_path))):
            self.assess().require()
            raise AnchorInvalid("audit anchor did not match; another process may be writing")

    def assess(self):
        return assess(self.s, self.anchor_path)

    # ---- audit log (hash chain) -------------------------------------------
    def audit(self, actor, action, payload, mutate=None):
        """Append one audit record and advance the anchor.

        mutate, if given, makes the change being audited. It runs after the
        integrity checks and in the same SQLite transaction, so the change and
        its record are saved together or not at all. It must use the store's db
        directly, must not commit, and may return extra payload fields.

        The anchor is a separate file and is not part of that transaction. Order:
        stage the next anchor, commit, then publish. A stop before the commit
        leaves only a staged file; a stop after it leaves the anchor one record
        behind. The anchor is never ahead.
        """
        tmp = None
        with self.s.transaction():
            self.require_anchor()  # never extend, and so re-anchor, an unverified chain
            if mutate:
                payload = {**payload, **(mutate() or {})}
            h = append_event(self.s.db, self._head()["hash"], actor, action, payload)
            if self.anchor_path:
                # Exclusive: fails, and rolls back, rather than overwrite a staged file.
                tmp = stage_anchor(self.anchor_path, self._head())
        if tmp:
            try:
                replace_anchor(tmp, self.anchor_path)
            except OSError as e:
                # The staged file is left in place: explicit recovery depends on it.
                raise AnchorInvalid(
                    f"audit record {h} was saved but the external anchor could not be advanced "
                    f"({e}). CIE will refuse to run until an operator uses 'recover-anchor'") from e
        return h

    def verify_audit(self):
        return self.assess().ok
