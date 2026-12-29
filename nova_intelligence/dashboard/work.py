"""What the person signed in to the dashboard has asked for: one piece of work at a time.

It runs the same commands as the terminal, in a thread of its own. When they ask something,
the thread waits here until the page sends the answer. Nothing is saved: the conversation is
gone when they sign out or NOVA stops.
"""
import os
import secrets
import sys
import threading

from nova_intelligence import actions
from nova_intelligence.orchestration.tools import APPROVAL_SECONDS

ASK_SECONDS = 1800.0
CLOSING_SECONDS = 5.0
# What the page can start, and whether it needs a file or an address as well.
KINDS = {"ask": False, "read": True, "web": True, "recall": False}


class Busy(Exception):
    """NOVA is still doing the last thing."""


class Work(actions.User):
    """One command. Its thread calls the User's methods, and requests call the others."""

    def __init__(self, owner, request, args, provider, talk):
        self.id, self.owner, self.request = secrets.token_hex(8), owner, request
        self._args, self._provider, self._talk = args, provider, talk
        self._lines, self._question, self._reply = [], None, None
        self._closed, self.busy = False, True
        self._changed = threading.Condition()
        self._thread = threading.Thread(target=self._go, daemon=True)

    def start(self):
        self._thread.start()

    def _go(self):
        try:
            actions.run(self._args, self, self._provider)
        except KeyboardInterrupt:  # it was closed
            pass
        except BaseException as exc:  # its text may be private
            name = type(exc).__name__
            print("The dashboard's work failed ({}).".format(name), file=sys.stderr)
            with self._changed:
                self._lines.append({"kind": "problem", "text":
                                    "Something went wrong inside NOVA ({}).".format(name)})
        finally:
            with self._changed:
                self.busy = False

    # ---- for the command
    def _add(self, kind, text):
        with self._changed:
            if self._closed:
                raise KeyboardInterrupt
            self._lines.append({"kind": kind, "text": actions.printable(text)})

    def say(self, text):
        self._add("say", text)

    def problem(self, text):
        self._add("problem", text)

    def _wait(self, seconds, **question):
        """Put a question on the page and return the reply. EOFError: there was none."""
        with self._changed:
            self._question, self._reply = {"id": secrets.token_hex(8), **question}, None
            self._changed.wait_for(lambda: self._closed or self._reply is not None, seconds)
            self._question = None
            if self._closed:
                raise KeyboardInterrupt
            if self._reply is None:
                raise EOFError
            return self._reply

    def ask(self, prompt):
        return self._wait(ASK_SECONDS, kind="ask", text=actions.printable(prompt))

    def list_options(self, options):
        """The page shows them all as buttons."""

    def pick(self, prompt, options):
        return self._wait(ASK_SECONDS, kind="pick", text="Which agent should do it?",
                          options=[{"name": n, "about": about} for n, about in options.items()])

    def approve(self, request):
        code = "{:04d}".format(secrets.randbelow(10_000))
        try:
            allowed = self._wait(APPROVAL_SECONDS, kind="approve", text=request.text(),
                                 code=code) == code
        except EOFError:
            self.say("You didn't answer in time, so it was refused.")
            return False
        self.say("You allowed this once." if allowed else "You refused.")
        return allowed

    def earlier(self):
        return list(self._talk)

    def answered(self, question, answer):
        self._talk.append((question, answer))

    # ---- for the page
    def look(self, after):
        with self._changed:
            return {"id": self.id, "request": self.request, "busy": self.busy,
                    "lines": self._lines[after:], "count": len(self._lines),
                    "question": self._question}

    def answer(self, question, reply):
        """Whether the reply fitted the question that is open now. Each takes one reply."""
        with self._changed:
            now = self._question
            if now is None or now["id"] != question:
                return False
            if now["kind"] == "pick" and reply not in [o["name"] for o in now["options"]] + ["q"]:
                return False
            self._question, self._reply = None, reply
            self._changed.notify_all()
            return True

    def close(self):
        """Refuse what is waiting, and stop before the next step."""
        with self._changed:
            self._closed = True
            self._lines, self._question = [], None
            self._changed.notify_all()

    def join(self):
        self._thread.join(CLOSING_SECONDS)


class Desk:
    """Holds the work. ``owner`` is the sign-in it belongs to, and no other can see it."""

    def __init__(self, provider, data, space, folders):
        self._provider, self._data, self._space = provider, data, space
        self._given = folders
        self.folders = [os.path.abspath(folder) for folder in folders or ["."]]
        self._lock = threading.Lock()
        self._work, self._talk = None, []

    def start(self, owner, allowed, kind, request, about):
        """allowed: whether the sign-in still holds, checked again so that none slips past
        ``close``. Returns the work's id, or None if it doesn't."""
        given = {}
        if kind == "read":  # a plain name is looked for in the first folder
            given["read"] = os.path.join(self.folders[0], about.strip().strip('"'))
        elif kind != "ask":
            given[kind] = about if KINDS[kind] else True
        args = actions.options(
            request=request, folder=self._given and list(self._given), space=self._space,
            data=None if self._space else self._data, **given)
        with self._lock:
            if not allowed():
                return None
            if self._work is not None and self._work.busy:
                raise Busy
            self._work = Work(owner, request, args, self._provider, self._talk)
            self._work.start()
            return self._work.id

    def _mine(self, owner):
        return self._work if self._work is not None and self._work.owner == owner else None

    def look(self, owner, work, after):
        """What is new since ``after`` lines of ``work``, or all of it if that is not the
        work at hand."""
        with self._lock:
            mine = self._mine(owner)
            found = {"id": None, "busy": False} if mine is None else mine.look(
                after if work == mine.id else 0)
            return {**found, "folders": self.folders, "space": self._space}

    def answer(self, owner, question, reply):
        with self._lock:
            mine = self._mine(owner)
            return mine is not None and mine.answer(question, reply)

    def forget(self):
        """Begin a new conversation."""
        with self._lock:
            if self._work is not None and self._work.busy:
                raise Busy
            self._work, self._talk = None, []

    def close(self):
        """The sign-in has ended."""
        with self._lock:
            self._talk = []
            if self._work is not None:
                self._work.close()
            return self._work
