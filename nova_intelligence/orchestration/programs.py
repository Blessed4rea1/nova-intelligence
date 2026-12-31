"""Which MCP programs NOVA may use, which of their tools a person has reviewed, and the
tools that start them.

The person lists programs in a settings file. NOVA only reads it, so no model, task or
program can add one. A program can be used only after its tools were shown in full and
accepted. The accepted text is kept, and a program whose tools or command differ from it
is refused until someone looks again.
"""

import json
import os
import re
import subprocess

from .changes import _write
from .mcp import SECONDS, Session, canonical, check_tools
from .task_guardian import SECRETS
from .tools import Tool, ToolRefused

MAX_FILE_BYTES = 1_000_000
MAX_SHOWN_CHARACTERS = 60_000
PROGRAM = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
TYPES = {"string": str, "boolean": bool, "integer": int, "number": (int, float),
         "array": list, "object": dict, "null": type(None)}
WARNING = "The program is not held back: it can do anything on this computer that you can."


def _load(path):
    """A JSON object from a file, or {} if there is no such file."""
    try:
        with open(path, "rb") as file:
            data = file.read(MAX_FILE_BYTES + 1)
        found = json.loads(data.decode("utf-8-sig")) if len(data) <= MAX_FILE_BYTES else None
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        found = None
    if not isinstance(found, dict):
        raise ToolRefused("{} can't be read. It must be a JSON file".format(path))
    return found


class Programs:
    """The two files, read once. So what a person approves is what runs, even if a file
    changes meanwhile."""

    def __init__(self, settings, reviewed):
        self.settings, self._reviewed_path = os.path.abspath(settings), os.path.abspath(reviewed)
        listed = _load(self.settings).get("mcpServers", {})
        if not isinstance(listed, dict):
            raise ToolRefused("mcpServers in {} must list programs by name".format(self.settings))
        self._listed = listed
        self._reviewed = _load(self._reviewed_path)

    @property
    def names(self):
        return sorted(self._listed)

    def entry(self, name):
        """The exact command and folder of a listed program."""
        found = self._listed.get(name)
        if found is None:
            raise ToolRefused("No program with that name is listed in {}".format(self.settings))

        def refuse(why):
            raise ToolRefused("Program {}: {}".format(ascii(name)[:40], why))
        if not PROGRAM.fullmatch(name):
            refuse("its name must be lower-case letters, digits, - and _")
        if not isinstance(found, dict) or set(found) - {"command", "args", "cwd", "type"}:
            refuse("only command, args and cwd can be set. NOVA passes no other settings on")
        if found.get("type", "stdio") != "stdio":
            refuse("only programs on this computer can be used")
        program, args = found.get("command"), found.get("args", [])
        folder = found.get("cwd", os.path.dirname(program) if isinstance(program, str) else "")
        if not isinstance(args, list) or not all(
                isinstance(t, str) and t.isprintable() for t in [program, folder, *args]):
            refuse("command, args and cwd must be plain text")
        # Not a .cmd or .bat file: Windows reads their input as more commands.
        if not program.lower().endswith(".exe"):
            refuse("command must be the full path of an .exe file")
        for path, exists in ((program, os.path.isfile), (folder, os.path.isdir)):
            # The text rules come first: looking at \\server\share contacts that server.
            if not re.match(r"[A-Za-z]:[\\/]", path) or not exists(path):
                refuse("{} is not a full path that exists".format(ascii(path)))
        if any(map(SECRETS.search, args)):
            refuse("args seem to hold a password or key, which NOVA doesn't pass on")
        return {"command": [program, *args], "folder": folder}

    def reviewed(self, name):
        """The accepted tools of a program, or refuse."""
        entry, record = self.entry(name), self._reviewed.get(name)
        if not isinstance(record, dict):
            raise ToolRefused("Its tools have not been reviewed. Use --connect {} first".format(
                name))
        if record.get("entry") != entry:
            raise ToolRefused("Its command has changed since you reviewed it. Use --connect "
                              "{}".format(name))
        return check_tools(record.get("tools"))

    def known(self, name):
        """The tools accepted before, whatever has changed since, or []."""
        try:
            return check_tools(self._reviewed[name]["tools"])
        except (KeyError, TypeError, ToolRefused):
            return []

    def accept(self, name, tools):
        # Read again, so a review of another program made meanwhile isn't lost.
        self._reviewed = {**_load(self._reviewed_path),
                          name: {"entry": self.entry(name), "tools": tools}}
        beside = "{}.{}.tmp".format(self._reviewed_path, os.getpid())
        try:
            _write(beside, json.dumps(self._reviewed, indent=1).encode("ascii"))
            os.replace(beside, self._reviewed_path)
        except OSError:
            raise ToolRefused("The review could not be saved")
        finally:
            if os.path.exists(beside):
                os.remove(beside)


def describe(tool):
    """Everything a program says about one tool."""
    rest = {k: v for k, v in tool.items() if k not in ("name", "description", "inputSchema")}
    return (["    " + line for line in tool.get("description", "").splitlines()]
            + ["    input: " + json.dumps(tool["inputSchema"], ensure_ascii=False)]
            + (["    also: " + json.dumps(rest, ensure_ascii=False)] if rest else []))


def for_model(tool):
    """One line about a tool, for the model that picks one. It copies the punctuation, so only
    a comma stands between two inputs, as in the JSON it must answer with."""
    schema = tool["inputSchema"]
    required = schema.get("required", [])
    fields = []
    for name, about in schema.get("properties", {}).items():
        about = about if isinstance(about, dict) else {}
        fields.append('"{}": {}{}{}'.format(
            name, about.get("type", "any"), "" if name in required else " (optional)",
            " ({})".format(about["description"]) if isinstance(about.get("description"), str)
            else ""))
    return "{}: {} INPUT: {{{}}}".format(
        tool["name"], " ".join(tool.get("description", "").split())[:300],
        " ".join(", ".join(fields).split())[:500])


def problem(schema, given):
    """What is plainly wrong with a tool's input, or None. The program checks the rest."""
    fields = schema.get("properties", {})
    missing = [n for n in schema.get("required", []) if n not in given]
    if missing:
        return "it needs {}, which your request doesn't seem to give".format(ascii(missing[0]))
    for name, value in given.items():
        if name not in fields:
            return "it has no input called {}".format(ascii(name)[:60])
        about = fields[name] if isinstance(fields[name], dict) else {}
        kinds = about.get("type", [])
        kinds = kinds if isinstance(kinds, list) else [kinds]
        kinds = [k for k in kinds if isinstance(k, str) and k in TYPES]
        if kinds and not any(isinstance(value, TYPES[k]) and (
                k == "boolean" or not isinstance(value, bool)) for k in kinds):
            return "{} must be {}".format(name, " or ".join(kinds))
        if isinstance(about.get("enum"), list) and value not in about["enum"]:
            return "{} must be one of {}".format(name, ascii(about["enum"])[:120])
    return None


def in_request(value, request):
    """Whether every text and number in a value stands in the request. An empty value
    never does: the model once chose to empty a file it was asked to delete."""
    if value in ("", [], {}) or isinstance(value, str) and not value.strip():
        return False
    if isinstance(value, dict):
        return all(in_request(k, request) and in_request(v, request) for k, v in value.items())
    if isinstance(value, list):
        return all(in_request(v, request) for v in value)
    if isinstance(value, str):
        return " ".join(value.lower().split()) in " ".join(request.lower().split())
    if isinstance(value, bool) or value is None:
        return False  # yes and no can be said in many ways
    return bool(re.search(r"(?<![\w.-]){}(?![\w]|[.,]\d)".format(re.escape(str(value))), request))


def only_asked(schema, given, request):
    """Leave out optional values the model made up. Refuse if it made up a needed one, such
    as which note to delete."""
    kept = {}
    for name, value in given.items():
        about = schema.get("properties", {}).get(name)
        choice = isinstance(value, bool) or isinstance(about, dict) and "enum" in about
        if in_request(value, request):
            kept[name] = value
        elif name in schema.get("required", []):
            if not choice:
                raise ToolRefused("Your request doesn't say what {} should be, so nothing was "
                                  "used. Give its value word for word".format(ascii(name)[:60]))
            kept[name] = value  # one of a few, and pointed out to the person
    return kept


class _ProgramTool(Tool):
    TIME_LIMIT = SECONDS + 15.0

    def __init__(self, programs):
        if not isinstance(programs, Programs):
            raise TypeError("programs must be a Programs")
        self._programs = programs

    def _session(self, name):
        entry = self._programs.entry(name)
        return Session(entry["command"], entry["folder"])

    def _runs(self, name):
        entry = self._programs.entry(name)
        return ["Program: " + name, "It runs: " + subprocess.list2cmdline(entry["command"]),
                "In folder: " + entry["folder"], WARNING]


class InspectProgram(_ProgramTool):
    """Starts a program and returns what it says its tools are. Uses none of them."""

    NAME = "inspect_program"
    DESCRIPTION = "Starts a program you listed and asks which tools it has. Uses none of them"
    FIELDS = {"program": str}

    def check(self, args):
        self._programs.entry(args["program"])
        return args

    def preview(self, args):
        return self._runs(args["program"])

    def run(self, args):
        with self._session(args["program"]) as session:
            tools = session.tools()
        try:
            same = canonical(self._programs.reviewed(args["program"])) == canonical(tools)
        except ToolRefused:
            same = False
        return {"tools": canonical(tools), "same": same}


class AcceptProgram(_ProgramTool):
    """Remembers a program's tools exactly as a person has just seen them."""

    NAME = "accept_program"
    DESCRIPTION = ("Lets NOVA offer these tools to its model. Using one still asks you each "
                   "time. The program wrote these descriptions, so they may not be true")
    FIELDS = {"program": str, "tools": str}

    def check(self, args):
        self._programs.entry(args["program"])
        if sum(map(len, self.preview(args))) > MAX_SHOWN_CHARACTERS:
            raise ToolRefused("The program has more tools than anyone could review")
        return args

    @staticmethod
    def _tools(args):
        return check_tools(json.loads(args["tools"]))

    def preview(self, args):
        before = {t["name"]: t for t in self._programs.known(args["program"])}
        lines = self._runs(args["program"])
        for tool in self._tools(args):
            old = before.pop(tool["name"], None)
            lines += ["", "TOOL {}{}".format(tool["name"], "" if old == tool else
                                             " (CHANGED)" if old else " (NEW)")] + describe(tool)
        return lines + ["TOOL {} (REMOVED)".format(name) for name in before]

    def run(self, args):
        tools = self._tools(args)
        self._programs.accept(args["program"], tools)
        return {"tools": [t["name"] for t in tools]}


class ReviewedTools(_ProgramTool):
    """Needs no approval: it reads NOVA's own record and starts nothing."""

    NAME = "reviewed_tools"
    DESCRIPTION = "Reads which tools of a program you have accepted"
    FIELDS = {"program": str}
    NEEDS_APPROVAL = False

    def run(self, args):
        return {"tools": [for_model(t) for t in self._programs.reviewed(args["program"])]}


class CallProgram(_ProgramTool):
    """Starts a program and uses one accepted tool once, if its tools are still the same.

    ``input`` is a JSON object. ``request`` is what the person asked for. It is not sent,
    and only used to find values that the model made up.
    """

    NAME = "call_program"
    DESCRIPTION = "Starts a program you listed and uses one of its tools, once"
    FIELDS = {"program": str, "tool": str, "input": str, "request": str}

    def _tool(self, args):
        tools = self._programs.reviewed(args["program"])
        found = next((t for t in tools if t["name"] == args["tool"]), None)
        if found is None:
            raise ToolRefused("You have accepted no tool with that name")
        return found

    def check(self, args):
        try:
            given = json.loads(args["input"])
        except (ValueError, RecursionError):
            given = None
        if not isinstance(given, dict):
            raise ToolRefused("The tool's input is not in the right form")
        schema = self._tool(args)["inputSchema"]
        given = only_asked(schema, given, args["request"])
        wrong = problem(schema, given)
        if wrong:
            raise ToolRefused("The tool can't be used like that: " + wrong)
        return {**args, "input": canonical(given)}

    def preview(self, args):
        lines = self._runs(args["program"]) + ["", "TOOL " + args["tool"]]
        lines += describe(self._tool(args)) + ["", "The exact input:"]
        given = json.loads(args["input"])
        for name, value in given.items():
            lines.append("  {} = {}".format(name, json.dumps(value, ensure_ascii=False)))
            if not in_request(value, args["request"]):
                lines.append("    ^ CHECK THIS: the model chose it. It isn't in your request")
        return lines + ([] if given else ["  (none)"])

    def run(self, args):
        reviewed = self._programs.reviewed(args["program"])
        with self._session(args["program"]) as session:
            if canonical(session.tools()) != canonical(reviewed):
                raise ToolRefused("The program's tools have changed since you reviewed them, so "
                                  "none was used. Look at them with --connect {}".format(
                                      args["program"]))
            return session.call(args["tool"], json.loads(args["input"]))
