"""The dashboard answers one person, on this computer, from its own page, and nobody else."""
import http.client
import json
import os
import re
import socket
import sqlite3
import threading
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest import mock

from nova_intelligence import __main__ as nova
from nova_intelligence import health
from nova_intelligence.dashboard import server, signin
from nova_intelligence.orchestration import TaskLog, ToolRefused
from nova_intelligence.providers import (ProviderConnectionError, ProviderHTTPError,
                                         ProviderTimeoutError)
from tests.test_ask import CODE, DEBUG, AskBase, Local

PASSWORD = "correct horse battery"
PRIVATE = "PRIVATE-WORDS"


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class Base(AskBase):
    def setUp(self):
        super().setUp()
        quick = mock.patch.dict(signin.SCRYPT, n=2 ** 4)
        quick.start()
        self.addCleanup(quick.stop)
        self.clock = Clock()


class TestPassword(Base):
    def test_only_a_salted_hash_is_kept(self):
        signin.set_password(PASSWORD)
        first = Path(signin.path()).read_text()
        self.assertNotIn(PASSWORD, first)
        self.assertEqual(set(json.loads(first)), {"salt", "scrypt"})
        os.remove(signin.path())
        signin.set_password(PASSWORD)
        self.assertNotEqual(first, Path(signin.path()).read_text())

    def test_the_hash_is_slow_to_guess_from(self):
        source = Path(signin.__file__).read_text(encoding="utf-8")  # the tests change the value
        self.assertIn('SCRYPT = {"n": 2 ** 17, "r": 8, "p": 1', source)

    def test_length_and_no_replacing(self):
        for bad in ("", "x" * 11, "x" * 201):
            with self.subTest(len(bad)), self.assertRaises(signin.SignInProblem):
                signin.set_password(bad)
        self.assertFalse(signin.is_set())
        signin.set_password("x" * 12)
        with self.assertRaises(signin.SignInProblem):
            signin.set_password(PASSWORD)
        self.assertIsNone(signin.SignIn().sign_in(PASSWORD))

    def test_a_damaged_file_lets_nobody_in(self):
        for text in ("", "[]", "{}", '{"salt": "00", "scrypt": "00"}',
                     json.dumps({"salt": "0" * 64, "scrypt": None}),
                     json.dumps({"salt": "0" * 64, "scrypt": "0" * 64, "more": "0" * 64})):
            Path(signin.path()).write_text(text)
            with self.subTest(text), self.assertRaises((signin.SignInProblem, ToolRefused)):
                signin.SignIn()

    def test_the_same_letters_typed_differently(self):
        signin.set_password("caf\u00e9 caf\u00e9 caf\u00e9")
        self.assertIsInstance(signin.SignIn().sign_in("cafe\u0301 cafe\u0301 cafe\u0301"), tuple)


class TestSignIn(Base):
    def setUp(self):
        super().setUp()
        signin.set_password(PASSWORD)
        self.said = []
        self.signin = signin.SignIn(self.said.append, self.clock)

    def test_it_takes_both_secrets(self):
        self.assertFalse(self.signin.allows(None, None))
        self.assertFalse(self.signin.allows("", ""))
        cookie, token = self.signin.sign_in(PASSWORD)
        self.assertTrue(self.signin.allows(cookie, token))
        for pair in ((cookie, None), (None, token), (cookie, cookie), (token, cookie), ("", ""),
                     (cookie, token + "x"), (cookie, "\u00e9")):
            with self.subTest(pair):
                self.assertFalse(self.signin.allows(*pair))
        self.assertTrue(self.signin.allows(cookie, token))

    def test_a_new_sign_in_ends_the_old_one_and_a_wrong_one_does_not(self):
        old = self.signin.sign_in(PASSWORD)
        self.assertIsNone(self.signin.sign_in("wrong"))
        self.assertTrue(self.signin.allows(*old))
        new = self.signin.sign_in(PASSWORD)
        self.assertFalse(set(old) & set(new))
        self.assertFalse(self.signin.allows(*old))
        self.assertTrue(self.signin.allows(*new))
        self.signin.sign_out()
        self.assertFalse(self.signin.allows(*new))

    def test_it_ends_without_use_and_after_a_day_of_use(self):
        both = self.signin.sign_in(PASSWORD)
        self.clock.now += signin.IDLE_SECONDS - 1
        self.assertTrue(self.signin.allows(*both, used=False))  # the page's own refresh
        self.clock.now += 1
        self.assertFalse(self.signin.allows(*both))
        both = self.signin.sign_in(PASSWORD)
        for _ in range(48):  # it is in use the whole time
            self.assertTrue(self.signin.allows(*both))
            self.clock.now += signin.LONGEST_SECONDS / 48
        self.assertFalse(self.signin.allows(*both))

    def test_guessing_gets_slower(self):
        waits = []
        for number in range(1, 13):
            self.assertIsNone(self.signin.sign_in("wrong"))
            if number >= 5:
                with mock.patch.object(signin, "_hash") as checked:  # not even looked at
                    waits.append(self.signin.sign_in(PASSWORD))
                checked.assert_not_called()
                self.clock.now += waits[-1]
        self.assertEqual(waits, [15, 30, 60, 120, 240, 300, 300, 300])
        self.assertIsInstance(self.signin.sign_in(PASSWORD), tuple)
        for _ in range(4):
            self.assertIsNone(self.signin.sign_in("wrong"))
        self.assertIsInstance(self.signin.sign_in(PASSWORD), tuple)
        self.assertEqual(self.said, ["WRONG_PASSWORD"] * 12 + [None] + ["WRONG_PASSWORD"] * 4
                         + [None])

    def test_guesses_sent_together_still_wait(self):
        found = []
        workers = [threading.Thread(target=lambda: found.append(self.signin.sign_in("wrong")))
                   for _ in range(20)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        self.assertEqual(found.count(None), 5)

    def test_a_very_long_guess_is_wrong_and_costs_nothing(self):
        with mock.patch.object(signin, "_hash") as checked:
            self.assertIsNone(self.signin.sign_in("x" * 201))
        checked.assert_not_called()


class ServerBase(Base):
    def setUp(self):
        super().setUp()
        signin.set_password(PASSWORD)
        self.provider = Local()
        self.server = self.make_server()
        self.server.signin._clock = self.clock
        worker = threading.Thread(target=self.server.serve_forever, args=(0.01,))
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_port

    def make_server(self):
        return server.Dashboard(self.provider, self.data, port=0)

    def send(self, method, path, body=None, drop=(), extra=(), **headers):
        """Send what the page would send, changed as asked. Returns (status, body, headers)."""
        sent = {"Host": self.server.name}
        if method == "POST":
            body = body if isinstance(body, bytes) else json.dumps(body or {}).encode()
            sent.update({"Origin": self.server.origin, "Content-Type": "application/json",
                         "Content-Length": str(len(body))})
        sent.update({k.replace("_", "-"): v for k, v in headers.items()})
        link = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            link.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in [*sent.items(), *extra]:
                if name not in drop:
                    link.putheader(name, value)
            link.endheaders(body)
            answer = link.getresponse()
            data = answer.read()
            return answer.status, data, answer.headers
        finally:
            link.close()

    def enter(self):
        """Sign in. Returns the headers every later request needs."""
        status, data, headers = self.send("POST", "/api/sign-in", {"password": PASSWORD})
        self.assertEqual(status, 200, data)
        self.cookie = headers["Set-Cookie"]
        return {"Cookie": self.cookie.split(";")[0], "X_Nova_Token": json.loads(data)["token"]}


class TestServer(ServerBase):
    def test_sign_in_look_and_sign_out(self):
        self.assertEqual(self.send("GET", "/api/health")[0], 401)
        mine = self.enter()
        self.assertEqual(self.cookie.split("; ")[1:], ["Path=/", "HttpOnly", "SameSite=Strict"])
        self.assertNotIn(mine["X_Nova_Token"], self.cookie)
        status, data, _ = self.send("GET", "/api/health", **mine)
        self.assertEqual(status, 200)
        self.assertEqual([p["name"] for p in json.loads(data)["parts"]],
                         ["Model", "Task log", "Sandbox", "ALIA", "CIE's records",
                          "The router's records", "Disk"])
        self.assertEqual(self.send("POST", "/api/sign-out", **mine)[0], 200)
        self.assertEqual(self.send("GET", "/api/health", **mine)[0], 401)
        self.assertEqual(self.commands(), [("command:sign-in", "done")])

    def test_the_pages_of_the_past(self):
        self.run_nova(DEBUG, replies=["y"], provider=Local(CODE))
        mine = self.enter()
        status, data, _ = self.send("POST", "/api/activity", {"show": "all", "skip": 0}, **mine)
        self.assertEqual((status, [r["what"] for r in json.loads(data)["runs"]]),
                         (200, ["Command: sign-in", "debugger"]))
        for address in ("/api/records", "/api/cie"):
            status, data, _ = self.send("GET", address, **mine)
            self.assertEqual(status, 200)
            self.assertIn("parts", json.loads(data))
        for body in ({}, {"show": "all"}, {"show": "x", "skip": 0}, {"show": [], "skip": 0},
                     {"show": "all", "skip": -1}, {"show": "all", "skip": True},
                     {"show": "all", "skip": "0"}, {"show": "all", "skip": 1.5},
                     {"show": "all", "skip": 10 ** 9}, {"show": "all", "skip": 0, "x": 0}):
            with self.subTest(body):
                self.assertEqual(self.send("POST", "/api/activity", body, **mine)[0], 400)

    def test_nothing_private_without_both_secrets(self):
        mine = self.enter()
        for address, method in (("/api/health", "GET"), ("/api/sign-out", "POST")):
            for drop in ({"Cookie"}, {"X_Nova_Token"}, set(mine)):
                with self.subTest(address, drop=drop):
                    left = {k: v for k, v in mine.items() if k not in drop}
                    self.assertEqual(self.send(method, address, **left)[0], 401)
        name, value = mine["Cookie"].split("=")
        for cookie in ("{0}=x; {0}={1}".format(name, value), "{0}={1}; {0}=x".format(name, value),
                       "x{}={}".format(name, value)):
            self.assertEqual(self.send("GET", "/api/health", **{**mine, "Cookie": cookie})[0], 401)
        self.assertEqual(self.provider.sent, [])
        self.assertEqual(self.send("GET", "/api/health", **mine)[0], 200)

    def test_every_address_but_the_page_and_sign_in_needs_the_sign_in(self):
        for method, address in server.ACTIONS:
            if address != "/api/sign-in":
                with self.subTest(address):
                    self.assertEqual(self.send(method, address)[0], 401)

    def test_other_names_for_this_computer_are_refused(self):
        mine = self.enter()
        for host in ("localhost:{}".format(self.port), "evil.example:{}".format(self.port),
                     "evil.example", "127.0.0.1", "", self.server.name + ".evil.example"):
            for address in ("/", "/api/health"):
                with self.subTest(host, address=address):
                    self.assertEqual(self.send("GET", address, **{**mine, "Host": host})[0], 403)
        self.assertEqual(self.send("GET", "/api/health", drop=("Host",), **mine)[0], 403)
        self.assertEqual(self.send("GET", "/api/health", extra=[("Host", "evil.example")],
                                   **mine)[0], 400)

    def test_other_pages_are_refused_even_with_every_secret(self):
        mine = self.enter()
        right = {"password": PASSWORD}
        for name, headers in (("site", {"Origin": "https://evil.example"}),
                              ("hidden", {"Origin": "null"}),
                              ("port", {"Origin": "http://127.0.0.1:1"}),
                              ("scheme", {"Origin": "https://" + self.server.name}),
                              ("cross", {"Sec_Fetch_Site": "cross-site"}),
                              ("same-site", {"Sec_Fetch_Site": "same-site"}),
                              ("typed", {"Sec_Fetch_Site": "none"})):
            with self.subTest(name):
                self.assertEqual(self.send("GET", "/api/health", **mine, **headers)[0], 403)
                self.assertEqual(self.send("POST", "/api/sign-out", **mine, **headers)[0], 403)
                self.assertEqual(self.send("POST", "/api/sign-in", right, **headers)[0], 403)
        self.assertEqual(self.send("POST", "/api/sign-out", drop=("Origin",), **mine)[0], 403)
        self.assertEqual(self.send("GET", "/api/health", Sec_Fetch_Site="same-origin", **mine)[0],
                         200)

    def test_requests_that_are_not_right(self):
        right = {"password": PASSWORD}
        for status, args, headers in (
                (415, {}, {"Content_Type": "text/plain"}),
                (415, {}, {"Content_Type": "application/x-www-form-urlencoded"}),
                (413, {}, {"Content_Length": "4097"}), (411, {}, {"Content_Length": "-1"}),
                (411, {}, {"Content_Length": "9" * 9}), (411, {"drop": ("Content-Length",)}, {}),
                (411, {}, {"Transfer_Encoding": "chunked"}),
                (400, {"extra": [("Content-Length", "3")]}, {}),
                (400, {"body": b"[]"}, {}), (400, {"body": b"\xff"}, {}), (400, {"body": b""}, {}),
                (400, {"body": b"[" * 4000}, {}), (400, {"body": {"password": 1}}, {}),
                (400, {"body": {"password": None}}, {}), (400, {"body": {**right, "x": 1}}, {}),
                (400, {"body": {}}, {})):
            with self.subTest(status, args=str(args)[:60], headers=headers):
                self.assertEqual(self.send("POST", "/api/sign-in", args.pop("body", right),
                                           **args, **headers)[0], status)
        self.assertIsNone(self.server.signin._session)
        self.assertEqual(self.commands(), [])

    def test_only_the_listed_addresses(self):
        mine = self.enter()
        for address in ("/api", "/api/health/", "/api/health?x=1", "/?x", "//",
                        "//api/health", "/app.py",
                        "/../server.py", "/..%2fserver.py", "/page/index.html", "/index.html",
                        "http://evil.example/", "/api/sign-in"):
            with self.subTest(address):
                status, data, headers = self.send("GET", address, **mine)
                self.assertEqual(status, 404)
                self.assertNotIn(b"evil", data)
        for method in ("PUT", "DELETE", "HEAD", "OPTIONS", "TRACE", "CONNECT"):
            with self.subTest(method):
                self.assertEqual(self.send(method, "/", **mine)[0], 501)
        self.assertEqual(self.send("POST", "/", **mine)[0], 404)

    def test_the_address_is_used_exactly_as_it_was_sent(self):
        """Python 3.10.6 and later shorten "//" to "/", and this must hold there too."""
        parse = server.Handler.parse_request

        def shortened(handler):
            found = parse(handler)
            handler.path = "/" + handler.path.lstrip("/")
            return found
        with mock.patch.object(server.Handler, "parse_request", shortened):
            self.assertEqual(self.send("GET", "//")[0], 404)
            self.assertEqual(self.send("GET", "/")[0], 200)

    def test_every_answer_tells_the_browser_to_be_strict(self):
        mine = self.enter()
        for method, address, given in (("GET", "/", {}), ("GET", "/app.js", {}),
                                       ("GET", "/api/health", mine), ("GET", "/api/health", {}),
                                       ("GET", "/x", {}), ("PUT", "/<b>", {}),
                                       ("GET", "/", {"Host": "evil.example"})):
            with self.subTest(method + address):
                _, data, headers = self.send(method, address, **given)
                for name, value in server.HEADERS.items():
                    self.assertEqual(headers.get_all(name), [value])
                self.assertNotIn("Python", str(headers))
                self.assertNotIn("Access-Control-Allow-Origin", headers)
                self.assertNotIn(b"<b>", data)
        rules = server.HEADERS["Content-Security-Policy"]
        self.assertNotIn("unsafe", rules)
        for rule in ("default-src 'none'", "script-src 'self'", "frame-ancestors 'none'",
                     "form-action 'none'", "require-trusted-types-for 'script'"):
            self.assertIn(rule, rules)

    def test_wrong_passwords_wait_and_are_recorded_without_their_text(self):
        for _ in range(5):
            self.assertEqual(self.send("POST", "/api/sign-in", {"password": PRIVATE})[0], 403)
        status, data, headers = self.send("POST", "/api/sign-in", {"password": PASSWORD})
        self.assertEqual((status, headers["Retry-After"]), (429, "16"))
        self.assertIn(b"Try again in 16 seconds", data)
        self.clock.now += 15
        self.enter()
        self.assertEqual(self.commands(), [("command:sign-in", "WRONG_PASSWORD")] * 5
                         + [("command:sign-in", "done")])
        with sqlite3.connect(os.path.join(self.home, "nova_tasks.db")) as db:
            text = str(db.execute("SELECT * FROM audit").fetchall())
        db.close()
        self.assertNotIn(PRIVATE, text)
        self.assertNotIn(PASSWORD, text)

    def test_it_signs_out_by_itself(self):
        mine = self.enter()
        self.clock.now += signin.IDLE_SECONDS - 1
        self.assertEqual(self.send("GET", "/api/health", X_Nova_Auto="1", **mine)[0], 200)
        self.clock.now += 1
        self.assertEqual(self.send("GET", "/api/health", **mine)[0], 401)

    def test_a_fault_says_nothing_about_itself(self):
        mine, err = self.enter(), StringIO()
        with mock.patch.object(health, "look", side_effect=RuntimeError(PRIVATE)), \
                redirect_stderr(err):
            status, data, _ = self.send("GET", "/api/health", **mine)
        self.assertEqual(status, 500)
        self.assertNotIn(PRIVATE, err.getvalue() + data.decode())
        self.assertIn("RuntimeError", err.getvalue())
        self.assertEqual(self.send("GET", "/api/health", **mine)[0], 200)

    def test_a_slow_request_does_not_hold_up_the_others(self):
        with socket.create_connection(("127.0.0.1", self.port)) as slow:
            slow.sendall(b"GET / HTTP/1.1\r\n")
            self.assertEqual(self.send("GET", "/")[0], 200)
        self.assertLessEqual(server.Handler.timeout, 10)

    def test_a_malformed_request_gets_a_plain_answer(self):
        with socket.create_connection(("127.0.0.1", self.port), 20) as link:
            link.sendall(b"<script> / HTTP/9.9\r\n\r\n")
            answer = b""
            while True:
                got = link.recv(4096)
                if not got:
                    break
                answer += got
        self.assertNotIn(b"<script>", answer)
        self.assertNotIn(b"Python", answer)

    def test_only_this_computer_and_only_one_server(self):
        self.assertEqual(self.server.socket.getsockname()[0], "127.0.0.1")
        if os.name == "nt":
            self.assertTrue(self.server.socket.getsockopt(socket.SOL_SOCKET,
                                                          socket.SO_EXCLUSIVEADDRUSE))
        for share in (False, True):  # sharing would let another program take over the address
            with self.subTest(share=share), socket.socket() as other:
                if share and os.name == "nt":
                    other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                with self.assertRaises(OSError):
                    other.bind(("127.0.0.1", self.port))
        with self.assertRaises(OSError):
            server.Dashboard(self.provider, self.data, port=self.port)


class TestPage(unittest.TestCase):
    """The files the browser gets. The browser's own rules are the second barrier."""

    def read(self, name):
        return Path(server.PAGE, name).read_text(encoding="utf-8")

    def test_text_is_never_made_into_page_code(self):
        self.assertNotRegex(self.read("app.js"),
                            r"innerHTML|outerHTML|insertAdjacent|document\.write|\beval\b"
                            r"|Function\(|DOMParser|createContextual"
                            r"|setAttribute\((?!\"aria-)|\.src\b"
                            r"|\.href\b|localStorage|console\.|javascript:")

    def test_nothing_comes_from_elsewhere_and_nothing_is_inline(self):
        page = self.read("index.html")
        self.assertNotRegex(page, r"(?i)https?:|\son\w+=|\sstyle=|<style"
                                  r"|<script(?! src=\"/app\.js\")")
        self.assertEqual(set(re.findall(r"(?:src|href)=\"([^\"]*)\"", page)),
                         {"/icon.svg", "/app.css", "/app.js"})
        self.assertNotRegex(self.read("app.css"), r"url\(|@import|https?:")
        self.assertNotRegex(self.read("app.js"), r"https?:")

    def test_only_these_files_are_served(self):
        self.assertEqual(sorted(name for name, _ in server.FILES.values()),
                         sorted(os.listdir(server.PAGE)))


class TestHealth(Base):
    def look(self, found=None):
        provider = Local()
        if found is not None:
            provider.found = found
        return {p["name"]: (p["state"], p["text"])
                for p in health.look(provider, self.data)["parts"]}

    def test_well(self):
        parts = self.look()
        self.assertEqual({n: s for n, (s, _) in parts.items()},
                         {"Model": "ok", "Task log": "nothing", "Sandbox": "nothing",
                          "ALIA": "nothing", "CIE's records": "nothing",
                          "The router's records": "nothing", "Disk": "ok"})
        self.assertIn("Q4<U+001B>[2J", parts["Model"][1])  # hidden characters show
        self.assertEqual(os.listdir(self.data), [])  # it only looks

    def test_no_model(self):
        self.assertEqual(self.look(ProviderConnectionError("x"))["Model"],
                         ("problem", "The model small:3b can't be used: " + health.CHECKS[
                             ProviderConnectionError]))
        self.assertRegex(self.look(ProviderHTTPError(404, "x"))["Model"][1],
                         r"small:3b can't be used: .*\n.*ollama list")

    def test_answers_and_a_damaged_log(self):
        self.run_nova(DEBUG, replies=["y"], provider=Local(CODE))
        self.assertEqual(self.look()["Answers"],
                         ("ok", "Of the model's last 1 tasks, 1 gave an answer."))
        self.run_nova(DEBUG, replies=["y"], provider=Local(ProviderTimeoutError(PRIVATE)))
        self.assertEqual(self.look()["Answers"], (
            "look", "Of the model's last 2 tasks, 1 gave an answer. The newest one failed: "
                    "PROVIDER_TIMEOUT."))
        with TaskLog(os.path.join(self.data, "nova_tasks.db")):  # while NOVA is working
            self.assertEqual(self.look()["Task log"][0], "ok")
        with open(os.path.join(self.data, "nova_tasks.db"), "r+b") as file:
            file.write(b"damaged!")
        parts = self.look()
        self.assertEqual(parts["Task log"][0], "problem")
        self.assertNotIn("Answers", parts)
        self.assertEqual(parts["Disk"][0], "ok")

    def test_the_last_time_the_sandbox_and_alia_were_used(self):
        def used(name, error):
            return {"name": name, "result": error, "at": 86400.0 * 400, "cloud": None,
                    "approved": True}

        for name, what in (("Sandbox", "tool:run_tests"), ("ALIA", "alia")):
            for results, state in ((["done"], "ok"), (["done", "failed: X"], "look"),
                                   (["failed: X", "done"], "ok"), (["refused: X"], "nothing"),
                                   (["done", "refused: X"], "ok"), (["not finished"], "nothing")):
                did = [used(what, result) for result in results] + [used("tool:x", "failed: X")]
                with self.subTest(name=name, results=results), mock.patch.object(
                        health.records, "tasks", return_value=("x", did)):
                    found = self.look()[name]
                    self.assertEqual(found[0], state)
                    self.assertEqual("1971" in found[1], state != "nothing")

    def test_cie_with_a_changed_record(self):
        path = os.path.join(self.data, "nova_cie.db")
        with mock.patch.object(health.records, "cie", side_effect=lambda path: (
                "fine" if path.endswith("router.db") else self.fail_check())):
            parts = self.look()
        self.assertEqual(parts["The router's records"], ("ok", "fine"))
        self.assertEqual(parts["CIE's records"], ("problem", "its settings differ"))
        Path(path).write_bytes(b"damaged!")
        self.assertEqual(self.look()["CIE's records"][0], "problem")

    def fail_check(self):
        raise health.records.Wrong("its settings differ")

    def test_a_full_disk(self):
        with mock.patch.object(health.shutil, "disk_usage", return_value=mock.Mock(
                free=health.LITTLE_ROOM - 1, total=10 ** 12)):
            self.assertEqual(self.look()["Disk"][0], "problem")
        with mock.patch.object(health.shutil, "disk_usage", side_effect=OSError("gone\u202e")):
            self.assertEqual(self.look()["Disk"], ("problem", "gone<U+202E>"))


class CommandBase(Base):
    def start(self, *args, typed=(), port=0):
        typed = list(typed)
        with mock.patch.object(nova.getpass, "getpass", lambda _: typed.pop(0)), \
                mock.patch.object(server.webbrowser, "open") as self.opened, \
                mock.patch.object(server.Dashboard, "serve_forever",
                                  side_effect=KeyboardInterrupt) as self.served, \
                mock.patch.dict(server.PORTS, dict.fromkeys(server.PORTS, port)):
            code = self.run_nova("--dashboard", *args, provider=Local())
        self.assertEqual(typed, [])
        return code


class TestCommand(CommandBase):
    def test_the_first_time_and_after(self):
        self.assertEqual(self.start(typed=[PASSWORD, PASSWORD]), 0, self.err)
        self.assertNotIn(PASSWORD, self.out)
        self.assertRegex(self.out, r"is at http://127\.0\.0\.1:\d+/\n")
        self.opened.assert_called_once()
        self.assertEqual(self.start(), 0, self.err)
        self.assertEqual(self.commands(), [("command:dashboard", "done")] * 2)
        self.assertEqual(os.listdir(self.data), [])

    def test_no_password_no_dashboard(self):
        for typed in ([PASSWORD, PASSWORD + "x"], ["short", "short"], ["", ""]):
            with self.subTest(typed):
                self.assertEqual(self.start(typed=typed), 2)
                self.served.assert_not_called()
                self.assertFalse(signin.is_set())

    def test_a_taken_address(self):
        signin.set_password(PASSWORD)
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            self.assertEqual(self.start(port=other.getsockname()[1]), 2)
        self.assertIn("don't type your password", self.err)
        self.opened.assert_not_called()

    def test_it_takes_no_request_and_keeps_to_its_space(self):
        self.assertEqual(self.start("x"), 2)
        signin.set_password(PASSWORD)
        Path(nova.spaces.FILE).write_text(json.dumps({"commercial": {
            "data": self.data, "folders": [self.home]}}))
        self.assertEqual(self.start(), 2)
        self.assertEqual(self.commands(), [("command:dashboard", "SPACE_REFUSED")])
        self.data = None
        self.assertEqual(self.start("--space", "commercial"), 0, self.err)
        self.assertEqual(self.commands()[-1], ("command:dashboard:commercial", "done"))

    def test_the_real_port(self):
        self.assertEqual((server.HOST, server.PORT), ("127.0.0.1", 8642))
        self.assertEqual(server.PORTS, {"development": 8642, "testing": 8643, "production": 8644})


if __name__ == "__main__":
    unittest.main()
