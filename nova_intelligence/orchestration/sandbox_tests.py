"""Runs inside the sandbox: runs tests.py against code.py and prints one JSON report.

The tested code shares this process, so it could fake the report. NOVA checks the
report's form, treats it as information and never as proof.
"""

import ast
import json
import os
import sys
import types
import unittest

MAX_FAILURES = 20
MAX_TEXT = 300


def short(text):
    text = str(text).partition("\n")[0]
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "..."


def describe(exc):
    return short("{}: {}".format(type(exc).__name__, exc))


def last_line(trace, lines):
    """The line of the tests that was running."""
    found = ""
    while trace:
        if trace.tb_frame.f_code.co_filename == "tests.py":
            found = lines[trace.tb_lineno - 1].strip()
        trace = trace.tb_next
    return short(found)


def defined(tree):
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
    return names


def checks_nothing(tree):
    """Tests that hold no assertion, so they would pass whatever the code did."""
    return [node.name for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test")
            and not any(isinstance(part, ast.Assert)
                        or isinstance(part, ast.Attribute) and part.attr.startswith(
                            ("assert", "fail")) for part in ast.walk(node))]


class Result(unittest.TestResult):
    def __init__(self, lines):
        super().__init__()
        self.lines, self.passed, self.found = lines, 0, []

    def addSuccess(self, test):
        self.passed += 1

    def _add(self, test, error):
        if len(self.found) < MAX_FAILURES:
            self.found.append({"test": short(test.id().split(".")[-1]),
                               "line": last_line(error[2], self.lines),
                               "message": describe(error[1])})

    addFailure = addError = _add

    def addSubTest(self, test, subtest, error):
        if error is not None:
            self._add(test, error)


def load(name, path):
    with open(path, encoding="utf-8") as file:
        source = file.read()
    return source, ast.parse(source, name)


def report():
    try:
        code, code_tree = load("code.py", "code.py")
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        return {"problem": "The file is not valid Python: " + describe(exc)}
    try:
        tests, tests_tree = load("tests.py", "tests.py")
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        return {"problem": "The tests are not valid Python: " + describe(exc)}
    copied = sorted(defined(code_tree) & defined(tests_tree))
    if copied:
        return {"problem": "The tests hold their own copy of what they should test: "
                + short(", ".join(copied))}
    empty = checks_nothing(tests_tree)
    if empty:
        return {"problem": "Some tests check nothing: " + short(", ".join(empty))}

    module = types.ModuleType("code_under_test")
    sys.modules["code_under_test"] = module
    try:
        exec(compile(code_tree, "code.py", "exec"), module.__dict__)
    except BaseException as exc:  # even sys.exit()
        return {"problem": "The file could not be loaded: " + describe(exc)}
    names = {k: v for k, v in vars(module).items() if not k.startswith("__")}
    space = {**names, "unittest": unittest, "__name__": "tests"}
    try:
        exec(compile(tests_tree, "tests.py", "exec"), space)
    except BaseException as exc:
        return {"problem": "The tests could not be loaded: " + describe(exc)}

    suite = unittest.TestSuite()
    for value in list(space.values()):
        if (isinstance(value, type) and issubclass(value, unittest.TestCase)
                and value.__module__ == "tests"):
            suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(value))
    result = Result(tests.splitlines())
    suite.run(result)
    return {"ran": result.testsRun, "passed": result.passed, "failures": result.found}


if __name__ == "__main__":
    out = os.dup(1)
    os.dup2(0, 1)  # to nowhere: what the code prints is not part of the report
    found = json.dumps(report()).encode("ascii")
    os.write(out, found)
    os._exit(0)  # don't wait for threads the code left behind
