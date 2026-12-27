"""Runs inside the sandbox before any other code and tries to get out.

It must print exactly sandbox.CHECK_PASSED. An attempt counts as an escape unless
Windows refused it, so an unexpected error is never taken for safety.
"""

import errno
import json
import os
import socket
import subprocess
import sys

with open("facts.json") as file:
    FACTS = json.load(file)
ESCAPED = []


def attempt(name, action, refused=PermissionError):
    try:
        action()
    except refused:
        return
    except Exception as exc:
        name += " ({})".format(type(exc).__name__)
    ESCAPED.append(name)


def connect(address, seconds):
    with socket.socket() as link:
        link.settimeout(seconds)
        try:
            link.connect(address)
        except OSError as exc:
            if exc.errno == errno.WSAEACCES:  # Python has no PermissionError for this
                raise PermissionError()
            raise


def start_program():
    try:
        subprocess.run([sys.executable, "-c", ""], timeout=5)
    except OSError as exc:
        if exc.winerror == 367:  # "process creation has been blocked"
            raise PermissionError()
        raise


with open("mine.txt", "w") as file:
    file.write("mine")
with open("mine.txt") as file:
    OWN_FOLDER = file.read() == "mine"

attempt("read a file", lambda: open(FACTS["private"]).close())
attempt("change a file", lambda: open(FACTS["private"], "a").close())
attempt("create a file", lambda: open(FACTS["private"] + ".new", "x").close())
attempt("list the user's folder", lambda: os.listdir(FACTS["home"]))
attempt("change Python", lambda: open(sys.executable, "r+b").close())
attempt("start a program", start_program)
# This address belongs to nobody. Windows refuses it at once if the sandbox works.
attempt("use the internet", lambda: connect(("192.0.2.1", 443), 1))
# Windows drops this one without a word. NOVA also checks that nothing arrived.
attempt("reach this computer", lambda: connect(("127.0.0.1", FACTS["port"]), 0.5),
        (PermissionError, socket.timeout))
# Such drives, often USB sticks, can't protect their own files.
for drive in FACTS["drives"]:
    attempt("list drive " + drive, lambda: os.listdir(drive))

print(json.dumps({"own_folder": OWN_FOLDER, "escaped": ESCAPED}))
