"""Copies NOVA's own data to a new folder, and puts such a copy back into a new folder.

Neither ever writes to NOVA's data or over an existing file. A backup gets its final name
only after a drill: it is put back into a throwaway folder, checked, and written to there.
It holds private text and is not encrypted. Its fingerprints show damage. Someone who can
change both a file and its fingerprint can hide that.
"""
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time

from . import records
from .cie import durable
from .cie.audit_log import AuditLog
from .cie.integrity import IntegrityError, anchor_path_for, preflight
from .cie.store import ExistingStore, ReadOnlyStore
from .orchestration.changes import CHANGE_ID
from .spaces import COPIES, DEVELOPMENT, NAMES, copy as this_copy

LOGS = (records.TASKS, *(file for _, file in records.CIE_LOGS))
SETTINGS = ("nova_programs.json", records.REVIEWED)
LIST = "backup.json"
USAGE = "nova_usage.db"  # only counts, so that a cloud provider's daily limit goes on
# The only names a backup may hold, so a changed one can't write anywhere else.
NAME = re.compile(r"nova_(?:tasks|router|cie|memory|usage)\.db"
                  r"|nova_(?:tasks|router|cie)\.db(?:\.[A-Za-z0-9-]+)*\.audit-head"
                  r"|nova_programs(?:_reviewed)?\.json"
                  r"|\.nova-backups/(?:\.gitignore|\d{8}-\d{6}-[0-9a-f]{6}\.(?:bak|json))")
TRIES, PAUSE = 40, 0.25


class BackupProblem(RuntimeError):
    """The backup or the restore was not made."""


def _read(path):
    with open(path, "rb") as file:
        return file.read()


def _write(folder, name, data):
    path = os.path.join(folder, *name.split("/"))
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    durable.write_new(path, data)


@contextlib.contextmanager
def _new_folder(path):
    """A folder that gets its name only if nothing went wrong, and is removed otherwise."""
    path = os.path.abspath(path)
    staged = "{}.partial-{}".format(path, secrets.token_hex(4))
    os.mkdir(staged, 0o700)
    try:
        yield staged
        if os.path.lexists(path):
            raise BackupProblem("{} already exists, so it was left alone".format(path))
        durable.retry(os.rename, staged, path)
    finally:
        shutil.rmtree(staged, ignore_errors=True)
    durable.sync_folder(path)


def _snapshot(source, target):
    """Copy a database as it is at one moment, even while NOVA writes to it."""
    store = ReadOnlyStore(source)
    try:
        copy = sqlite3.connect(target)
        try:
            store.db.backup(copy)
        finally:
            copy.close()
    finally:
        store.close()
    durable.flush_existing(target)


def _copy_log(source, target):
    """Copy a log and its anchor. They match only between two of NOVA's writes."""
    for left in reversed(range(TRIES)):
        _snapshot(source, target)
        with contextlib.suppress(FileNotFoundError):  # a log with no entries has none
            durable.write_new(anchor_path_for(target), _read(anchor_path_for(source)))
        try:
            preflight(target)
            return
        except IntegrityError as exc:
            if not left:
                raise BackupProblem("{} kept changing. Close NOVA and try again ({})".format(
                    source, exc))
        for path in (target, anchor_path_for(target)):
            if os.path.exists(path):
                durable.remove(path)
        time.sleep(PAUSE)


def _other_files(data):
    """Everything to copy that is not a database or its anchor."""
    for name in sorted(os.listdir(data)):
        if name in SETTINGS or (name.endswith(".audit-head") and any(
                name.startswith(log + ".") and name != anchor_path_for(log) for log in LOGS)):
            yield name
    folder = os.path.join(data, records.BACKUPS)
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
        change, ending = os.path.splitext(name)
        if name == ".gitignore":
            yield records.BACKUPS + "/" + name
        elif ending == ".json" and CHANGE_ID.fullmatch(change):  # its .bak came first
            yield records.BACKUPS + "/" + change + ".bak"
            yield records.BACKUPS + "/" + name


def _checked(folder):
    """The names of the records in a folder, all of which passed their check."""
    checks, _did = records.verify(folder)
    wrong = ["{}: {}".format(name, text) for name, ok, text in checks if not ok]
    if wrong:
        raise BackupProblem("these records fail their check. " + "; ".join(wrong))
    return [name for name, _, text in checks if text is not None]


def back_up(data, to, space=None):
    """Make a backup in a new folder inside ``to``. Return ``(its path, what it holds)``.
    space: the one the data belongs to, if any. It can be restored only there."""
    if not os.path.isdir(to):
        raise BackupProblem("{} is not a folder".format(to))
    held = _checked(data)
    if not held:
        raise BackupProblem("there is nothing to back up here. Name NOVA's folder with --data")
    path = os.path.join(os.path.abspath(to), time.strftime("nova-backup-%Y%m%d-%H%M%S"))
    with _new_folder(path) as staged:
        _write(staged, ".gitignore", b"*\n")  # private, so never into a Git project
        for name in LOGS:
            if os.path.exists(os.path.join(data, name)):
                _copy_log(os.path.join(data, name), os.path.join(staged, name))
        for name in (records.MEMORY, USAGE):
            if os.path.exists(os.path.join(data, name)):
                _snapshot(os.path.join(data, name), os.path.join(staged, name))
        for name in _other_files(data):
            _write(staged, name, _read(os.path.join(data, *name.split("/"))))
        files = {}
        for folder, _, names in os.walk(staged):
            for name in names:
                full = os.path.join(folder, name)
                files[os.path.relpath(full, staged).replace(os.sep, "/")] = _digest(_read(full))
        del files[".gitignore"]
        _write(staged, LIST, json.dumps({"made": int(time.time()), "space": space, "copy": this_copy(),
                                         "files": files}, indent=1, sort_keys=True).encode("ascii"))
        drill(staged, held, space)
    return path, held


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def drill(backup, held, space):
    """Put the backup back into a throwaway folder, and see that NOVA could go on from it."""
    with tempfile.TemporaryDirectory(prefix="nova-drill-") as top:
        data = os.path.join(top, "data")
        _made, found = restore(backup, data, space)
        if found != held:
            raise BackupProblem("the restore drill found other records than were copied")
        for name in LOGS:
            path = os.path.join(data, name)
            if os.path.exists(path) and not preflight(path):
                store = ExistingStore(path)
                try:
                    AuditLog(store, anchor_path_for(path)).audit("backup", "restore_drill", {})
                finally:
                    store.close()
                preflight(path)


def _listed(backup):
    """Return ``(when it was made, its space, its copy, {name: fingerprint})``."""
    try:
        found = json.loads(_read(os.path.join(backup, LIST)).decode("ascii"))
        made, space, files = found["made"], found.get("space"), found["files"]
        copy = found.get("copy", DEVELOPMENT)  # older ones don't say
        if type(made) is int and space in (None, *NAMES) and copy in COPIES and files and all(
                NAME.fullmatch(name) and isinstance(digest, str)
                for name, digest in files.items()):
            return made, space, copy, files
    except OSError:
        raise BackupProblem("{} is not a finished NOVA backup".format(backup))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    raise BackupProblem("the backup's {} is damaged".format(LIST))


def restore(backup, data, space=None):
    """Put a backup into the new folder ``data``. Return ``(when it was made, what it holds)``."""
    if os.path.lexists(data):
        raise BackupProblem("{} already exists. Give --data the name of a new folder, so that "
                            "nothing is overwritten".format(os.path.abspath(data)))
    made, belongs, copy, files = _listed(backup)
    if belongs != space:
        raise BackupProblem("this backup belongs to {}, so it can only be restored there".format(
            "the {} space".format(belongs) if belongs else "no space"))
    # Development's may start another copy. Production's private data must not leave it, and
    # nothing made up for testing may get into it.
    if copy not in (DEVELOPMENT, this_copy()):
        raise BackupProblem("this backup belongs to the {} copy of NOVA, so it can only be "
                            "restored with --env {}".format(copy, copy))
    with _new_folder(data) as staged:
        for name, digest in sorted(files.items()):
            try:
                content = _read(os.path.join(backup, *name.split("/")))
            except OSError:
                content = None
            if content is None or _digest(content) != digest:
                raise BackupProblem("{} is missing or damaged in this backup, so nothing was "
                                    "restored".format(name))
            _write(staged, name, content)
        held = _checked(staged)
    return made, held
