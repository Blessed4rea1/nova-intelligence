"""Records the commands that are not tasks: --backup, --restore and --verify, each start of the
dashboard and each sign-in to it, and every command refused because of the two spaces.

They go in a task log of their own, next to spaces.json (each copy of NOVA has one), and not in the folder they are
about: a check must change nothing there, and a refused command may touch neither space.
Only the command, the space and the result are kept, never a path or any other text.

You need these commands most when something is broken, so they still work if they can't be
recorded. NOVA then says so.
"""
import contextlib
import os
import sys
import time
import uuid

from . import spaces
from .orchestration.authority import ContextAuthority
from .orchestration.contracts import ExecutionResult, Task
from .orchestration.task_log import TaskLog
from .orchestration.tools import visible

USER = "local-user"


def folder():
    return spaces.home()


def _open():
    os.makedirs(folder(), mode=0o700, exist_ok=True)
    return TaskLog(os.path.join(folder(), "nova_tasks.db"))


def _command(name, space):
    task = Task("command-" + uuid.uuid4().hex[:12],
                "command:" + name + (":" + space if space else ""), {}, {})
    return task, ContextAuthority({USER: []}).issue(USER)


def _missed(exc):
    print("This command could not be recorded: {}".format(visible(str(exc))), file=sys.stderr)


def refused(name, space, error="SPACE_REFUSED"):
    """Record a command that did not run, by default because of the rules for the spaces."""
    task, context = _command(name, space)
    try:
        with _open() as log:
            log.refused(task, context, True, error)
    except Exception as exc:
        _missed(exc)


def recorded(name, space, work):
    """Return ``work()``, an exit code, and record when it began and how it ended."""
    task, context = _command(name, space)
    with contextlib.ExitStack() as stack:
        run = None
        try:
            log = stack.enter_context(_open())
            run = log.started(task, context, True, None)
        except Exception as exc:
            _missed(exc)
        began, error = time.perf_counter(), "COMMAND_FAILED"
        try:
            code = work()
            error = "PROBLEM_FOUND" if code else None
            return code
        finally:
            if run is not None:
                try:
                    log.finished(run, ExecutionResult(
                        task.task_id, task.agent, error is None, error_code=error,
                        duration_ms=(time.perf_counter() - began) * 1000))
                except Exception as exc:
                    _missed(exc)
