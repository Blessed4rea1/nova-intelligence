"""The only commands NOVA can run on this computer. All of them only look.

The model picks a name and, for a few, a value that must match a pattern here. It
never writes a command. To add one, choose something that changes nothing, sends
nothing out and starts no other program. commands.py also has Windows enforce that.
"""

import re
from dataclasses import dataclass
from typing import Optional

GIT, POWERSHELL = "git", "powershell"

# A project's own settings can name programs for Git to start. These turn off the
# ones that have a switch. Windows stops the rest.
GIT_SETTINGS = ("--no-pager", "--no-optional-locks", "-c", "core.fsmonitor=false",
                "-c", "core.hooksPath=NUL", "-c", "core.quotePath=false",
                "-c", "diff.autoRefreshIndex=false")
# These can't be overruled by a project's settings: fetch nothing, ask nothing.
GIT_VARIABLES = {"GIT_ALLOW_PROTOCOL": "none", "GIT_TERMINAL_PROMPT": "0",
                 "GIT_OPTIONAL_LOCKS": "0"}
DIFF = ("--no-ext-diff", "--no-textconv", "--ignore-submodules=all")

# Loads only Windows' own modules, and writes the text itself because there is no
# console to write to.
SCRIPT = ("$ErrorActionPreference = 'Stop'; $env:PSModulePath = \"$PSHOME\\Modules\"; "
          "[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false; "
          "try {{ [Console]::Out.Write(({} | Out-String -Width 120)) }} "
          "catch {{ [Console]::Out.Write(\"$_\"); exit 1 }}")

NUMBER = re.compile(r"[1-9]|[1-4][0-9]|50", re.A)
COMMIT = re.compile(r"[0-9a-f]{4,40}|HEAD(?:~[0-9]{1,3})?", re.A)


@dataclass(frozen=True)
class Command:
    program: str
    about: str                      # shown to the model and the user
    text: tuple                     # {} stands for the value
    value: Optional[re.Pattern] = None
    default: str = ""
    value_about: str = ""


def _git(about, *text, **value):
    return Command(GIT, about, text, **value)


def _powershell(about, text, **value):
    return Command(POWERSHELL, about, (text,), **value)


COMMANDS = {
    "git_status": _git("which files changed and are not saved in Git yet",
                       "status", "--ignore-submodules=all"),
    "git_diff": _git("the exact lines that changed since the last commit",
                     "diff", *DIFF, "HEAD", "--"),
    "git_log": _git("the newest commits, with dates and authors",
                    "log", "--no-show-signature", "--max-count={}", "--date=short",
                    "--format=%h  %ad  %an  %s",
                    value=NUMBER, default="10", value_about="how many, 1 to 50"),
    "git_show": _git("what one commit changed",
                     "show", "--no-show-signature", *DIFF, "{}", "--",
                     value=COMMIT, default="HEAD",
                     value_about="the commit's id. HEAD is the newest, HEAD~1 the one before"),
    "git_branches": _git("the branches, and which one is in use", "branch", "--all",
                         "--verbose"),
    "disk_space": _powershell(
        "how full each drive is",
        "[IO.DriveInfo]::GetDrives() | Where-Object IsReady | Select-Object Name, "
        "@{n='Size GB';e={[math]::Round($_.TotalSize/1GB,1)}}, "
        "@{n='Free GB';e={[math]::Round($_.AvailableFreeSpace/1GB,1)}} | Format-Table"),
    "memory": _powershell(
        "how much memory is in use",
        "Get-CimInstance Win32_OperatingSystem | Select-Object "
        "@{n='Memory GB';e={[math]::Round($_.TotalVisibleMemorySize/1MB,1)}}, "
        "@{n='Free GB';e={[math]::Round($_.FreePhysicalMemory/1MB,1)}} | Format-Table"),
    "processes": _powershell(
        "the running programs that use the most memory",
        "Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First {} Name, Id, "
        "@{n='Memory MB';e={[math]::Round($_.WorkingSet64/1MB)}} | Format-Table",
        value=NUMBER, default="10", value_about="how many, 1 to 50"),
    "system_info": _powershell(
        "the Windows version and when the computer was last started",
        "Get-CimInstance Win32_OperatingSystem | Format-List Caption, Version, OSArchitecture, "
        "LastBootUpTime"),
    "services": _powershell(
        "the Windows services that are running",
        "Get-Service | Where-Object Status -eq Running | Format-Table Name, DisplayName"),
    "ports": _powershell(
        "which programs are waiting for network connections, and on which port",
        "Get-NetTCPConnection -State Listen | Sort-Object LocalPort | Select-Object "
        "LocalAddress, LocalPort, @{n='Program';e={(Get-Process -Id $_.OwningProcess)."
        "ProcessName}} | Format-Table"),
}


def value_for(name, value):
    """The value to use, or None if the command doesn't exist or can't take it."""
    command = COMMANDS.get(name)
    if command is None:
        return None
    if command.value is None:
        return "" if not value else None
    value = value or command.default
    return value if command.value.fullmatch(value) else None


def arguments(name, value, folder):
    """Everything after the program's own name. The value must come from value_for."""
    command = COMMANDS[name]
    text = [part.replace("{}", value) if command.value else part for part in command.text]
    if command.program == GIT:
        return [*GIT_SETTINGS, "-C", folder, *text]
    return ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", SCRIPT.format(text[0])]
