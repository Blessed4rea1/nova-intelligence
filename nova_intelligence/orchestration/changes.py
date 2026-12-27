"""Changing one text file, with a backup first and a way back.

The person approves a comparison made by code, not the model's description of it.
The new version is written beside the file and then takes its place in a single
step, so stopping NOVA at any moment leaves the old file or the new one.
"""

import difflib
import hashlib
import json
import os
import re
import secrets
import shutil
import time

from .files import FileTool, _inside, digest, to_text
from .task_critic import _inspect
from .tools import ToolRefused

MAX_CHANGE_BYTES = 50_000
CHANGE_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
HIDDEN, SYSTEM, ENCRYPTED = 0x2, 0x4, 0x4000
OWN_CODE = os.path.realpath(os.path.dirname(os.path.dirname(__file__)))


def _write(path, data, like=None):
    """Create a file that must not exist yet, and wait until it is on the disk. It gets
    the permissions of ``like`` before it holds anything."""
    with open(path, "xb") as file:
        if like is not None:
            _copy_access(like, path)
        file.write(data)
        file.flush()
        os.fsync(file.fileno())


def _copy_access(source, target):
    """Give target the same permissions, so a private file stays private."""
    if os.name != "nt":
        shutil.copymode(source, target)
        return
    import ctypes
    api, dacl, size = ctypes.WinDLL("advapi32"), 4, ctypes.c_ulong()
    api.GetFileSecurityW(source, dacl, None, 0, ctypes.byref(size))
    rules = ctypes.create_string_buffer(size.value)
    if not (api.GetFileSecurityW(source, dacl, rules, size, ctypes.byref(size))
            and api.SetFileSecurityW(target, dacl, rules)):
        raise OSError("the file's permissions can't be copied")
    # Windows marks downloaded files so it can warn before one is run. Keep the mark.
    mark = ":Zone.Identifier"
    try:
        with open(source + mark, "rb") as file:
            data = file.read()
    except OSError:
        return
    with open(target + mark, "wb") as file:
        file.write(data)


class Backups:
    """The earlier version of every file NOVA changed, kept until someone deletes it."""

    def __init__(self, folder):
        self.folder = os.path.abspath(folder)

    def _path(self, change, ending):
        return os.path.join(self.folder, change + ending)

    def save(self, change, path, old, new, undoes=None):
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        ignore = os.path.join(self.folder, ".gitignore")
        if not os.path.exists(ignore):  # these are copies of private files
            with open(ignore, "w") as file:
                file.write("*\n")
        _write(self._path(change, ".bak"), old, path)
        # The record comes last, so a record always has its backup.
        _write(self._path(change, ".tmp"), json.dumps({
            "path": path, "before": digest(old), "after": digest(new), "undoes": undoes,
            "when": time.time_ns()}).encode("utf-8"))
        os.replace(self._path(change, ".tmp"), self._path(change, ".json"))

    def load(self, change):
        """Return the record of a change and the file as it was before it."""
        if not CHANGE_ID.fullmatch(change):
            raise ToolRefused("That is not the id of a change")
        try:
            with open(self._path(change, ".json"), "rb") as file:
                record = json.loads(file.read())
            with open(self._path(change, ".bak"), "rb") as file:
                old = file.read()
        except (OSError, ValueError):
            raise ToolRefused("There is no backup for that change")
        if digest(old) != record["before"]:
            raise ToolRefused("The backup is damaged, so it was not used")
        return record, old

    def latest(self):
        """The id of the newest change whose file is still as that change left it, or
        None. Undoing isn't counted, so undoing twice goes back two changes."""
        found = []
        for name in os.listdir(self.folder) if os.path.isdir(self.folder) else ():
            change, ending = os.path.splitext(name)
            if ending == ".json" and CHANGE_ID.fullmatch(change):
                record, _old = self.load(change)
                if record["undoes"] is None:
                    found.append((record["when"], change, record))
        for _when, change, record in sorted(found, key=lambda f: f[0], reverse=True):
            try:
                with open(record["path"], "rb") as file:
                    now = digest(file.read())
            except OSError:
                continue
            if now == record["after"]:
                return change
        return None


def compare(path, old, new):
    """Every changed line, with three lines around it. Nothing is left out."""
    old, new = old.split("\n"), new.split("\n")
    # Show line endings only if some of them differ.
    if all(line.endswith("\r") for line in old[:-1] + new[:-1]):
        old, new = ([line[:-1] for line in text[:-1]] + text[-1:] for text in (old, new))
    lines = list(difflib.unified_diff(old, new, n=3, lineterm=""))[2:]
    return ["File: " + path,
            "{} lines removed (-), {} lines added (+)".format(
                sum(line[0] == "-" for line in lines), sum(line[0] == "+" for line in lines)),
            ""] + ["" if line == " " else line for line in lines]  # an unchanged empty line


class _Changer(FileTool):
    TIME_LIMIT = 60.0

    def __init__(self, folders, backups):
        super().__init__(folders)
        if not isinstance(backups, Backups):
            raise TypeError("backups must be a Backups")
        self._backups = backups

    def _current(self, path, expected):
        """The file's bytes, if it is still the version the change is meant for."""
        if _inside(path, OWN_CODE):
            raise ToolRefused("NOVA doesn't edit its own code, which holds the rules "
                              "for asking you")
        data = self._bytes(path)
        if digest(data) != expected:
            raise ToolRefused("The file has changed since then, so it was left alone")
        info = os.stat(path)
        if getattr(info, "st_file_attributes", 0) & (HIDDEN | SYSTEM | ENCRYPTED):
            raise ToolRefused("The file is hidden, encrypted or part of the system")
        if not os.access(path, os.W_OK):
            raise ToolRefused("The file is read-only")
        return data

    def _preview(self, path, old, new):
        lines = compare(path, to_text(old), to_text(new))
        if path.lower().endswith(".py"):
            found, before = (_inspect(to_text(data), []) for data in (new, old))
            if found is not None and not found["valid"]:
                lines.insert(0, "WARNING: the result is not valid Python (line {})".format(
                    found["line"]))
            elif found is not None:
                lost = set(found["missing"]) - set(before["missing"] if before else ())
                if lost:
                    lines.insert(0, "WARNING: the result uses names that are no longer "
                                    "defined: " + ", ".join(sorted(lost)))
        return lines

    def _replace(self, path, expected, new, undoes=None):
        old = self._current(path, expected)
        change = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
        beside = os.path.join(os.path.dirname(path), ".nova-{}.tmp".format(change))
        try:
            self._backups.save(change, path, old, new, undoes)
            try:
                _write(beside, new, path)
                self._current(path, expected)  # the last look before it is replaced
                os.replace(beside, path)
            finally:
                if os.path.exists(beside):
                    os.remove(beside)
        except OSError:
            raise ToolRefused("The file can't be changed. It may be open in another "
                              "program, or the disk may be full")
        return {"change": change, "path": path}


class ChangeFile(_Changer):
    """Replaces the text of a file that already exists.

    ``sha256`` is the fingerprint ReadFile gave for the version being changed.
    """

    NAME = "change_file"
    DESCRIPTION = "Changes one text file, after keeping a copy of the old version"
    FIELDS = {"path": str, "text": str, "sha256": str}

    def check(self, args):
        path = self._real_path(args["path"])
        self._new(self._current(path, args["sha256"]), args["text"])
        return {**args, "path": path}

    def _new(self, old, text):
        """The bytes to write. A file keeps its byte-order mark."""
        try:
            new = (b"\xef\xbb\xbf" if old.startswith(b"\xef\xbb\xbf") else b"") + text.encode()
        except UnicodeEncodeError:
            raise ToolRefused("The new text holds characters that can't be saved")
        if len(new) > MAX_CHANGE_BYTES:
            raise ToolRefused("The new text is over {:,} bytes".format(MAX_CHANGE_BYTES))
        to_text(new)
        if new == old:
            raise ToolRefused("The edit changes nothing")
        return new

    def preview(self, args):
        old = self._current(args["path"], args["sha256"])
        return self._preview(args["path"], old, self._new(old, args["text"]))

    def run(self, args):
        new = self._new(self._current(args["path"], args["sha256"]), args["text"])
        return self._replace(args["path"], args["sha256"], new)


class UndoChange(_Changer):
    """Puts back the version from before one change, if nothing has touched the file
    since. The version it replaces is kept as well."""

    NAME = "undo_change"
    DESCRIPTION = "Puts a file back as it was before NOVA changed it"
    FIELDS = {"change": str}

    def _load(self, change):
        record, old = self._backups.load(change)
        if self._real_path(record["path"]) != record["path"]:
            raise ToolRefused("The file is not where it was")
        return record, old

    def check(self, args):
        record, _old = self._load(args["change"])
        self._current(record["path"], record["after"])
        return args

    def preview(self, args):
        record, old = self._load(args["change"])
        when = time.strftime("%d %B %Y at %H:%M", time.localtime(record["when"] / 1e9))
        return ["Undoes the change made on " + when] + self._preview(
            record["path"], self._current(record["path"], record["after"]), old)

    def run(self, args):
        record, old = self._load(args["change"])
        return self._replace(record["path"], record["after"], old, args["change"])
