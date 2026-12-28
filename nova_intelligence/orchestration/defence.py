"""Looks for weaknesses in a project the user names, and fixes the simplest ones.

Plain code does all of it, without a model. It only reads files: nothing in the project is
run, nothing is attacked and nothing is sent anywhere. Each fix is approved as an exact
comparison, saved with a backup, and proved by running the same check again.
"""

import json
import os
import subprocess
import sys
import time

from .changes import ChangeFile
from .files import TEXT_TYPES, FileTool, digest, is_link, to_text
from .tools import ToolRefused
from .weaknesses import RULES, Rule

CHECKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "weaknesses.py")
KEY = "exposed-key"
ALL_RULES = {KEY: Rule("CWE-798", "This looks like a password or key",
                       "Replace it with a new one, because deleting it here doesn't take it out "
                       "of Git. Keep the new one out of the project.", None, None), **RULES}
CHECK_SECONDS = 60.0
MAX_FILES, MAX_BYTES, MAX_FOUND = 3000, 20_000_000, 500
# Other people's code, or made by a program.
SKIPPED = {"node_modules", "venv", "env", "__pycache__", "site-packages", "build", "dist"}


def inspect(texts, fix=None, deadline=None):
    """Return one result for each text, or None where the check gave no answer."""
    deadline = deadline or time.monotonic() + CHECK_SECONDS
    keep = {k: v for k, v in os.environ.items() if k.upper() == "SYSTEMROOT"}
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-S", CHECKER], env=keep,
            timeout=max(0.1, deadline - time.monotonic()),
            input=json.dumps({"files": texts, "fix": fix}).encode("ascii"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        answer = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        answer = None
    if answer is not None:
        if not answer["rules_work"]:
            raise ToolRefused("NOVA's own checks don't work, so their result would mean nothing")
        return answer["files"]
    if len(texts) < 2 or time.monotonic() > deadline:
        return [None] * len(texts)
    half = len(texts) // 2  # one file can end the process, so find out which
    return inspect(texts[:half], fix, deadline) + inspect(texts[half:], fix, deadline)


def to_lines(data):
    return data.decode("utf-8-sig").splitlines()


class CheckProject(FileTool):
    """Checks every text file in the chosen folders."""

    NAME = "check_project"
    DESCRIPTION = ("Reads the code and text files in a folder, and all folders in it, to look "
                   "for weaknesses. Changes nothing, runs nothing and sends nothing")
    FIELDS = {}
    TIME_LIMIT = 180.0

    def _files(self):
        """Every file to look at. Links are not followed."""
        found, size = [], 0
        for top in self._folders:
            for folder, inner, names in os.walk(top):
                inner[:] = sorted(
                    d for d in inner if not d.startswith(".") and d.lower() not in SKIPPED
                    and not is_link(os.lstat(os.path.join(folder, d))))
                for name in sorted(names):
                    path = os.path.join(folder, name)
                    if not name.startswith(".") \
                            and os.path.splitext(name)[1].lower() in TEXT_TYPES:
                        found.append(path)
                        size += os.lstat(path).st_size
                if len(found) > MAX_FILES or size > MAX_BYTES:
                    raise ToolRefused("There are over {:,} files or {:,} bytes to check. Choose "
                                      "a smaller folder".format(MAX_FILES, MAX_BYTES))
        return found, size

    def preview(self, args):
        found, size = self._files()
        if not found:
            raise ToolRefused("There are no code or text files to check")
        return ["Folder: " + folder for folder in self._folders] + [
            "{:,} files, {:,} bytes in all".format(len(found), size),
            "Left out: names that start with a dot, and folders called "
            + ", ".join(sorted(SKIPPED))]

    def _made_up(self):
        """The keys that a project lists as made up for its tests, as key_check reads them."""
        from ..key_check import FAKES  # here, because key_check needs this package first
        for top in self._folders:
            try:
                yield from to_lines(self._bytes(self._real_path(os.path.join(top, FAKES))))
            except (ToolRefused, UnicodeDecodeError):
                pass  # it has no such list

    def run(self, args):
        from ..key_check import find
        found, code, skipped, prints, looked = [], {}, [], {}, 0
        made_up = frozenset(self._made_up()) - {""}
        for path in self._files()[0]:
            try:
                path = self._real_path(path)
                data = self._bytes(path)
                text = data.decode("utf-8-sig")
            except ToolRefused as exc:
                skipped.append([path, str(exc)])
                continue
            except UnicodeDecodeError:
                skipped.append([path, "The file is not UTF-8 text"])
                continue
            looked += 1
            for line in sorted(set(find(data, made_up))):
                found.append({"rule": KEY, "path": path, "line": line, "fix": False})
            if path.lower().endswith(".py"):
                code[path], prints[path] = text, digest(data)
        for path, result in zip(code, inspect(list(code.values())) if code else ()):
            if result is None or not result["valid"]:
                skipped.append([path, "It could be checked for keys only, because it is not "
                                      "valid Python {}.{}".format(*sys.version_info)])
                continue
            found += [{"rule": rule, "path": path, "line": line, "fix": fix}
                      for rule, line, fix in result["found"]]
        found.sort(key=lambda f: (f["path"], f["line"]))
        kept = found[:MAX_FOUND]
        return {"files": looked, "found": kept, "more": len(found) - len(kept),
                "skipped": skipped,
                "sha256": {f["path"]: prints[f["path"]] for f in kept if f["fix"]}}


class FixWeakness(ChangeFile):
    """Fixes one kind of weakness in one Python file, then checks the file again.

    ``sha256`` is the fingerprint CheckProject gave for the version it checked.
    """

    NAME = "fix_weakness"
    DESCRIPTION = "Fixes one kind of weakness in a Python file, after keeping a copy of it"
    FIELDS = {"path": str, "rule": str, "sha256": str}
    TIME_LIMIT = 180.0

    def _versions(self, args):
        if args["rule"] not in RULES or not args["path"].lower().endswith(".py"):
            raise ToolRefused("NOVA can't fix that")
        old = self._current(args["path"], args["sha256"])
        result = inspect([to_text(old)], args["rule"])[0]
        if result is None or result["text"] is None:
            raise ToolRefused("NOVA has no exact fix for this")
        return old, self._new(old, result["text"]), result

    def check(self, args):
        args = {**args, "path": self._real_path(args["path"])}
        self._versions(args)
        return args

    def preview(self, args):
        old, new, _ = self._versions(args)
        rule = RULES[args["rule"]]
        return ["Fixes: {} ({})".format(rule.title, rule.cwe)] + self._preview(
            args["path"], old, new)

    def run(self, args):
        _, new, before = self._versions(args)
        done = self._replace(args["path"], args["sha256"], new)
        # The same check, on what is now on the disk. inspect() has just proved again
        # that each rule still finds a file with the weakness.
        data = self._bytes(args["path"])
        try:
            after = inspect([to_text(data)])[0]
        except ToolRefused:
            after = None
        had, has = (sorted(r for r, _, _ in x["found"] if r != args["rule"]) if x else None
                    for x in (before, after))
        left = [line for rule, line, _ in after["found"] if rule == args["rule"]] if after else []
        proved = bool(after and after["valid"] and had == has and digest(data) == digest(new)
                      and not any(r == args["rule"] and fix for r, _, fix in after["found"]))
        return {**done, "sha256": digest(data), "left": left,
                "status": "inconclusive" if not proved else "partly" if left else "fixed"}
