"""Audit integrity checks and the external anchor file.

Two different questions are answered here:

* Internal chain: does every audit record hash onto the one before it? Anyone
  who can write to the database can rewrite the whole chain consistently, so a
  valid chain does NOT show that history is original.
* External anchor: does the chain head match the one recorded outside SQLite?
  This detects a full rewrite, but only of records made since the anchor began.

Nothing here writes to the database except append_event(), and the anchor file
helpers only write files. See docs/CIE_ANCHOR_PROTOCOL.md for the full protocol.
"""
import hashlib
import json
import os
import re
import sqlite3
import time
from dataclasses import asdict, dataclass

from . import durable
from .store import TABLES, ReadOnlyStore, canon, sha

GENESIS = "genesis"
MIGRATION_ACTION = "anchor_baseline"
RECOVERY_ACTION = "anchor_recovery"
RESOLVE_ACTION = "staged_anchor_resolved"


class IntegrityError(RuntimeError):
    """CIE refuses to operate because audit integrity cannot be confirmed."""


class AuditChainInvalid(IntegrityError):
    pass


class AnchorMissing(IntegrityError):
    """Established database without an anchor: explicit migration required."""


class AnchorInvalid(IntegrityError):
    """The anchor is malformed or does not match the audit chain."""


class StagedEvidence(IntegrityError):
    """A staged anchor was left behind and an operator has not resolved it."""


class AcknowledgementRequired(RuntimeError):
    """An operator must explicitly accept what an operation does not prove."""


def require_acknowledgement(acknowledged, operator, reason, disclosure):
    """Return the cleaned (operator, reason), or refuse."""
    if acknowledged is not True:
        raise AcknowledgementRequired(disclosure)
    operator, reason = operator.strip(), reason.strip()
    if not operator or not reason:
        raise AcknowledgementRequired("a named operator and a reason are required")
    return operator, reason


@dataclass
class Assessment:
    chain_valid: bool
    chain_detail: str
    records: int
    head: str
    anchor: str  # valid | missing | malformed | mismatched | not_used
    anchor_detail: str
    staged_evidence: bool = False  # an unexplained .audit-head.tmp exists
    unfinished: str = ""  # command to run again, if a migration or recovery left its file

    @property
    def ok(self):
        return (self.chain_valid and self.anchor in ("valid", "not_used")
                and not self.staged_evidence and not self.unfinished)

    def as_dict(self):
        return {"ok": self.ok, **asdict(self)}

    def require(self, allow_staged=False):
        if not self.chain_valid:
            raise AuditChainInvalid(f"audit chain is invalid: {self.chain_detail}")
        if self.anchor == "missing":
            raise AnchorMissing(
                f"{self.anchor_detail}. This database already has history, so CIE will not create "
                "a replacement automatically. Investigate first; if the loss is explained, run the "
                "explicit 'migrate-anchor' command")
        if self.anchor not in ("valid", "not_used"):
            raise AnchorInvalid(f"audit anchor is {self.anchor}: {self.anchor_detail}. "
                                "CIE will not repair or overwrite it")
        if self.staged_evidence and not allow_staged:
            raise StagedEvidence(
                "a staged anchor (.audit-head.tmp) was left by an audit write that did not finish. "
                "CIE will not overwrite or delete it. Investigate, then use "
                "'resolve-staged-anchor'")
        if self.unfinished:
            raise StagedEvidence(f"an anchor operation did not finish; run '{self.unfinished}' "
                                 "again to complete it")


def anchor_path_for(db_path):
    return None if str(db_path) == ":memory:" else str(db_path) + ".audit-head"


# ---- anchor file ----------------------------------------------------------
# <db>.audit-head               the anchor
# <db>.audit-head.tmp           next anchor staged by Guardian.audit(). If a write is
#                               interrupted this is the evidence recovery relies on,
#                               so it is created exclusively and never overwritten.
#                               Only an operator command may supersede it, after
#                               keeping a verified copy.
# <db>.migration.audit-head.tmp anchor that migrate-anchor is about to publish
# <db>.recovery.audit-head.tmp  anchor that recover-anchor is about to publish
# <db>.before-recovery-*, <db>.staged-evidence-*   preserved copies
# <db>.new-*.audit-head.tmp     scratch for creating a file in one step; never evidence
def staged_path(path):
    return path + ".tmp"


def sibling(path, label):
    return f"{path.removesuffix('.audit-head')}.{label}.audit-head"


def read_anchor(path):
    """Return (state, anchor, detail); state is 'present', 'missing' or 'malformed'."""
    if not os.path.lexists(path):
        return "missing", None, f"external audit anchor not found: {path}"
    try:
        with open(path, encoding="utf-8") as fh:
            a = json.loads(fh.read())
    except (OSError, ValueError, RecursionError) as e:
        return "malformed", None, f"cannot read anchor as JSON ({type(e).__name__})"
    if (not isinstance(a, dict) or set(a) != {"count", "hash"} or type(a["count"]) is not int
            or a["count"] < 0 or not isinstance(a["hash"], str)
            or not re.fullmatch(r"[0-9a-f]{64}|genesis", a["hash"])
            or (a["count"] == 0) != (a["hash"] == GENESIS)):
        return "malformed", None, "anchor does not have the expected {count, hash} form"
    return "present", a, ""


def pending_path(path, operation):
    return staged_path(sibling(path, operation))


def stage_anchor(path, head):
    """Durably write the next anchor to path's .tmp file, without publishing it.

    Raises FileExistsError if a staged file is already there.
    """
    tmp = staged_path(path)
    durable.write_new(tmp, canon(head).encode())
    return tmp


def replace_anchor(tmp, path):
    """Advance an anchor that the caller has already verified."""
    durable.replace(tmp, path)


def create_anchor(path, head):
    """Publish a first anchor atomically. Never overwrites: raises FileExistsError."""
    _create_file(path, canon(head).encode())


def preserve_anchor(path, anchor):
    """Keep a byte-for-byte copy of an anchor before it is superseded. Repeatable."""
    return _preserve(path, sibling(
        path, f"before-recovery-{anchor['count']}-{anchor['hash'][:12]}"))


def file_sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def preserve_staged(path, tmp=None):
    """Keep a byte-for-byte copy of a staged file, named by its content. Repeatable.

    Returns (copy, sha256). The staged file itself is not touched.
    """
    tmp = tmp or staged_path(path)
    digest = file_sha256(tmp)
    return _preserve(tmp, sibling(path, f"staged-evidence-{digest[:12]}")), digest


def supersede_staged(path, head):
    """Atomically swap preserved staged evidence for the next anchor to publish."""
    preserve_staged(path)
    new = _scratch(path)
    durable.write_new(new, canon(head).encode())
    durable.replace(new, staged_path(path))


def discard_staged(path, tmp=None):
    """Remove a staged file, but only once an identical copy is confirmed."""
    preserve_staged(path, tmp)
    durable.remove(tmp or staged_path(path))


def _preserve(source, copy):
    with open(source, "rb") as fh:
        data = fh.read()
    if os.path.lexists(copy):
        with open(copy, "rb") as fh:
            if fh.read() != data:
                raise AnchorInvalid(f"{copy} already exists with different content")
        durable.flush_existing(copy)  # an earlier attempt may have stopped before flushing
    else:
        _create_file(copy, data)
    return copy


def _scratch(path):
    # A unique name, so a file left by an earlier crash is never reused or removed.
    return staged_path(sibling(path, "new-" + os.urandom(8).hex()))


def _create_file(path, data):
    """Create a complete file in one step. Raises FileExistsError if it exists."""
    tmp = _scratch(path)
    try:
        durable.write_new(tmp, data)
        durable.move_new(tmp, path)
    finally:
        if os.path.exists(tmp):
            durable.remove(tmp)


# ---- database checks ------------------------------------------------------
def _tables(store):
    return {r["name"] for r in store.q("SELECT name FROM sqlite_master WHERE type='table'")}


def is_new(store):
    """True if the database shows no sign of ever having held data.

    This is a heuristic, not proof of provenance. Row counts alone are not
    enough, as rows can be deleted, so sqlite_sequence is also checked: it
    remembers that an AUTOINCREMENT table once had rows. But it is an ordinary
    writable table. Someone who deletes the rows AND clears sqlite_sequence, or
    replaces the file with an empty one, leaves nothing here to detect.
    Only evidence outside the database helps then: an anchor that is still
    present makes CIE refuse, and an independent backup shows what was lost.

    Any remaining sign of use, including unknown tables, counts as established,
    so uncertainty fails closed.
    """
    tables = _tables(store)
    if "sqlite_sequence" in tables:
        if store.q("SELECT 1 FROM sqlite_sequence WHERE seq > 0 LIMIT 1"):
            return False
        tables.discard("sqlite_sequence")
    return tables <= TABLES and not any(
        store.q(f"SELECT 1 FROM {t} LIMIT 1") for t in tables)


def walk_chain(store):
    """Return (valid, detail, hashes) for the internal chain."""
    tables = _tables(store)
    if "audit" not in tables:
        return is_new(store), "audit table is missing", []
    hashes, prev, last_id = [], GENESIS, 0
    for r in store.q("SELECT * FROM audit ORDER BY id"):
        try:
            good = (r["prev_hash"] == prev and
                    sha(prev + r["actor"] + r["action"] + r["payload"] + repr(r["at"])) == r["hash"])
        except (KeyError, TypeError, AttributeError):
            good = False
        if not good:
            return False, f"hash chain breaks at audit id {r['id']}", hashes
        prev, last_id = r["hash"], r["id"]
        hashes.append(prev)
    seq = ("sqlite_sequence" in tables and
           store.q("SELECT seq FROM sqlite_sequence WHERE name='audit'"))
    if seq and seq[0]["seq"] > last_id:
        return False, f"records after audit id {last_id} have been deleted", hashes
    if not hashes and not is_new(store):
        return False, "database has data but no audit records", hashes
    return True, "every record links to the one before it", hashes


def last_event(store):
    """Return (action, payload) of the newest audit record."""
    rows = store.q("SELECT action, payload FROM audit ORDER BY id DESC LIMIT 1")
    if not rows:
        return None, {}
    try:
        payload = json.loads(rows[0]["payload"])
    except (TypeError, ValueError):
        payload = {}
    return rows[0]["action"], payload if isinstance(payload, dict) else {}


def append_event(db, prev, actor, action, payload):
    """Insert the next audit record in the caller's transaction and return its hash."""
    at, body = time.time(), canon(payload)
    h = sha(prev + actor + action + body + repr(at))
    db.execute("INSERT INTO audit(actor,action,payload,prev_hash,hash,at) VALUES(?,?,?,?,?,?)",
               (actor, action, body, prev, h, at))
    return h


def _hint(store, path, current):
    """Name the command that continues from a head whose next anchor is staged."""
    if read_anchor(pending_path(path, "recovery"))[1] == current:
        command = "recover-anchor"
    elif read_anchor(staged_path(path))[1] != current:
        return ""
    elif last_event(store)[0] == RESOLVE_ACTION:
        command = "resolve-staged-anchor"
    else:
        command = "recover-anchor"
    return f". A staged anchor matches the current head; see '{command}'"


def assess(store, anchor_path):
    """Check the chain and the anchor. Reads only."""
    valid, detail, hashes = walk_chain(store)
    count, head = len(hashes), hashes[-1] if hashes else GENESIS
    if anchor_path is None:
        return Assessment(valid, detail, count, head, "not_used", "in-memory or unanchored store")
    state, a, why = read_anchor(anchor_path)
    if state == "present":
        if a == {"count": count, "hash": head}:
            state, why = "valid", "anchor matches the audit chain head"
        else:
            state = "mismatched"
            if a["count"] > count:
                why = (f"anchor covers {a['count']} records but only {count} could be read: the "
                       "anchor is ahead of the database, so records have been lost or removed")
            elif a["count"] == 0 or hashes[a["count"] - 1] == a["hash"]:
                why = (f"{count - a['count']} record(s) follow the anchored head: an interrupted "
                       "write, or records added without CIE")
                why += _hint(store, anchor_path, {"count": count, "hash": head})
            else:
                why = "anchored record has a different hash: history was rewritten"
    return Assessment(valid, detail, count, head, state, why,
                      os.path.lexists(staged_path(anchor_path)), _unfinished(anchor_path))


def _unfinished(path):
    for operation, command in (("recovery", "recover-anchor"), ("migration", "migrate-anchor")):
        if os.path.lexists(pending_path(path, operation)):
            return command
    return ""


def preflight(db_path):
    """Read-only check before a database is opened for writing.

    Returns True if it is new and still needs its first anchor. Raises
    IntegrityError unless it is new or fully verified.
    """
    path = anchor_path_for(db_path)
    leftover = os.path.lexists(staged_path(path)) or _unfinished(path)
    orphaned = StagedEvidence(
        f"a staged anchor exists for {path} without the history or anchor it belongs to. CIE will not "
        "initialise over it. Find out where it came from, then move it and its database aside")
    if not os.path.exists(db_path):
        if leftover:
            raise orphaned
        state, a, why = read_anchor(path)
        if state == "missing":
            return True
        if state == "present" and a["count"] == 0:
            return False  # first initialisation stopped before the database was written
        raise AnchorInvalid(f"an audit anchor exists at {path} but its database does not "
                            f"({why or str(a['count']) + ' records anchored'})")
    try:
        store = ReadOnlyStore(db_path)
        try:
            result = assess(store, path)
            if result.anchor == "missing" and is_new(store):
                if leftover:
                    raise orphaned
                return True
        finally:
            store.close()
    except sqlite3.DatabaseError as e:
        raise IntegrityError(f"cannot read {db_path} as a CIE database: {e}") from e
    result.require()
    return False
