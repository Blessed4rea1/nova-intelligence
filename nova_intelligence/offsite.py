"""Encrypted backups in a folder that is not only on this computer, made on a schedule.

    python -m nova_intelligence.offsite setup --env production --to FOLDER
    python -m nova_intelligence.offsite run --env production
    python -m nova_intelligence.offsite schedule --env production --at 19:00
    python -m nova_intelligence.offsite unschedule --env production
    python -m nova_intelligence.offsite check FILE
    python -m nova_intelligence.offsite open FILE --to NEW_FOLDER

FOLDER can be on another drive, or one that Google Drive or OneDrive copies to the internet.
Nobody can read a file there without your password, and nobody can recover the password.

Each file holds an ordinary NOVA backup, which was restored and checked first. Personal and
commercial data never share a file. The file with no space also holds the copy's settings:
the log of commands, the dashboard's password hash and the list of spaces. A file counts only
after it was read back and decrypted. Files are never deleted.

run needs no password: setup keeps the key, encrypted for your Windows account. check asks
for the password, so it proves that you still have the right one.
"""
import argparse
import base64
import binascii
import getpass
import hashlib
import io
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
import zipfile
from html import escape

from . import backup, command_log, crypt, releases, spaces
from .actions import options
from .cie import durable
from .orchestration.programs import _load
from .orchestration.tools import ToolRefused, visible

SETUP, ENDING = "offsite.json", ".nova-encrypted"
MAGIC, SALT = b"NOVA encrypted backup 1\n", 32
MIN_LENGTH, MAX_LENGTH = 12, 200
SCRYPT = {"n": 2 ** 17, "r": 8, "p": 1, "maxmem": 2 ** 28}
SETTINGS = ("spaces.json", "dashboard.json", releases.INSTALLED)
AT = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
TASK_SECONDS = 60
TASK = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{about}</Description></RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>2026-01-01T{at}:00</StartBoundary>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{program}</Command>
      <Arguments>{arguments}</Arguments>
      <WorkingDirectory>{folder}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


class OffsiteProblem(RuntimeError):
    """No backup was made or opened."""


def _key(password, salt):
    text = unicodedata.normalize("NFKC", password).encode("utf-8", "surrogatepass")
    return hashlib.scrypt(text, salt=salt, dklen=crypt.KEY, **SCRYPT)


def _path():
    return os.path.join(spaces.home(), SETUP)


# ---- files
def seal(key, salt, data):
    return MAGIC + salt + crypt.encrypt(key, data, MAGIC + salt)


def unseal(data, key=None, password=None):
    """The data in an encrypted file, given its key or its password."""
    start, salt = len(MAGIC), data[len(MAGIC):len(MAGIC) + SALT]
    if not data.startswith(MAGIC) or len(salt) != SALT:
        raise OffsiteProblem("this is not an encrypted NOVA backup")
    return crypt.decrypt(key or _key(password, salt), data[start + SALT:], data[:start + SALT])


def _packed(folder):
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as file:
        for top, _folders, names in os.walk(folder):
            for name in sorted(names):
                full = os.path.join(top, name)
                file.write(full, os.path.relpath(full, folder).replace(os.sep, "/"))
    return held.getvalue()


def _unpack(data, folder):
    with zipfile.ZipFile(io.BytesIO(data)) as file:
        for name in file.namelist():
            parts = name.split("/")
            if parts[0] not in ("backup", "settings") or len(parts) < 2 or any(
                    part in ("", ".", "..") or re.search(r'[\\:]', part) for part in parts):
                raise OffsiteProblem("this backup holds a file with a strange name")
            backup._write(folder, name, file.read(name))


# ---- setting up
def _place(copy, data, to):
    """The copy's own data folder, once the rules for copies and spaces allow both folders."""
    args = options(env=copy, data=data, backup=to)
    spaces.choose(args, uses_folders=False)
    return os.path.abspath(args.data)


def set_up(copy, to, password, data=None):
    if os.path.lexists(_path()):
        raise OffsiteProblem("the {} copy is set up already. To choose again, delete {}. Your "
                             "older backups still open with the older password".format(
                                 copy, _path()))
    if not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        raise OffsiteProblem("the password must have {} to {} characters".format(
            MIN_LENGTH, MAX_LENGTH))
    to = os.path.abspath(to)
    if not os.path.isdir(to):
        raise OffsiteProblem("{} is not a folder".format(to))
    place = _place(copy, data, to)
    if spaces._within(spaces._real(to), spaces._real(spaces.home())) or spaces._within(
            spaces._real(to), spaces._real(place)):
        raise OffsiteProblem("that folder is inside NOVA's own data. Choose one outside it")
    salt = secrets.token_bytes(SALT)
    os.makedirs(spaces.home(), mode=0o700, exist_ok=True)
    durable.write_new(_path(), json.dumps({
        "to": to, "data": place if copy == spaces.DEVELOPMENT else None, "salt": salt.hex(),
        "key": base64.b64encode(crypt.protect(_key(password, salt))).decode("ascii"),
    }, indent=1).encode("ascii"))
    return os.stat(to).st_dev == os.stat(spaces.home()).st_dev


def _set_up(copy):
    """Return ``(folder, own data or None, salt, key)``."""
    if not os.path.exists(_path()):
        raise OffsiteProblem("the {0} copy has no encrypted backups yet. First: python -m "
                             "nova_intelligence.offsite setup --env {0} --to FOLDER".format(copy))
    found = _load(_path())
    try:
        salt, key = bytes.fromhex(found["salt"]), base64.b64decode(found["key"], validate=True)
        if (isinstance(found["to"], str) and len(salt) == SALT
                and isinstance(found["data"], (str, type(None)))):
            return found["to"], found["data"], salt, crypt.unprotect(key)
    except (KeyError, TypeError, ValueError, binascii.Error):
        pass
    raise OffsiteProblem("{} is damaged. Delete it and set this up again".format(_path()))


# ---- making one
def _collect(copy, data, space, top):
    """Put what belongs in one file in a folder. Return whether there is anything."""
    if os.path.isdir(data) and backup._checked(data):
        made, _held = backup.back_up(data, top, space or None)
        os.rename(made, os.path.join(top, "backup"))
    if not space:
        log = os.path.join(spaces.home(), "nova_tasks.db")
        settings = os.path.join(top, "settings")
        os.mkdir(settings)
        if os.path.exists(log):
            backup._copy_log(log, os.path.join(settings, "nova_tasks.db"))
        for name in SETTINGS:
            if os.path.exists(os.path.join(spaces.home(), name)):
                backup._write(settings, name, backup._read(os.path.join(spaces.home(), name)))
    return bool(os.listdir(top))


def make(copy):
    """Make one encrypted file for each space, and one for the rest. Return their paths."""
    to, data, salt, key = _set_up(copy)
    if not os.path.isdir(to):
        raise OffsiteProblem("{} is not there. If it is on another drive, connect it".format(to))
    places = {"": _place(copy, data, to),
              **{name: own for name, (own, _folders) in spaces.load().items()}}
    made, wrong = [], []
    for space, place in places.items():
        try:
            path = _make_one(copy, place, space, to, salt, key)
        except (RuntimeError, OSError, sqlite3.DatabaseError) as exc:
            wrong.append("{}: {}".format(space or "no space", exc))  # the others still count
        else:
            made += [path] if path else []
    if wrong:
        raise OffsiteProblem("{} of {} backups failed. {}".format(
            len(wrong), len(places), "; ".join(wrong)))
    return made


def _make_one(copy, place, space, to, salt, key):
    with tempfile.TemporaryDirectory(prefix="nova-offsite-") as top:
        if not _collect(copy, place, space, top):
            return None
        packed = _packed(top)
    path = os.path.join(to, "nova-{}{}-{}{}".format(
        copy, "-" + space if space else "", time.strftime("%Y%m%d-%H%M%S"), ENDING))
    staged = path + ".partial"
    try:
        durable.write_new(staged, seal(key, salt, packed))
        if unseal(backup._read(staged), key) != packed:
            raise OffsiteProblem("the file could not be read back, so it was not kept")
        durable.move_new(staged, path)
    finally:
        if os.path.exists(staged):
            durable.remove(staged)
    return path


# ---- reading one
def open_it(path, to, password):
    """Decrypt a file into the new folder ``to``. Return ``(copy, space)`` of its backup."""
    data = unseal(backup._read(path), password=password)
    if os.path.lexists(to):
        raise OffsiteProblem("{} already exists. Name a new folder, so that nothing is "
                             "overwritten".format(os.path.abspath(to)))
    with backup._new_folder(to) as staged:
        _unpack(data, staged)
    inside = os.path.join(to, "backup")
    if not os.path.isdir(inside):
        return None, None
    _made, space, copy, _files = backup._listed(inside)
    return copy, space


def check(path, password):
    """Open a file in a throwaway folder and restore its backup there. Return what it holds."""
    with tempfile.TemporaryDirectory(prefix="nova-offsite-") as top:
        opened = os.path.join(top, "opened")
        copy, space = open_it(path, opened, password)
        held = []
        if copy:
            with spaces.using(copy):
                _made, held = backup.restore(os.path.join(opened, "backup"),
                                             os.path.join(top, "data"), space)
        settings = os.path.join(opened, "settings")
        return held + (["settings"] if os.path.isdir(settings) and os.listdir(settings) else [])


# ---- the schedule
def task_name(copy):
    return "NOVA encrypted backup ({})".format(copy)


def task(copy, at):
    """What Windows is told. It runs as you, only while you are signed in, without a window."""
    program = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return TASK.format(
        about=escape("Makes NOVA's encrypted backup of the {} copy.".format(copy)), at=at,
        program=escape(program if os.path.exists(program) else sys.executable),
        arguments=escape("-m nova_intelligence.offsite run --env " + copy),
        folder=escape(os.path.dirname(releases.CODE)))


def _schtasks(*args):
    root = os.environ.get("SystemRoot", r"C:\Windows")
    done = subprocess.run([os.path.join(root, "System32", "schtasks.exe"), *args],
                          env={"SystemRoot": root}, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=TASK_SECONDS)
    if done.returncode:
        raise OffsiteProblem("Windows did not accept that: {}".format(
            visible(done.stdout.decode("oem", "replace").strip())))


def schedule(copy, at):
    if not AT.fullmatch(at):
        raise OffsiteProblem("give the time as hours and minutes, such as 19:00")
    if releases.running():  # that folder's release may be replaced, and this one stays
        raise OffsiteProblem("run this in NOVA's project folder")
    _set_up(copy)
    with tempfile.TemporaryDirectory() as top:
        path = os.path.join(top, "task.xml")
        with open(path, "w", encoding="utf-16") as file:
            file.write(task(copy, at))
        _schtasks("/Create", "/TN", task_name(copy), "/XML", path)


# ---- the command
def _new_password():
    print("Choose a password for these backups, with at least {} characters. Without it nobody "
          "can open them, not even you, so keep it somewhere other than this computer.".format(
              MIN_LENGTH))
    password = getpass.getpass("New backup password (hidden): ")
    if getpass.getpass("The same again (hidden): ") != password:
        raise OffsiteProblem("the two were not the same, so nothing was set up")
    return password


def _do(args):
    if args.command == "setup":
        if args.env != spaces.DEVELOPMENT and args.data is not None:
            raise OffsiteProblem("the {} copy has its own data folder, so leave out "
                                 "--data".format(args.env))
        if set_up(args.env, args.to, _new_password(), args.data):
            print("That folder is on the same drive as NOVA's data. Unless something copies it "
                  "elsewhere, such as Google Drive, you lose both if the drive fails.")
        print("Set up. Next: python -m nova_intelligence.offsite run --env {}".format(args.env))
    elif args.command == "run":
        for path in make(args.env):
            print("Made {}".format(visible(path)))
        print("Read back and decrypted. Older files were kept.")
    elif args.command == "schedule":
        schedule(args.env, args.at)
        print("Windows will make this backup every day at {}, or once you are back if the "
              "computer was off.".format(args.at))
    elif args.command == "unschedule":
        _schtasks("/Delete", "/TN", task_name(args.env), "/F")
        print("The schedule is gone. Your backups are still there.")
    else:
        password = getpass.getpass("Backup password (hidden): ")
        if args.command == "check":
            print("It opened and passed its check. It holds: {}.".format(
                ", ".join(check(args.file, password))))
            return 0
        copy, space = open_it(args.file, args.to, password)
        print("Opened in {}. It is no longer encrypted there.".format(
            visible(os.path.abspath(args.to))))
        if copy:
            print("To use the data, add {}--restore \"{}\" to: python -m nova_intelligence".format(
                "{}{}".format("--env {} ".format(copy) if copy != spaces.DEVELOPMENT else
                              "" if space else "--data NEW_FOLDER ",
                              "--space {} ".format(space) if space else ""),
                visible(os.path.join(os.path.abspath(args.to), "backup"))))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m nova_intelligence.offsite",
                                     description="Make encrypted backups of NOVA's data in a "
                                                 "folder off this computer.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("setup", "choose the folder and the password"),
                       ("run", "make the backups now"),
                       ("schedule", "have Windows make them every day"),
                       ("unschedule", "stop that")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--env", choices=spaces.COPIES, default=spaces.DEVELOPMENT)
        if name == "setup":
            command.add_argument("--to", required=True, metavar="FOLDER")
            command.add_argument("--data", metavar="FOLDER",
                                 help="development's data (default: the current folder)")
        if name == "schedule":
            command.add_argument("--at", required=True, metavar="HH:MM")
    for name, text in (("check", "prove that a file opens and can be restored"),
                       ("open", "decrypt a file into a new folder")):
        command = commands.add_parser(name, help=text)
        command.add_argument("file")
        if name == "open":
            command.add_argument("--to", required=True, metavar="NEW_FOLDER")
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            releases.hand_over(args.env, argv, "nova_intelligence.offsite")
        with spaces.using(getattr(args, "env", None)):
            return command_log.recorded("offsite-" + args.command, None, lambda: _do(args))
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.")
        return 1
    except (RuntimeError, ToolRefused, OSError, sqlite3.DatabaseError, zipfile.BadZipFile,
            subprocess.SubprocessError) as exc:
        print("error: {}".format(visible(str(exc))), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
