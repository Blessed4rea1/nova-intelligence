"""What the person signed in to the dashboard has asked for: one piece of work at a time, and a
short list of what waits for its turn.

It runs the same commands as the terminal, in a thread of its own. When they ask something,
the thread waits here until the page sends the answer. Nothing is saved: the conversation is
gone when they sign out or NOVA stops.
"""
import os
import re
import secrets
import sys
import threading

from nova_intelligence import actions, spaces
from nova_intelligence.orchestration.limited_run import stop_when
from nova_intelligence.orchestration.tools import APPROVAL_SECONDS

ASK_SECONDS = 1800.0
CLOSING_SECONDS = 5.0
NO, MAY, MUST = "no", "may", "must"
# What the page can start. Whether it comes with a file, folder, address, number or name, and
# whether with a request.
KINDS = {"ask": (NO, MUST), "read": (MUST, MUST), "web": (MUST, MUST), "recall": (NO, MUST),
         "do": (NO, MAY), "edit": (MUST, MUST), "undo": (MAY, NO), "test": (MUST, MAY),
         "defend": (MAY, NO), "operate": (MAY, MUST), "remember": (NO, MUST),
         "memories": (NO, NO), "forget": (MUST, NO), "connect": (MAY, NO), "use": (MUST, MUST)}
OWN_STEPS = "A job with steps of your own"
TITLES = {"edit": "Change", "undo": "Undo a change", "test": "Test",
          "defend": "Look for weaknesses", "operate": "Look", "remember": "Remember",
          "memories": "Show what NOVA remembers", "forget": "Forget memory",
          "connect": "Programs", "use": "Use"}
MAX_WAITING = 5
MAX_KEPT = 30  # the newest that the page can show again after it is loaded anew


class Busy(Exception):
    """NOVA can't take this until it has finished something."""


class Unusable(Exception):
    """The page has to ask for something else, for the reason given."""


class Work(actions.User):
    """One command. Its thread calls the User's methods, and requests call the others."""

    def __init__(self, owner, request, args, provider, talk, folder=".", ended=lambda: None):
        self.id, self.owner, self.request = secrets.token_hex(8), owner, request
        self._args, self._provider, self._talk = args, provider, talk
        self._folder, self._ended = folder, ended
        self._lines, self._question, self._reply = [], None, None
        self._steps, self._step = [], 0
        self._stop, self._closed = False, False
        self.waiting, self.busy = True, True  # busy until it has ended
        self._changed = threading.Condition()
        self._thread = threading.Thread(target=self._go, daemon=True)

    def start(self):
        self.waiting = False
        self._thread.start()

    def _go(self):
        stop_when(lambda: self._stop)
        try:
            actions.run(self._args, self, self._provider)
        except BaseException as exc:  # its text may be private
            name = type(exc).__name__
            print("The dashboard's work failed ({}).".format(name), file=sys.stderr)
            self.problem("Something went wrong inside NOVA ({}).".format(name))
        finally:
            with self._changed:
                self.busy = False
            self._ended()

    # ---- for the command
    def _add(self, kind, text):
        with self._changed:
            if not self._closed:  # after a stop too, so that you hear what an action did
                self._lines.append({"kind": kind, "text": actions.printable(text)})

    def say(self, text):
        self._add("say", text)

    def problem(self, text):
        self._add("problem", text)

    def _wait(self, seconds, **question):
        """Put a question on the page and return the reply. EOFError: there was none."""
        with self._changed:
            self._question, self._reply = {"id": secrets.token_hex(8), **question}, None
            self._changed.wait_for(lambda: self._stop or self._reply is not None, seconds)
            self._question = None
            if self._stop:
                raise KeyboardInterrupt
            if self._reply is None:
                raise EOFError
            return self._reply

    def ask(self, prompt):
        return self._wait(ASK_SECONDS, kind="ask", text=actions.printable(prompt))

    def list_options(self, options):
        """The page shows them all as buttons."""

    def pick(self, prompt, options, title):
        return self._wait(ASK_SECONDS, kind="pick", text=title,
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

    def folder(self):
        return self._folder

    def steps(self, names):
        with self._changed:
            self._steps = list(names)

    def at(self, number):
        with self._changed:
            self._step = number

    # ---- for the page
    def look(self, after):
        with self._changed:
            return {"id": self.id, "request": self.request, "busy": self.busy,
                    "steps": self._steps, "step": self._step,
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

    def stop(self):
        """Refuse what is waiting for an answer and throw away what a model is writing. From now
        on every question and every model stops the command, so nothing new can begin. An
        action that has begun is left to finish, and the command may still say what it did."""
        with self._changed:
            self._stop = True
            self._question = None
            self._changed.notify_all()

    def close(self):
        """Stop, and hold nothing of it any longer."""
        with self._changed:  # in one go, so that no line slips in between
            self.stop()
            self._closed = True
            self._lines, self._steps, self.request = [], [], ""

    def join(self):
        self._thread.join(CLOSING_SECONDS)


class Desk:
    """Holds the work of one sign-in, which no other can see, in the order it was asked."""

    def __init__(self, provider, data, space, folders):
        self._provider, self._data, self._space = provider, data, space
        self._given = folders
        self.folders = [os.path.abspath(folder) for folder in folders or ["."]]
        self._lock = threading.Lock()
        self._running, self._works, self._talk = None, [], []

    def use(self, provider):
        """What is asked from now on goes to this model."""
        with self._lock:
            self._provider = provider

    def start(self, owner, allowed, kind, request, about):
        """allowed: whether the sign-in still holds, checked again so that none slips past
        ``close``. Returns the work's id, or None if it doesn't. It may have to wait."""
        about = (about or "").strip().strip('"')
        title = ": ".join(filter(None, (TITLES.get(kind), about, request.strip()))) or OWN_STEPS
        given = {"folder": self._given and list(self._given),
                 "request": request if request.strip() or kind == "do" else None}
        if kind in ("read", "edit", "test"):  # a plain name is looked for in the first folder
            given[kind] = os.path.join(self.folders[0], about)
        elif kind in ("defend", "operate"):
            folder = os.path.join(self.folders[0], about)
            if not spaces.inside(folder, self.folders):
                raise Unusable("NOVA can look only in: {}".format(", ".join(self.folders)))
            given.update({"defend": folder, "folder": None} if kind == "defend"
                         else {"operate": True, "folder": [folder]})
        elif kind == "forget":
            if not re.fullmatch(r"[0-9]{1,9}", about):
                raise Unusable("Type the number of the memory.")
            given[kind] = int(about)
        elif kind in ("undo", "connect"):
            given[kind] = about or {"undo": actions.NEWEST, "connect": actions.ALL}[kind]
        elif kind != "ask":
            given[kind] = about or True
        args = actions.options(space=self._space, data=None if self._space else self._data,
                               **given)
        with self._lock:
            if not allowed():
                return None
            if sum(work.waiting for work in self._works) >= MAX_WAITING:
                raise Busy
            work = Work(owner, title, args, self._provider, self._talk,
                        self.folders[0], self._next)
            self._works.append(work)
            while len(self._works) > MAX_KEPT and not self._works[0].busy:
                del self._works[0]
            self._start_next()
            return work.id

    def _next(self):
        with self._lock:
            self._start_next()

    def _start_next(self):
        if self._running is None or not self._running.busy:
            self._running = next((work for work in self._works if work.waiting), None)
            if self._running is not None:
                self._running.start()

    def _mine(self, owner):
        return [work for work in self._works if work.owner == owner]

    def look(self, owner, work, after):
        """What is new in ``work`` since ``after`` lines, or the oldest kept if there is no
        such work, and what comes after it."""
        with self._lock:
            mine = self._mine(owner)
            place = next((n for n, one in enumerate(mine) if one.id == work), None)
            if place is None:
                place, after = 0, 0
            begun = [one for one in mine if not one.waiting]
            return {
                **(mine[place].look(after) if place < len(begun) else
                   {"id": None, "busy": bool(mine)}),
                "next": begun[place + 1].id if place + 1 < len(begun) else None,
                "waiting": [{"id": one.id, "request": one.request} for one in mine if one.waiting],
                "folders": self.folders, "space": self._space}

    def answer(self, owner, question, reply):
        with self._lock:
            return any(work.answer(question, reply) for work in self._mine(owner))

    def stop(self, owner, work):
        """Stop it, or take it off the list if it still waits. False if it has ended."""
        with self._lock:
            found = next((w for w in self._mine(owner) if w.id == work and w.busy), None)
            if found is None:
                return False
            if found.waiting:
                self._works.remove(found)
            else:
                found.stop()
            return True

    def forget(self):
        """Begin a new conversation."""
        with self._lock:
            if any(work.busy for work in self._works):
                raise Busy
            self._works, self._talk = [], []

    def close(self):
        """The sign-in has ended. Returns the work that is still ending, or None."""
        with self._lock:
            for work in self._works:
                work.close()
            self._works, self._talk = [], []
            return self._running
