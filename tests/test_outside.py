"""Your other devices reach the dashboard only at one name, encrypted, and with a second step."""
import json
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from nova_intelligence import crypt
from nova_intelligence.dashboard import outside, server, signin
from nova_intelligence.orchestration import ToolRefused
from tests import browser
from tests.test_dashboard import PASSWORD, Base, Clock, CommandBase, ServerBase
from tests.test_page import PROGRAM, PageBase

NAME = "nova.example.test"
KEY = b"12345678901234567890"  # the one RFC 6238 uses in its examples
OPENSSL = shutil.which("openssl") or next(filter(os.path.isfile, [os.path.join(
    os.environ.get("ProgramFiles", ""), "Git", "usr", "bin", "openssl.exe")]), None)


def at(clock, steps=0):
    return outside.code(KEY, int(clock() // 30) + steps)


class TestName(unittest.TestCase):
    def test_only_a_full_name(self):
        for good, sent in ((NAME, NAME), ("My-PC.Example.ts.net", "my-pc.example.ts.net"),
                           (NAME + ":443", NAME), (NAME + ":8443", NAME + ":8443")):
            self.assertEqual(outside.name(good), sent)
        for bad in ("", "localhost", "my-pc", "127.0.0.1", "10.0.0.5:80", "[::1]", "0x7f.1",
                    "https://" + NAME, NAME + "/", NAME + ":", NAME + ":0", NAME + ":65536",
                    NAME + ".", "." + NAME, "a..b.test", "-a.test", "a b.test", NAME + "\n",
                    "x@" + NAME, "*.test", "\u00e9.test", "a" * 64 + ".test", "a." * 130 + "test"):
            with self.subTest(bad), self.assertRaises(outside.OutsideProblem):
                outside.name(bad)


class TestSecond(Base):
    def setUp(self):
        super().setUp()
        self.second = outside.Second(KEY, self.clock)
        self.clock.now += 60

    def test_the_published_codes(self):
        """The examples of RFC 6238, of which an app shows the last six digits."""
        for when, code in ((59, "287082"), (1111111109, "081804"), (1111111111, "050471"),
                           (1234567890, "005924"), (2000000000, "279037"),
                           (20000000000, "353130")):
            self.assertEqual(outside.code(KEY, when // 30), code)

    def test_only_near_its_time(self):
        for steps, good in ((-2, False), (-1, True), (0, True), (1, True), (2, False)):
            self.assertEqual(self.second.find(at(self.clock, steps)) is not None, good, steps)
        for bad in ("", "1", at(self.clock) + "0", at(self.clock)[:-1], " " + at(self.clock),
                    "\u0661" * 6, "\ud800"):
            self.assertIsNone(self.second.find(bad))

    def test_each_is_good_once(self):
        code = at(self.clock)
        self.second.use(self.second.find(code))
        self.assertIsNone(self.second.find(code))
        self.assertIsNone(self.second.find(at(self.clock, -1)))  # nor an older one
        self.assertIsNotNone(self.second.find(at(self.clock, 1)))

    def test_not_even_after_starting_again(self):
        code = at(self.clock)
        self.assertIsNotNone(self.second.find(code))
        self.assertIsNone(outside.Second(KEY, self.clock).find(code))

    def test_the_key_is_kept_encrypted_and_once_only(self):
        clock = Clock()
        for wrong in ("000000", "", at(clock, 5)):
            with self.assertRaises(outside.OutsideProblem):
                outside.save(KEY, wrong, clock)
        self.assertFalse(outside.is_set())
        outside.save(KEY, at(clock), clock)
        self.assertEqual(outside.load(), KEY)
        text = Path(outside.path()).read_text()
        for form in (KEY.decode(), outside.shown(KEY).replace(" ", ""),
                     outside.base64.b64encode(KEY).decode()):
            self.assertNotIn(form, text)
        with self.assertRaises(FileExistsError):
            outside.save(KEY, at(clock), clock)
        self.assertEqual(outside.shown(KEY), "GEZD GNBV GY3T QOJQ GEZD GNBV GY3T QOJQ")
        self.assertNotEqual(outside.new_key(), outside.new_key())
        short = outside.base64.b64encode(crypt.protect(b"short")).decode()
        for bad in ("", "{}", '{"key": 5}', '{"key": "x"}', '{"key": "AAAA"}',
                    json.dumps({"key": short})):
            Path(outside.path()).write_text(bad)
            with self.subTest(bad), self.assertRaises((RuntimeError, ToolRefused)):
                outside.load()


class TestSignIn(Base):
    def setUp(self):
        super().setUp()
        signin.set_password(PASSWORD)
        self.said = []
        self.signin = signin.SignIn(self.said.append, self.clock,
                                    outside.Second(KEY, self.clock))
        self.clock.now += 60

    def test_it_takes_both(self):
        code = at(self.clock)
        self.assertIsNone(self.signin.sign_in(PASSWORD))
        self.assertIsNone(self.signin.sign_in("wrong", code))
        # A wrong password doesn't use up the code.
        both = self.signin.sign_in(PASSWORD, code)
        self.assertTrue(self.signin.allows(*both))
        self.assertIsNone(self.signin.sign_in(PASSWORD, code))
        self.assertEqual(self.said, ["WRONG_CODE", "WRONG_PASSWORD", None, "WRONG_CODE"])

    def test_guessing_gets_slower_sooner(self):
        waits = []
        for number in range(1, 12):
            self.assertIsNone(self.signin.sign_in(PASSWORD, "000000"))
            if number >= 3:
                waits.append(self.signin.sign_in(PASSWORD, at(self.clock)))
                self.clock.now += waits[-1]
        self.assertEqual(waits, [60, 120, 240, 480, 960, 1920, 3600, 3600, 3600])

    def test_it_ends_sooner(self):
        both = self.signin.sign_in(PASSWORD, at(self.clock))
        self.clock.now += 599
        self.assertTrue(self.signin.allows(*both))
        self.clock.now += 600
        self.assertFalse(self.signin.allows(*both))
        both = self.signin.sign_in(PASSWORD, at(self.clock))
        for _ in range(48):
            self.assertTrue(self.signin.allows(*both))
            self.clock.now += 300
        self.assertFalse(self.signin.allows(*both))


class Outside:
    """For a server that other devices can reach."""

    name = NAME

    def make_server(self):
        return server.Dashboard(self.provider, self.data, port=0, outside=self.name,
                                second=outside.Second(KEY, self.clock))

    def enter(self):
        self.clock.now += 60
        status, data, headers = self.send("POST", "/api/sign-in", {
            "password": PASSWORD, "code": at(self.clock)})
        self.assertEqual(status, 200, data)
        return {"Cookie": headers["Set-Cookie"].split(";")[0],
                "X_Nova_Token": json.loads(data)["token"]}


class TestServer(Outside, ServerBase):
    def setUp(self):
        super().setUp()
        self.clock.now += 60

    def test_sign_in(self):
        for body in ({"password": PASSWORD}, {"password": PASSWORD, "code": 5},
                     {"password": PASSWORD, "code": None}, {"code": at(self.clock)},
                     {"password": PASSWORD, "code": at(self.clock), "x": ""}):
            self.assertEqual(self.send("POST", "/api/sign-in", body)[0], 400)
        wrong = [self.send("POST", "/api/sign-in", body)[:2] for body in (
            {"password": PASSWORD, "code": "000000"}, {"password": "x", "code": at(self.clock)})]
        self.assertEqual(wrong[0][0], 403)
        self.assertEqual(wrong[0], wrong[1])  # it doesn't say which
        self.assertIn(b"wait for a new code", wrong[0][1])
        status, data, headers = self.send("POST", "/api/sign-in", {
            "password": PASSWORD, "code": at(self.clock)})
        self.assertEqual(status, 200, data)
        cookie, *flags = headers["Set-Cookie"].split("; ")
        self.assertTrue(cookie.startswith("__Host-nova_dashboard_"))
        self.assertEqual(flags, ["Path=/", "HttpOnly", "SameSite=Strict", "Secure"])
        mine = {"Cookie": cookie, "X_Nova_Token": json.loads(data)["token"]}
        status, _, headers = self.send("GET", "/api/health", **mine)
        self.assertEqual((status, headers["Strict-Transport-Security"]),
                         (200, "max-age=31536000"))
        self.assertIn("Secure", self.send("POST", "/api/sign-out", **mine)[2]["Set-Cookie"])

    def test_only_the_one_name_and_only_encrypted(self):
        local = "127.0.0.1:{}".format(self.port)
        for host in (local, "localhost", NAME + ":80", NAME + ":443", "x." + NAME, "evil.example"):
            for path in ("/", "/api/health"):
                self.assertEqual(self.send("GET", path, Host=host)[0], 403, host)
        self.assertEqual(self.send("GET", "/")[0], 200)
        for origin in ("http://" + NAME, "http://" + local, "https://evil.example", "null"):
            self.assertEqual(self.send("POST", "/api/sign-in", {
                "password": PASSWORD, "code": at(self.clock)}, Origin=origin)[0], 403)

    def test_it_still_listens_here_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_never_without_the_second_step(self):
        for more in ({"outside": NAME}, {"second": outside.Second(KEY)}):
            with self.assertRaises(ValueError):
                server.Dashboard(self.provider, self.data, port=0, **more)


class TestStart(CommandBase):
    def test_the_first_time_and_after(self):
        shown = mock.patch.object(outside, "new_key", return_value=KEY)
        shown.start()
        self.addCleanup(shown.stop)
        now = outside.code(KEY, int(outside.time.time() // 30))
        for wrong in ("000000", ""):
            typed = [PASSWORD, PASSWORD, wrong] if not signin.is_set() else [wrong]
            self.assertEqual(self.start("--outside", NAME, typed=typed), 2)
            self.served.assert_not_called()
        self.assertEqual(self.start("--outside", NAME, typed=[" " + now + " "]), 0, self.err)
        self.assertIn(outside.shown(KEY), self.out)
        self.assertRegex(self.out, "https://nova.example.test/ .* to 127.0.0.1:[0-9]+")
        self.opened.assert_not_called()
        self.assertEqual(self.start("--outside", NAME), 0, self.err)
        self.assertNotIn(outside.shown(KEY), self.out)
        self.assertEqual(self.commands(), [("command:dashboard-outside", "done")] * 2)
        # It is off again unless you ask for it.
        self.assertEqual(self.start(), 0, self.err)
        self.assertIn("is at http://127.0.0.1:", self.out)
        self.assertNotIn(NAME, self.out)

    def test_what_is_refused(self):
        self.assertEqual(self.start("--outside", "https://" + NAME), 2)
        self.assertFalse(signin.is_set())  # before anything is asked
        self.assertEqual(self.run_nova("--status", "--outside", NAME), 2)
        self.assertIn("belongs to --dashboard", self.err)


class Service:
    """A stand-in for a connection service: it takes encrypted connections and passes them on."""

    def __init__(self, folder):
        key, made = os.path.join(folder, "key.pem"), os.path.join(folder, "made.pem")
        subprocess.run([OPENSSL, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                        "-subj", "//CN=" + NAME if "usr" in OPENSSL else "/CN=" + NAME,
                        "-keyout", key, "-out", made], check=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
                       env={**os.environ, "MSYS_NO_PATHCONV": "1"})
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(made, key)
        self._listen = socket.create_server(("127.0.0.1", 0))
        self.port, self.to, self.versions = self._listen.getsockname()[1], None, set()
        threading.Thread(target=self._take, daemon=True).start()

    def _take(self):
        while True:
            try:
                link = self._listen.accept()[0]
            except OSError:
                return
            threading.Thread(target=self._pass_on, args=(link,), daemon=True).start()

    def _pass_on(self, link):
        try:
            link.settimeout(20)
            with self._context.wrap_socket(link, server_side=True) as near, \
                    socket.create_connection(("127.0.0.1", self.to), timeout=20) as far:
                self.versions.add(near.version())
                data = b""
                while b"\r\n\r\n" not in data:
                    data += near.recv(65536) or b"\r\n\r\n"
                head, _, body = data.partition(b"\r\n\r\n")
                size = next((int(line.split(b":")[1]) for line in head.split(b"\r\n")
                             if line.lower().startswith(b"content-length:")), 0)
                while len(body) < size:
                    body += near.recv(65536)
                far.sendall(head + b"\r\n\r\n" + body)
                while True:
                    answer = far.recv(65536)
                    if not answer:
                        break
                    near.sendall(answer)
        except OSError:  # the browser opens some it never uses
            pass

    def close(self):
        self._listen.close()


class TestTools(unittest.TestCase):
    def test_github_has_them(self):
        """Or the test below would be skipped there without anyone noticing."""
        if os.environ.get("CI"):
            self.assertIsNotNone(OPENSSL)


@unittest.skipUnless(PROGRAM and OPENSSL, "needs Edge or Chrome, and OpenSSL")
class TestInABrowser(Outside, PageBase):
    @classmethod
    def setUpClass(cls):
        super(PageBase, cls).setUpClass()
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.service = Service(folder.name)
        cls.addClassCleanup(cls.service.close)
        cls.name = "{}:{}".format(NAME, cls.service.port)
        cls.browser = browser.Browser(PROGRAM, "--ignore-certificate-errors",
                                      "--host-resolver-rules=MAP {} 127.0.0.1".format(NAME))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        super().setUp()
        self.service.to = self.port
        self.clock.now += 60

    def enter_with(self, code):
        self.page.run("$('password').value = {}; $('second-code').value = {}; "
                      "$('enter').click()".format(json.dumps(PASSWORD), json.dumps(code)))

    def test_the_whole_way(self):
        page = self.open(sign_in=False, width=375)
        page.wait("!$('sign-in').hidden")
        self.assertTrue(self.seen("second-code"))
        widths = page.run("['password', 'second-code'].map((id) => $(id).clientWidth)")
        self.assertEqual(widths[0], widths[1])
        self.enter_with("000000")
        self.says("sign-in-note", "wait for a new code")
        self.assertEqual(page.run("$('second-code').value"), "")
        self.enter_with(at(self.clock))
        page.wait("!$('inside').hidden && !$('talking').hidden")
        self.assertTrue(page.run("isSecureContext && location.protocol === 'https:'"))
        self.assertEqual(page.run("document.cookie"), "")
        self.turn_to("health", "at \\d")
        self.assertTrue(self.service.versions <= {"TLSv1.2", "TLSv1.3"}, self.service.versions)
        page.run("$('leave').click()")
        page.wait("!$('sign-in').hidden")


if __name__ == "__main__":
    unittest.main()
