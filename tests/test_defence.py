"""--defend finds planted weaknesses, leaves harmless code alone, and proves its fixes."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from nova_intelligence import __main__ as nova
from nova_intelligence.orchestration import Backups, CheckProject, FixWeakness, ToolRefused
from nova_intelligence.orchestration import defence
from nova_intelligence.orchestration.tools import ask_at_terminal
from nova_intelligence.orchestration.weaknesses import RULES, inspect, rules_work
from tests.test_ask import AskBase, Scripted

KEY = "ghp" + "_" + "a1B2" * 9  # in pieces, so that no scanner takes it for a leak
TLS = "import requests\n\ndef get(u):\n    return requests.get(u, verify=False)  # caf\u00e9\n"


def rules(code):
    return [rule for rule, _, _ in inspect(code)["found"]]


class TestRules(unittest.TestCase):
    def test_each_rule_works_on_its_own_examples(self):
        self.assertTrue(rules_work())
        for name, rule in RULES.items():
            self.assertEqual(rules(rule.bad), [name])
            self.assertEqual(rules(rule.good), [])

    def test_other_ways_to_write_them(self):
        for name, code in (
                ("tls-off", "import requests as r\ns = r.Session()\ns.verify = False\n"),
                ("tls-off", "import httpx\nhttpx.AsyncClient(verify=False)\n"),
                ("tls-off", "from httpx import Client\nClient(verify=False)\n"),
                ("tls-off", "import ssl\nssl._create_default_https_context = "
                            "ssl._create_unverified_context\n"),
                ("tls-off", "import ssl\nc.verify_mode = ssl.CERT_NONE\n"),
                ("yaml-load", "from yaml import load\nload(f)\n"),
                ("yaml-load", "import yaml as y\ny.load(f, y.UnsafeLoader)\n"),
                ("yaml-load", "import yaml\nyaml.unsafe_load(f)\n"),
                ("unpickle", "from pickle import loads as l\nl(d)\n"),
                ("run-text", "exec(f'x = {y}')\n"),
                ("shell-text", "import subprocess as s\ns.run(f'ping {h}', shell=True)\n"),
                ("shell-text", "from os import popen\npopen(command)\n"),
                ("sql-text", "c.execute('SELECT * FROM t WHERE n = %s' % n)\n"),
                ("sql-text", "c.execute('DELETE FROM t WHERE n = ' + n + ';')\n"),
                ("sql-text", "c.execute('SELECT {} FROM t'.format(n))\n"),
                ("sql-text", "c.executemany('INSERT INTO ' f'{t} VALUES (?)', rows)\n")):
            with self.subTest(code):
                self.assertEqual(rules(code), [name])

    def test_harmless_code(self):
        for code in ("model.eval()\n", "df.eval('a + b')\n", "eval('1 + 1')\n",
                     "def eval(x):\n    return x\neval(y)\n", "x.verify = False\n",
                     "import os\nos.system('cls')\n", "import yaml\nyaml.safe_load(f)\n",
                     "import yaml\nyaml.load(f, Loader=yaml.CSafeLoader)\n",
                     "import subprocess\nsubprocess.run('dir', shell=True)\n",
                     "import subprocess\nsubprocess.run([a, b])\n", "job.run(debug=True)\n",
                     "import asyncio, flask\nasyncio.run(f(), debug=True)\n",
                     "c.execute('SELECT 1' + ' FROM t')\n", "c.execute(query)\n",
                     "plan.execute(f'step {n}')\n", "load(f)\n",
                     "import requests\nx(verify=False)\n",
                     "import requests\nrequests.get(u, verify=flag)\n", ""):
            with self.subTest(code):
                self.assertEqual(rules(code), [])

    def test_exact_fixes(self):
        for rule, old, new in (
                ("tls-off", TLS, TLS.replace("False", "True")),
                ("tls-off", "import ssl\nx = 'é'; c = ssl._create_unverified_context()\r\n",
                 "import ssl\nx = 'é'; c = ssl.create_default_context()\r\n"),
                ("yaml-load", "import yaml as y\na = y.load(\n    y.load(f))\n",
                 "import yaml as y\na = y.safe_load(\n    y.safe_load(f))\n"),
                ("yaml-load", "import yaml\nyaml.load(f, Loader=yaml.Loader)",
                 "import yaml\nyaml.load(f, Loader=yaml.SafeLoader)"),
                ("yaml-load", "import yaml\nyaml.unsafe_load_all(f)\n",
                 "import yaml\nyaml.safe_load_all(f)\n"),
                ("debug-on", "import flask\n\x0capp.run(port=1,\r\n  debug = True)\r\n",
                 "import flask\n\x0capp.run(port=1,\r\n  debug = False)\r\n")):
            with self.subTest(old):
                self.assertEqual(inspect(old, rule)["text"], new)
                self.assertNotIn(rule, rules(new))

    def test_what_has_no_exact_fix(self):
        for rule, code in (("yaml-load", "from yaml import load\nload(f)\n"),
                           ("tls-off", "import ssl\nssl._create_unverified_context(cafile=c)\n"),
                           *((r, RULES[r].bad) for r in (
                               "unpickle", "run-text", "shell-text", "sql-text", "temp-name"))):
            with self.subTest(code):
                self.assertEqual([f[2] for f in inspect(code, rule)["found"]], [False])
                self.assertIsNone(inspect(code, rule)["text"])


class ProjectBase(AskBase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = os.path.realpath(folder.name)

    def write(self, name, text):
        path = Path(self.top, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return str(path)

    def look(self):
        return CheckProject([self.top]).run({})

    def defend(self, *approve, extra=()):
        """Run the command. The person approves only these tools."""
        self.asked = []

        def ask(request, _read):
            self.asked.append(request)
            return ask_at_terminal(request, lambda prompt: (
                prompt.split()[1] if request.tool[5:] in approve else "yes"))
        with mock.patch.object(nova, "ask_at_terminal", ask):
            model = Scripted()
            code = self.run_nova("--defend", self.top, *extra, provider=model)
        self.assertEqual(model.sent, [])  # no model has a say in any of this
        return code


class TestLooking(ProjectBase):
    def test_finds_each_with_its_place(self):
        path = self.write("a/app.py", TLS + "x = eval(input())\n")
        notes = self.write("notes.md", "one\n\ntoken: " + KEY + "\n")
        found = self.look()
        self.assertEqual([(f["rule"], f["path"], f["line"], f["fix"]) for f in found["found"]],
                         [("tls-off", path, 4, True), ("run-text", path, 5, False),
                          ("exposed-key", notes, 3, False)])
        self.assertNotIn(KEY, json.dumps(found))
        self.assertEqual(found["files"], 2)

    def test_made_up_keys_a_project_lists_are_left_out(self):
        self.write("tests/fake_keys.txt", KEY + "\n")
        self.write("tests/test_a.py", "a = 1\nk = '" + KEY + "'\n")
        self.write("b.py", "k = '" + KEY[:-1] + "Z'\n")
        self.assertEqual([os.path.basename(f["path"]) for f in self.look()["found"]], ["b.py"])

    def test_what_it_leaves_out(self):
        for name in (".env", ".git/x.py", "venv/x.py", "node_modules/x.py", "photo.png"):
            self.write(name, TLS + KEY)
        self.write("ok.py", "x = 1\n")
        self.assertEqual((self.look()["files"], self.look()["found"]), (1, []))

    def test_what_it_can_not_check_is_listed(self):
        self.write("old.py", "print 'hello'\n" + "# " + KEY + "\n")
        self.write("latin.txt", b"caf\xe9")
        self.write("my_token.py", TLS)
        found = self.look()
        self.assertEqual([os.path.basename(p) for p, _ in found["skipped"]],
                         ["latin.txt", "my_token.py", "old.py"])
        self.assertEqual([f["rule"] for f in found["found"]], ["exposed-key"])

    def test_a_file_that_ends_the_check_does_not_hide_the_others(self):
        self.write("a.py", TLS)
        self.write("z.py", TLS)
        crash = self.write("m.py", "crash")
        real = subprocess.run

        def run(command, **options):
            if b'"crash"' in options["input"]:
                return mock.Mock(returncode=3, stdout=b"")
            return real(command, **options)
        with mock.patch.object(defence.subprocess, "run", run):
            found = self.look()
        self.assertEqual([p for p, _ in found["skipped"]], [crash])
        self.assertEqual(len(found["found"]), 2)

    def test_links_are_not_followed(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        Path(other.name, "x.py").write_text(TLS, encoding="utf-8")
        link = os.path.join(self.top, "linked")
        if os.name == "nt":  # a junction needs no special rights
            subprocess.run(["cmd", "/c", "mklink", "/J", link, other.name], check=True,
                           stdout=subprocess.DEVNULL)
            self.addCleanup(os.rmdir, link)
        else:
            os.symlink(other.name, link)
        self.assertEqual((self.look()["files"], self.look()["found"]), (0, []))

    def test_too_much_is_refused(self):
        self.write("a.py", TLS)
        for limit in ("MAX_FILES", "MAX_BYTES"):
            with mock.patch.object(defence, limit, 0), self.assertRaises(ToolRefused):
                self.look()

    def test_checks_that_do_not_work_give_no_result(self):
        self.write("a.py", TLS)
        answer = mock.Mock(returncode=0, stdout=b'{"rules_work": false, "files": []}')
        with mock.patch.object(defence.subprocess, "run", return_value=answer), \
                self.assertRaisesRegex(ToolRefused, "don't work"):
            self.look()

    def test_the_checker_gets_no_settings_and_no_code_runs(self):
        mark = os.path.join(self.top, "ran")
        self.write("a.py", "open({!r}, 'w')\n".format(mark))
        with mock.patch.dict(os.environ, NOVA_KEY="x"), mock.patch.object(
                defence.subprocess, "run", side_effect=subprocess.run) as run:
            self.look()
        self.assertLessEqual({k.upper() for k in run.call_args[1]["env"]}, {"SYSTEMROOT"})
        self.assertFalse(os.path.exists(mark))


class TestFixing(ProjectBase):
    def fix(self, path, rule="tls-off", sha256=None):
        tool = FixWeakness([self.top], Backups(os.path.join(self.data, "b")))
        args = tool.check({"path": path, "rule": rule, "sha256": sha256 or defence.digest(
            Path(path).read_bytes())})
        tool.preview(args)
        return tool.run(args)

    def test_only_the_weakness_changes(self):
        path = self.write("a.py", b"\xef\xbb\xbf" + TLS.replace("\n", "\r\n").encode())
        done = self.fix(path)
        self.assertEqual((done["status"], done["left"]), ("fixed", []))
        self.assertEqual(Path(path).read_bytes(), b"\xef\xbb\xbf" + TLS.replace(
            "\n", "\r\n").replace("False", "True").encode())

    def test_partly(self):
        path = self.write("a.py", TLS + "import ssl\nc.verify_mode = ssl.CERT_NONE\n")
        done = self.fix(path)
        self.assertEqual((done["status"], done["left"]), ("partly", [6]))

    def test_no_proof_is_not_called_fixed(self):
        path, real = self.write("a.py", TLS), defence.inspect
        for after in (None, {"valid": False, "found": [], "text": None},
                      {"valid": True, "found": [["tls-off", 4, True]], "text": None},
                      {"valid": True, "found": [["run-text", 1, False]], "text": None}):
            self.write("a.py", TLS)
            with self.subTest(after), mock.patch.object(
                    defence, "inspect",
                    lambda texts, fix=None: real(texts, fix) if fix else [after]):
                self.assertEqual(self.fix(path)["status"], "inconclusive")

    def test_refusals(self):
        path = self.write("a.py", TLS)
        own = os.path.abspath(defence.__file__)
        for args in ({"rule": "sql-text"}, {"rule": "exposed-key"}, {"rule": "x"},
                     {"sha256": "0" * 64}):
            with self.subTest(args), self.assertRaises(ToolRefused):
                self.fix(path, **args)
        with self.assertRaises(ToolRefused):
            self.fix(self.write("a.txt", TLS))
        with self.assertRaisesRegex(ToolRefused, "own code"):
            FixWeakness([os.path.dirname(own)], Backups(self.data)).check(
                {"path": own, "rule": "tls-off", "sha256": "0" * 64})
        self.assertEqual(Path(path).read_text(encoding="utf-8"), TLS)


class TestCommand(ProjectBase):
    def test_find_fix_prove_and_undo(self):
        code = TLS + "import yaml\nyaml.load(f)\n"
        path = self.write("a.py", code)
        self.assertEqual(self.defend("check_project", "fix_weakness"), 0, self.out + self.err)
        self.assertEqual([r.tool for r in self.asked],
                         ["tool:check_project", "tool:fix_weakness", "tool:fix_weakness"])
        self.assertEqual(self.out.count("FIXED. The same check"), 2)
        self.assertIn("+    return requests.get(u, verify=True)", self.asked[1].text())
        self.assertEqual(Path(path).read_text(encoding="utf-8"),
                         code.replace("False", "True").replace("yaml.load", "yaml.safe_load"))
        self.assertEqual(self.defend("check_project"), 0)
        self.assertIn("None of the checks found anything", self.out)
        self.assertIn("doesn't prove", self.out)

    def test_nothing_changes_without_approval(self):
        path = self.write("a.py", TLS)
        self.assertEqual(self.defend(), 1)
        self.assertNotIn("CWE", self.out)
        self.assertEqual(self.defend("check_project"), 1)
        self.assertIn("a.py, line 4", self.out)
        self.assertIn("Left as it was", self.out)
        self.assertEqual(Path(path).read_text(encoding="utf-8"), TLS)

    def test_what_a_person_has_to_fix(self):
        self.write("a.py", "eval(x)\nkey = '" + KEY + "'\n")
        self.assertEqual(self.defend("check_project", "fix_weakness"), 1)
        self.assertEqual(len(self.asked), 1)
        self.assertIn("CWE-95", self.out)
        self.assertIn("CWE-798", self.out)
        self.assertNotIn(KEY, self.out)
        self.assertNotIn(KEY.encode(), Path(self.data, "nova_tasks.db").read_bytes())

    def test_only_the_folder_you_name(self):
        self.assertEqual(self.defend("check_project", extra=["--folder", self.top]), 2)
        self.assertIn("leave out --folder", self.err)
        self.assertEqual(self.run_nova("--defend", os.path.expanduser("~")), 2)
        self.assertEqual(self.run_nova("--defend", os.path.join(self.top, "none")), 2)
        self.assertEqual(self.run_nova("look", "--defend", self.top), 2)

    def test_an_empty_folder(self):
        self.assertEqual(self.defend("check_project"), 1)
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()
