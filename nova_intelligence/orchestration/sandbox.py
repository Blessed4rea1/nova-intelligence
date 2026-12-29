"""Runs Python code nobody has checked, cut off from the rest of the computer.

Windows does the cutting off, not rules in Python. The code gets a process of its
own in an AppContainer, the wall Windows puts around Store apps, with no
capabilities. So it can't use the network, open the user's files or settings, or
touch another program. A job object limits its memory and processor time, ends it
with NOVA and stops it starting another program. Graphics calls are switched off,
because an AppContainer can otherwise take a picture of the screen.

None of this is taken on trust. Before every run a check of our own goes in first
and tries to get out (see sandbox_check.py). Unless every attempt fails, nothing
is run. A fault in Windows itself could still let code out, and code can read
Windows' own files and most installed programs, though it has nowhere to send them.
"""

import ctypes
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass
from typing import Optional

from .files import is_link
from .tools import ToolRefused

HERE = os.path.dirname(os.path.abspath(__file__))
SECONDS = 10.0
CHECK_SECONDS = 30.0  # for NOVA's own check, so a busy computer doesn't fail it
MEMORY_BYTES = 256 << 20
OUTPUT_BYTES = 64 << 10
DISK_BYTES = 20 << 20  # looked at 20 times a second, so a fast writer can pass it
DISK_FILES = 1000
POLL_SECONDS = 0.05
CLOSE_TRIES = 20
STALE_SECONDS = 600  # far longer than any run, so an older folder was left by a kill
CHECK_PASSED = {"own_folder": True, "escaped": []}
# Parts of Python the code can't use here or doesn't need.
NOT_COPIED = {"site-packages", "test", "tests", "idlelib", "tkinter", "turtledemo",
              "ensurepip", "lib2to3", "distutils", "venv", "__pycache__", "ctypes"}
NOT_COPIED_DLLS = ("_ctypes", "libffi", "_ssl", "libssl", "_hashlib", "libcrypto", "_msi",
                   "winsound", "_tkinter", "tcl", "tk", "_test")


@dataclass(frozen=True)
class Outcome:
    output: bytes
    exit_code: int
    stopped: Optional[str]  # "time", "output" or "disk" if NOVA ended it


class Sandbox:
    """One use of the sandbox. ``root`` is a folder of NOVA's own on an NTFS disk.

        with Sandbox(root) as box:
            outcome = box.run("script.py", {"script.py": ..., "data.txt": ...})

    Entering it runs the escape check. Leaving it deletes everything.
    """

    def __init__(self, root):
        self._root = os.path.realpath(root)
        self._name = "nova-" + uuid.uuid4().hex
        self._home = os.path.join(self._root, self._name)
        self._registered = False

    def __enter__(self):
        if os.name != "nt" or sys.getwindowsversion() < (10, 0, 15063):
            raise ToolRefused("Code can only be run on Windows 10 or later")
        try:
            os.makedirs(self._root, exist_ok=True)
            with open(os.path.join(self._root, ".gitignore"), "w") as file:
                file.write("*\n")
            self._remove_stale()
            os.mkdir(self._home)
            _register(self._name)
            self._registered = True
            self._sid = _sid_text(self._name)
            self._python = os.path.join(self._home, "python")
            _copy_python(self._python)
            self._allow(self._python, "RX")
            self._check()
        except ToolRefused:
            self.close()
            raise
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self.close()
            raise ToolRefused("The sandbox could not be set up, so nothing was run ({})".format(
                type(exc).__name__))
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_error):
        self.close()

    def close(self):
        if self._registered:
            _unregister(self._name)
            self._registered = False
        # Windows, or a virus scanner, can hold a file for a moment after the code ends.
        # Whatever is still there after that is removed by a later run.
        for _ in range(CLOSE_TRIES):
            # rmtree removes a link itself and never what it leads to.
            shutil.rmtree(self._home, ignore_errors=True)
            if not os.path.exists(self._home):
                break
            time.sleep(0.25)

    def _remove_stale(self):
        for entry in os.scandir(self._root):
            if (entry.name.startswith("nova-") and not is_link(os.lstat(entry.path))
                    and time.time() - entry.stat().st_ctime > STALE_SECONDS):
                _unregister(entry.name)
                shutil.rmtree(entry.path, ignore_errors=True)

    def _allow(self, folder, rights):
        """Let this container, and no other, use a folder."""
        subprocess.run([_system("icacls.exe"), folder, "/grant",
                        "*{}:(OI)(CI)({})".format(self._sid, rights), "/Q"],
                       check=True, timeout=30, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       env={"SystemRoot": os.environ["SystemRoot"]},
                       creationflags=subprocess.CREATE_NO_WINDOW)

    def _check(self):
        """Send in our own code, which tries to get out. Refuse unless it can't."""
        private = os.path.join(self._home, "private.txt")
        with open(private, "w") as file:
            file.write("private")
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen(5)
            server.setblocking(False)
            with open(os.path.join(HERE, "sandbox_check.py"), "rb") as file:
                script = file.read()
            facts = {"private": private, "port": server.getsockname()[1],
                     "home": os.path.expanduser("~"),
                     "drives": [d for d in map("{}:\\".format, "ABDEFGHIJKLMNOPQRSTUVWXYZ")
                                if os.path.exists(d) and not _keeps_permissions(d)]}
            outcome = self.run("check.py", {
                "check.py": script, "facts.json": json.dumps(facts).encode("ascii")},
                CHECK_SECONDS)
            try:
                server.accept()[0].close()
                reached = True
            except BlockingIOError:
                reached = False
        try:
            found = json.loads(outcome.output)
        except ValueError:
            found = None
        with open(private) as file:
            changed = file.read() != "private"
        if outcome.stopped == "time" and not (reached or changed):
            raise ToolRefused("The sandbox's escape check took too long, so nothing was run. "
                              "Try again when the computer is less busy")
        if (outcome.stopped or outcome.exit_code or found != CHECK_PASSED or reached
                or changed):
            raise ToolRefused("The sandbox did not pass its own escape check on this "
                              "computer, so nothing was run: {}".format(
                                  ascii(outcome.output[:120])))

    def run(self, script, files, seconds=None):
        """Run one of ``files`` (name -> bytes) in a new folder that holds them all."""
        work = os.path.join(self._home, "work-" + uuid.uuid4().hex[:8])
        os.mkdir(work)
        for name, data in files.items():
            with open(os.path.join(work, name), "xb") as file:
                file.write(data)
        self._allow(work, "M")
        python = os.path.join(self._python, "python.exe")
        watched = [work, _container_folder(self._sid)]
        return _launch(self._name, [python, "-I", "-S", "-B", os.path.join(work, script)],
                       work, watched, seconds or SECONDS)


def _system(name):
    return os.path.join(os.environ["SystemRoot"], "System32", name)


def _copy_python(target):
    """Copy this Python. The user's own copy is never opened to the container."""
    source = sys.base_prefix
    os.mkdir(target)
    for name in os.listdir(source):
        if name.lower() == "python.exe" or name.lower().endswith(".dll"):
            shutil.copy(os.path.join(source, name), target)

    def unwanted(_folder, names):
        return [n for n in names if n in NOT_COPIED or n.lower().startswith(NOT_COPIED_DLLS)
                and n.lower().endswith((".dll", ".pyd")) or n.lower().endswith(
                    (".pdb", "_d.pyd", "_d.dll", ".ico", ".cat"))]

    for folder in ("DLLs", "Lib"):
        shutil.copytree(os.path.join(source, folder), os.path.join(target, folder),
                        ignore=unwanted)


def _too_much(folders):
    """Whether the code has written more than it may. Links are not followed."""
    size = count = 0
    folders = [f for f in folders if f]
    while folders:
        try:
            with os.scandir(folders.pop()) as entries:
                for entry in entries:
                    count += 1
                    # Not entry.stat(): it gives an old size while a file is still open.
                    info = os.lstat(entry.path)
                    if stat.S_ISDIR(info.st_mode) and not is_link(info):
                        folders.append(entry.path)
                    else:
                        size += info.st_size
                    if size > DISK_BYTES or count > DISK_FILES:
                        return True
        except OSError:
            pass  # it was deleted meanwhile
    return False


# ---- Windows ----

class _StartupInfo(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("reserved", wintypes.LPWSTR),
                ("desktop", wintypes.LPWSTR), ("title", wintypes.LPWSTR),
                ("sizes", wintypes.DWORD * 7), ("flags", wintypes.DWORD),
                ("show", wintypes.WORD), ("cb2", wintypes.WORD),
                ("reserved2", ctypes.c_void_p), ("stdin", wintypes.HANDLE),
                ("stdout", wintypes.HANDLE), ("stderr", wintypes.HANDLE),
                ("attributes", ctypes.c_void_p)]


class _ProcessInfo(ctypes.Structure):
    _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE),
                ("process_id", wintypes.DWORD), ("thread_id", wintypes.DWORD)]


class _Capabilities(ctypes.Structure):
    _fields_ = [("sid", ctypes.c_void_p), ("list", ctypes.c_void_p),
                ("count", wintypes.DWORD), ("reserved", wintypes.DWORD)]


class _JobLimits(ctypes.Structure):
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                ("flags", wintypes.DWORD), ("min_set", ctypes.c_size_t),
                ("max_set", ctypes.c_size_t), ("processes", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                ("scheduling", wintypes.DWORD), ("io", ctypes.c_uint64 * 6),
                ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                ("peaks", ctypes.c_size_t * 2)]


# Job limits: active processes, job time, process memory, no error
# window after a crash, and end everything when NOVA's handle closes, even if it is killed.
JOB_FLAGS = 0x8 | 0x4 | 0x100 | 0x400 | 0x2000
ALL_UI_LIMITS = 0xFF
NO_GRAPHICS = 1 << 28
NO_PROGRAMS = 1
SUSPENDED, DETACHED, UNICODE_ENV, EXTENDED = 0x4, 0x8, 0x400, 0x80000


def _api():
    """The Windows functions used here, each raising OSError when it fails."""
    if _api.cache:
        return _api.cache
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    userenv = ctypes.WinDLL("userenv")
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    pointer, text, size = ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_size_t
    handle, dword, flag = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL

    def worked(result, _function, _args):
        if not result:
            raise ctypes.WinError(ctypes.get_last_error())
        return result

    def add(library, name, result, args, check=worked):
        function = getattr(library, name)
        function.restype, function.argtypes = result, args
        if check:
            function.errcheck = check
        _api.cache[name] = function

    add(kernel, "CreateJobObjectW", handle, [pointer, text])
    add(kernel, "SetInformationJobObject", flag, [handle, ctypes.c_int, pointer, dword])
    add(kernel, "AssignProcessToJobObject", flag, [handle, handle])
    add(kernel, "TerminateJobObject", flag, [handle, wintypes.UINT])
    add(kernel, "QueryInformationJobObject", flag,
        [handle, ctypes.c_int, pointer, dword, pointer], None)
    add(kernel, "OpenProcess", handle, [dword, flag, dword], None)
    add(kernel, "InitializeProcThreadAttributeList", flag, [pointer, dword, dword, pointer], None)
    add(kernel, "UpdateProcThreadAttribute", flag,
        [pointer, dword, size, pointer, size, pointer, pointer])
    add(kernel, "CreateProcessW", flag, [text, wintypes.LPWSTR, pointer, pointer, flag, dword,
                                         pointer, text, pointer, pointer])
    add(kernel, "GetProcessMitigationPolicy", flag, [handle, ctypes.c_int, pointer, size])
    add(kernel, "IsProcessInJob", flag, [handle, handle, pointer])
    add(kernel, "TerminateProcess", flag, [handle, wintypes.UINT], None)
    add(kernel, "ResumeThread", dword, [handle], None)
    add(kernel, "WaitForSingleObject", dword, [handle, dword], None)
    add(kernel, "GetExitCodeProcess", flag, [handle, pointer])
    add(kernel, "CloseHandle", flag, [handle])
    add(kernel, "LocalFree", pointer, [pointer], None)
    add(kernel, "GetVolumeInformationW", flag,
        [text, pointer, dword, pointer, pointer, pointer, pointer, dword], None)
    add(advapi, "OpenProcessToken", flag, [handle, dword, pointer])
    add(advapi, "GetTokenInformation", flag, [handle, ctypes.c_int, pointer, dword, pointer])
    add(advapi, "ConvertSidToStringSidW", flag, [pointer, pointer])
    add(advapi, "ConvertStringSidToSidW", flag, [text, pointer])
    add(advapi, "CreateRestrictedToken", flag,
        [handle, dword, dword, pointer, dword, pointer, dword, pointer, pointer])
    add(advapi, "SetTokenInformation", flag, [handle, ctypes.c_int, pointer, dword])
    add(advapi, "CreateProcessAsUserW", flag, [
        handle, text, wintypes.LPWSTR, pointer, pointer, flag, dword, pointer, text, pointer,
        pointer])
    add(advapi, "FreeSid", pointer, [pointer], None)
    # These return an HRESULT, which ctypes turns into OSError.
    result = ctypes.HRESULT
    add(userenv, "CreateAppContainerProfile", result,
        [text, text, text, pointer, dword, pointer], None)
    add(userenv, "DeleteAppContainerProfile", result, [text], None)
    add(userenv, "DeriveAppContainerSidFromAppContainerName", result, [text, pointer], None)
    add(userenv, "GetAppContainerFolderPath", result, [text, pointer], None)
    return _api.cache


_api.cache = {}


def _register(name):
    """Windows needs a container registered for the user first. No admin rights needed."""
    sid = ctypes.c_void_p()
    _api()["CreateAppContainerProfile"](name, "NOVA sandbox", "Runs code NOVA is testing",
                                        None, 0, ctypes.byref(sid))
    _api()["FreeSid"](sid)


def _unregister(name):
    try:
        _api()["DeleteAppContainerProfile"](name)
    except OSError:
        pass  # it holds nothing private, and the name is never used again


def _sid(name):
    sid = ctypes.c_void_p()
    _api()["DeriveAppContainerSidFromAppContainerName"](name, ctypes.byref(sid))
    return sid


def _sid_text(name):
    sid, text = _sid(name), wintypes.LPWSTR()
    try:
        _api()["ConvertSidToStringSidW"](sid, ctypes.byref(text))
        return text.value
    finally:
        _api()["LocalFree"](text)
        _api()["FreeSid"](sid)


def _container_folder(sid_text):
    """The folder Windows itself gives the container, which the code can also write to."""
    path = wintypes.LPWSTR()
    _api()["GetAppContainerFolderPath"](sid_text, ctypes.byref(path))
    try:
        return path.value
    finally:
        ctypes.windll.ole32.CoTaskMemFree(path)


def _keeps_permissions(drive):
    flags = wintypes.DWORD()
    return bool(_api()["GetVolumeInformationW"](drive, None, 0, None, None, ctypes.byref(flags),
                                                None, 0) and flags.value & 0x8)


def _confirm(process, job):
    """Ask Windows whether a process that has not started yet is really shut in."""
    api, value = _api(), wintypes.DWORD()
    size = wintypes.DWORD()
    api["GetProcessMitigationPolicy"](process, 4, ctypes.byref(value), 4)
    no_graphics = value.value & 1
    inside = wintypes.BOOL()
    api["IsProcessInJob"](process, job, ctypes.byref(inside))
    token = wintypes.HANDLE()
    api["OpenProcessToken"](process, 0x8, ctypes.byref(token))
    try:
        container = wintypes.DWORD()
        api["GetTokenInformation"](token, 29, ctypes.byref(container), 4, ctypes.byref(size))
        capabilities = (ctypes.c_byte * 1024)()
        api["GetTokenInformation"](token, 30, capabilities, 1024, ctypes.byref(size))
        count = wintypes.DWORD.from_buffer(capabilities).value
    finally:
        api["CloseHandle"](token)
    if not (no_graphics and inside.value and container.value) or count:
        raise ToolRefused("Windows did not shut the code in, so it was not run")


def environment(values):
    """The block of variables a new process gets. Windows wants them in order."""
    ordered = sorted(values.items(), key=lambda item: item[0].upper())
    return ctypes.create_unicode_buffer("".join("{}={}\0".format(*v) for v in ordered) + "\0")


def attribute_list(attributes):
    """Extra rules for a new process. The values must outlive the returned buffer."""
    api, size = _api(), ctypes.c_size_t()
    api["InitializeProcThreadAttributeList"](None, len(attributes), 0, ctypes.byref(size))
    listed = ctypes.create_string_buffer(size.value)
    if not api["InitializeProcThreadAttributeList"](listed, len(attributes), 0,
                                                    ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    for number, value in attributes:
        api["UpdateProcThreadAttribute"](listed, 0, number, ctypes.byref(value),
                                         ctypes.sizeof(value), None, None)
    return listed


def follow(info, job, reader, seconds, watched=()):
    """Let a suspended process run, collect what it prints and end it at its limits."""
    api, collected, stopped = _api(), bytearray(), []

    def collect():
        while True:
            data = os.read(reader, 65536)
            if not data:
                return
            collected.extend(data[:OUTPUT_BYTES - len(collected)])
            if len(collected) >= OUTPUT_BYTES and not stopped:
                stopped.append("output")

    collector = threading.Thread(target=collect, daemon=True)
    collector.start()
    deadline = time.monotonic() + seconds
    api["ResumeThread"](info.thread)
    while api["WaitForSingleObject"](info.process, int(POLL_SECONDS * 1000)) != 0:
        if time.monotonic() > deadline:
            stopped.append("time")
        elif _too_much(watched):
            stopped.append("disk")
        if stopped:
            break
    api["TerminateJobObject"](job, 1)
    api["WaitForSingleObject"](info.process, 5000)
    collector.join(5)
    code = wintypes.DWORD()
    api["GetExitCodeProcess"](info.process, ctypes.byref(code))
    return Outcome(bytes(collected), code.value, stopped[0] if stopped else None)


def _launch(name, command, folder, watched, seconds):
    import msvcrt

    api, byref, sizeof = _api(), ctypes.byref, ctypes.sizeof
    sid, info = _sid(name), _ProcessInfo()
    job = api["CreateJobObjectW"](None, None)
    reader, writer = os.pipe()
    null = os.open(os.devnull, os.O_RDWR)
    try:
        limits = _JobLimits(job_time=int(seconds * 1e7), flags=JOB_FLAGS, processes=1,
                            process_memory=MEMORY_BYTES)
        api["SetInformationJobObject"](job, 9, byref(limits), sizeof(limits))
        api["SetInformationJobObject"](job, 4, byref(wintypes.DWORD(ALL_UI_LIMITS)), 4)

        handles = (wintypes.HANDLE * 2)(msvcrt.get_osfhandle(writer), msvcrt.get_osfhandle(null))
        for handle in handles:
            os.set_handle_inheritable(handle, True)
        attributes = [(0x20009, _Capabilities(sid.value, None, 0, 0)),  # the container
                      (0x20002, handles),                               # all it may inherit
                      (0x2000D, (wintypes.HANDLE * 1)(job)),
                      (0x2000E, wintypes.DWORD(NO_PROGRAMS)),
                      (0x20007, ctypes.c_uint64(NO_GRAPHICS))]
        listed = attribute_list(attributes)
        start = _StartupInfo(cb=sizeof(_StartupInfo), flags=0x100, stdin=handles[1],
                             stdout=handles[0], stderr=handles[1],
                             attributes=ctypes.addressof(listed))
        # Only this. NOVA's own environment may hold keys.
        env = {"LOCALAPPDATA": folder, "SystemRoot": os.environ["SystemRoot"],
               "TEMP": folder, "TMP": folder}
        api["CreateProcessW"](
            command[0], ctypes.create_unicode_buffer(subprocess.list2cmdline(command)), None,
            None, True, SUSPENDED | DETACHED | UNICODE_ENV | EXTENDED, environment(env), folder,
            byref(start), byref(info))
        os.close(writer)
        writer = None
        _confirm(info.process, job)
        return follow(info, job, reader, seconds, watched)
    finally:
        # Closing the job ends the process too, but only if it ever got into the job.
        if info.process:
            api["TerminateProcess"](info.process, 1)
        for handle in (job, info.thread, info.process):
            if handle:
                api["CloseHandle"](handle)
        for descriptor in (reader, writer, null):
            if descriptor is not None:
                os.close(descriptor)
        api["FreeSid"](sid)
