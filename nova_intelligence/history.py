"""What the dashboard shows of NOVA's past: what it did, whether its records are in order, and
how CIE's versions compare. Only reads. What a record says is shown only if it passes its check.
"""
import os
import threading
import time

from . import command_log, monitor, records
from .cie.agent import KeywordNBAgent
from .cie.engine import CIEInspector
from .health import LOOK, NOTHING, OK, PROBLEM
from .orchestration.tools import visible
from .routing import AgentRouter

PAGE = 50
SHOWS = {"all": lambda run: True,
         "approved": lambda run: run["approved"],
         "problems": lambda run: run["result"] != "done",
         "cloud": lambda run: run["cloud"] is not None}
OLD_BACKUP = 30 * 86400.0
COMMANDS = "Commands and sign-ins"
CIE_PARTS = (  # name, file, what it is about, what the test is made of
    ("Inquiry router", "nova_cie.db", KeywordNBAgent,
     "sorts messages to Nova Links by topic", "made-up messages"),
    ("Task router", "nova_router.db", AgentRouter,
     "suggests which agent fits a request", "example requests"))
OUTCOMES = {"rejected_guardian": "refused by Guardian", "rejected_experiment": "no better",
            "rejected_gate": "refused by the final checks",
            "outranked": "better, but another was better still"}
_reports, _one = {}, threading.Lock()


def commands(data, space):
    """What the command log says about this space, or about none. It holds both spaces."""
    folder = command_log.folder()
    if os.path.realpath(folder) == os.path.realpath(data):
        return None, []  # it is the folder being shown already
    text, runs = records.tasks(folder)
    return text, [run for run in runs if run["name"].split(":")[2:] == ([space] if space else [])]


def _label(name):
    kind, _, rest = name.partition(":")
    rest = rest.split(":")[0].replace("_", " ")
    return {"tool": "Action: ", "command": "Command: "}[kind] + rest if (
        kind in ("tool", "command") and rest) else name


def activity(data, space, show, skip):
    """One page of what NOVA did, newest first."""
    runs, problems = [], []
    for name, read in (("Task log", lambda: records.tasks(data)),
                       (COMMANDS, lambda: commands(data, space))):
        ok, found = records.attempt(read)
        if ok:
            runs += found[1]
        else:
            problems.append("{}: {}".format(name, visible(found)))
    runs.sort(key=lambda run: run["at"], reverse=True)
    chosen = [run for run in runs if SHOWS[show](run)]
    return {"problems": problems, "count": len(chosen), "skip": skip,
            "counts": {name: sum(map(test, runs)) for name, test in SHOWS.items()},
            "runs": [{"at": run["at"], "what": visible(_label(run["name"])),
                      "result": visible(run["result"]), "approved": run["approved"],
                      "cloud": run["cloud"] and visible(run["cloud"])}
                     for run in chosen[skip:skip + PAGE]]}


def _backup(data, space):
    text, runs = commands(data, space)
    if text is None and not runs:  # the folder shown may be the command log's own
        runs = records.tasks(data)[1]
    name = "command:backup" + (":" + space if space else "")
    made = [run["at"] for run in runs if run["name"] == name and run["result"] == "done"]
    if not made:
        return LOOK, "No backup is recorded. Make one with --backup."
    old = time.time() - made[-1] > OLD_BACKUP
    return LOOK if old else OK, "The newest was made on {}{}.{}".format(
        time.strftime("%d %B %Y at %H:%M", time.localtime(made[-1])),
        "" if space else ". The record doesn't say of which folder",
        " That is over 30 days ago." if old else "")


def kept(data, space):
    """Whether every record passes its check, and when the last backup was made."""
    checks, _ = records.verify(data)
    parts = [{"name": name, "state": NOTHING if ok and text is None else OK if ok else PROBLEM,
              "text": visible(text or "None in this folder")} for name, ok, text in checks]
    ok, found = records.attempt(commands, data, space)
    text = found[0] if ok else found
    parts.append({"name": COMMANDS, "state": NOTHING if text is None else OK if ok else PROBLEM,
                  "text": visible(text or "None recorded separately")})
    ok, found = records.attempt(_backup, data, space)
    state, text = found if ok else (PROBLEM, "It can't be told: " + found)
    parts.append({"name": "Last backup", "state": state, "text": visible(text)})
    parts += monitor.extra()
    return {"parts": parts}


def _compare(path, agent):
    """Both versions answer the same questions again, now. CIE never uses these to choose."""
    view = CIEInspector(path, agent)
    try:
        report = view.report()
        states = view.store.q("SELECT status, COUNT(*) n FROM configs GROUP BY status")
        used = view.store.q("SELECT config_id, at, reason FROM production ORDER BY seq")
    finally:
        view.store.close()
    gain = report["improvement"]
    return {
        "questions": gain["benchmark_n"],
        **{key: {"version": visible(report[key]["config"]),
                 "right": report[key]["accuracy"], "unsure": report[key]["abstain_rate"]}
           for key in ("baseline", "current")},
        "gain": gain["accuracy_delta"], "range": gain["ci95"], "proven": gain["significant"],
        "trial": report["current"]["status"] == "canary",
        "tried": {OUTCOMES[s["status"]]: s["n"] for s in states if s["status"] in OUTCOMES},
        "history": [{"at": h["at"], "version": visible(h["config_id"]),
                     "why": visible(h["reason"] or "")} for h in reversed(used)]}


def cie(data):
    """What CIE improves, each with its first version and the one in use."""
    found = []
    for name, file, agent, about, questions in CIE_PARTS:
        path = os.path.join(data, file)
        part = {"name": name, "about": about, "made_of": questions}
        with _one:  # comparing takes a few seconds, so it is done once for each change
            now = records.changed(path)
            ok, text = records.attempt(records.cie, path)
            if ok and text is not None:
                if _reports.get(path, (None,))[0] != now:
                    ok, report = records.attempt(_compare, path, agent)
                    if ok:
                        _reports[path] = now, report
                    else:
                        text = report
                if ok:
                    part["report"] = _reports[path][1]
        part.update(state=PROBLEM if not ok else NOTHING if text is None else OK,
                    text=visible(text or "None in this folder"))
        found.append(part)
    return {"parts": found}
