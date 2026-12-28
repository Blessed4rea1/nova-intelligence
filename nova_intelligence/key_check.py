"""Looks for keys and passwords where none may be: in a Git project and in NOVA's records.

    python -m nova_intelligence.key_check [PROJECT] [--data FOLDER]

It searches every version of every file that Git still reaches, all commit messages, and
the files that are not saved in Git yet. A key that was deleted later is still in Git.
It changes nothing, sends nothing out and never shows a key, only where it is.

It knows the common shapes of keys, so finding none does not prove there is none. The made-up
ones that tests need are listed, one on each line, in tests/fake_keys.txt.

Exit code: 0 nothing found, 1 something found, 2 it could not look everywhere.
"""
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

from .orchestration.command_list import GIT, GIT_VARIABLES
from .orchestration.commands import program_path
from .orchestration.task_guardian import SECRETS
from .orchestration.tools import ToolRefused, visible

FAKES = "tests/fake_keys.txt"
RECORDS = ("nova_*.db", "nova_*.db-journal", "nova_*.audit-head*", ".nova-backups/*")
# CIE gives itself a one-use token for each change it makes, and records it on purpose.
# It opens nothing outside that database.
ONE_USE = re.compile(rb'"token":["][0-9a-f]{64}"')
SECONDS = 120


class CanNotCheck(RuntimeError):
    pass


def find(data, fakes=frozenset()):
    """The line numbers of everything in these bytes that looks like a key."""
    text = data.decode("utf-8", "replace")
    found = []
    for match in SECRETS.finditer(text):
        shown = match[0].strip()
        if shown.startswith("-----BEGIN"):  # the start alone would excuse every such key
            shown += text[match.end():].split("\n", 1)[0].rstrip()
        if shown not in fakes:
            found.append(text.count("\n", 0, match.start()) + 1)
    return found


def git(project, *args, given=None):
    # Only these: NOVA's own environment may hold keys, or settings for Git.
    env = {"SystemRoot": os.environ.get("SystemRoot", ""), **GIT_VARIABLES}
    try:
        done = subprocess.run([program_path(GIT), "-C", str(project), *args], input=given or b"",
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=SECONDS, creationflags=subprocess.CREATE_NO_WINDOW)
    except (ToolRefused, OSError, subprocess.SubprocessError) as exc:
        raise CanNotCheck("Git can't be used: {}".format(exc)) from exc
    if done.returncode:
        raise CanNotCheck("Git could not read the project {}".format(project))
    return done.stdout


def history(project):
    """Every file version and message that Git reaches, as ``(place, bytes)``."""
    places = {}
    for line in git(project, "rev-list", "--objects", "--all").splitlines():
        name, _, path = line.partition(b" ")
        places.setdefault(name, path.decode("utf-8", "replace"))
    found = git(project, "cat-file", "--batch", given=b"\n".join(places) + b"\n")
    at = 0
    for name in places:
        end = found.index(b"\n", at)
        seen, kind, size = found[at:end].split()
        if seen != name:
            raise CanNotCheck("Git's answer could not be read")
        at = end + 1 + int(size) + 1
        if kind != b"tree":
            yield "{} in Git, {} {}".format(places[name] or "a message", kind.decode(),
                                            name.decode()[:10]), found[end + 1:at - 1]


def project_files(project):
    """The files as they are now, saved in Git or not. Files that Git ignores are left out."""
    for name in git(project, "ls-files", "-z", "--cached", "--others",
                    "--exclude-standard").split(b"\0"):
        path = Path(project, os.fsdecode(name))
        if name and path.is_file():
            yield str(path), path.read_bytes()


def records(folder):
    for pattern in RECORDS:
        for path in sorted(Path(folder).glob(pattern)):
            if path.is_file():
                yield str(path), ONE_USE.sub(b"", path.read_bytes())


def check(project, data):
    """Return ``(how many things were searched, places that seem to hold a key)``."""
    top = Path(os.fsdecode(git(project, "rev-parse", "--show-toplevel").rstrip(b"\n")))
    listed = top / FAKES
    fakes = frozenset(listed.read_text(encoding="utf-8").splitlines()
                      if listed.is_file() else ()) - {""}
    count, found = 0, []
    for source, known in ((history(top), fakes), (project_files(top), fakes),
                          (records(data), frozenset())):
        for place, content in source:
            count += 1
            found += ["{}, line {}".format(place, line) for line in find(content, known)]
    return count, found


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m nova_intelligence.key_check",
                                     description="Look for keys and passwords in a Git project, "
                                                 "all its history, and NOVA's records.")
    parser.add_argument("project", nargs="?", default=".")
    parser.add_argument("--data", default=".", help="the folder that holds NOVA's records")
    args = parser.parse_args(argv)
    try:
        if not os.path.isdir(args.data):
            raise CanNotCheck("{} is not a folder".format(args.data))
        count, found = check(args.project, args.data)
    except (CanNotCheck, OSError) as exc:
        print("Could not check: {}".format(visible(str(exc))), file=sys.stderr)
        return 2
    for place in found:
        print("Looks like a key or password: " + visible(place))
    print("Searched {:,} files, versions and messages. {}".format(
        count, "Found {}. Replace a real key at once: deleting it from the file does not take "
               "it out of Git.".format(len(found)) if found else "Found no key."))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
