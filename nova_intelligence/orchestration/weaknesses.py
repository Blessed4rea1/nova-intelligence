"""Finds a few well-known weaknesses in Python code, and fixes the simplest ones.

The code is only parsed, never run. defence.py starts this file as its own process, because
some short code ends the whole process that parses it. It uses only the standard library.

Reads ``{"files": [text, ...], "fix": rule or null}`` from standard input. Prints one
``{"valid", "found": [[rule, line, fixable], ...], "text"}`` for each file, and whether
the rules still work: each must find its own bad example and pass its good one.
"""

import ast
import json
import re
import sys
from collections import namedtuple

Rule = namedtuple("Rule", "cwe title advice bad good")
RULES = {
    "tls-off": Rule(
        "CWE-295", "Certificate checks are switched off, so anyone on the way can read and "
        "change the traffic",
        "Leave the checks on. For your own certificate, give the path of its file instead.",
        "import requests\nrequests.get(u, verify=False)\n",
        "import requests\nrequests.get(u, verify='ca.pem')\n"),
    "yaml-load": Rule(
        "CWE-502", "Loading this YAML can run code that is hidden in the file",
        "Use yaml.safe_load.",
        "import yaml\nyaml.load(f)\n", "import yaml\nyaml.load(f, Loader=yaml.SafeLoader)\n"),
    "debug-on": Rule(
        "CWE-489", "Flask's debug mode lets a visitor run code if others can reach the app",
        "Turn it off, and switch it on for yourself with: flask run --debug",
        "from flask import Flask\napp.run(debug=True)\n",
        "from flask import Flask\napp.run(debug=False)\n"),
    "unpickle": Rule(
        "CWE-502", "Unpickling can run code that is hidden in the data",
        "It is fine only for data that nobody else could have changed. Otherwise use JSON.",
        "import pickle\npickle.loads(d)\n", "import json\njson.loads(d)\n"),
    "run-text": Rule(
        "CWE-95", "Text is run as Python code",
        "For plain values use ast.literal_eval. Never do this with text from outside.",
        "eval(text)\n", "import ast\nast.literal_eval(text)\n"),
    "shell-text": Rule(
        "CWE-78", "A command is put together from text, so part of it could be a second command",
        "Use subprocess.run with a list of words and without shell=True.",
        "import os\nos.system('ping ' + host)\n",
        "import subprocess\nsubprocess.run(['ping', host])\n"),
    "sql-text": Rule(
        "CWE-89", "A database query is put together from text, so a value could change its meaning",
        "Put a placeholder such as ? or %s in the query, and give the values separately.",
        "db.execute(f'SELECT * FROM t WHERE n = {n}')\n",
        "db.execute('SELECT * FROM t WHERE n = ?', (n,))\n"),
    "temp-name": Rule(
        "CWE-377", "Another program can take this temporary file name first",
        "Use tempfile.NamedTemporaryFile or tempfile.mkstemp.",
        "import tempfile\ntempfile.mktemp()\n", "import tempfile\ntempfile.mkstemp()\n"),
}
WEB = {"get", "post", "put", "patch", "delete", "head", "options", "request", "stream",
       "Client", "AsyncClient"}
UNSAFE_LOADERS = {"yaml." + name for name in ("Loader", "UnsafeLoader", "CLoader", "CUnsafeLoader")}
SQL = re.compile(r"\s*(?:select|insert|update|delete|replace|create|drop|alter)\s", re.I)


def is_true(node, value=True):
    return isinstance(node, ast.Constant) and node.value is value


def is_fixed_text(node):
    """Whether nothing outside the code can change this value."""
    if isinstance(node, (ast.List, ast.Tuple)):
        return all(map(is_fixed_text, node.elts))
    if isinstance(node, ast.JoinedStr):
        return all(isinstance(part, ast.Constant) for part in node.values)
    if isinstance(node, ast.BinOp):
        return is_fixed_text(node.left) and is_fixed_text(node.right)
    return isinstance(node, ast.Constant)


def starts_like_sql(node):
    """Whether this builds a query from a text that starts one and something else."""
    if is_fixed_text(node):
        return False
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        first = node.left
        while isinstance(first, ast.BinOp):
            first = first.left
    elif isinstance(node, ast.JoinedStr):
        first = node.values[0]
    elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
          and node.func.attr == "format"):
        first = node.func.value
    else:
        return False
    if isinstance(first, ast.JoinedStr) and first.values:
        first = first.values[0]
    return (isinstance(first, ast.Constant) and isinstance(first.value, str)
            and SQL.match(first.value) is not None)


class Finder:
    def __init__(self, tree):
        self.names, self.modules, self.found = {}, set(), []
        self.own = {n.name for n in ast.walk(tree)
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    self.modules.add(a.name.split(".")[0])
                    self.names[a.asname or a.name.split(".")[0]] = (
                        a.name if a.asname else a.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                self.modules.add(node.module.split(".")[0])
                for a in node.names:
                    self.names[a.asname or a.name] = node.module + "." + a.name
        self.web = bool(self.modules & {"requests", "httpx"})
        # A function called with arguments can't simply be swapped for another.
        self.called_with = {id(n.func) for n in ast.walk(tree)
                            if isinstance(n, ast.Call) and (n.args or n.keywords)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                self.call(node)
            elif isinstance(node, ast.Assign):
                self.assign(node)
            elif isinstance(node, ast.Attribute):
                if self.full_name(node) == "ssl._create_unverified_context":
                    self.add("tls-off", node, None if id(node) in self.called_with else (
                        node, ast.unparse(node.value) + ".create_default_context"))

    def add(self, rule, node, fix=None):
        """fix: the part of the code to replace, and what with."""
        self.found.append((rule, node.lineno, fix))

    def full_name(self, node):
        """Such as "yaml.load", whatever the file calls it. None if it wasn't imported."""
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name) or node.id not in self.names:
            return None
        return ".".join([self.names[node.id], *reversed(parts)])

    def assign(self, node):
        for target in node.targets:
            if isinstance(target, ast.Attribute):
                if target.attr == "verify" and self.web and is_true(node.value, False):
                    self.add("tls-off", node, (node.value, "True"))
                elif target.attr == "verify_mode" and self.full_name(node.value) == "ssl.CERT_NONE":
                    self.add("tls-off", node)

    def call(self, node):
        name, given = self.full_name(node.func), {k.arg: k.value for k in node.keywords}
        method = node.func.attr if isinstance(node.func, ast.Attribute) else None
        first = node.args[0] if node.args else None
        if self.web and (method in WEB or name in ("httpx.Client", "httpx.AsyncClient")
                         ) and is_true(given.get("verify"), False):
            self.add("tls-off", node, (given["verify"], "True"))
        if name in ("yaml.load", "yaml.load_all"):
            loader = given.get("Loader", node.args[1] if len(node.args) > 1 else None)
            if loader is None and None not in given:
                self.add("yaml-load", node, method and (node.func, "{}.safe_{}".format(
                    ast.unparse(node.func.value), method)))
            elif self.full_name(loader) in UNSAFE_LOADERS:
                self.add("yaml-load", node, isinstance(loader, ast.Attribute) and (
                    loader, ast.unparse(loader.value) + ".SafeLoader"))
        elif name in ("yaml.unsafe_load", "yaml.unsafe_load_all"):
            self.add("yaml-load", node, method and (node.func, "{}.{}".format(
                ast.unparse(node.func.value), method.replace("unsafe", "safe"))))
        elif name in ("pickle.load", "pickle.loads", "pickle.Unpickler"):
            self.add("unpickle", node)
        elif name == "tempfile.mktemp":
            self.add("temp-name", node)
        elif name in ("os.system", "os.popen"):
            if first is not None and not is_fixed_text(first):
                self.add("shell-text", node)
        elif name and name.startswith("subprocess.") and is_true(given.get("shell")):
            first = first if first is not None else given.get("args")
            if first is not None and not is_fixed_text(first):
                self.add("shell-text", node)
        elif (isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec")
              and node.func.id not in self.own and node.func.id not in self.names):
            if first is not None and not is_fixed_text(first):
                self.add("run-text", node)
        elif method == "run" and name is None and "flask" in self.modules \
                and is_true(given.get("debug")):
            self.add("debug-on", node, (given["debug"], "False"))
        elif method in ("execute", "executemany", "executescript") and first is not None \
                and starts_like_sql(first):
            self.add("sql-text", node)


def replace(text, fixes):
    """The text with each part of the code replaced. Everything else stays as it is."""
    lines = re.findall(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+", text)
    data, starts = b"", []
    for line in lines:
        starts.append(len(data))
        data += line.encode("utf-8")
    places = sorted(((starts[n.lineno - 1] + n.col_offset, starts[n.end_lineno - 1]
                      + n.end_col_offset, new) for n, new in fixes), reverse=True)
    for start, end, new in places:  # from the end, so earlier places stay right
        data = data[:start] + new.encode("utf-8") + data[end:]
    return data.decode("utf-8")


def inspect(text, fix=None):
    try:
        found = Finder(ast.parse(text)).found
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return {"valid": False, "found": [], "text": None}
    fixes = [f for rule, _, f in found if rule == fix and f]
    return {"valid": True, "text": replace(text, fixes) if fixes else None,
            "found": sorted([rule, line, bool(f)] for rule, line, f in found)}


def rules_work():
    return all(name in [f[0] for f in inspect(rule.bad)["found"]]
               and not inspect(rule.good)["found"] for name, rule in RULES.items())


if __name__ == "__main__":
    given = json.load(sys.stdin)
    print(json.dumps({"rules_work": rules_work(),
                      "files": [inspect(text, given["fix"]) for text in given["files"]]}))
