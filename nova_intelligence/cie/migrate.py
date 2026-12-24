"""Explicit legacy-anchor migration. Never called by CIE() or by inspection.

SQLite and the anchor file can't be changed together, so the committed baseline
event is the record of intent and fully determines the anchor to publish:

    LEGACY     no anchor, no baseline event at the end of the chain
       | stage the target anchor, commit the baseline event
    INTENT     baseline event is last, still no anchor
       | publish exactly that event's anchor, never overwriting
    PUBLISHED  the anchor matches the baseline event

Running migrate_anchor() again continues from whichever state it finds. Anything
else is refused. See docs/CIE_ANCHOR_PROTOCOL.md.
"""
import os
import sqlite3

from .integrity import MIGRATION_ACTION as ACTION
from .integrity import (AcknowledgementRequired, AnchorInvalid, AuditChainInvalid,  # noqa: F401
                        IntegrityError, StagedEvidence, anchor_path_for, append_event, assess,
                        discard_staged, file_sha256, is_new, last_event, pending_path,
                        preserve_staged, read_anchor, require_acknowledgement, sibling,
                        stage_anchor, staged_path, walk_chain)
from . import durable
from .store import ExistingStore, ReadOnlyStore

LEGACY, INTENT, PUBLISHED = "legacy", "intent", "published"
DISCLOSURE = (
    "The existing audit history cannot be independently authenticated. Its internal hash chain "
    "can be checked, but anyone able to write to the database could have rewritten the whole "
    "chain consistently. A new anchor protects the state from this baseline onward. It does not "
    "prove that earlier records were never modified.")


def _state(store, path):
    """Return (state, hashes, event), or refuse. Reads only."""
    if is_new(store):
        raise IntegrityError("database has no history; nothing to migrate")
    valid, detail, hashes = walk_chain(store)
    if not valid:
        raise AuditChainInvalid(f"migration refused, audit chain is invalid: {detail}")
    if os.path.lexists(pending_path(path, "recovery")):
        raise StagedEvidence("migration refused: a recovery was in progress when the anchor was "
                             "lost. Restore the anchor from its before-recovery copy, then run "
                             "'recover-anchor'")
    action, event = last_event(store)
    ours = (action == ACTION and event.get("baseline_records") == len(hashes) - 1
            and hashes[-2:-1] == [event.get("baseline_head")])
    head = {"count": len(hashes), "hash": hashes[-1]}
    target_state, target, _ = read_anchor(pending_path(path, "migration"))
    anchor_state, anchor, _ = read_anchor(path)
    if anchor_state != "missing":
        if ours and anchor == head and (target_state == "missing" or target == head):
            return PUBLISHED, hashes, event
        raise AnchorInvalid(f"an audit anchor already exists at {path}; migration never "
                            "overwrites an anchor, valid or not")
    if target_state == "present":
        if ours and target == head:
            return INTENT, hashes, event
        if not ours and target["count"] == len(hashes) + 1:
            return LEGACY, hashes, event  # stopped before the baseline event was committed
        raise AnchorInvalid("migration refused: the audit chain changed after an earlier "
                            f"migration attempt staged {pending_path(path, 'migration')}")
    return (INTENT if ours else LEGACY), hashes, event


def migrate_anchor(db_path, *, acknowledged=False, operator="", reason=""):
    """Record a baseline event, then create the missing anchor. Safe to run again.

    A retry finishes the event already recorded and does not add another, so the
    audit log keeps the operator and reason given when that event was made.
    """
    operator, reason = require_acknowledgement(acknowledged, operator, reason, DISCLOSURE)
    path = anchor_path_for(db_path)
    if path is None:
        raise IntegrityError("an in-memory database has no anchor to migrate")
    try:
        # Refuse before any writable connection exists.
        store = ReadOnlyStore(db_path)
        try:
            start, hashes, event = _state(store, path)
        finally:
            store.close()
        if start != PUBLISHED or os.path.lexists(pending_path(path, "migration")):
            store = ExistingStore(db_path)
            try:
                if start == LEGACY:
                    _record(store, path, operator, reason)
                hashes, event = _finalise(store, path)
            finally:
                store.close()
    except sqlite3.DatabaseError as e:
        raise IntegrityError(f"cannot migrate {db_path}: {e}") from e
    return {"migrated": True, "resumed": start != LEGACY, "already_complete": start == PUBLISHED,
            "baseline_records": event["baseline_records"], "baseline_head": event["baseline_head"],
            "baseline_event": hashes[-1], "operator": event["operator"],
            "reason": event["reason"], "anchor": path,
            "unresolved_staged_evidence": os.path.lexists(staged_path(path)),
            "history_authenticated": False, "disclosure": DISCLOSURE}


def _describe_staged(path, hashes):
    """Preserve and classify a staged anchor left by an unfinished audit write."""
    tmp = staged_path(path)
    if not os.path.lexists(tmp):
        return None
    copy, digest = preserve_staged(path)
    state, anchor, _ = read_anchor(tmp)
    if state != "present":
        kind = "malformed"
    elif anchor["count"] == len(hashes) + 1:
        kind = "possible_uncommitted_write"
    elif 0 < anchor["count"] <= len(hashes) and hashes[anchor["count"] - 1] == anchor["hash"]:
        kind = "matches_existing_record"
    else:
        kind = "not_in_this_chain"
    return {"classification": kind, "anchor": anchor, "sha256": digest,
            "copy": os.path.basename(copy)}


def _record(store, path, operator, reason):
    """LEGACY -> INTENT."""
    with store.transaction():
        state, hashes, _ = _state(store, path)  # again, now that writers are locked out
        if state != LEGACY:
            raise IntegrityError("another migration is in progress; nothing was changed")
        pending = pending_path(path, "migration")
        if os.path.lexists(pending):  # from an attempt that never committed
            discard_staged(path, pending)
        earlier = [r["hash"] for r in
                   store.q("SELECT hash FROM audit WHERE action=? ORDER BY id", (ACTION,))]
        head = append_event(store.db, hashes[-1], "human", ACTION, {
            "baseline_records": len(hashes), "baseline_head": hashes[-1],
            "history_authenticated": False, "disclosure": DISCLOSURE, "acknowledged": True,
            "operator": operator, "reason": reason, "earlier_baseline_events": earlier,
            "staged_evidence": _describe_staged(path, hashes)})
        # Staged before the commit, so records added after the intent can be detected.
        stage_anchor(sibling(path, "migration"), {"count": len(hashes) + 1, "hash": head})


def _finalise(store, path):
    """INTENT -> PUBLISHED.

    The event is already committed. This transaction changes nothing: it only
    holds the write lock, so the chain can't move while its anchor is published.
    If it fails to end cleanly, neither the database nor the anchor is affected.
    """
    pending = pending_path(path, "migration")
    with store.transaction():
        state, hashes, event = _state(store, path)
        if state == LEGACY:
            raise IntegrityError("the baseline event is missing; no anchor was created")
        head = {"count": len(hashes), "hash": hashes[-1]}
        if state == INTENT:
            if read_anchor(pending)[1] != head:  # lost or damaged; the event defines it
                if os.path.lexists(pending):
                    discard_staged(path, pending)
                stage_anchor(sibling(path, "migration"), head)
            try:
                durable.move_new(pending, path)
            except FileExistsError as e:
                raise AnchorInvalid(f"an audit anchor appeared at {path} during migration; "
                                    "it was not overwritten") from e
        elif os.path.lexists(pending):  # POSIX: stopped between the two halves of the move
            if file_sha256(pending) != file_sha256(path):
                raise AnchorInvalid("the published anchor and its staged copy differ")
            durable.remove(pending)
        # Staged evidence from before the migration is kept, and still blocks CIE
        # until an operator resolves it separately.
        assess(store, path).require(allow_staged=True)
        return hashes, event
