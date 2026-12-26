"""Compiles code without running it. Critic starts this file as its own process.

Reads ``{"code": ..., "known": [...]}`` from standard input and prints
``{"valid": ..., "line": ..., "missing": [...]}``. It uses only the standard
library, because it runs without access to the rest of NOVA.
"""

import ast
import builtins
import json
import symtable
import sys

BUILTINS = frozenset(dir(builtins)) | {"__file__", "__builtins__", "__class__"}
# Code using these can create names while it runs, or expects one to be missing.
DYNAMIC = frozenset({"globals", "locals", "vars", "exec", "eval", "NameError"})


def undefined_names(code, known=()):
    """Names the code reads but never defines or imports. ``known`` are left out.

    Empty if the code can create names in ways that can't be followed from here.
    """
    for node in ast.walk(ast.parse(code)):
        if (isinstance(node, ast.ImportFrom) and node.names[0].name == "*"
                or isinstance(node, ast.Name) and node.id in DYNAMIC):
            return []
    top = symtable.symtable(code, "<answer>", "exec")
    defined, used, tables = set(BUILTINS) | set(known), set(), [top]
    while tables:
        table = tables.pop()
        tables += table.get_children()
        for symbol in table.get_symbols():
            if table is top or symbol.is_declared_global():
                if symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace():
                    defined.add(symbol.get_name())
            if symbol.is_referenced() and (table is top or symbol.is_global()):
                used.add(symbol.get_name())
    return sorted(used - defined)


def inspect(code, known):
    try:
        compile(code, "<answer>", "exec", dont_inherit=True)
        return {"valid": True, "line": None, "missing": undefined_names(code, known)}
    except (SyntaxError, ValueError) as exc:
        return {"valid": False, "line": getattr(exc, "lineno", None), "missing": []}


if __name__ == "__main__":
    print(json.dumps(inspect(**json.load(sys.stdin))))
