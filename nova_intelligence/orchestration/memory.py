"""What NOVA remembers: short notes in the user's own words, in a file of their own.

A note is saved exactly as the person typed it, after they approved that text. No
model can write, change or delete one. Notes are information for an answer. They
can't start a step, and give no instructions or permissions to NOVA's own code.
"""

import contextlib
import os
import re
import sqlite3
import time

from .task_guardian import SECRETS
from .tools import Tool, ToolRefused

MAX_MEMORIES = 500
MAX_MEMORY_BYTES = 400
# How people write a password in a sentence. Like SECRETS, it can't recognise them all.
SPOKEN_SECRET = re.compile(
    r"\b(?:pass ?(?:word|phrase|code)|pin|(?:api|secret|private|recovery) ?key"
    r"|(?:pin|recovery|security|login|door|alarm) ?code|cvv)s?\b[^.?!]{0,40}?"
    r"(?:\b(?:is|are|was)\b|[:=])\s*\S", re.I)
TABLE = """CREATE TABLE IF NOT EXISTS memories(
  id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, saved TEXT NOT NULL)"""


def memory_text(text):
    """The text to save, on one line, or ToolRefused."""
    text = " ".join(text.split())
    if not text:
        raise ToolRefused("There is nothing to remember")
    if not text.isprintable():
        raise ToolRefused("The text holds characters that can't be seen")
    if len(text.encode("utf-8")) > MAX_MEMORY_BYTES:
        raise ToolRefused("One memory can be at most {} bytes, about {} words".format(
            MAX_MEMORY_BYTES, MAX_MEMORY_BYTES // 6))
    if SECRETS.search(text) or SPOKEN_SECRET.search(text):
        raise ToolRefused("The text seems to hold a password, PIN or key, which NOVA "
                          "doesn't keep")
    return text


class Memories:
    """The notes in one SQLite file. It is created when the first note is saved."""

    def __init__(self, path):
        self.path = os.path.abspath(path)

    @contextlib.contextmanager
    def _open(self):
        """The database inside one transaction, which is undone if anything fails."""
        db = None
        try:
            db = sqlite3.connect(self.path, isolation_level=None)
            # Overwrite deleted text instead of leaving it in the file.
            db.execute("PRAGMA secure_delete=ON")
            db.execute("PRAGMA synchronous=EXTRA")
            db.execute("BEGIN IMMEDIATE")
            tables = {name for name, in db.execute("SELECT name FROM sqlite_master")}
            if tables - {"memories", "sqlite_sequence"}:
                raise ToolRefused("That file is another program's database, so it was left "
                                  "alone")
            db.execute(TABLE)
            yield db
            db.execute("COMMIT")
        except sqlite3.Error:
            raise ToolRefused("NOVA's memory file can't be used. It may be damaged or open "
                              "in another program")
        finally:
            if db is not None:
                db.close()  # undoes what was not committed

    def all(self):
        """Every note, oldest first."""
        if not os.path.exists(self.path):
            return []
        with self._open() as db:
            return [{"id": id, "text": text, "saved": saved} for id, text, saved in
                    db.execute("SELECT id, text, saved FROM memories ORDER BY id")]

    def get(self, id):
        found = next((m for m in self.all() if m["id"] == id), None)
        if found is None:
            raise ToolRefused("There is no memory with that number")
        return found

    def check_new(self, text):
        self._check_new(text, self.all())

    @staticmethod
    def _check_new(text, notes):
        if any(m["text"].lower() == text.lower() for m in notes):
            raise ToolRefused("NOVA already remembers that")
        if len(notes) >= MAX_MEMORIES:
            raise ToolRefused("NOVA's memory is full ({} memories). Forget one "
                              "first".format(MAX_MEMORIES))

    def add(self, text):
        with self._open() as db:
            # Another NOVA may have saved something during the question.
            self._check_new(text, [{"text": t} for t, in db.execute(
                "SELECT text FROM memories")])
            return db.execute("INSERT INTO memories(text, saved) VALUES (?, ?)", (
                text, time.strftime("%Y-%m-%d"))).lastrowid

    def remove(self, id):
        with self._open() as db:
            if db.execute("DELETE FROM memories WHERE id = ?", (id,)).rowcount != 1:
                raise ToolRefused("There is no memory with that number")


class _MemoryTool(Tool):
    def __init__(self, memories):
        if not isinstance(memories, Memories):
            raise TypeError("memories must be a Memories")
        self._memories = memories


class SaveMemory(_MemoryTool):
    NAME = "save_memory"
    DESCRIPTION = ("Saves this text on this computer, so NOVA can use it in later answers. "
                   "You can delete it again with --forget")
    FIELDS = {"text": str}

    def check(self, args):
        text = memory_text(args["text"])
        self._memories.check_new(text)
        return {"text": text}

    def preview(self, args):
        return ["Remember exactly this:", "  " + args["text"]]

    def run(self, args):
        return {"id": self._memories.add(args["text"])}


class ReadMemories(_MemoryTool):
    """Needs no approval: it changes nothing, and Guardian keeps notes from cloud models."""

    NAME = "read_memories"
    DESCRIPTION = "Reads what NOVA remembers"
    NEEDS_APPROVAL = False

    def run(self, args):
        return {"memories": self._memories.all()}


class ForgetMemory(_MemoryTool):
    """A number is never used again, so it can't come to mean another note."""

    NAME = "forget_memory"
    DESCRIPTION = "Deletes one memory for good. There is no undo"
    FIELDS = {"id": int}

    def preview(self, args):
        found = self._memories.get(args["id"])
        return ["Forget memory {}, saved on {}:".format(found["id"], found["saved"]),
                "  " + found["text"]]

    def run(self, args):
        self._memories.remove(args["id"])
        return {"id": args["id"]}
