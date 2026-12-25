"""Runs one ALIA script with its settings locked.

NOVA starts ALIA's own Python on this file: python launcher.py path/to/app.py
It uses only the standard library and imports nothing from NOVA.

ALIA can load a settings file of its own, which could switch the sandbox to a
cloud provider or to the real database. After this file starts the script, any
attempt to add, change or remove an ALIA setting, API key or proxy setting ends
the process at once. Setting a variable to the value it already has is allowed.

This catches mistakes and unexpected settings files. It is not a defence against
hostile code, which could avoid the check.
"""
import os
import re
import runpy
import sys

LOCKED = re.compile(r"^ALIA_|_API_KEY$|_PROXY$", re.IGNORECASE)
EXIT_CODE = 78


def _guard(event, args):
    if event not in ("os.putenv", "os.unsetenv"):
        return
    name = os.fsdecode(args[0])
    if not LOCKED.search(name):
        return
    new = os.fsdecode(args[1]) if event == "os.putenv" else None
    if os.environ.get(name) == new:
        return
    # Exit rather than raise, so that no handler can carry on. Never print a value.
    os.write(2, f"NOVA sandbox: stopped ALIA, which tried to change the locked setting {name}\n"
             .encode("utf-8", "replace"))
    os._exit(EXIT_CODE)


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: launcher.py SCRIPT")
    script = os.path.abspath(sys.argv[1])
    sys.argv = [script]
    # NOVA starts this in ALIA's main folder. ALIA's scripts import from there, even
    # the ones in subfolders, such as alia/security/setup_password.py.
    sys.path[0] = os.getcwd()
    sys.addaudithook(_guard)  # can't be removed once added
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
