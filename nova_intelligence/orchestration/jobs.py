"""Jobs of several steps, which only look and write answers.

A person approves the whole list of steps before the first one runs. It is made from
their own words, before anything is opened, so no file, page or answer can add a step,
change the order or choose a file. NOVA's code finds the files and pages in the request;
a model only suggests what to do with them.

Each step is an ordinary task, with its own permissions, approval, checks and record.
Code passes the results on. The job stops at the first step that fails, finds nothing,
or gives an answer that a check proved wrong, because later steps would build on it.
"""

import os
import re
from dataclasses import dataclass

from .files import TEXT_TYPES
from .passages import select
from .specialists import MAX_PLAN_STEPS, PLAN_STEPS, SPECIALISTS, code_blocks
from .task_critic import FAILED

OPENS = {"read": "opens a file", "web": "opens a web page"}
HELPERS = {**OPENS, **PLAN_STEPS}
NEED_MATERIAL = ("reader", "reviewer")
# Part of a table gives wrong totals, and part of a program looks broken.
NEED_ALL = ("analyst", "coder", "debugger", "reviewer")
ANSWERS = ("reader", "analyst", "notes")
MAX_JOB_BYTES = 1000
MAX_STEP_BYTES = 3000  # the most the model reads in time without a graphics card
LIMITS = {agent.NAME: min(MAX_STEP_BYTES, agent.MAX_INPUT_BYTES) for agent in SPECIALISTS}
_TYPES = "|".join(sorted((t[1:] for t in TEXT_TYPES), key=len, reverse=True))
SOURCES = re.compile(
    r'(?P<web>https?://[^\s"<>]+)'
    r'|"(?P<quoted>[^"\n]+\.(?:{0}))"'
    r'|(?P<full>[A-Za-z]:[\\/][^"<>|?*\n]*?\.(?:{0}))(?!\w)'
    r'|(?P<name>[\w.\\/-]+\.(?:{0}))(?!\w)'.format(_TYPES), re.I)


OPENING = re.compile(r"\W*(?:read|open|load|view|get)\b(?:\W|\b(?:the|this|file|document|page|"
                     r"web|website|contents?|text|of|from|at|in|and)\b)*", re.I)
# Some of these are also harmless nouns, so they only lead to a reminder.
ACTIONS = re.compile(r"\b(send|e-?mail|post|publish|upload|download|print|save|delete|remove|"
                     r"rename|move|overwrite|install|run|execute|buy|order|book|pay|call|"
                     r"remind)(?:s|ing)?\b", re.I)


class PlanProblem(ValueError):
    """The steps can't be used, for the reason given."""


class JobStopped(Exception):
    """The job ended early, for the reason given."""


@dataclass(frozen=True)
class Step:
    helper: str
    job: str  # what to do, or the file or address to open
    uses: tuple = ()  # the numbers of the earlier steps whose results it gets


def sources_in(request):
    """The files and pages that a request names, as steps that open them."""
    found = []
    for match in SOURCES.finditer(request):
        kind = "web" if match["web"] else "read"
        value = match[match.lastgroup]
        step = kind, value.rstrip(".,;:!?)'") if kind == "web" else value
        if step not in found:
            found.append(step)
    return found


def read_step(line):
    """A step typed as ``helper: job``, with ``(uses 1, 2)`` at the end if wanted."""
    found = re.fullmatch(r"\s*(?:\d+[.)]\s*)?([\w-]+)\s*:\s*(\S.*?)\s*"
                         r"(?:\(uses\s+(\d[\d, ]*)\)\s*)?", line)
    if found is None:
        raise PlanProblem("write each step as a helper, a colon and what it should do")
    uses = None if found[3] is None else tuple(map(int, re.findall(r"\d+", found[3])))
    return found[1].lower(), found[2], uses


def short_names(request):
    """The request with only the name of each file, which a small model plans better with."""
    return SOURCES.sub(lambda m: m[0] if m["web"] else re.split(
        r"[\\/]", m[0].strip('"'))[-1], request)


def only_opens(job):
    """Whether a suggested step just opens what is already open. If it stayed, the next
    step would get a summary in place of the file."""
    return OPENING.fullmatch(SOURCES.sub("", job)) is not None


def not_possible(request):
    """Words in a request that ask for something no helper can do."""
    return list(dict.fromkeys(w.lower() for w in ACTIONS.findall(SOURCES.sub("", request))))


def make_plan(steps, finished=True, folder="."):
    """Check ``(helper, job, uses)`` steps and return the plan, or raise PlanProblem.

    If uses is None, reader and analyst get the files and pages themselves: another step's
    answer may leave out what they need. Other steps get everything not used so far.
    finished=False allows more steps to follow. folder is where a plain file name is.
    """
    if not 1 <= len(steps) <= MAX_PLAN_STEPS:
        raise PlanProblem("a job needs 1 to {} steps, counting each file and page".format(
            MAX_PLAN_STEPS))
    plan, waiting = [], []
    for number, (helper, job, uses) in enumerate(steps, 1):
        def refuse(why):
            raise PlanProblem("step {}: {}".format(number, why))
        if helper not in HELPERS:
            refuse("{} is not a helper. Choose from {}".format(
                ascii(helper)[:30], ", ".join(HELPERS)))
        if not job.strip() or not job.isprintable():
            refuse("say in plain text what it should do")
        if len(job.encode("utf-8", "replace")) > MAX_JOB_BYTES:
            refuse("it is over {:,} bytes".format(MAX_JOB_BYTES))
        if helper in OPENS or helper == "notes":
            if uses:
                refuse("{} can't use an earlier step".format(helper))
            uses = ()
            if helper == "read":
                job = os.path.abspath(os.path.join(folder, job.strip('"')))
        else:
            opened = [n for n, step in enumerate(plan, 1) if step.helper in OPENS]
            if uses is None:
                uses = waiting
                if helper in ANSWERS and opened:
                    uses = [n for n in opened if n in waiting] or opened
            uses = tuple(sorted(set(uses)))
            if any(not 1 <= n < number for n in uses):
                refuse("it can only use earlier steps")
            if not uses and helper in NEED_MATERIAL:
                refuse("there is nothing for {} to look at".format(helper))
            # An answer replaces what it used, but a review goes on beside the code.
            if helper != "reviewer":
                waiting = [n for n in waiting if n not in uses]
        waiting.append(number)
        plan.append(Step(helper, job, uses))
    if finished and plan[-1].helper in OPENS:
        raise PlanProblem("the last step only opens something. Say what to do with it")
    used = {n for step in plan for n in step.uses}
    for number, step in enumerate(plan, 1):
        if finished and step.helper in OPENS and number not in used:
            raise PlanProblem("step {}: it opens something that no later step uses".format(number))
    return tuple(plan)


def material_for(step, plan, results):
    """Return ``(material, complete)`` for a step: the results it uses, shortened to fit.
    Raise JobStopped if they don't fit and the step needs all of them."""
    texts = {}
    for number in step.uses:
        text, source = results[number], plan[number - 1]
        if source.helper not in OPENS:
            code = code_blocks(text)
            if step.helper in ("coder", "debugger", "reviewer") and len(code) == 1:
                text = code[0]
            elif source.helper in ANSWERS:  # "February" says little without the question
                text = "Question: {}\nAnswer: {}".format(source.job, text)
        texts[number] = text
    # A label would spoil a table, so there is none if only one thing is used.
    labels = {n: "" if len(texts) == 1 else "FROM {}:\n".format(
        os.path.basename(plan[n - 1].job) or plan[n - 1].job if plan[n - 1].helper in OPENS
        else "STEP {}".format(n)) for n in texts}
    left = LIMITS[step.helper] - len((step.job + "\n".join(labels.values())).encode("utf-8"))
    parts, complete = {}, True
    # The shortest first, so that what it doesn't need is left for the others.
    for count, number in enumerate(sorted(texts, key=lambda n: len(texts[n].encode("utf-8")))):
        part, whole = select(texts[number], step.job, max(0, left // (len(texts) - count)))
        left -= len(part.encode("utf-8"))
        parts[number] = labels[number] + part
        complete = complete and whole
    if not complete and step.helper in NEED_ALL:
        raise JobStopped("{} needs all of it, and it is too long: the job and what it uses can "
                         "be at most {:,} bytes".format(step.helper, LIMITS[step.helper]))
    return "\n".join(parts[n] for n in step.uses), complete


def run_plan(plan, execute):
    """Run an approved plan. ``execute(agent, input)`` runs one task and returns its result.

    Yields ``(number, None, None)`` before each step and ``(number, result, complete)``
    after it. Raises JobStopped if the job can't go on.
    """
    results = {}
    for number, step in enumerate(plan, 1):
        yield number, None, None
        complete = True
        if step.helper == "read":
            result = execute("open-file", {"path": step.job})
        elif step.helper == "web":
            result = execute("open-page", {"address": step.job})
        elif step.helper == "notes":
            result = execute("recall", {"request": step.job})
        else:
            material, complete = material_for(step, plan, results)
            result = execute(step.helper, {
                "request": step.job, **({"material": material} if step.uses else {})})
        if not result.success:
            raise JobStopped("{} ({})".format(result.error_message, result.error_code))
        output = result.output
        if output.get("moved"):
            raise JobStopped("the page has moved to another site. If you trust it, use this "
                             "address instead: " + output["moved"])
        text = output["text"] if step.helper in OPENS else output["response"]
        if text is None:
            raise JobStopped("NOVA remembers nothing yet")
        yield number, result, complete and output.get("complete", True)
        if step.helper not in OPENS:
            if number < len(plan) and result.critic["status"] == FAILED:
                raise JobStopped("a check proved something wrong with this answer, so nothing "
                                 "was built on it")
            if number < len(plan) and re.fullmatch(r"\s*\[missing:[^\]]*\]\s*", text):
                raise JobStopped("the answer isn't there, so there is nothing to go on with")
        results[number] = text

