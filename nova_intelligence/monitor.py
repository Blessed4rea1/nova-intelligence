"""Looks after NOVA while you don't, and tells you through Windows when something is wrong.

    python -m nova_intelligence.monitor check --env production
    python -m nova_intelligence.monitor try-alert
    python -m nova_intelligence.monitor schedule --env production [--minutes 60]
    python -m nova_intelligence.monitor unschedule --env production

check only looks, and shows everything. What the schedule starts is run: the same look, and
a notification if something is wrong. You get one for each new problem, and one a day while
it lasts. It names what is wrong and nothing else, as others may see your screen.

It changes nothing it looks at. A model that isn't running is shown but is no alert, because
you notice that yourself when you use NOVA. These looks are not in the log of commands.

Exit code: 0 all is well, 1 something is wrong, 2 it could not look or could not tell you.
"""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time

from . import command_log, health, offsite, records, releases, spaces, timetable
from .actions import options
from .cie import durable
from .health import LOOK, NOTHING, OK, PROBLEM
from .orchestration.tools import ToolRefused, visible
from .providers import OllamaProvider

STATE = "monitor.json"
DAY = 86400.0
LATE = 2 * DAY  # for a backup that is made every day
GUESSES = 5  # wrong passwords in a day
MINUTES = (15, 1440)
SHOW_SECONDS = 60
# Windows shows notifications only for programs it knows, so this one is PowerShell's. The
# words come in through the environment, never as part of the script.
SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$env:PSModulePath = "$PSHOME\Modules"
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime]
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent('ToastText02')
$places = $xml.GetElementsByTagName('text')
[void]$places.Item(0).AppendChild($xml.CreateTextNode($env:NOVA_TITLE))
[void]$places.Item(1).AppendChild($xml.CreateTextNode($env:NOVA_TEXT))
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app)
if ($env:NOVA_SHOW -eq 'yes') {
    $setting = "$($notifier.Setting)"  # empty until the first one was ever shown
    if ($setting -and $setting -ne 'Enabled') { throw "notifications are off ($setting)" }
    $notifier.Show([Windows.UI.Notifications.ToastNotification]::new($xml))
}
[Console]::Out.Write($xml.GetXml())
"""


class MonitorProblem(RuntimeError):
    """It could not look, or could not tell you."""


# ---- looking
def _part(name, state, text):
    return {"name": name, "state": state, "text": visible(text)}


def _encrypted(runs, settled=True):
    """How the encrypted backups are doing. settled: the computer was on for a while, so one
    that was due has had its chance."""
    name = "Encrypted backup"
    if not os.path.exists(offsite._path()):
        return _part(name, NOTHING, "None is set up. See: python -m nova_intelligence.offsite "
                                    "--help")
    tried = [run for run in runs if run["name"] == "command:offsite-run"
             and run["result"] != "not finished"]
    made = [run["at"] for run in tried if run["result"] == "done"]
    if tried and tried[-1]["result"] != "done":
        return _part(name, PROBLEM, "The newest one failed, on {}.{}".format(
            records.when(tried[-1]["at"]), " The last good one was made on {}.".format(
                records.when(made[-1])) if made else " None was ever made."))
    since = made[-1] if made else os.stat(offsite._path()).st_mtime
    late = time.time() - since > LATE
    return _part(name, (PROBLEM if settled else LOOK) if late else OK if made else LOOK,
                 ("The newest was made on {}.".format(records.when(since)) if made else
                  "It is set up, but none was made yet.") + (
                      " That is over two days ago." if late else ""))


def _guesses(runs):
    wrong = [run for run in runs if run["name"].startswith("command:sign-in")
             and run["result"] in ("refused: WRONG_PASSWORD", "refused: WRONG_CODE") and time.time() - run["at"] < DAY]
    if len(wrong) < GUESSES:
        return _part("Sign-ins", OK, "{} wrong tries in the last day.".format(len(wrong)))
    return _part("Sign-ins", PROBLEM, "A wrong dashboard password or code was typed {} times in "
                                      "the last day, the newest on {}.{}".format(
                                          len(wrong), records.when(wrong[-1]["at"]),
                                          " With a wrong code, the password was right, so "
                                          "choose a new one if that wasn't you." if any(
                                              run["result"].endswith("CODE") for run in wrong)
                                          else ""))


def _release(copy):
    version = releases.installed(copy) if copy in releases.COPIES else None
    if version is None:
        return _part("Release", NOTHING, "None is installed.")
    releases.checked(version)
    return _part("Release", OK, "Version {}, and no file of it was changed.".format(version))


def _attempt(name, check, *args):
    ok, found = records.attempt(check, *args)
    return found if ok else _part(name, PROBLEM, found)


def _state():
    """What the last look left behind. A damaged file only means you may be told again."""
    try:
        with open(os.path.join(spaces.home(), STATE), "rb") as file:
            found = json.loads(file.read().decode("ascii"))
        if (type(found["checked"]) in (int, float) and all(
                type(at) in (int, float) for at in found["told"].values())):
            return found
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    return {"checked": 0, "told": {}}


def look(copy, provider, data=None):
    """Return a list of ``{"name", "state", "text"}`` about everything a copy keeps."""
    args = options(env=copy, data=data)
    spaces.choose(args, uses_folders=False)
    places = {"": args.data, **{name: own for name, (own, _folders) in spaces.load().items()}}
    parts = []
    for space, place in places.items():
        label = " ({})".format(space) if space else ""
        for part in health.look(provider, place)["parts"]:
            if part["name"] in ("Disk", "Answers") or part["name"] == "Model" and not space:
                parts.append({**part, "name": part["name"] + label})
        for name, ok, text in records.verify(place)[0]:
            parts.append(_part(name + label, NOTHING if ok and text is None else OK if ok
                               else PROBLEM, text or "None in this folder."))
    ok, found = records.attempt(records.tasks, spaces.home())
    parts.append(_part("Log of commands", PROBLEM if not ok else NOTHING if found[0] is None
                       else OK, (found if not ok else found[0]) or "Nothing is recorded yet."))
    if ok:
        settled = time.time() - _state()["checked"] < DAY / 4
        parts += [_attempt("Encrypted backup", _encrypted, found[1], settled),
                  _attempt("Sign-ins", _guesses, found[1])]
    parts.append(_attempt("Release", _release, copy))
    return parts


def extra():
    """What the dashboard's Records page shows about encrypted backups and this module."""
    ok, found = records.attempt(records.tasks, spaces.home())
    backup = _attempt("Encrypted backup", _encrypted, found[1]) if ok else _part(
        "Encrypted backup", PROBLEM, "It can't be told: " + found)
    last = _state()["checked"]
    late = time.time() - last > 2 * DAY
    return [backup, _part("Monitoring", NOTHING, "It is not in use. See: python -m "
                          "nova_intelligence.monitor --help") if not last else
            _part("Monitoring", LOOK if late else OK, "NOVA last looked after itself on {}.{}"
                  .format(records.when(last), " It seems to have stopped." if late else ""))]


# ---- telling
def alert(title, text, show=True):
    """Show a Windows notification. Return what Windows was given."""
    root = os.environ.get("SystemRoot", r"C:\Windows")
    env = {name: os.environ[name] for name in ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP",
                                               "TMP") if name in os.environ}
    env.update(SystemRoot=root, NOVA_TITLE=title, NOVA_TEXT=text, NOVA_SHOW="yes" if show else "")
    try:
        done = subprocess.run(
            [os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
             "-NoProfile", "-NonInteractive", "-Command", SCRIPT],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=SHOW_SECONDS, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        raise MonitorProblem("Windows could not show a notification: {}".format(exc)) from exc
    if done.returncode:
        raise MonitorProblem("Windows could not show a notification: {}".format(visible(
            done.stderr.decode("oem", "replace").strip()[:300])))
    return done.stdout.decode("oem", "replace")


def tell(copy, parts, now=None):
    """Tell the user about new problems, and once a day about old ones. Return their names."""
    now = time.time() if now is None else now
    told = _state()["told"]
    wrong = [part["name"] for part in parts if part["state"] == PROBLEM
             and part["name"] != "Model"]
    due = [name for name in wrong if not 0 <= now - told.get(name, 0) < DAY]
    try:
        if due:
            alert("NOVA needs attention ({})".format(copy),
                  "{}. To see more: python -m nova_intelligence.monitor check --env {}".format(
                      ", ".join(wrong), copy))
            told = {**told, **dict.fromkeys(wrong, now)}
    finally:  # it did look, even if it could not tell
        os.makedirs(spaces.home(), mode=0o700, exist_ok=True)
        path = os.path.join(spaces.home(), STATE)
        with open(path + ".new", "wb") as file:
            file.write(json.dumps({"checked": now, "told": {
                name: at for name, at in told.items() if name in wrong}}).encode("ascii"))
        durable.replace(path + ".new", path)
    return due


# ---- the command
def task_name(copy):
    return "NOVA monitoring ({})".format(copy)


def _look(args, provider):
    try:
        return look(args.env, provider or OllamaProvider("qwen2.5-coder:3b"), args.data)
    except (RuntimeError, ToolRefused, OSError, sqlite3.DatabaseError) as exc:
        return [_part("NOVA itself", PROBLEM, "It could not be checked: {}".format(exc))]


def _run(args, provider):
    parts = _look(args, provider)
    marks = {OK: "OK", LOOK: "LOOK", PROBLEM: "PROBLEM", NOTHING: "-"}
    for part in parts:
        print("{:8}{}: {}".format(marks[part["state"]], part["name"], part["text"]))
    if args.command == "run":
        tell(args.env, parts)
    return int(any(part["state"] == PROBLEM and part["name"] != "Model" for part in parts))


def _schedule(args):
    low, high = MINUTES
    if not low <= args.minutes <= high:
        raise MonitorProblem("give --minutes as {} to {}".format(low, high))
    command = ["-m", "nova_intelligence.monitor", "run", "--env", args.env]
    if args.env == spaces.DEVELOPMENT:
        command += ["--data", os.path.abspath(args.data or ".")]
    elif args.data is not None:
        raise MonitorProblem("the {} copy has its own data folder, so leave out --data".format(
            args.env))
    timetable.add(task_name(args.env), "Looks after the {} copy of NOVA.".format(args.env),
                  command, minutes=args.minutes)
    print("Windows will have NOVA look after itself every {} minutes while you are signed "
          "in.".format(args.minutes))
    return 0


def _unschedule(args):
    timetable.remove(task_name(args.env))
    print("The monitoring is off.")
    return 0


def _try(args):
    alert("NOVA can reach you", "This is only a test. Nothing is wrong.")
    print("Windows accepted it. If you saw nothing, look in Windows' notification centre, and "
          "check that notifications are on and Focus assist is off.")
    return 0


def main(argv=None, provider=None):
    parser = argparse.ArgumentParser(prog="python -m nova_intelligence.monitor",
                                     description="Check that NOVA is well, and be told by "
                                                 "Windows if it isn't.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("check", "look at everything and show it"),
                       ("run", "look, and show a notification if something is wrong"),
                       ("try-alert", "show a test notification"),
                       ("schedule", "have Windows do run regularly"),
                       ("unschedule", "stop that")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--env", choices=spaces.COPIES, default=spaces.DEVELOPMENT)
        if name in ("check", "run", "schedule"):
            command.add_argument("--data", metavar="FOLDER",
                                 help="development's data (default: the current folder)")
        if name == "schedule":
            command.add_argument("--minutes", type=int, default=60)
    args = parser.parse_args(argv)
    try:
        with spaces.using(args.env):
            if args.command in ("check", "run"):
                try:
                    releases.hand_over(args.env, argv, "nova_intelligence.monitor")
                except (releases.ReleaseProblem, OSError) as exc:
                    # This is what monitoring is for, so go on with the code that is here.
                    print("This is not the release's own check: {}".format(visible(str(exc))))
                return _run(args, provider)
            work = {"schedule": _schedule, "unschedule": _unschedule, "try-alert": _try}
            return command_log.recorded("monitor-" + args.command, None,
                                        lambda: work[args.command](args))
    except KeyboardInterrupt:
        print("\nStopped.")
        return 1
    except (RuntimeError, ToolRefused, OSError, sqlite3.DatabaseError) as exc:
        print("error: {}".format(visible(str(exc))), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
