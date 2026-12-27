r"""Runs one command from the fixed list in command_list.py on the real computer.

The list holds only commands that look. That isn't trusted alone, because a project's
own settings can tell Git to start other programs. So Windows also gets the process a
token of the lowest trust, with no privileges, and a job of one process. It can read
what the user can read, but can't change the user's files or settings, or start or stop
a program. Network paths such as \\server\share are hidden from it, because opening one can
offer that server the user's Windows login.

It is not cut off like the sandbox: it can read private files, and an ordinary
connection to the internet is not blocked. So run only the listed commands here, never
code or a command that someone else wrote.
"""

import ctypes
import os
import subprocess
from ctypes import wintypes

from .command_list import COMMANDS, GIT, GIT_VARIABLES, arguments, value_for
from .files import FileTool, is_link
from .sandbox import (EXTENDED, SUSPENDED, UNICODE_ENV, _api, _JobLimits, _ProcessInfo,
                      _StartupInfo, _system, attribute_list, environment, follow)
from .task_guardian import SECRETS
from .tools import ToolRefused

SECONDS = 20.0
MEMORY_BYTES = 512 << 20
# Job limits: one process, its memory, no error window, end with NOVA.
JOB_FLAGS = 0x8 | 0x100 | 0x400 | 0x2000
LOW_TRUST = "S-1-16-4096"
NO_PRIVILEGES = 0x1
NO_WINDOW = 0x08000000
# Every name that leads to a network path, and a device that doesn't exist.
NETWORK_NAMES = ("UNC", "MUP", "GLOBALROOT", "Global", "LanmanRedirector",
                 "WebDavRedirector")
NOWHERE = "\\Device\\NovaNothing"


class RunCommand(FileTool):
    """Runs one listed command, once a person has approved it. Git looks only at
    ``folder``, which comes from the application and never from a request."""

    NAME = "run_command"
    DESCRIPTION = ("Runs one command that only looks, on this computer. Windows stops it "
                   "changing your files or starting other programs")
    FIELDS = {"command": str, "value": str}

    def __init__(self, folder):
        super().__init__([folder])  # refuses folders that are too wide
        self._folder = self._folders[0]

    def check(self, args):
        if os.name != "nt":
            raise ToolRefused("Commands can only be run on Windows")
        name, value = args["command"], value_for(args["command"], args["value"])
        if value is None:
            raise ToolRefused("That is not one of NOVA's commands, or its value is not allowed")
        if COMMANDS[name].program == GIT:
            self._check_project()
        program_path(COMMANDS[name].program)
        return {"command": name, "value": value}

    def _check_project(self):
        # Only a real folder: a file or link here can lead Git somewhere else.
        try:
            info = os.lstat(os.path.join(self._folder, ".git"))
        except OSError:
            raise ToolRefused("{} is not the top folder of a Git project".format(self._folder))
        if is_link(info) or not os.path.isdir(os.path.join(self._folder, ".git")):
            raise ToolRefused("The project's .git is not an ordinary folder")

    def _command(self, args):
        name = args["command"]
        return [program_path(COMMANDS[name].program)] + arguments(
            name, args["value"], self._folder)

    def preview(self, args):
        return ["It shows " + COMMANDS[args["command"]].about + ".", "The exact command:",
                "  " + subprocess.list2cmdline(self._command(args))]

    def run(self, args):
        if COMMANDS[args["command"]].program == GIT:
            self._check_project()
        try:
            outcome = launch(self._command(args))
        except OSError as exc:
            raise ToolRefused("The command could not be started safely, so it was not run "
                              "({})".format(type(exc).__name__))
        if outcome.stopped == "time":
            raise ToolRefused("The command was stopped after {:.0f} seconds".format(SECONDS))
        text = outcome.output.decode("utf-8", "replace")
        text = "\n".join(line.rstrip() for line in text.splitlines()).strip("\n")
        if SECRETS.search(text):
            raise ToolRefused("The result seems to hold a password or key, so it is not shown")
        return {"output": text, "worked": outcome.exit_code == 0 or outcome.stopped == "output",
                "complete": outcome.stopped is None}


def program_path(program):
    """Where Windows or Git's installer put it. PATH and the project are never searched."""
    if program != GIT:
        return _system(r"WindowsPowerShell\v1.0\powershell.exe")
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\GitForWindows") as key:
            core = winreg.QueryValueEx(key, "LibexecPath")[0]
    except OSError:
        raise ToolRefused("Git for Windows is not installed for all users")
    # The program itself: the git.exe on PATH only starts this one.
    path = os.path.normpath(os.path.join(core, "..", "..", "bin", "git.exe"))
    if not os.path.isfile(path):
        raise ToolRefused("Git for Windows could not be found")
    return path


def _low_token():
    """A copy of NOVA's own token with the lowest trust and no privileges."""
    api, byref = _api(), ctypes.byref
    own, low, sid = wintypes.HANDLE(), wintypes.HANDLE(), ctypes.c_void_p()
    api["OpenProcessToken"](wintypes.HANDLE(-1), 0xF01FF, byref(own))
    try:
        api["CreateRestrictedToken"](own, NO_PRIVILEGES, 0, None, 0, None, 0, None, byref(low))
        api["ConvertStringSidToSidW"](LOW_TRUST, byref(sid))
        label = (ctypes.c_void_p * 2)(sid.value, 0x20)
        api["SetTokenInformation"](low, 25, byref(label), ctypes.sizeof(label))
        return low
    except OSError:
        if low:
            api["CloseHandle"](low)
        raise
    finally:
        api["CloseHandle"](own)
        api["LocalFree"](sid)


def _confirm(process, job):
    """Ask Windows whether a process that has not started yet is really held back."""
    api, byref = _api(), ctypes.byref
    inside, token, size = wintypes.BOOL(), wintypes.HANDLE(), wintypes.DWORD()
    api["IsProcessInJob"](process, job, byref(inside))
    api["OpenProcessToken"](process, 0x8, byref(token))
    text = wintypes.LPWSTR()
    try:
        label = (ctypes.c_void_p * 32)()
        api["GetTokenInformation"](token, 25, label, ctypes.sizeof(label), byref(size))
        api["ConvertSidToStringSidW"](label[0], byref(text))
        trust = text.value
    finally:
        api["LocalFree"](text)
        api["CloseHandle"](token)
    if trust != LOW_TRUST or not inside.value:
        raise ToolRefused("Windows did not hold the command back, so it was not run")


class _Text(ctypes.Structure):
    _fields_ = [("size", wintypes.USHORT), ("room", wintypes.USHORT),
                ("text", wintypes.LPWSTR)]

    def __init__(self, text):
        super().__init__(len(text) * 2, len(text) * 2 + 2, text)


class _ObjectName(ctypes.Structure):
    _fields_ = [("length", wintypes.ULONG), ("folder", wintypes.HANDLE),
                ("name", ctypes.POINTER(_Text)), ("flags", wintypes.ULONG),
                ("security", ctypes.c_void_p), ("quality", ctypes.c_void_p)]


def _hide_network(process, handles):
    """Give a process its own list of device names, in which network paths lead nowhere.
    Names that aren't in it, such as C:, are still found as usual. It lasts only while
    the handles added to ``handles`` stay open.

    Microsoft doesn't document this use of Windows, so any failure stops the command.
    """
    windows, byref = ctypes.WinDLL("ntdll"), ctypes.byref

    def call(function, *args):
        if function(*args) != 0:
            raise ToolRefused("Windows could not hide the network from the command, so it "
                              "was not run")

    def new(function, access, name, folder, *more):
        handle = wintypes.HANDLE()
        about = _ObjectName(ctypes.sizeof(_ObjectName), folder,
                            ctypes.pointer(_Text(name)) if name else None, 0x40, None, None)
        call(function, byref(handle), access, byref(about), *more)
        handles.append(handle)
        return handle

    names = new(windows.NtCreateDirectoryObject, 0xF000F, None, None)
    for name in NETWORK_NAMES:
        new(windows.NtCreateSymbolicLinkObject, 0xF0001, name, names, byref(_Text(NOWHERE)))
    call(windows.NtSetInformationProcess, wintypes.HANDLE(process), 23, byref(names),
         ctypes.sizeof(names))


def launch(command, seconds=None):
    import msvcrt

    api, byref, sizeof = _api(), ctypes.byref, ctypes.sizeof
    info, names = _ProcessInfo(), []
    token = _low_token()
    job = api["CreateJobObjectW"](None, None)
    reader, writer = os.pipe()
    null = os.open(os.devnull, os.O_RDWR)
    try:
        limits = _JobLimits(flags=JOB_FLAGS, processes=1, process_memory=MEMORY_BYTES)
        api["SetInformationJobObject"](job, 9, byref(limits), sizeof(limits))
        handles = (wintypes.HANDLE * 2)(msvcrt.get_osfhandle(writer), msvcrt.get_osfhandle(null))
        for handle in handles:
            os.set_handle_inheritable(handle, True)
        attributes = [(0x20002, handles), (0x2000D, (wintypes.HANDLE * 1)(job))]
        listed = attribute_list(attributes)
        start = _StartupInfo(cb=sizeof(_StartupInfo), flags=0x100, stdin=handles[1],
                             stdout=handles[0], stderr=handles[0],
                             attributes=ctypes.addressof(listed))
        # Only these. NOVA's own environment may hold keys, or settings for Git.
        kept = {name: os.environ[name] for name in ("SystemRoot", "USERPROFILE", "TEMP", "TMP")
                if name in os.environ}
        # Starting in System32 means a program planted in a project is never picked up.
        api["CreateProcessAsUserW"](
            token, command[0], ctypes.create_unicode_buffer(subprocess.list2cmdline(command)),
            None, None, True, SUSPENDED | UNICODE_ENV | EXTENDED | NO_WINDOW,
            environment({**kept, **GIT_VARIABLES}), _system(""), byref(start), byref(info))
        os.close(writer)
        writer = None
        _confirm(info.process, job)
        _hide_network(info.process, names)
        return follow(info, job, reader, seconds or SECONDS)
    finally:
        # Closing the job ends the process too, but only if it ever got into the job.
        if info.process:
            api["TerminateProcess"](info.process, 1)
        for handle in (job, info.thread, info.process, token, *names):
            if handle:
                api["CloseHandle"](handle)
        for descriptor in (reader, writer, null):
            if descriptor is not None:
                os.close(descriptor)
