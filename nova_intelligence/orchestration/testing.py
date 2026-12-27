"""Running tests against a file, inside the sandbox. See sandbox.py for the walls."""

import json
import os

from .sandbox import HERE, MEMORY_BYTES, SECONDS, Sandbox
from .tools import Tool, ToolRefused

MAX_CODE_BYTES = 20_000
STOPPED = {
    "time": "It was stopped after {:.0f} seconds. The code may never finish".format(SECONDS),
    "output": "It was stopped because it printed too much",
    "disk": "It was stopped because it wrote too much to its folder",
}


class RunTests(Tool):
    """Runs tests against code, once a person has approved exactly that code.

    ``root`` is where the sandbox may keep its temporary folders. The result says what
    the tests reported. The code they test could fake that, and the tests may be wrong.
    """

    NAME = "run_tests"
    DESCRIPTION = ("Runs the code below in a sandbox with no network and no access to your "
                   "files. It is stopped after {:.0f} seconds or {} MB of memory".format(
                       SECONDS, MEMORY_BYTES >> 20))
    FIELDS = {"code": str, "tests": str}
    TIME_LIMIT = 90.0  # copying Python for the first time can take 10 seconds or more

    def __init__(self, root):
        self._root = root

    def check(self, args):
        if os.name != "nt":
            raise ToolRefused("Code can only be run on Windows 10 or later")
        for name, text in args.items():
            try:
                size = len(text.encode("utf-8"))
            except UnicodeEncodeError:
                raise ToolRefused("The {} holds characters that can't be saved".format(name))
            if not text.strip() or size > MAX_CODE_BYTES:
                raise ToolRefused("The {} is empty or over {:,} bytes".format(
                    name, MAX_CODE_BYTES))
        return args

    def preview(self, args):
        lines = []
        for title, name in (("The code to test:", "code"), ("The tests:", "tests")):
            # Only line feeds divide lines here, so anything unusual shows as a code.
            text = args[name].replace("\r\n", "\n")
            lines += [title] + ["  | " + line for line in text.rstrip("\n").split("\n")]
        return lines

    def run(self, args):
        with open(os.path.join(HERE, "sandbox_tests.py"), "rb") as file:
            script = file.read()
        with Sandbox(self._root) as box:
            outcome = box.run("run.py", {"run.py": script, "code.py": args["code"].encode("utf-8"),
                                         "tests.py": args["tests"].encode("utf-8")})
        return read_report(outcome)


def read_report(outcome):
    """Turn what came out of the sandbox into a result, trusting none of its form."""
    result = {"status": "not_run", "ran": 0, "passed": 0, "failures": [], "problem": None}
    if outcome.stopped:
        return {**result, "problem": STOPPED[outcome.stopped]}
    try:
        report = json.loads(outcome.output)
        if set(report) == {"problem"} and isinstance(report["problem"], str):
            return {**result, "problem": report["problem"][:1000]}
        ran, passed, failures = report["ran"], report["passed"], report["failures"]
        clean = [{key: str(f[key])[:400] for key in ("test", "line", "message")}
                 for f in failures[:20]]
        if type(ran) is not int or type(passed) is not int or not 0 <= passed <= ran <= 10_000:
            raise ValueError("impossible numbers")
    except (ValueError, TypeError, KeyError, RecursionError):
        return {**result, "problem": "The code ended before the tests could report"}
    if not ran:
        return {**result, "problem": "No tests were found"}
    # Anything but a full pass is a failure, such as a skipped test.
    status = "passed" if passed == ran and not clean else "failed"
    return {"status": status, "ran": ran, "passed": passed, "failures": clean, "problem": None}
