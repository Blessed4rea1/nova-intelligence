"""Numbered releases of NOVA, so that testing and production run code that stays the same.

    python -m nova_intelligence.releases make
    python -m nova_intelligence.releases add FILE
    python -m nova_intelligence.releases list
    python -m nova_intelligence.releases use VERSION --env testing
    python -m nova_intelligence.releases use VERSION --env production
    python -m nova_intelligence.releases back --env production [--restore-data]

make copies the code that is committed in Git into a folder of its own. Its number is
__version__, so change that first. A release never changes. NOVA checks its fingerprints
each time and refuses to run a damaged one. That shows damage. Someone who can change both
a file and its fingerprint can hide that.

add takes in a release that GitHub tested and built, which you downloaded. GitHub makes that
file with pack. It is added only if your own project's Git holds the very same code.

use first backs up the copy's data. Then it tries the release on a throwaway copy of that
data, and only then does the copy run it. Production takes only what testing uses or used.

back returns to the release before, after the same backup and trial. If the newer one left
data that the older can't use, --restore-data also puts back the data from just before the
update. What was there since is set aside, not deleted.
"""
import argparse
import hashlib
import io
import json
import os
import re
import runpy
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
import zlib

from . import backup, command_log, spaces
from .cie import durable
from .key_check import CanNotCheck, git
from .orchestration.tools import visible

PACKAGE = "nova_intelligence"
CODE = os.path.realpath(os.path.dirname(__file__))
VERSION = re.compile(r"(?:0|[1-9]\d{0,5})(?:\.(?:0|[1-9]\d{0,5})){2}")
LIST, INSTALLED = "release.json", "installed.json"
COPIES = tuple(name for name in spaces.COPIES if name != spaces.DEVELOPMENT)
TRIAL_SECONDS = 120
MAX_PACKED = 50_000_000
# Starts a release without looking in the current folder or at Python's settings.
START = ("import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
         "runpy.run_module('{}', run_name='__main__', alter_sys=True)".format(PACKAGE))


class ReleaseProblem(RuntimeError):
    """The release was not made or used. Nothing changed, unless the message says so."""


def folder():
    return os.path.join(spaces.home(spaces.DEVELOPMENT), "releases")


def _compiled():
    """Where Python keeps compiled releases, so that it never uses what lies in one."""
    return os.path.join(folder(), ".compiled")


def running():
    """The version of the release this code belongs to, or None if it is a project's."""
    place, version = os.path.split(os.path.dirname(CODE))
    same = os.path.normcase(place) == os.path.normcase(os.path.realpath(folder()))
    return version if same else None


def _json(path):
    """What a file of NOVA's holds, or None if that is not JSON."""
    with open(path, "rb") as file:
        try:
            return json.loads(file.read().decode("utf-8"))
        except (ValueError, RecursionError):
            return None


def _digest(data):
    return hashlib.sha256(data).hexdigest()


# ---- releases
def _committed(project, commit):
    """Return ``(version, {name: bytes})`` of NOVA's code in one commit."""
    files = {}
    # As they are in Git: line endings must not depend on this computer's settings.
    packed = git(project, "-c", "core.autocrlf=false", "archive", "--format=tar", commit, PACKAGE)
    with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
        for member in tar:
            if member.isfile():
                files[member.name] = tar.extractfile(member).read()
            elif not member.isdir():
                raise ReleaseProblem("{} is a link, which a release can't hold".format(
                    member.name))
    found = re.search(rb'^__version__ = "([^"\n]*)"', files.get(PACKAGE + "/__init__.py", b""),
                      re.MULTILINE)
    version = found[1].decode("utf-8", "replace") if found else ""
    if not VERSION.fullmatch(version):
        raise ReleaseProblem("__version__ in {}/__init__.py must be a number like 0.2.0".format(
            PACKAGE))
    return version, files


def _project(project):
    project = project or os.path.dirname(CODE)
    if not os.path.exists(os.path.join(project, ".git")):
        raise ReleaseProblem("{} is not NOVA's Git project. Run this there".format(project))
    return project


def _newest(project):
    """Return ``(version, commit, files)`` of what is committed, if nothing else is there."""
    if git(project, "status", "--porcelain", "--", PACKAGE).strip():
        raise ReleaseProblem("the code has changes that are not committed. Commit them first, "
                             "so that a release always matches one commit")
    commit = git(project, "rev-parse", "HEAD").decode("ascii").strip()
    version, files = _committed(project, commit)
    return version, commit, files


def _list(version, commit, files):
    return json.dumps({"version": version, "commit": commit, "made": int(time.time()),
                       "files": {name: _digest(data) for name, data in files.items()}},
                      indent=1, sort_keys=True).encode("ascii")


def _save(version, commit, files):
    path = os.path.join(folder(), version)
    if os.path.lexists(path):
        raise ReleaseProblem("version {} was already made, and a release never changes. Give "
                             "__version__ a new number and commit that".format(version))
    os.makedirs(folder(), mode=0o700, exist_ok=True)
    with backup._new_folder(path) as staged:
        for name, data in files.items():
            backup._write(staged, name, data)
        backup._write(staged, LIST, _list(version, commit, files))
    return version, commit


def make(project=None):
    """Make a release of what is committed. Return ``(version, commit)``."""
    return _save(*_newest(_project(project)))


def pack(to, project=None):
    """Write what is committed to a new file in ``to``, for GitHub to publish. Return it."""
    project = _project(project)
    version, commit, files = _newest(project)
    if git(project, "tag", "--list", "v" + version).strip():
        raise ReleaseProblem("version {} was already published. Give __version__ a new number "
                             "and commit that".format(version))
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as file:
        for name, data in [(LIST, _list(version, commit, files)), *files.items()]:
            file.writestr(name, data)
    path = os.path.join(to, "nova-{}.zip".format(version))
    durable.write_new(path, packed.getvalue())
    return path


def add(path, project=None):
    """Take in a release that GitHub built. Return ``(version, commit)``.

    The file is only believed where this project's own Git says the same: the commit must be
    part of main on GitHub, and every file must be as it is in that commit."""
    project, found = _project(project), {}
    try:
        with zipfile.ZipFile(path) as file:
            if sum(member.file_size for member in file.infolist()) > MAX_PACKED:
                raise ReleaseProblem("{} is too large to be a release".format(path))
            for member in file.infolist():
                if member.filename in found:
                    raise ReleaseProblem("{} is not a release".format(path))
                found[member.filename] = file.read(member)
        about_it = json.loads(found.pop(LIST).decode("ascii"))
        commit = about_it["commit"]
        if not re.fullmatch("[0-9a-f]{40}", commit):
            raise ValueError
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, KeyError, TypeError,
            ValueError, RecursionError) as exc:
        raise ReleaseProblem("{} is not a release, or it is damaged".format(path)) from exc
    try:
        git(project, "merge-base", "--is-ancestor", commit, "origin/main")
    except CanNotCheck as exc:
        raise ReleaseProblem("this project doesn't know commit {} as part of main on GitHub. "
                             "Update it first with: git pull".format(commit[:10])) from exc
    version, files = _committed(project, commit)
    if found != files or about_it.get("version") != version:
        raise ReleaseProblem("{} is not what commit {} holds, so it was not added. Don't use "
                             "it".format(path, commit[:10]))
    return _save(version, commit, files)


def about(version):
    """What a release says about itself."""
    path = os.path.join(folder(), version)
    if not VERSION.fullmatch(version) or not os.path.isdir(path):
        raise ReleaseProblem("there is no release {}. See them with: python -m "
                             "nova_intelligence.releases list".format(version))
    try:
        found = _json(os.path.join(path, LIST))
        if (found["version"] == version and isinstance(found["commit"], str)
                and type(found["made"]) is int and isinstance(found["files"], dict)):
            return found
    except (OSError, KeyError, TypeError):
        pass
    raise ReleaseProblem("release {} is damaged, so it was not used".format(version))


def checked(version):
    """The folder of a release, every file of which is as it was made."""
    path, listed, found = os.path.join(folder(), version), about(version)["files"], {}
    for top, folders, names in os.walk(os.path.join(path, PACKAGE)):
        # Python may put these here. They are never used: see _compiled.
        folders[:] = [name for name in folders if name != "__pycache__"]
        for name in names:
            full = os.path.join(top, name)
            with open(full, "rb") as file:
                found[os.path.relpath(full, path).replace(os.sep, "/")] = _digest(file.read())
    if found != listed:
        raise ReleaseProblem("release {} is damaged, so it was not used".format(version))
    return path


# ---- which one a copy runs
def updates(copy):
    """What a copy was updated to, oldest first. It runs the last."""
    path = os.path.join(spaces.home(copy), INSTALLED)
    try:
        found = _json(path)
    except FileNotFoundError:
        return []
    try:
        if isinstance(found, list) and all(
                VERSION.fullmatch(step["version"]) and all(
                    space in ("", *spaces.NAMES) and isinstance(made, str)
                    for space, made in step["backups"].items()) for step in found):
            return found
    except (KeyError, TypeError, AttributeError):
        pass
    # Never fall back to other code: it could be newer than the data allows.
    raise ReleaseProblem("{} is damaged, so NOVA can't tell which release the {} copy "
                         "runs".format(path, copy))


def installed(copy):
    found = updates(copy)
    return found[-1]["version"] if found else None


def _install(copy, found):
    path = os.path.join(spaces.home(copy), INSTALLED)
    staged = path + ".new"
    if os.path.exists(staged):  # left by an update that was cut off
        durable.remove(staged)
    durable.write_new(staged, json.dumps(found, indent=1).encode("ascii"))
    durable.replace(staged, path)


def hand_over(copy, argv, module=PACKAGE):
    """If the copy runs another release than this code, run that one, and never return."""
    if copy not in COPIES:
        return
    version = installed(copy)
    if version in (None, running()):
        return
    path = checked(version)
    for name in [n for n in sys.modules if n == PACKAGE or n.startswith(PACKAGE + ".")]:
        del sys.modules[name]
    sys.pycache_prefix = _compiled()
    sys.path[0] = path  # was the current folder, which may hold NOVA's project
    if argv is not None:
        sys.argv[1:] = argv
    runpy.run_module(module, run_name="__main__", alter_sys=True)
    raise SystemExit(0)


# ---- changing it
def _places(copy):
    """``{space or "": data folder}`` of a copy."""
    return {"": os.path.join(spaces.home(copy), "data"),
            **{name: data for name, (data, _folders) in spaces.load(copy).items()}}


def _back_up(copy):
    """Back up all the data of the copy in use. Return ``{space or "": backup}``."""
    made = {}
    for space, data in _places(copy).items():
        if os.path.isdir(data) and backup._checked(data):
            to = os.path.join(spaces.home(copy), "backups", space or "no-space")
            os.makedirs(to, mode=0o700, exist_ok=True)
            made[space], _held = backup.back_up(data, to, space or None)
    return made


def _trial(version, backups):
    """See that a release starts, and can read and write a throwaway copy of the data."""
    path = checked(version)
    with tempfile.TemporaryDirectory(prefix="nova-trial-") as top:
        data = {space: os.path.join(top, "data-" + space) for space in backups or [""]}
        for space, place in data.items():
            if backups:
                backup.restore(backups[space], place, space or None)
            else:
                os.mkdir(place)
        env = {name: os.environ[name] for name in ("SystemRoot", "PATH") if name in os.environ}
        # A home of its own, so that the trial finds no copy, space or record of yours.
        env.update(dict.fromkeys(("USERPROFILE", "HOME", "TEMP", "TMP"), top))
        for place in data.values():
            for command in ("--memories", "--verify"):  # the first also writes to the log
                try:
                    done = subprocess.run(
                        [sys.executable, "-I", "-X", "pycache_prefix=" + _compiled(), "-c", START,
                         path, command, "--data", place], cwd=top, env=env,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE, timeout=TRIAL_SECONDS)
                    said = done.stderr.decode("utf-8", "replace").strip().splitlines()
                    wrong = done.returncode and (said[-1] if said else "it found a problem")
                except subprocess.TimeoutExpired:
                    wrong = "it took too long"
                if wrong:
                    raise ReleaseProblem("version {} did not work with a copy of this data, so "
                                         "nothing was changed ({})".format(
                                             version, visible(str(wrong))[:300]))


def _closed(copy):
    """The dashboard would go on with the old code, and write to data that is being moved."""
    from .dashboard import server  # which itself needs this module
    with socket.socket() as probe:
        try:
            probe.bind((server.HOST, server.PORTS[copy]))
        except OSError as exc:
            raise ReleaseProblem("the dashboard of the {} copy seems to be open. Stop it "
                                 "first".format(copy)) from exc


def use(copy, version):
    """Update a copy. Return the backups made before it."""
    before = updates(copy)
    checked(version)
    if before and before[-1]["version"] == version:
        raise ReleaseProblem("the {} copy already runs version {}".format(copy, version))
    if copy == "production" and version not in [s["version"] for s in updates("testing")]:
        raise ReleaseProblem("version {0} was not used in testing yet. First: python -m "
                             "nova_intelligence.releases use {0} --env testing".format(version))
    _closed(copy)
    os.makedirs(spaces.home(copy), mode=0o700, exist_ok=True)
    made = _back_up(copy)
    _trial(version, made)
    _install(copy, before + [{"version": version, "at": int(time.time()), "backups": made}])
    return made


def back(copy, restore_data=False):
    """Return a copy to its release before. Return ``(version, backups, set aside)``."""
    before = updates(copy)
    if len(before) < 2:
        raise ReleaseProblem("the {} copy has no earlier release to go back to".format(copy))
    version, made = before[-2]["version"], before[-1]["backups"]
    _closed(copy)
    if not restore_data:
        try:
            made = _back_up(copy)
            _trial(version, made)
        except (ReleaseProblem, backup.BackupProblem, sqlite3.DatabaseError) as exc:
            raise ReleaseProblem("{}. To also put back the data from just before the update, "
                                 "add --restore-data".format(exc)) from exc
        _install(copy, before[:-1])
        return version, made, []
    _trial(version, made)
    places, aside, new = _places(copy), [], []
    gone = [space for space in made if space not in places]
    if gone:
        raise ReleaseProblem("the {} space is no longer in {}, so its data can't be put "
                             "back".format(gone[0], spaces.file(copy)))
    mark = time.strftime(".set-aside-%Y%m%d-%H%M%S")
    try:
        for space, data in places.items():
            if os.path.isdir(data):
                os.rename(data, data + mark)
                aside.append((data, data + mark))
            if space in made:
                backup.restore(made[space], data, space or None)
                new.append(data)
            elif aside and aside[-1][0] == data:
                os.mkdir(data, 0o700)
                new.append(data)
        _install(copy, before[:-1])
    except BaseException:
        for data in new:  # only what was put there a moment ago
            shutil.rmtree(data)
        for data, moved in aside:
            os.rename(moved, data)
        raise
    return version, made, [moved for _data, moved in aside]


# ---- the command
def show():
    names = [n for n in (os.listdir(folder()) if os.path.isdir(folder()) else ())
             if VERSION.fullmatch(n)]
    now = {copy: installed(copy) for copy in COPIES}
    for name in sorted(names, key=lambda n: [int(part) for part in n.split(".")]):
        try:
            checked(name)
            found = about(name)
            text = "made {} from commit {}".format(
                time.strftime("%Y-%m-%d", time.localtime(found["made"])),
                visible(found["commit"][:10]))
        except ReleaseProblem:
            text = "DAMAGED"
        users = [copy for copy in COPIES if now[copy] == name]
        print("{:10}{}{}".format(name, text, ", used by " + " and ".join(users) if users else ""))
    if not names:
        print("There are no releases yet.")
    for copy in COPIES:
        if now[copy] is None:
            print("The {} copy has no release, so it runs the code of the folder you are "
                  "in.".format(copy))
    return 0


def _made(args):
    version, commit = make()
    print("Made version {} from commit {}.".format(version, commit[:10]))
    print("Next: python -m nova_intelligence.releases use {} --env testing".format(version))
    return 0


def _packed(args):
    print("Packed {}".format(visible(pack(args.folder))))
    return 0


def _added(args):
    version, commit = add(args.file)
    print("Added version {}. It holds exactly the code of commit {}.".format(
        version, commit[:10]))
    print("Next: python -m nova_intelligence.releases use {} --env testing".format(version))
    return 0


def _tell(copy, backups):
    print("A copy of the {} data was tried with it first, and worked.".format(copy)
          if backups else "There was no data to back up. It was tried with an empty folder.")
    for made in backups.values():
        print("Backup: {}".format(visible(made)))


def _used(args):
    backups = use(args.env, args.version)
    print("The {} copy now runs version {}.".format(args.env, args.version))
    _tell(args.env, backups)
    return 0


def _went_back(args):
    version, backups, aside = back(args.env, args.restore_data)
    print("The {} copy runs version {} again.".format(args.env, version))
    _tell(args.env, backups)
    if args.restore_data:
        print("Its data is as it was just before the update.")
        for path in aside:
            print("What was there since is in {}".format(visible(path)))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m nova_intelligence.releases",
                                     description="Make numbered releases of NOVA, and choose "
                                                 "which one testing and production run.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("make", help="make a release of the code committed in Git")
    commands.add_parser("pack", help="write the committed code to a file, as GitHub does to "
                                     "publish it").add_argument("folder")
    commands.add_parser("add", help="take in a release you downloaded from GitHub"
                        ).add_argument("file")
    commands.add_parser("list", help="show the releases and who uses them")
    one = commands.add_parser("use", help="update a copy, after a backup and a trial")
    one.add_argument("version")
    two = commands.add_parser("back", help="return a copy to the release before")
    two.add_argument("--restore-data", action="store_true",
                     help="also put back the data from just before the update. What is there "
                          "now is set aside")
    for command in (one, two):
        command.add_argument("--env", choices=COPIES, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            return show()
        work = {"make": _made, "pack": _packed, "add": _added, "use": _used,
                "back": _went_back}[args.command]
        with spaces.using(getattr(args, "env", None)):
            return command_log.recorded("release-" + args.command, None, lambda: work(args))
    except KeyboardInterrupt:
        print("\nStopped.")
        return 1
    except (RuntimeError, OSError, sqlite3.DatabaseError, tarfile.TarError) as exc:
        print("error: {}".format(visible(str(exc))), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
