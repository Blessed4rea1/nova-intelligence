"""Checks everything NOVA has recorded in one folder, and sums up what it did.

Only reads. A log that fails its check stays exactly as it was found, as evidence, and what
it says is not shown. The hash chain and its anchor file show that a log was changed by
something other than NOVA. Someone who can change both of them, or who deletes them together,
can hide that, so keep a copy off this computer.
"""
import json
import os
import sqlite3
import time
from collections import Counter

from .cie.integrity import (MIGRATION_ACTION, IntegrityError, anchor_path_for, preflight,
                            staged_path)
from .cie.store import ReadOnlyStore, sha
from .orchestration.changes import CHANGE_ID, Backups
from .orchestration.programs import _load
from .orchestration.task_log import FINISHED, INTERRUPTED, LATE, REFUSED, STARTED
from .orchestration.tools import ToolRefused

TASKS, MEMORY, REVIEWED = "nova_tasks.db", "nova_memory.db", "nova_programs_reviewed.json"
CIE_LOGS = (("CIE's records", "nova_cie.db"), ("The router's records", "nova_router.db"))
BACKUPS = ".nova-backups"
# A problem is believed only once the files have been still for STILL looks in a row.
TRIES, STILL, PAUSE = 120, 12, 0.25
SHOWN = 10


class Wrong(RuntimeError):
    """A record that does not pass its check."""


def _query(path, *queries):
    store = ReadOnlyStore(path)
    try:
        return [store.q(query) for query in queries]
    finally:
        store.close()


def changed(path):
    """When the log's files last changed."""
    found = []
    for name in (path, anchor_path_for(path), staged_path(anchor_path_for(path))):
        try:
            found.append(os.stat(name).st_mtime_ns)
        except OSError:
            found.append(None)
    return found


def _logged(path):
    """Check a hash chain and its anchor. Return its records, or None if nothing is there."""
    before, still = None, 0
    for left in reversed(range(TRIES)):
        now = changed(path)
        before, still = now, still + 1 if now == before else 0
        try:
            new = preflight(path)
            break
        except IntegrityError as exc:
            # A NOVA that is writing has the two apart for a moment. Damage stays still.
            if not left or still == STILL:
                raise Wrong("{}. If NOVA is running in this folder, close it and check "
                            "again first".format(exc))
            time.sleep(PAUSE)
    if new or not os.path.exists(path):
        return None
    rows, = _query(path, "SELECT id, action, payload, at FROM audit ORDER BY id")
    return [(row["action"], json.loads(row["payload"]), row["at"]) for row in rows]


def tasks(data):
    rows = _logged(os.path.join(data, TASKS))
    if rows is None:
        return None, []
    return "{:,} entries, none changed since NOVA wrote them".format(len(rows)), runs(rows)


def runs(rows):
    """Every task or tool that was started or refused, oldest first."""
    found, started = [], {}
    for action, entry, at in rows:
        if action == STARTED:
            started[entry["run"]] = run = {
                "at": at, "name": entry["agent"], "result": "not finished",
                "cloud": entry["provider"] if entry.get("cloud") else None,
                "approved": entry.get("approval") == "given"}
            found.append(run)
        elif action == REFUSED:
            found.append({"at": at, "name": entry["agent"], "approved": False, "cloud": None,
                          "result": "refused: {}".format(entry["error_code"])})
        elif action == FINISHED:
            started[entry["run"]]["result"] = (
                "done" if entry["success"] else "failed: {}".format(entry["error_code"]))
        elif action == INTERRUPTED:
            started[entry["run"]]["result"] = "interrupted"
        elif action != LATE:
            raise Wrong("it holds an entry NOVA doesn't write: {}".format(action))
    return found


def cie(path):
    """The log, and that the settings in use are the ones it says were approved."""
    rows = _logged(path)
    if rows is None:
        return None
    configs, production = _query(path, "SELECT id, agent, body, hash FROM configs",
                                 "SELECT agent, config_id FROM production ORDER BY seq")
    registered = {entry["config"]: entry["hash"] for action, entry, _ in rows
                  if action == "config_registered"}
    older = set()
    if any(action == MIGRATION_ACTION for action, _, _ in rows):
        # Before its log had an anchor, CIE did not record new settings in it either.
        first = min(map(_version, registered), default=float("inf"))
        older = {c["id"] for c in configs if _version(c["id"]) < first}
    if ({c["id"]: c["hash"] for c in configs if c["id"] not in older} != registered
            or any(sha(c["body"]) != c["hash"] for c in configs)):
        raise Wrong("its settings differ from the ones in its log")
    approved = [(entry["agent"], entry["config" if action == "promote" else "to"])
                for action, entry, _ in rows if action in ("promote", "rollback")]
    if [(p["agent"], p["config_id"]) for p in production] != approved:
        raise Wrong("the settings in use are not the ones its log says were approved")
    in_use = sorted(dict(approved).values())
    text = "{:,} entries, none changed since {}. In use: {}".format(
        len(rows), "you accepted the older ones" if older else "NOVA wrote them",
        ", ".join(in_use) or "nothing yet")
    if older:
        text += (". {:,} settings{} are older than this check, so a change to them would not "
                 "show".format(len(older), ", with the one in use," if older & set(in_use) else ""))
    return text


def _version(config):
    return int(config.rsplit("@v", 1)[1])


def memory(data):
    path = os.path.join(data, MEMORY)
    if not os.path.exists(path):
        return None
    (check,), tables = _query(path, "PRAGMA integrity_check(1)",
                              "SELECT name FROM sqlite_master WHERE type='table'")
    if check["integrity_check"] != "ok":
        raise Wrong("the file is damaged")
    if {t["name"] for t in tables} != {"memories", "sqlite_sequence"}:
        raise Wrong("it is not NOVA's memory")
    (count,), = _query(path, "SELECT COUNT(*) n FROM memories")
    return "{:,} notes, and the file is not damaged. Edits by others would not show".format(
        count["n"])


def backups(data):
    folder = os.path.join(data, BACKUPS)
    if not os.path.isdir(folder):
        return None
    store, bad, good = Backups(folder), [], 0
    for change, ending in map(os.path.splitext, sorted(os.listdir(folder))):
        if ending == ".json" and CHANGE_ID.fullmatch(change):
            try:
                store.load(change)
                good += 1
            except (ToolRefused, KeyError, TypeError):
                bad.append(change)
    if bad:
        raise Wrong("damaged or missing: {}".format(", ".join(bad)))
    return "{:,} earlier versions of files, each as it was saved".format(good)


def reviewed(data):
    path = os.path.join(data, REVIEWED)
    if not os.path.exists(path):
        return None
    return "{:,} programs accepted. Edits by others would not show".format(len(_load(path)))


def attempt(check, *args):
    """Return ``(True, what the check returned)`` or ``(False, why it can't be trusted)``."""
    try:
        return True, check(*args)
    except (KeyError, TypeError, ValueError, AttributeError):
        return False, "it holds something NOVA doesn't write"
    except (RuntimeError, ToolRefused, OSError, sqlite3.Error) as exc:
        return False, str(exc)


def verify(data):
    """Return ``(checks, what NOVA did)``. A check is ``(name, ok, text)``, and its text is
    None if NOVA keeps no such record here."""
    checks, did = [], []

    def add(name, check, *args):
        checks.append((name, *attempt(check, *args)))

    def task_log():
        text, found = tasks(data)
        did.extend(found)
        return text

    add("Task log", task_log)
    for name, file in CIE_LOGS:
        add(name, cie, os.path.join(data, file))
    add("Memory", memory, data)
    add("Backups of changed files", backups, data)
    add("Reviewed programs", reviewed, data)
    return checks, did


def summary(did):
    """What NOVA did, in lines of text."""
    if not did:
        return []
    results = Counter(run["result"].split(":")[0] for run in did)
    lines = ["What NOVA did: {:,} steps since {}. {}.".format(
        len(did), _when(did[0]["at"]),
        ", ".join("{:,} {}".format(n, result) for result, n in results.most_common()))]
    lines.append("{:,} of them were for a cloud model. You approved {:,}. The newest:".format(
        sum(run["cloud"] is not None for run in did), sum(run["approved"] for run in did)))
    for run in reversed(did[-SHOWN:]):
        lines.append("  {}  {}{}{}, {}".format(
            _when(run["at"]), run["name"],
            ", cloud model from " + run["cloud"] if run["cloud"] else "",
            ", approved" if run["approved"] else "", run["result"]))
    return lines


def _when(at):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at))
