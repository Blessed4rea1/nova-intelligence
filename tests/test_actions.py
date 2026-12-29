"""The commands know nothing about who asked: whoever does gets the same checks, words and
approvals, and nothing reaches the screen or the keyboard behind their back."""
import ast
import contextlib
import io
import os
import unittest
from pathlib import Path
from unittest import mock

from nova_intelligence import __main__ as nova
from nova_intelligence import actions
from tests.test_ask import CODE, DEBUG, AskBase, Local


class Page(actions.User):
    """Stands in for any front end that is not the terminal."""

    def __init__(self, *replies, allow=()):
        self.replies, self.allow = list(replies), list(allow)
        self.said, self.problems, self.prompts, self.requests = [], [], [], []

    def say(self, text):
        self.said.append(text)

    def problem(self, text):
        self.problems.append(text)

    def ask(self, prompt):
        self.prompts.append(prompt)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def approve(self, request):
        self.requests.append(request)
        return self.allow.pop(0)


class Base(AskBase):
    def given(self, *args):
        """What the terminal makes of the same words."""
        seen = []
        with mock.patch.object(nova, "run", lambda args, *_: seen.append(args) or 0):
            nova.main([*args, "--data", self.data], provider=Local())
        return seen[0]

    def act(self, user, *args, provider=None):
        """Run a command for someone who is not at the terminal, which must stay silent."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                mock.patch("builtins.input", side_effect=AssertionError("keyboard")), \
                mock.patch("getpass.getpass", side_effect=AssertionError("keyboard")):
            code = actions.run(self.given(*args), user, provider or Local(CODE))
        self.assertEqual(out.getvalue(), "")
        return code


class TestAnyUser(Base):
    def test_the_same_words_as_in_the_terminal(self):
        with mock.patch.object(actions, "present", wraps=actions.present) as present:
            self.assertEqual(self.run_nova(DEBUG, replies=["x", "y"], provider=Local(CODE)), 0)
            page = Page("x", "y")
            self.assertEqual(self.act(page, DEBUG), 0)
        self.assertEqual(present.call_count, 2)
        said = "\n".join(page.said) + "\n"
        self.assertIn("That is not one of the choices.", said)
        self.assertEqual(said, self.out)
        self.assertEqual(page.prompts, self.prompts)

    def test_an_approval_goes_to_whoever_asked(self):
        for allow, code in ((True, 0), (False, 1), ("yes", 1), (None, 1)):
            with self.subTest(allow):
                page = Page(allow=[allow])
                note = "I like tea {}".format(allow)
                self.assertEqual(self.act(page, note, "--remember"), code)
                request, = page.requests
                self.assertIn(note, request.text())
                self.assertEqual(page.prompts, [])
        page = Page()
        self.assertEqual(self.act(page, "--memories"), 0)
        self.assertEqual([line.split("tea ")[1] for line in page.said], ["True"])

    def test_problems_and_stopping(self):
        page = Page()
        self.assertEqual(self.act(page, " "), 2)
        self.assertEqual((page.said, page.problems), ([], ["the request is empty"]))
        for stop in (EOFError(), KeyboardInterrupt()):
            page = Page(stop)
            self.assertEqual(self.act(page, DEBUG), 1)
            self.assertEqual((page.said[-1], page.problems), ("\nStopped.", []))
        with mock.patch.object(actions, "handle", side_effect=RuntimeError("a\x1b[2J\u202eb")):
            page = Page()
            self.assertEqual(self.act(page, "x"), 2)
        self.assertEqual(page.problems, ["a[2Jb"])

    def test_only_a_terminal_starts_the_dashboard(self):
        page = Page()
        with mock.patch.object(nova.server, "Dashboard") as made:
            self.assertEqual(self.act(page, "--dashboard"), 2)
        made.assert_not_called()
        self.assertIn("only be started in a terminal", page.problems[0])


class TestNothingAssumed(Base):
    def test_a_front_end_that_leaves_something_out(self):
        """An approval nobody answers is refused."""
        class Silent(Page):
            approve = actions.User.approve
        page = Silent()
        self.assertEqual(self.act(page, "I like tea", "--remember"), 1)
        self.assertFalse(os.path.exists(os.path.join(self.data, "nova_memory.db")))
        for name, args in (("say", ("x",)), ("problem", ("x",)), ("ask", ("x",)),
                           ("secret", ("x",)), ("approve", (None,))):
            with self.subTest(name), self.assertRaises(NotImplementedError):
                getattr(actions.User(), name)(*args)

    def test_the_commands_never_use_the_screen_or_keyboard_themselves(self):
        tree = ast.parse(Path(actions.__file__).read_text(encoding="utf-8"))
        used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                used |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                used |= {node.module} | {a.name for a in node.names}
        self.assertEqual(used & {"print", "input", "getpass", "sys", "argparse",
                                 "ask_at_terminal", "nova_intelligence.dashboard", "webbrowser"},
                         set())


if __name__ == "__main__":
    unittest.main()
