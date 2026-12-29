"""Labels every answer with what code could prove about it.

    failed      a check proved something wrong with it
    unproven    it passed every check, but may still be wrong
    unchecked   no check applies to this kind of answer, or it could not be checked

There is no label for "correct", because nothing here can show that. Code is
compiled but never run. No model is asked, so a model's opinion can't
change a label.
"""

import json
import os
import re
import subprocess
import sys

from .specialists import code_blocks
from .tables import facts, unknown_numbers

FAILED, UNPROVEN, UNCHECKED = "failed", "unproven", "unchecked"
MAX_CODE_BYTES = 20000
CHECK_SECONDS = 10
CHECKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "code_checker.py")

ONE_BLOCK = "holds exactly one code block"
VALID = "is valid Python {}.{}".format(*sys.version_info)
DEFINED = "every name it uses is defined"
CHANGED = "changes the code it was given"
QUOTED = "it quotes words that are in the text it was given"
SOURCED = "every number is in the data or was calculated by code"


def _inspect(code, known):
    """Compile the code in a process of its own. None if that gave no answer.

    Some short code overflows the stack of Python's compiler and ends the whole
    process, which can't be caught. The process gets none of NOVA's environment,
    so no API keys.
    """
    keep = {k: v for k, v in os.environ.items() if k.upper() == "SYSTEMROOT"}
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-S", CHECKER], env=keep, timeout=CHECK_SECONDS,
            input=json.dumps({"code": code, "known": known}).encode("ascii"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def check_code(task_input, answer):
    """Return the checks made on an answer that should be code, or None if it
    could not be checked.

    Each is ``{"check": ..., "passed": ..., "detail": ...}``. Later checks need the
    earlier ones to pass.
    """
    if len(answer.encode("utf-8", "surrogatepass")) > MAX_CODE_BYTES:
        return None
    checks = []

    def record(check, passed, detail=None):
        checks.append({"check": check, "passed": passed, "detail": detail})
        return passed

    blocks = [b for b in code_blocks(answer) if b.strip()]
    if not record(ONE_BLOCK, len(blocks) == 1):
        return checks
    code, given = blocks[0], task_input.get("material")
    # A name in the request or the original code may be defined somewhere else.
    known = re.findall(r"\w+", "{}\n{}".format(task_input.get("request"), given))
    found = _inspect(code, known)
    if found is None:
        return None
    if not record(VALID, found["valid"], found["line"] and "line {}".format(found["line"])):
        return checks
    record(DEFINED, not found["missing"], ", ".join(found["missing"]) or None)
    if given is not None:
        record(CHANGED, code.strip() != given.strip())
    return checks


def check_numbers(task_input, answer):
    """Say whether an answer about data uses any number that has no source."""
    # Code may write 500000 as 500_000.
    answer, material = (re.sub(r"(?<=\d)_(?=\d)", "", text)
                        for text in (answer, task_input.get("material") or ""))
    unknown = unknown_numbers(answer, task_input["request"], material,
                              "\n".join(facts(material)))
    return [{"check": SOURCED, "passed": not unknown, "detail": ", ".join(unknown) or None}]


def check_quote(task_input, answer):
    """Say whether a document reader's answer is backed by the document's own words."""
    checks = check_numbers(task_input, answer)
    if re.fullmatch(r"\s*\[missing:[^\]]*\]\s*", answer):
        return checks

    def plain(text):
        return " ".join(re.sub(r"[\"'\u2018\u2019\u201c\u201d*`]", "", text).split()).lower()

    # Small models also write it on the answer's own line, or with the words below it.
    quotes = [plain(q).rstrip(".)]") for q in re.findall(r"\bQUOTE\W*:\s*(.*)", answer)]
    found = len(quotes) == 1 and len(quotes[0]) >= 3 and quotes[0] in plain(
        task_input["material"])
    return checks + [{"check": QUOTED, "passed": found, "detail": None}]


def status_of(checks):
    if not checks:
        return UNCHECKED
    return UNPROVEN if all(c["passed"] for c in checks) else FAILED


class TaskCritic:
    """Assesses successful answers. Agents and workflows can't set their own label."""


    def assess(self, task, output):
        checks = None
        try:
            if task.agent in ("coder", "debugger", "reviewed-code"):
                checks = check_code(task.input, output["response"])
            elif task.agent == "analyst":
                checks = check_numbers(task.input, output["response"])
            elif task.agent in ("reader", "researcher", "memory-keeper"):
                checks = check_quote(task.input, output["response"])
            elif task.agent in ("read-document", "read-page", "recall"):
                checks = check_quote({**task.input, "material": output["material"]},
                                     output["response"])
        except Exception:
            pass  # not checked, and labelled so
        return {"status": status_of(checks), "checks": checks or []}
