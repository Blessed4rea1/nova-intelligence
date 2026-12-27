"""Tools: actions NOVA can take, each behind its own permission.

A tool runs only if the authority's policy gives the requester ``tool:<name>``,
the input matches the tool's fixed fields and, unless the tool says it is
harmless, a person has just approved that exact action. Plain code decides all
of this. A model can ask for a tool but can't allow one.

An approval is not a token. The runner asks, then runs the same frozen request
once, so there is nothing to reuse, copy or change. Every call asks again.

These are rules for NOVA's own code, not a wall around it. A tool's code runs
inside NOVA with the same access NOVA has, so register only tools you trust.
"""

import re
import secrets
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, Optional

from .authority import ContextAuthority
from .contracts import ExecutionContext, ExecutionResult, Task, validate_time_limit
from .limited_run import LimitedRun
from .registry import RegistrySealedError
from .task_log import TaskLog, _size

PREFIX = "tool:"  # a tool's name in tasks, permissions and the log
NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
FIELD_TYPES = (str, int, bool)
MAX_INPUT_BYTES = 100_000
MAX_OUTPUT_BYTES = 1_000_000
APPROVAL_SECONDS = 300.0  # a later yes may be to something the person has forgotten


class ToolRefused(Exception):
    """A tool won't do this. Its message is shown to the requester, so it must hold
    nothing private."""


class Tool(ABC):
    """One action. Its settings are read once, when it is registered."""

    NAME = None
    DESCRIPTION = None  # shown to the person who approves it
    FIELDS = {}         # name -> str, int or bool. Every field must be given.
    # Set this to False only for a tool that changes nothing and sends nothing out.
    NEEDS_APPROVAL = True
    TIME_LIMIT = 30.0

    def check(self, args: dict) -> dict:
        """Look at the input before anyone is asked. Return the exact input to show
        and run, such as a file's real path, or raise ToolRefused. Change nothing."""
        return args

    def preview(self, args: dict) -> Optional[list]:
        """Lines that show a person what would happen, in place of the input. They must
        leave nothing out. None shows the input itself."""
        return None

    @abstractmethod
    def run(self, args: dict) -> Any:
        """Do it, and return JSON-compatible data. Raise ToolRefused to give a reason."""


@dataclass(frozen=True)
class _Entry:
    check: Callable
    preview: Callable
    run: Callable
    description: str
    fields: Mapping
    needs_approval: bool
    time_limit: float


class ToolRegistry:
    """The fixed list of tools. Nothing can be added once it is sealed."""

    def __init__(self):
        self._tools = {}
        self._sealed = False

    def seal(self):
        self._sealed = True

    @property
    def sealed(self):
        return self._sealed

    def register(self, tool):
        if self._sealed:
            raise RegistrySealedError("Tool registry is sealed")
        if not isinstance(tool, Tool):
            raise TypeError("Registered objects must implement Tool")
        if not isinstance(tool.NAME, str) or not NAME.fullmatch(tool.NAME):
            raise ValueError("Tool NAME must be lower-case letters, digits and _")
        name = PREFIX + tool.NAME
        if name in self._tools:
            raise ValueError("Tool already registered: {}".format(name))
        if not isinstance(tool.DESCRIPTION, str) or not tool.DESCRIPTION.strip():
            raise ValueError("A tool needs a DESCRIPTION")
        if not isinstance(tool.FIELDS, Mapping) or not all(
                isinstance(k, str) and NAME.fullmatch(k) and v in FIELD_TYPES
                for k, v in tool.FIELDS.items()):
            raise ValueError("FIELDS must map field names to str, int or bool")
        if not isinstance(tool.NEEDS_APPROVAL, bool):
            raise ValueError("NEEDS_APPROVAL must be True or False")
        self._tools[name] = _Entry(tool.check, tool.preview, tool.run, tool.DESCRIPTION,
                                   dict(tool.FIELDS), tool.NEEDS_APPROVAL,
                                   validate_time_limit(tool.TIME_LIMIT))
        return name

    def get(self, name):
        return self._tools.get(name)

    @property
    def names(self):
        return tuple(sorted(self._tools))


@dataclass(frozen=True)
class ApprovalRequest:
    """The exact action a person is asked to allow."""

    tool: str
    description: str
    args: Mapping
    principal: str
    task_id: str
    preview: Optional[tuple] = None  # shown in place of args, see Tool.preview

    def text(self):
        """All of it, for showing on a screen. Nothing is shortened. Line breaks,
        control characters and text-direction marks appear as codes, so the input
        can't disguise itself."""
        lines = ["{} wants to use {}".format(*map(repr, (self.principal, self.tool))),
                 "What it does: " + self.description,
                 "Task: {!r}".format(self.task_id)]
        if self.preview is None:
            lines += ["  {} = {!r}".format(k, v) for k, v in self.args.items()]
        else:
            lines += map(visible, self.preview)
        return "\n".join(lines)


def visible(line):
    """One line of text with everything that can't be seen written as a code."""
    kept = line.rstrip(" ")
    return "".join(c if c.isprintable() else "<U+{:04X}>".format(ord(c)) for c in kept
                   ) + "<space>" * (len(line) - len(kept))


def ask_at_terminal(request, read=input, write=print):
    """Ask the person at the keyboard. The code is new each time, so neither
    Enter nor text pasted beforehand can approve anything."""
    code = "{:04d}".format(secrets.randbelow(10_000))
    write(request.text())
    try:
        return read("Type {} to allow this once, or anything else to refuse: ".format(
            code)).strip() == code
    except EOFError:
        return False


class ToolRunner:
    """Runs registered tools for contexts issued by ``authority``.

    ``ask`` gets an ApprovalRequest and must return True to allow it. Any other
    answer, an error, or an answer after APPROVAL_SECONDS refuses. Without
    ``ask``, only tools that need no approval can run. Give it to the runner
    from application code, and never let an agent supply it.

    Every call is recorded in ``task_log`` as agent ``tool:<name>``, without its
    input or result. A call that can't be recorded does not run.

    A timeout stops the waiting, not the tool, which may still finish. Until it
    does, that tool is refused with TOOL_BUSY.
    """

    def __init__(self, registry, authority, task_log, ask=None):
        if not isinstance(registry, ToolRegistry):
            raise TypeError("registry must be a ToolRegistry")
        if not registry.sealed:
            raise ValueError("seal the tool registry first")
        if not isinstance(authority, ContextAuthority):
            raise TypeError("authority must be a ContextAuthority")
        if not isinstance(task_log, TaskLog):
            raise TypeError("task_log must be a TaskLog")
        if ask is not None and not callable(ask):
            raise TypeError("ask must be callable or None")
        self._registry, self._authority = registry, authority
        self._log, self._ask = task_log, ask
        self._overdue = {}  # tool -> abandoned calls that have not ended
        self._lock = threading.Lock()
        self._asking = threading.Lock()  # one question at a time, so answers can't mix

    @property
    def names(self):
        return self._registry.names

    def time_limit(self, name):
        return self._registry.get(name).time_limit

    def execute(self, task, context):
        """Run the tool named by ``task.agent`` (``tool:<name>``) with ``task.input``."""
        return self.run_step(task, context)[0]

    def run_step(self, task, context, link=None):
        """The same, for a workflow. Returns the result and the seconds spent waiting
        for a person. link is the step's place in the log (see TaskLog.started)."""
        waited = [0.0]
        return self._execute(task, context, link or {}, waited), waited[0]

    def _execute(self, task, context, link, waited):
        if not isinstance(task, Task):
            raise TypeError("task must be a Task")
        if not isinstance(context, ExecutionContext):
            raise TypeError("context must be an ExecutionContext")

        # Our own copy: what is checked and approved is what runs.
        task = Task(task.task_id, task.agent, task.input, {}, task.time_limit)
        verified = self._authority.verify(context)

        def refuse(code, message, missing=()):
            try:
                self._log.refused(task, context, verified, code, missing, link)
            except Exception as exc:
                message += " (not recorded: {})".format(type(exc).__name__)
            return _failure(task, code, message)

        if not verified:
            return refuse("CONTEXT_NOT_ISSUED",
                          "Execution context was not issued by the authority")
        entry = self._registry.get(task.agent)
        if entry is None:
            return refuse("TOOL_NOT_FOUND", "Requested tool is not registered")
        if task.agent not in context.permissions:
            return refuse("PERMISSION_DENIED", "Required permissions were not granted",
                          (task.agent,))
        args = dict(task.input)
        problem = _input_problem(entry.fields, args)
        if problem:
            return refuse("TOOL_INPUT_INVALID", problem)
        if self._busy(task.agent):
            return refuse(*BUSY)
        try:
            args = dict(entry.check(dict(args)))
            preview = entry.preview(dict(args)) if entry.needs_approval else None
            preview = None if preview is None else tuple(preview)
        except ToolRefused as exc:
            return refuse("TOOL_REFUSED", str(exc))
        except Exception:
            return refuse("TOOL_INPUT_INVALID", "The input could not be checked")
        problem = _input_problem(entry.fields, args)
        if problem:
            return refuse("TOOL_INPUT_INVALID", problem)

        if entry.needs_approval:
            asked = time.monotonic()
            try:
                refusal = self._refusal(ApprovalRequest(
                    task.agent, entry.description, MappingProxyType(dict(args)),
                    context.principal, task.task_id, preview))
            except BaseException:  # Ctrl+C at the question
                refuse("APPROVAL_FAILED", "The question was interrupted")
                raise
            waited[0] = time.monotonic() - asked
            if refusal:
                return refuse(*refusal)
            if self._busy(task.agent):  # it may have timed out during the question
                return refuse(*BUSY)

        limit = min(entry.time_limit, task.time_limit or entry.time_limit)
        try:
            run = self._log.started(
                task, context, verified, limit,
                {**link, "approval": "given" if entry.needs_approval else "not_needed"})
        except Exception as exc:
            return _failure(task, "TASK_LOG_UNAVAILABLE", "The tool was not run because it "
                            "could not be recorded ({})".format(type(exc).__name__))
        result = self._run_limited(entry, task, args, limit, run)
        try:
            self._log.finished(run, result)
        except Exception as exc:
            return _failure(task, "TASK_RESULT_NOT_RECORDED", "The tool ran, but its result "
                            "could not be recorded ({})".format(type(exc).__name__),
                            result.duration_ms)
        return result

    def _refusal(self, request):
        """Ask, and return why the tool may not run, or None if it may."""
        if self._ask is None:
            return "APPROVAL_UNAVAILABLE", "This tool needs approval and nobody can be asked"
        with self._asking:
            asked = time.monotonic()
            try:
                answer = self._ask(request)
            except Exception:
                return "APPROVAL_FAILED", "The approval question failed"
            waited = time.monotonic() - asked
        if answer is not True:
            return "APPROVAL_DENIED", "The action was not approved"
        if waited > APPROVAL_SECONDS:
            return "APPROVAL_EXPIRED", "The approval came too late, so nothing was run"
        return None

    def _run_limited(self, entry, task, args, limit, run):
        started = time.perf_counter()

        def elapsed():
            return (time.perf_counter() - started) * 1000

        def work():
            try:
                output = entry.run(args)
            except ToolRefused as exc:
                return _failure(task, "TOOL_REFUSED", str(exc), elapsed())
            except BaseException as exc:  # even sys.exit(). Its message may be private
                return _failure(task, "TOOL_FAILED", "The tool failed ({})".format(
                    type(exc).__name__), elapsed())
            try:
                result = ExecutionResult(task.task_id, task.agent, True, output,
                                         duration_ms=elapsed())
                size = _size(result.output)
            except Exception:
                size = None
            if size is None or size > MAX_OUTPUT_BYTES:
                return _failure(task, "TOOL_RESULT_INVALID", "The tool ran, but its result "
                                "is too large or not plain data", elapsed())
            return result

        def late(result):
            try:
                if result is not None:
                    self._log.finished(run, result, late=True)
            except Exception:
                pass  # the log may be closed, and the timeout is already recorded
            finally:
                self._count_overdue(task.agent, -1)

        call = LimitedRun(work, late)
        try:
            try:
                result = call.run(limit)
            except RuntimeError:  # its thread could not start
                return _failure(task, "TOOL_FAILED", "The tool could not be started")
            if result is None:
                return _failure(task, "TOOL_TIMEOUT", "The tool passed its time limit. It "
                                "may still finish", elapsed())
            return result
        finally:
            if call.abandoned:
                self._count_overdue(task.agent, 1)
            call.settle()

    def _busy(self, name):
        with self._lock:
            return self._overdue.get(name, 0) > 0

    def _count_overdue(self, name, change):
        with self._lock:
            self._overdue[name] = self._overdue.get(name, 0) + change


BUSY = "TOOL_BUSY", "The tool is still finishing a call that timed out"


def _failure(task, code, message, duration_ms=0.0):
    return ExecutionResult(task.task_id, task.agent, False, error_code=code,
                           error_message=message[:256], duration_ms=duration_ms)


def _input_problem(fields, args):
    if set(args) != set(fields):
        return "The tool needs exactly these fields: {}".format(
            ", ".join(sorted(fields)) or "none")
    for name, kind in fields.items():
        if type(args[name]) is not kind:  # so True is not a number
            return "{} must be {}".format(name, kind.__name__)
    size = _size(args)
    if size is None or size > MAX_INPUT_BYTES:
        return "The input is too large"
    return None
