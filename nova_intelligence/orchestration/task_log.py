"""Tamper-evident record of every task the orchestrator handles.

Uses the same hash chain and external anchor as CIE, in a database of its own.
It records who asked, which agent, which model provider and whether that is a cloud
one, permissions, sizes, timing, result codes and Critic's label.
It never records task input, output, metadata or error messages.

Task ids, request ids, unknown agent names and error codes are free text chosen
elsewhere, so they are kept only if they look like identifiers. Anything else is
replaced by its SHA-256, which still lets the caller match a record to a task.
"""
import hashlib
import json
import os
import re
import threading
import uuid
from collections.abc import Mapping

from nova_intelligence.cie.audit_log import AuditLog
from nova_intelligence.cie.integrity import anchor_path_for, preflight
from nova_intelligence.cie.store import AUDIT_SCHEMA, ReadOnlyStore, Store

ACTOR = "orchestrator"
STARTED, FINISHED = "task_started", "task_finished"
REFUSED, INTERRUPTED = "task_refused", "task_interrupted"
LATE = "task_late"
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@/-]{0,63}")


class TaskLogUnavailable(RuntimeError):
    """Tasks can't be recorded, so none may run."""


class _TaskStore(Store):
    SCHEMA = AUDIT_SCHEMA


def _identifier(text):
    if IDENTIFIER.fullmatch(text):
        return text
    return "sha256:" + hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _thaw(value):
    if isinstance(value, Mapping):
        return {k: _thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw(v) for v in value]
    return value


def _size(value):
    """Bytes as JSON, or None if it can't be measured."""
    try:
        text = json.dumps(_thaw(value), ensure_ascii=False, separators=(",", ":"))
        return len(text.encode("utf-8", "surrogatepass"))
    except (TypeError, ValueError, RecursionError):
        return None


class _ProcessLock:
    """Held while a log is open. The system releases it if the process dies."""

    def __init__(self, path):
        self._file = open(path, "a+b")
        try:
            self._file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._file.close()
            raise TaskLogUnavailable(
                "the task log is already open in another NOVA process") from exc

    def release(self):
        self._file.close()


class TaskLog:
    """Opens, or creates, a task log. The caller closes it.

    Opening checks the whole log and refuses it if anything is wrong. A task
    whose finish was never recorded, usually because NOVA stopped while it ran,
    then gets a ``task_interrupted`` record and is listed in ``interrupted``.

    Only one process may have a log open: another one would mistake this one's
    running tasks for interrupted ones. Threads may share a TaskLog.
    """

    def __init__(self, path="nova_tasks.db"):
        path = os.fspath(path)
        self._mutex = threading.Lock()
        self._lock = self._store = None
        in_memory = path == ":memory:"
        try:
            if not in_memory:
                self._lock = _ProcessLock(path + ".lock")
            new = not in_memory and preflight(path)
            if not in_memory and os.path.exists(path):
                self._require_own_database(path)
            self._store = _TaskStore(path, any_thread=True)  # guarded by _mutex
            self._audit = AuditLog(self._store, anchor_path_for(path))
            if new:
                self._audit.create_initial_anchor()
            self.interrupted = self._close_interrupted()
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _require_own_database(path):
        """Never add task records to another database, such as CIE's."""
        store = ReadOnlyStore(path)
        try:
            tables = {r["name"] for r in store.q(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            store.close()
        if tables - {"audit", "sqlite_sequence"}:
            raise TaskLogUnavailable("{} is not a task log".format(path))

    def _close_interrupted(self):
        running = {}
        for row in self._store.q("SELECT action, payload FROM audit ORDER BY id"):
            if row["action"] == STARTED:
                start = json.loads(row["payload"])
                running[start["run"]] = start
            elif row["action"] in (FINISHED, INTERRUPTED):
                running.pop(json.loads(row["payload"])["run"], None)
        found = tuple({k: start[k] for k in ("run", "task_id", "agent")}
                      for start in running.values())
        for task in found:
            self._write(INTERRUPTED, task)
        return found

    def recent(self, agents, limit):
        """The newest finished runs of these agents on this computer's model, newest first,
        as ``(agent, error_code, seconds)``. error_code is None for a success."""
        with self._mutex:
            if self._store is None:
                raise TaskLogUnavailable("the task log is closed")
            rows = self._store.q("SELECT action, payload FROM audit WHERE action IN (?, ?) "
                                 "ORDER BY id DESC", (STARTED, FINISHED))
        finished, found = {}, []
        for row in rows:  # a run's finish comes before its start here
            entry = json.loads(row["payload"])
            if row["action"] == FINISHED:
                finished[entry["run"]] = entry
            elif (entry["agent"] in agents and entry["run"] in finished
                  and not entry.get("cloud")):
                end = finished[entry["run"]]
                found.append((entry["agent"], end["error_code"], end["duration_ms"] / 1000))
                if len(found) == limit:
                    break
        return found

    def _write(self, action, payload):
        with self._mutex:
            if self._store is None:
                raise TaskLogUnavailable("the task log is closed")
            self._audit.audit(ACTOR, action, payload)

    @staticmethod
    def _describe(task, context, verified):
        """verified: an authority confirmed who is asking and what they may do."""
        return {
            "task_id": _identifier(task.task_id),
            "request_id": _identifier(context.request_id),
            "agent": _identifier(task.agent),
            "principal": context.principal if verified else _identifier(context.principal),
            "principal_verified": verified,
            "permissions": sorted(context.permissions if verified else
                                  map(_identifier, context.permissions)),
            "input_bytes": _size(task.input),
        }

    def started(self, task, context, verified, time_limit, link=None, destination=None):
        """Record a task that is about to run. Returns the id of this run.

        link: for a workflow's step, its number and the workflow's own run id.
        destination: for a model, its provider's name and whether that is a cloud one.
        It is written before anything is sent, so the result says if it got that far.
        """
        run = uuid.uuid4().hex  # task ids are chosen by callers and can repeat
        self._write(STARTED, {"run": run, "time_limit_s": time_limit, **(link or {}),
                              **({"provider": _identifier(destination[0]),
                                  "cloud": destination[1]} if destination else {}),
                              **self._describe(task, context, verified)})
        return run

    def finished(self, run, result, late=False):
        """late: the agent ended after its task had already been given up on."""
        self._write(LATE if late else FINISHED, {
            "run": run,
            "success": result.success,
            "error_code": result.error_code and _identifier(result.error_code),
            "output_bytes": _size(result.output),
            "duration_ms": round(result.duration_ms, 3),
            **({"critic": result.critic["status"]} if result.critic else {}),
        })

    def refused(self, task, context, verified, error_code, missing=(), link=None):
        self._write(REFUSED, {
            **self._describe(task, context, verified),
            **(link or {}),
            "error_code": error_code,
            "missing_permissions": sorted(missing),
        })

    def close(self):
        with self._mutex:
            if self._store is not None:
                self._store.close()
                self._store = None
            if self._lock is not None:
                self._lock.release()
                self._lock = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class MissingTaskLog:
    """Stands in when no log was supplied: nothing is recorded, so nothing runs."""

    def started(self, *args, **kwargs):
        raise TaskLogUnavailable("no task log was supplied")

    finished = refused = started
