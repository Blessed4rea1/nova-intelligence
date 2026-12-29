"""Whether NOVA is well: its model, its records and the disk. Only looks, and starts nothing."""
import shutil
import sqlite3
import threading
import time

from . import records
from .orchestration import LLMAgent
from .orchestration.specialists import SPECIALISTS
from .orchestration.tools import ToolRefused, visible
from .providers import (ProviderConnectionError, ProviderError, ProviderHTTPError,
                        ProviderNotLocalError, ProviderTimeoutError)

CHECKS = {
    ProviderConnectionError: "Ollama isn't answering. Is it running?",
    ProviderTimeoutError: "Ollama took too long to answer.",
    ProviderNotLocalError: "it doesn't run on this computer, so NOVA won't send it anything.",
    ProviderHTTPError: "Ollama refused the question.",
}
UNREADABLE = "Ollama gave an answer NOVA can't read."
MODEL_AGENTS = frozenset({LLMAgent.NAME, *(agent.NAME for agent in SPECIALISTS)})
LAST = 50
LITTLE_ROOM = 2 * 10 ** 9
OK, LOOK, PROBLEM, NOTHING = "ok", "look", "problem", "nothing"
_one = threading.Lock()


def model(provider):
    """Return whether the model can be used, and a sentence about it."""
    name = visible(provider.model)
    try:
        details = provider.check()
    except ProviderError as exc:
        text = "The model {} can't be used: {}".format(name, CHECKS.get(type(exc), UNREADABLE))
        if isinstance(exc, ProviderHTTPError) and exc.status == 404:
            text += "\nOllama doesn't have it. The ones it has: ollama list"
        return False, text
    return True, "The model {} is ready and runs on this computer ({}, {}).".format(
        name, *(visible(str(details.get(k) or "size unknown"))
                for k in ("parameter_size", "quantization_level")))


def _model(provider, data):
    ready, text = model(provider)
    return [("Model", OK if ready else PROBLEM, text)]


def _tasks(provider, data):
    text, did = records.tasks(data)
    if text is None:
        return [("Task log", NOTHING, "No tasks are recorded in this folder yet.")]
    found = [("Task log", OK, text + ".")]
    runs = [run["result"] for run in did if run["name"] in MODEL_AGENTS and not run["cloud"]
            and run["result"].split(":")[0] in ("done", "failed")][-LAST:]
    if runs:
        good = runs.count("done")
        found.append(("Answers", OK if good == len(runs) else LOOK,
                      "Of the model's last {} tasks, {} gave an answer.{}".format(
                          len(runs), good, "" if runs[-1] == "done" else
                          " The newest one {}.".format(runs[-1]))))
    return found


def _disk(provider, data):
    disk = shutil.disk_usage(data)
    low = disk.free < LITTLE_ROOM
    return [("Disk", PROBLEM if low else OK, "{:,.1f} GB of {:,.0f} GB are free on the drive with "
             "NOVA's data.{}".format(disk.free / 1e9, disk.total / 1e9,
                                     " That is too little to work safely." if low else ""))]


def look(provider, data):
    """Return ``{"at": time, "parts": [{"name", "state", "text"}]}``. One look at a time."""
    parts = []
    with _one:
        for name, check in (("Model", _model), ("Task log", _tasks), ("Disk", _disk)):
            try:
                found = check(provider, data)
            except (records.Wrong, ToolRefused, OSError, sqlite3.Error) as exc:
                found = [(name, PROBLEM, "{}: {}".format(type(exc).__name__, exc)
                          if not isinstance(exc, records.Wrong) else str(exc))]
            except (KeyError, TypeError, ValueError, AttributeError):
                found = [(name, PROBLEM, "It holds something NOVA doesn't write.")]
            parts += [{"name": n, "state": state, "text": "\n".join(map(
                visible, text.split("\n")))} for n, state, text in found]
    return {"at": time.time(), "parts": parts}
