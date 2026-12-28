"""Reading text files, only in folders the user chose. See changes.py for writing.

The checks run before anyone is asked, so the approval shows the file's real
path, and again after it is opened. They rely on plain rules: a file is refused
unless it is clearly fine. They can't recognise every secret, which is one
reason every read still needs approval.
"""

import hashlib
import os
import re
import stat

from .task_guardian import SECRETS
from .tools import Tool, ToolRefused

MAX_FILE_BYTES = 500_000
TEXT_TYPES = frozenset(
    ".txt .md .rst .log .csv .tsv .json .yaml .yml .toml .xml .html .css .sql .py .js .ts "
    ".java .c .h .cpp .hpp .cs .go .rs .rb .php .sh .ps1 .bat".split())
# Names that usually mean a password or key. Anything starting with a dot, such as
# .env, .ssh or .git, is refused as well.
SECRET_NAMES = re.compile(r"secret|passw|credential|token|api[-_ ]?key|private[-_ ]?key|"
                          r"^id_(?:rsa|dsa|ecdsa|ed25519)|recovery[-_ ]?code", re.I)
LINK = 0x20000000  # Windows sets this on links and junctions, not on OneDrive files


# Older Windows opens a device for these names in any folder, whatever their ending.
DEVICE = re.compile(r"[\\/](?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9\u00b9\u00b2\u00b3])"
                    r" *(?:\.[^\\/]*)?(?:[\\/]|$)", re.I)


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0) & LINK)


def _inside(path, folder):
    """The parts of path below folder, or None if it is not below it."""
    path, start = os.path.normcase(path), os.path.normcase(folder).rstrip(os.sep) + os.sep
    return path[len(start):].split(os.sep) if path.startswith(start) else None


def digest(data):
    return hashlib.sha256(data).hexdigest()


def to_text(data):
    """Decode a file's bytes, or refuse them."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ToolRefused("The file is not UTF-8 text")
    if "\0" in text:
        raise ToolRefused("The file is not text")
    if not text.strip():
        raise ToolRefused("The file is empty")
    if SECRETS.search(text):
        raise ToolRefused("The file seems to hold a password or key")
    return text


class FileTool(Tool):
    """Base for tools that open files. ``folders`` comes from the application, never
    from a request."""

    def __init__(self, folders):
        if isinstance(folders, (str, bytes)) or not folders:
            raise ValueError("folders must be a list of folders")
        home = os.path.realpath(os.path.expanduser("~"))
        self._folders = []
        for folder in folders:
            real = os.path.realpath(folder)
            if real.startswith("\\\\") or not os.path.isdir(real):
                raise ValueError("not a folder on this computer: {}".format(folder))
            if os.path.normcase(real) == os.path.normcase(home) or _inside(home, real):
                raise ValueError("{} is too wide: choose a folder inside your own "
                                 "user folder".format(folder))
            self._folders.append(real)

    def _real_path(self, path):
        # Text rules come first: merely looking at a path like \\server\share
        # would send the user's Windows login to that server.
        if (not os.path.isabs(path) or path.startswith(("\\\\", "//"))
                or ":" in os.path.splitdrive(path)[1] or not path.isprintable()
                or DEVICE.search(path)):
            raise ToolRefused("Give the full path of a file on this computer")
        path = os.path.abspath(path)
        folder = next((f for f in self._folders if _inside(path, f)), None)
        if folder is None:
            raise ToolRefused("The file is not in a folder NOVA may read")
        try:
            # Look for links from the top down, before following anything.
            step = folder
            for part in path[len(folder.rstrip(os.sep)) + 1:].split(os.sep):
                step = os.path.join(step, part)
                info = os.lstat(step)
                if is_link(info):
                    raise ToolRefused("The path goes through a link, which could lead "
                                      "somewhere else")
            real = os.path.realpath(path)  # also turns NOVA_C~1.TXT into its full name
        except (OSError, ValueError):
            raise ToolRefused("There is no such file, or it can't be opened")
        parts = _inside(real, folder)
        if parts is None:
            raise ToolRefused("The file is not in a folder NOVA may read")
        if not stat.S_ISREG(info.st_mode):
            raise ToolRefused("That is not a file")
        if info.st_nlink > 1:
            raise ToolRefused("The file has a second name elsewhere, so it may not be "
                              "what it seems")
        if any(p.startswith(".") or SECRET_NAMES.search(p) for p in parts):
            raise ToolRefused("Its name suggests it holds settings or secrets")
        if os.path.splitext(real)[1].lower() not in TEXT_TYPES:
            raise ToolRefused("NOVA can only read plain text, Markdown, CSV and code files")
        if info.st_size > MAX_FILE_BYTES:
            raise ToolRefused("The file is over {:,} bytes".format(MAX_FILE_BYTES))
        return real

    def _bytes(self, path):
        """Read a path that _real_path returned."""
        try:
            with open(path, "rb") as file:
                # The file opened must still be the one that was checked and approved.
                if (self._real_path(path) != path
                        or not os.path.samestat(os.fstat(file.fileno()), os.lstat(path))):
                    raise ToolRefused("The file was swapped after it was approved")
                data = file.read(MAX_FILE_BYTES + 1)
        except OSError:
            raise ToolRefused("The file can't be opened")
        if len(data) > MAX_FILE_BYTES:
            raise ToolRefused("The file is over {:,} bytes".format(MAX_FILE_BYTES))
        return data


class ReadFile(FileTool):
    """Returns the text of one file, and a fingerprint of the version it read."""

    NAME = "read_file"
    DESCRIPTION = "Reads one text file so NOVA can work on it. Changes nothing"
    FIELDS = {"path": str}

    def check(self, args):
        return {"path": self._real_path(args["path"])}

    def run(self, args):
        data = self._bytes(args["path"])
        return {"text": to_text(data), "sha256": digest(data)}
