"""The documents' links lead somewhere, their commands exist, and their lists are complete."""
import contextlib
import importlib
import io
import re
import shlex
import unittest
from pathlib import Path
from unittest import mock

from nova_intelligence.dashboard import server
from nova_intelligence.orchestration.specialists import SPECIALISTS
from nova_intelligence.providers import OllamaProvider

TOP = Path(__file__).resolve().parent.parent
PAGES = [TOP / "README.md", *sorted((TOP / "docs").glob("*.md")), TOP / "deploy/azure/README.md"]
FENCE = re.compile(r"(?ms)^ *```(\w*)\n(.*?)^ *```")
COMMAND = re.compile(r"python -m (nova_intelligence[\w.]*|demo\b)(.*)")


def text(page):
    return page.read_text(encoding="utf-8")


def anchors(page):
    """The names GitHub gives a page's headings."""
    found = re.findall(r"(?m)^#+ (.*)$", FENCE.sub("", text(page)))
    return {re.sub(r"[^\w\- ]", "", re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", h).strip().lower())
            .replace(" ", "-") for h in found}


def commands():
    """Every NOVA command in a code block, as (page, module, words)."""
    for page in PAGES:
        for _, block in FENCE.findall(text(page)):
            block = re.sub(r"\\\n\s*", " ", block)  # a command over several lines
            for module, rest in COMMAND.findall(block):
                rest = re.sub(r"\s#.*", "", rest).replace("\\", "/")
                yield page.name, module, shlex.split(rest)


def help_of(module, *words):
    out = io.StringIO()
    name = module + ".__main__" if (TOP / module.replace(".", "/")).is_dir() else module
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            importlib.import_module(name).main([*words, "--help"])
        except SystemExit as exc:
            if exc.code:
                return None
    return out.getvalue()


class TestDocuments(unittest.TestCase):
    def test_every_link_leads_somewhere(self):
        for page in PAGES:
            for address in re.findall(r"\]\(([^)\s]+)\)", FENCE.sub("", text(page))):
                if re.match(r"https?://", address):
                    continue
                with self.subTest(page.name, link=address):
                    path, _, anchor = address.partition("#")
                    target = (page.parent / path).resolve() if path else page
                    self.assertTrue(target.exists())
                    if anchor:
                        self.assertIn(anchor, anchors(target))

    def test_every_command_exists(self):
        found, shown = list(commands()), {}
        self.assertGreater(len(found), 60)
        for page, module, words in found:
            with self.subTest(page, command=" ".join([module, *words])):
                shown.setdefault((module, None), help_of(module))
                options = shown[module, None]
                self.assertIsNotNone(options)
                choices = re.search(r"\{([\w,-]+)\}\s*\.\.\.", options)
                if choices:
                    step = next((w for w in words if w in choices[1].split(",")), None)
                    self.assertIsNotNone(step, "no such step")
                    shown.setdefault((module, step), help_of(module, step))
                    options += shown[module, step]
                for word in words:
                    if word.startswith("-"):
                        self.assertRegex(options, re.escape(word) + r"(?![\w-])")

    def test_the_lists_are_complete(self):
        api = text(TOP / "docs/API.md")
        listed = set(re.findall(r"(?m)^\| `(GET|POST) (/api/[\w-]+)`", api))
        self.assertEqual(listed, set(server.ACTIONS))
        for agent in SPECIALISTS:
            self.assertIn("| `{0}` | `agent:{0}` |".format(agent.NAME), api)
        readme = text(TOP / "README.md")
        for page in PAGES[1:-1]:
            self.assertIn("docs/" + page.name, readme)

    def test_every_result_code_named_is_real(self):
        code = "".join(text(p) for p in (TOP / "nova_intelligence").rglob("*.py"))
        named = {c for page in PAGES for c in re.findall(
            r"`((?:PROVIDER|TASK|TOOL|APPROVAL|GUARDIAN|PLAN|AGENT|STEP|WORKFLOW|INPUT|ALIA|"
            r"CONTEXT)_[A-Z_]+)`", text(page))}
        self.assertGreater(len(named), 20)
        self.assertEqual({c for c in named if '"{}"'.format(c) not in code}, set())

    def test_the_example_in_the_api_document_works(self):
        example = next(block for kind, block in FENCE.findall(text(TOP / "docs/API.md"))
                       if kind == "python")
        out = io.StringIO()
        with mock.patch.object(OllamaProvider, "chat", lambda *_: "Hello"), \
                contextlib.redirect_stdout(out):
            exec(example.replace('"nova_tasks.db"', '":memory:"'), {})
        self.assertEqual(out.getvalue(), "unchecked Hello\n")


if __name__ == "__main__":
    unittest.main()
