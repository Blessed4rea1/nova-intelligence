"""Has Windows start NOVA at set times: as you, without a window, only while you are signed in."""
import os
import subprocess
import sys
import tempfile
from html import escape

from . import releases
from .orchestration.tools import visible

SECONDS = 60
AGAIN = """      <Repetition>
        <Interval>PT{}M</Interval><Duration>P1D</Duration>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
"""
TASK = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{about}</Description></RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
{again}      <StartBoundary>2026-01-01T{at}:00</StartBoundary>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{program}</Command>
      <Arguments>{arguments}</Arguments>
      <WorkingDirectory>{folder}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


class TimetableProblem(RuntimeError):
    """Nothing was scheduled or removed."""


def _windows(*args):
    root = os.environ.get("SystemRoot", r"C:\Windows")
    try:
        done = subprocess.run([os.path.join(root, "System32", "schtasks.exe"), *args],
                              env={"SystemRoot": root}, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=SECONDS)
    except subprocess.SubprocessError as exc:
        raise TimetableProblem("Windows did not answer: {}".format(exc)) from exc
    if done.returncode:
        raise TimetableProblem("Windows did not accept that: {}".format(
            visible(done.stdout.decode("oem", "replace").strip())))


def add(name, about, arguments, at="00:00", minutes=None):
    """Start NOVA's Python with these arguments every day, or every so many minutes. Refuses a
    name that is taken."""
    if releases.running():  # that release may be replaced, and the project folder stays
        raise TimetableProblem("run this in NOVA's project folder")
    program = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    text = TASK.format(
        about=escape(about), at=at, again=AGAIN.format(minutes) if minutes else "",
        program=escape(program if os.path.exists(program) else sys.executable),
        arguments=escape(subprocess.list2cmdline(arguments)),
        folder=escape(os.path.dirname(releases.CODE)))
    with tempfile.TemporaryDirectory() as top:
        path = os.path.join(top, "task.xml")
        with open(path, "w", encoding="utf-16") as file:
            file.write(text)
        _windows("/Create", "/TN", name, "/XML", path)


def remove(name):
    _windows("/Delete", "/TN", name, "/F")
