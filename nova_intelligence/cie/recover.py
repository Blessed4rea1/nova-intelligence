"""Explicit handling of audit writes that did not finish.

Separate from migration, which needs the anchor to be missing. Never called by
CIE() or by inspection.

Guardian.audit() stages the next anchor, commits the record, then publishes the
anchor. It can therefore stop in two ways, each with its own command:

recover_anchor: the record was committed, but its anchor was not published.

    INTERRUPTED  one record past the anchor, matching the staged file
       | copy the anchor and staged file, commit a recovery event
    RECORDED     recovery event is last, the old anchor is still in place
       | publish the anchor for the recovery event
    PUBLISHED    anchor matches, the staged file is still there
       | verify the copies, then remove the staged file
    DONE

resolve_staged_anchor: the record was not committed, but the staged file remains.

    ABANDONED    anchor matches, unexplained staged file
       | copy it, swap in the next anchor, commit a resolution event
    RECORDED     resolution event is last, its anchor is staged
       | publish the anchor
    DONE

Running the same command again continues from whichever state it finds, without
a second event. Anything else is refused. An anchor ahead of the database is
never treated as an interrupted write. See docs/CIE_ANCHOR_PROTOCOL.md.
"""
import glob
import os
import sqlite3

from .integrity import RECOVERY_ACTION as ACTION
from .integrity import (RESOLVE_ACTION, AnchorInvalid, AnchorMissing, AuditChainInvalid,
                        IntegrityError, StagedEvidence, anchor_path_for, append_event, assess,
                        discard_staged, file_sha256, last_event, pending_path, preserve_anchor,
                        preserve_staged, read_anchor, replace_anchor, require_acknowledgement,
                        sibling, stage_anchor, staged_path, supersede_staged, walk_chain)
from .store import ExistingStore, ReadOnlyStore

INTERRUPTED, RECORDED, PUBLISHED, DONE = "interrupted", "recorded", "published", "done"
ABANDONED = "abandoned"
DISCLOSURE = (
    "One audit record was saved without its external anchor being updated. Recovery accepts that "
    "record because it matches the anchor CIE had staged for it. This does not rule out tampering "
    "by someone able to write to both the database and the anchor's folder, and it does not finish "
    "or undo the CIE operation that was interrupted.")
RESOLVE_DISCLOSURE = (
    "A staged anchor exists although the audit chain and the published anchor agree. Usually an "
    "audit write stopped before its database commit, so the record it describes was never saved. "
    "Resolving keeps a copy of the staged file and records your decision. It does not establish "
    "why the file was left, and it does not restore the unsaved record.")


def _position(store, path, verb):
    """Return (anchor, hashes) if the anchor marks a real point in a valid chain."""
    valid, detail, hashes = walk_chain(store)
    if not valid:
        raise AuditChainInvalid(f"{verb} refused, audit chain is invalid: {detail}")
    state, anchor, why = read_anchor(path)
    if state == "missing":
        raise AnchorMissing(f"{verb} refused, {why}. It needs the existing anchor")
    if state != "present":
        raise AnchorInvalid(f"{verb} refused, audit anchor is malformed: {why}")
    n = anchor["count"]
    if n > len(hashes):
        raise AnchorInvalid(
            f"{verb} refused: the anchor is ahead of the database ({n} records anchored, "
            f"{len(hashes)} present). Records have been lost or removed. This is not an "
            "interrupted write; restore the database and anchor together from a backup")
    if n and hashes[n - 1] != anchor["hash"]:
        raise AnchorInvalid(f"{verb} refused: the anchor does not match any point in the audit "
                            "chain, so this is not an interrupted write")
    return anchor, hashes


def _sha256_or_none(path):
    return file_sha256(path) if os.path.lexists(path) else None


def _recovery_state(store, path):
    """Return (state, anchor, hashes, event), or refuse. Reads only."""
    anchor, hashes = _position(store, path, "recovery")
    action, event = last_event(store)
    n, extra = anchor["count"], len(hashes) - anchor["count"]
    staged, pending = staged_path(path), pending_path(path, "recovery")
    if extra == 0:
        if os.path.lexists(pending):
            raise AnchorInvalid(f"recovery refused: {pending} is not expected while the anchor "
                                "matches. Find out where it came from and move it aside")
        if action != ACTION:
            raise IntegrityError("the anchor already matches; nothing to recover")
        if not os.path.lexists(staged):
            return DONE, anchor, hashes, event
        if file_sha256(staged) != event.get("staged_sha256"):
            raise StagedEvidence("the last recovery is complete, but a different staged anchor is "
                                 "present; see 'resolve-staged-anchor'")
        copy = os.path.join(os.path.dirname(path), str(event.get("previous_anchor_copy")))
        if _sha256_or_none(copy) != event.get("previous_anchor_sha256"):
            raise AnchorInvalid(f"recovery refused: the preserved anchor {copy} is missing or "
                                "changed, so staged evidence will not be removed")
        return PUBLISHED, anchor, hashes, event
    if extra > 2 or read_anchor(staged)[1] != {"count": n + 1, "hash": hashes[n]}:
        raise AnchorInvalid(
            f"recovery refused: {extra} record(s) follow the anchored head and no staged anchor "
            "shows that they came from one interrupted CIE write")
    if extra == 1:
        if action == RESOLVE_ACTION:
            raise IntegrityError("an unfinished 'resolve-staged-anchor' left this state; run that "
                                 "command again")
        return INTERRUPTED, anchor, hashes, event
    if (action != ACTION or event.get("previous_anchor") != anchor
            or event.get("previous_anchor_sha256") != file_sha256(path)
            or event.get("staged_sha256") != file_sha256(staged)
            or read_anchor(pending)[1] != {"count": n + 2, "hash": hashes[-1]}):
        raise AnchorInvalid("recovery refused: the last record is not an unfinished recovery")
    return RECORDED, anchor, hashes, event


def _run(db_path, state_of, finished, verb, steps):
    """Check read-only first, then apply the remaining steps with a writable store."""
    path = anchor_path_for(db_path)
    if path is None:
        raise IntegrityError(f"an in-memory database has no anchor to {verb}")
    try:
        store = ReadOnlyStore(db_path)
        try:
            start, _, hashes, event = state_of(store, path)
        finally:
            store.close()
        if start != finished:
            store = ExistingStore(db_path)
            try:
                hashes, event = steps(store, path, start)
            finally:
                store.close()
    except sqlite3.DatabaseError as e:
        raise IntegrityError(f"cannot {verb} {db_path}: {e}") from e
    return path, start, hashes, event


def recover_anchor(db_path, *, acknowledged=False, operator="", reason=""):
    """Record the recovery, then advance the anchor past the interrupted write.

    Safe to run again. A retry finishes the event already recorded, so the audit
    log keeps the operator and reason given when that event was made.
    """
    operator, reason = require_acknowledgement(acknowledged, operator, reason, DISCLOSURE)

    def steps(store, path, start):
        if start == INTERRUPTED:
            _record(store, path, operator, reason)
        return _finalise(store, path)

    path, start, hashes, event = _run(db_path, _recovery_state, DONE, "recover", steps)
    folder = os.path.dirname(path)
    return {"recovered": True, "resumed": start != INTERRUPTED, "already_complete": start == DONE,
            "recovered_record": event["recovered_record"], "recovery_event": hashes[-1],
            "operator": event["operator"], "reason": event["reason"], "anchor": path,
            "previous_anchor_copy": os.path.join(folder, event["previous_anchor_copy"]),
            "staged_evidence_copy": os.path.join(folder, event["staged_evidence_copy"]),
            "disclosure": DISCLOSURE}


def _record(store, path, operator, reason):
    """INTERRUPTED -> RECORDED."""
    with store.transaction():
        state, anchor, hashes, _ = _recovery_state(store, path)
        if state != INTERRUPTED:
            raise IntegrityError("another recovery is in progress; nothing was changed")
        copy = preserve_anchor(path, anchor)
        evidence, digest = preserve_staged(path)
        # A recovery that stopped before its commit may have left its own staged file.
        pending, abandoned = pending_path(path, "recovery"), None
        if os.path.lexists(pending):
            abandoned = os.path.basename(preserve_staged(path, pending)[0])
            discard_staged(path, pending)
        head = append_event(store.db, hashes[-1], "human", ACTION, {
            "previous_anchor": anchor, "previous_anchor_copy": os.path.basename(copy),
            "previous_anchor_sha256": file_sha256(path), "recovered_record": hashes[-1],
            "staged_evidence_copy": os.path.basename(evidence), "staged_sha256": digest,
            "abandoned_recovery_copy": abandoned, "disclosure": DISCLOSURE, "acknowledged": True,
            "operator": operator, "reason": reason})
        # Staged separately, so the evidence of the interrupted write survives.
        stage_anchor(sibling(path, "recovery"), {"count": len(hashes) + 1, "hash": head})


def _finalise(store, path):
    """RECORDED -> PUBLISHED -> DONE.

    The event is already committed. This transaction changes nothing: it only
    holds the write lock. If it fails to end cleanly, neither the database nor
    the files are affected.
    """
    with store.transaction():
        state, anchor, hashes, event = _recovery_state(store, path)
        if state == INTERRUPTED:
            raise IntegrityError("the recovery event is missing; the anchor was not changed")
        if state == RECORDED:
            preserve_anchor(path, anchor)  # both copies verified before the original goes
            preserve_staged(path)
            replace_anchor(pending_path(path, "recovery"), path)
            state = _recovery_state(store, path)[0]
        if state == PUBLISHED:
            discard_staged(path)
        assess(store, path).require()
        return hashes, event


# ---- staged evidence without a committed record ---------------------------
def _resolve_state(store, path):
    """Return (state, anchor, hashes, event), or refuse. Reads only."""
    anchor, hashes = _position(store, path, "resolution")
    action, event = last_event(store)
    staged = staged_path(path)
    if (action == RESOLVE_ACTION and len(hashes) == anchor["count"] + 1
            and event.get("previous_anchor") == anchor
            and read_anchor(staged)[1] == {"count": len(hashes), "hash": hashes[-1]}):
        return RECORDED, anchor, hashes, event
    assess(store, path).require(allow_staged=True)  # any other mismatch belongs to recovery
    if os.path.lexists(staged):
        if action == ACTION and event.get("staged_sha256") == file_sha256(staged):
            raise IntegrityError("this staged anchor belongs to an unfinished recovery; run "
                                 "'recover-anchor' again")
        return ABANDONED, anchor, hashes, event
    if action != RESOLVE_ACTION:
        raise IntegrityError("there is no staged anchor to resolve")
    return DONE, anchor, hashes, event


def resolve_staged_anchor(db_path, *, acknowledged=False, operator="", reason=""):
    """Keep a copy of abandoned staged evidence, record the decision, and reopen CIE.

    A staged file is present at every step, so stopping part-way leaves CIE
    closed. Run it again to continue.
    """
    operator, reason = require_acknowledgement(acknowledged, operator, reason, RESOLVE_DISCLOSURE)

    def steps(store, path, start):
        if start == ABANDONED:
            _record_resolution(store, path, operator, reason)
        return _publish_resolution(store, path)

    path, start, hashes, event = _run(db_path, _resolve_state, DONE, "resolve", steps)
    return {"resolved": True, "resumed": start != ABANDONED, "already_complete": start == DONE,
            "resolution_event": hashes[-1], "staged_sha256": event["staged_sha256"],
            "operator": event["operator"], "reason": event["reason"],
            "staged_evidence_copy": os.path.join(os.path.dirname(path),
                                                 event["staged_evidence_copy"]),
            "disclosure": RESOLVE_DISCLOSURE}


def _record_resolution(store, path, operator, reason):
    """ABANDONED -> RECORDED."""
    with store.transaction():
        state, anchor, hashes, _ = _resolve_state(store, path)
        if state != ABANDONED:
            raise IntegrityError("another resolution is in progress; nothing was changed")
        copy, digest = preserve_staged(path)
        pattern = sibling(glob.escape(path), "staged-evidence-*")
        head = append_event(store.db, hashes[-1] if hashes else anchor["hash"], "human",
                            RESOLVE_ACTION, {
            "previous_anchor": anchor, "staged_sha256": digest,
            "staged_anchor": read_anchor(staged_path(path))[1],
            "staged_evidence_copy": os.path.basename(copy),
            "all_evidence_copies": sorted(map(os.path.basename, glob.glob(pattern))),
            "disclosure": RESOLVE_DISCLOSURE, "acknowledged": True, "operator": operator,
            "reason": reason})
        supersede_staged(path, {"count": len(hashes) + 1, "hash": head})


def _publish_resolution(store, path):
    """RECORDED -> DONE. As in _finalise, the transaction only holds the lock."""
    with store.transaction():
        state, _, hashes, event = _resolve_state(store, path)
        if state != RECORDED:
            raise IntegrityError("the resolution event is missing; the anchor was not changed")
        replace_anchor(staged_path(path), path)
        assess(store, path).require()
        return hashes, event
