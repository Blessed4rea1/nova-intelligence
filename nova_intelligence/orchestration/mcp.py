"""Talks to one MCP program on this computer: starts it, lists its tools, uses one, ends it.

MCP is a standard way for AI programs to use tools made by others. Only the part NOVA
needs is here: the "stdio" transport and tools. Both ways of opening are supported,
the one since 2026-07-28 (every request says its version) and the older handshake.

The program is NOT cut off from the computer: it can do whatever the user can. NOVA
gives it none of its own environment, offers it nothing in return, limits its time and
output, and ends it together with every program it started.
"""

import contextlib
import ctypes
import json
import os
import queue
import re
import subprocess
import threading
import time

from .sandbox import _api, _JobLimits
from .tools import ToolRefused

SECONDS = 60.0         # for everything, from start to answer
PROBE_SECONDS = 5.0    # older programs may not answer the newer opening at all
CLOSE_SECONDS = 2.0
END_SECONDS = 5.0      # Windows needs a moment to end programs, not this long
MAX_OUTPUT_BYTES = 2_000_000
MAX_TOOLS = 100
MAX_TOOLS_BYTES = 90_000
MODERN, LEGACY = "2026-07-28", ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
WRONG_VERSION = -32022
CLIENT = {"name": "nova-intelligence", "version": "1"}
TOOL_NAME = re.compile(r"[A-Za-z0-9_./-]{1,128}")
SUSPENDED, NO_WINDOW, END_WITH_NOVA = 0x4, 0x08000000, 0x2000
CAN_WAIT = 0x100000
# What a program needs to run at all. NOVA's own environment may hold keys.
ENVIRONMENT = ("APPDATA", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "PATH",
               "PROCESSOR_ARCHITECTURE", "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "USERNAME",
               "USERPROFILE")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def check_tools(tools):
    """Return a program's tools sorted by name, or refuse them all if one is odd."""
    fine = isinstance(tools, list) and len(tools) <= MAX_TOOLS and all(
        isinstance(t, dict) and isinstance(t.get("name"), str) and TOOL_NAME.fullmatch(t["name"])
        and isinstance(t.get("description", ""), str) and isinstance(t.get("inputSchema"), dict)
        and isinstance(t["inputSchema"].get("properties", {}), dict)
        and isinstance(t["inputSchema"].get("required", []), list)
        and all(isinstance(n, str) for n in t["inputSchema"].get("required", []))
        for t in tools)
    if not fine or len({t["name"].lower() for t in tools}) != len(tools):
        raise ToolRefused("The program describes its tools in a way NOVA can't check")
    if not tools:
        raise ToolRefused("The program has no tools")
    if len(canonical(tools)) > MAX_TOOLS_BYTES:
        raise ToolRefused("The program has more tools than anyone could review")
    return sorted(tools, key=lambda t: t["name"])


class Session:
    """One run of a program.

        with Session(command, folder) as session:
            session.tools()
            session.call(name, arguments)
    """

    def __init__(self, command, folder):
        self._command, self._folder = command, folder
        self._process = self._job = None
        self._lines = queue.Queue()
        self._lock = threading.Lock()
        self._late = self._too_much = False
        self._modern, self._last_id = True, 0

    # ---- the process ----

    def __enter__(self):
        if os.name != "nt":
            raise ToolRefused("Programs can only be used on Windows")
        try:
            self._start()
            self._timer = threading.Timer(SECONDS, self._time_up)
            self._timer.daemon = True
            self._timer.start()
            self._open()
        except OSError as exc:
            self._close()
            raise ToolRefused("The program could not be started ({})".format(
                type(exc).__name__))
        except BaseException:
            self._close()
            raise
        return self

    def __exit__(self, *_error):
        with contextlib.suppress(OSError):
            self._process.stdin.close()  # asks it to end by itself
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._process.wait(CLOSE_SECONDS)
        self._close()

    def _start(self):
        api = _api()
        self._job = api["CreateJobObjectW"](None, None)
        limits = _JobLimits(flags=END_WITH_NOVA)
        api["SetInformationJobObject"](self._job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
        kept = {k: v for k, v in os.environ.items() if k.upper() in ENVIRONMENT}
        # It starts paused, so it can't start another program before the job holds it.
        self._process = subprocess.Popen(
            self._command, cwd=self._folder, env=kept, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=SUSPENDED | NO_WINDOW)
        handle = ctypes.c_void_p(int(self._process._handle))
        api["AssignProcessToJobObject"](self._job, handle)
        if ctypes.WinDLL("ntdll").NtResumeProcess(handle) != 0:
            raise OSError("the program can't be resumed")
        threading.Thread(target=self._read, args=(self._process.stdout,), daemon=True).start()

    def _time_up(self):
        self._late = True
        self._end()

    def _end(self):
        """End the program and everything it started, and wait until all of it is gone.

        Windows only begins to end them. Until it is done, they still hold their folder.
        """
        with self._lock:
            if self._job:
                api, until = _api(), time.monotonic() + END_SECONDS
                members = self._members()
                with contextlib.suppress(OSError):
                    api["TerminateJobObject"](self._job, 1)
                for member in members:
                    left = max(0, int((until - time.monotonic()) * 1000))
                    api["WaitForSingleObject"](member, left)
                    api["CloseHandle"](member)

    def _members(self):
        """A handle for each program in the job, only good for waiting."""
        found = (ctypes.c_size_t * 1025)()  # two 32-bit counts, then the ids
        _api()["QueryInformationJobObject"](self._job, 3, found, ctypes.sizeof(found), None)
        listed = found[0] >> 32
        handles = [_api()["OpenProcess"](CAN_WAIT, False, id) for id in found[1:1 + listed]]
        return [handle for handle in handles if handle]

    def _close(self):
        if getattr(self, "_timer", None):
            self._timer.cancel()
        self._end()
        with self._lock:
            if self._job:
                _api()["CloseHandle"](self._job)
                self._job = None
        if self._process:
            self._process.kill()  # in case it never got into the job
            self._process.wait()
            for stream in (self._process.stdin, self._process.stdout):
                with contextlib.suppress(OSError):
                    stream.close()

    def _read(self, stream):
        left = MAX_OUTPUT_BYTES
        try:
            while left > 0:
                line = stream.readline(left)
                if not line:
                    break
                left -= len(line)
                self._lines.put(line)
            else:
                self._too_much = True
        except (OSError, ValueError):
            pass  # it was ended
        self._lines.put(None)

    # ---- the messages ----

    def _send(self, message):
        data = json.dumps({"jsonrpc": "2.0", **message}).encode("ascii") + b"\n"
        try:
            self._process.stdin.write(data)
            self._process.stdin.flush()
        except (OSError, ValueError):
            self._stopped()

    def _stopped(self):
        if self._late:
            raise ToolRefused("The program was stopped after {:.0f} seconds".format(SECONDS))
        if self._too_much:
            raise ToolRefused("The program sent more than {:,} bytes, so it was stopped".format(
                MAX_OUTPUT_BYTES))
        raise ToolRefused("The program ended without an answer")

    def _receive(self, ids, seconds=None):
        """The next answer to one of our requests, or None after that many seconds."""
        until = None if seconds is None else time.monotonic() + seconds
        while True:
            try:
                line = self._lines.get(timeout=None if until is None
                                       else max(0.0, until - time.monotonic()))
            except queue.Empty:
                return None
            if line is None:
                self._lines.put(None)  # for whoever asks next
                self._stopped()
            try:
                message = json.loads(line)
            except (ValueError, RecursionError):
                continue  # some programs print other things as well
            if not isinstance(message, dict):
                continue
            if "method" in message:
                # Older programs may ask for something. NOVA has offered nothing.
                if not self._modern and "id" in message:
                    ping = message["method"] == "ping"
                    self._send({"id": message["id"], **({"result": {}} if ping else {
                        "error": {"code": -32601, "message": "Not supported"}})})
            elif type(message.get("id")) is int and message["id"] in ids:
                return message

    def _request(self, method, params=None):
        params = dict(params or {})
        if self._modern:
            params["_meta"] = {"io.modelcontextprotocol/protocolVersion": MODERN,
                               "io.modelcontextprotocol/clientInfo": CLIENT,
                               "io.modelcontextprotocol/clientCapabilities": {}}
        self._last_id += 1
        self._send({"id": self._last_id, "method": method, "params": params})
        return self._last_id

    def _result(self, id):
        found = self._receive({id}).get("result")
        if not isinstance(found, dict):  # its own message could be meant to mislead
            raise ToolRefused("The program reported an error")
        kind = found.get("resultType", "complete")
        if kind == "input_required":
            raise ToolRefused("The program asked for more information, which NOVA doesn't give")
        if kind != "complete":
            raise ToolRefused("The program gave an answer NOVA doesn't understand")
        return found

    def _open(self):
        probe = self._request("server/discover")
        found = self._receive({probe}, PROBE_SECONDS)
        if found is None or not self._is_modern(found):
            self._modern = False
            first = self._request("initialize", {
                "protocolVersion": LEGACY[0], "capabilities": {}, "clientInfo": CLIENT})
            # A newer program that was only slow to start still answers the probe first.
            waiting = {probe, first} if found is None else {first}
            found = self._receive(waiting)
            if found["id"] == probe and self._is_modern(found):
                self._modern = True
            else:
                if found["id"] == probe:
                    found = self._receive({first})
                result = found.get("result")
                if not isinstance(result, dict) or result.get("protocolVersion") not in LEGACY:
                    raise ToolRefused("The program uses a version of MCP that NOVA doesn't know")
                self._send({"method": "notifications/initialized"})

    @staticmethod
    def _is_modern(answer):
        result, error = answer.get("result"), answer.get("error")
        if isinstance(error, dict) and error.get("code") == WRONG_VERSION:
            raise ToolRefused("The program uses a version of MCP that NOVA doesn't know")
        if not isinstance(result, dict) or not isinstance(result.get("supportedVersions"), list):
            return False
        if MODERN not in result["supportedVersions"]:
            raise ToolRefused("The program uses a version of MCP that NOVA doesn't know")
        return True

    # ---- what NOVA uses ----

    def tools(self):
        """Every tool the program has now, checked and sorted by name."""
        found, params = [], {}
        while True:
            page = self._result(self._request("tools/list", params))
            if not isinstance(page.get("tools"), list):
                raise ToolRefused("The program describes its tools in a way NOVA can't check")
            found += page["tools"]
            following = page.get("nextCursor")
            if following is None or len(found) > MAX_TOOLS or not page["tools"]:
                return check_tools(found)
            params = {"cursor": following}

    def call(self, name, arguments):
        """Use a tool once. Returns its text and whether it says it worked."""
        try:
            found = self._result(self._request("tools/call", {
                "name": name, "arguments": arguments}))
            content = found.get("content", [])
            if not isinstance(content, list):
                raise ToolRefused("The program gave an answer NOVA doesn't understand")
        except ToolRefused as exc:  # it may have acted before that
            raise ToolRefused("{}. The tool may still have done something, so check before you "
                              "try again".format(exc))
        parts = [c["text"] if isinstance(c, dict) and isinstance(c.get("text"), str)
                 else "[something that is not text was left out]" for c in content]
        if not parts and "structuredContent" in found:
            parts = [json.dumps(found["structuredContent"], indent=1, ensure_ascii=False)]
        text = "\n".join(parts).encode("utf-8", "replace").decode("utf-8")
        return {"text": text, "worked": found.get("isError") is not True}
