"""The dashboard's web server. It answers only this computer, only its own page, and only a
fixed list of addresses. Everything but the empty page needs the sign-in.

With an outside name, a connection service on this computer passes requests on from your other
devices. Then only that name is answered, over an encrypted connection, and each sign-in takes
a second step.

A website you have open, or a program on this computer, can send it anything. So each request
is refused unless every check passes, and refusals say little.
"""
import json
import os
import re
import socket
import sys
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from nova_intelligence import command_log, health, history, spaces
from nova_intelligence.dashboard.signin import SignIn
from nova_intelligence.dashboard.work import KINDS, MUST, NO, Busy, Desk, Unusable
from nova_intelligence.providers import ProviderError

HOST, PORT = "127.0.0.1", 8642
PORTS = {spaces.DEVELOPMENT: PORT, "testing": 8643, "production": 8644}
COOKIE = "nova_dashboard"  # and the copy, as a browser gives one address's cookies to every port
MARK = b'<span class="copy">development</span>'  # where the page says which copy it is
SECOND = b'<div id="second" hidden>'  # the box for the code of the second step
MAX_BODY, SECONDS = 4096, 10.0
LONGER = {"/api/ask": 32768}  # more than NOVA takes, so that it can say so itself
MAX_ABOUT = 2000
PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "page")
FILES = {"/": ("index.html", "text/html"), "/app.css": ("app.css", "text/css"),
         "/app.js": ("app.js", "text/javascript"), "/icon.svg": ("icon.svg", "image/svg+xml")}
HEADERS = {
    # The page may use NOVA's own files and nothing else, and can't turn text into code.
    "Content-Security-Policy":
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
        "require-trusted-types-for 'script'; trusted-types 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}


class Refused(Exception):
    def __init__(self, status, message, **headers):
        super().__init__(message)
        self.status, self.headers = status, headers


class Dashboard(ThreadingHTTPServer):
    """Give it a free port with ``port=0``. The caller runs and closes it."""

    daemon_threads = True
    allow_reuse_address = False  # on Windows it would let another program share the port

    def __init__(self, provider, data, space=None, port=PORT, signin=None, *, folders=None,
                 outside=None, second=None):
        if bool(outside) != bool(second):
            raise ValueError("other devices need the second step")
        self.provider, self.data, self.space = provider, data, space
        self.signin = signin or SignIn(self._record, second=second)
        self.outside, self.headers = outside, dict(HEADERS)
        self.desk = Desk(provider, data, space, folders)
        self.cookie, self.files = "{}_{}".format(COOKIE, spaces.copy()), {}
        for address, (name, kind) in FILES.items():
            with open(os.path.join(PAGE, name), "rb") as file:
                self.files[address] = (file.read().replace(MARK, MARK.replace(
                    spaces.DEVELOPMENT.encode(), spaces.copy().encode())).replace(
                    SECOND, SECOND.replace(b" hidden", b"") if outside else SECOND),
                    kind + "; charset=utf-8")
        super().__init__((HOST, port), Handler)
        self.name = "{}:{}".format(HOST, self.server_port)
        self.origin, self.flags = "http://" + self.name, "Path=/; HttpOnly; SameSite=Strict"
        if outside:
            self.name, self.origin = outside, "https://" + outside
            # A browser keeps such a cookie to this one name, and to encrypted connections.
            self.cookie, self.flags = "__Host-" + self.cookie, self.flags + "; Secure"
            self.headers["Strict-Transport-Security"] = "max-age=31536000"

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def server_close(self):
        super().server_close()
        work = self.desk.close()
        if work is not None and work.busy:  # so that it isn't cut off while writing its log
            work.join()

    def handle_error(self, request, client_address):
        """A browser that hangs up is normal. Anything else is named, without its text."""
        kind = sys.exc_info()[0]
        if not issubclass(kind, (ConnectionError, TimeoutError, socket.timeout)):
            print("The dashboard could not answer a request ({}).".format(kind.__name__),
                  file=sys.stderr)

    def _record(self, error):
        if error:
            command_log.refused("sign-in", self.space, error)
        else:
            command_log.recorded("sign-in", self.space, lambda: 0)


class Handler(BaseHTTPRequestHandler):
    timeout = SECONDS

    def log_message(self, *args):
        """Say nothing: a request can hold anything."""

    def version_string(self):
        return "NOVA"

    def do_GET(self):
        self._answer("GET")

    def do_POST(self):
        self._answer("POST")

    def send_error(self, code, message=None, explain=None):
        """For requests Python itself refuses. Its own answer would lack our headers."""
        self._send(int(code), {"error": HTTPStatus(code).phrase})

    def _send(self, status, body, kind="application/json; charset=utf-8", **headers):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode("ascii")
        self.close_connection = True
        self.send_response(status)
        for name, value in {**self.server.headers, "Content-Type": kind, "Content-Length": str(len(body)),
                            **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _answer(self, method):
        self.path = self.requestline.split()[1]  # as sent: newer Pythons shorten "//" to "/"
        self.limit = LONGER.get(self.path, MAX_BODY)
        self.unread = self.limit if method == "POST" else 0
        try:
            self._check_sender(method)
            if method == "GET" and self.path in self.server.files:
                return self._send(200, *self.server.files[self.path])
            action = ACTIONS.get((method, self.path))
            if action is None:
                raise Refused(404, "There is nothing here.")
            body = self._body() if method == "POST" else None
            self.unread = 0
            if action is not Handler.sign_in:
                self._check_signed_in()
            return action(self, body)
        except Refused as exc:
            self._discard()
            self._send(exc.status, {"error": str(exc)},
                       **{k.replace("_", "-"): v for k, v in exc.headers.items()})
        except (ConnectionError, socket.timeout):
            raise
        except Exception as exc:
            print("The dashboard failed ({}).".format(type(exc).__name__), file=sys.stderr)
            self._send(500, {"error": "Something went wrong inside NOVA."})

    def _discard(self):
        """Take in a refused body, or Windows drops the connection and our answer with it."""
        self.connection.settimeout(0.5)
        try:
            while self.unread > 0:
                got = len(self.rfile.read1(self.unread))
                self.unread = self.unread - got if got else 0
        except OSError:
            pass
        self.connection.settimeout(SECONDS)

    def _one(self, name):
        """A header's value, or None. A second one could hide something, so it is refused."""
        found = self.headers.get_all(name, [])
        if len(found) > 1:
            raise Refused(400, "That request can't be used.")
        return found[0] if found else None

    def _check_sender(self, method):
        if self._one("Host") != self.server.name:  # a name that was pointed at this computer
            raise Refused(403, "Open {}/ instead.".format(self.server.origin))
        if self.path in self.server.files:
            return  # the empty page. It holds nothing private, and links may lead to it
        origin, site = self._one("Origin"), self._one("Sec-Fetch-Site")
        if (origin != self.server.origin and (origin is not None or method != "GET")
                or site not in (None, "same-origin")):
            raise Refused(403, "Only the dashboard's own page can do that.")

    def _body(self):
        size = self._one("Content-Length")
        if (self._one("Transfer-Encoding") is not None or size is None
                or not re.fullmatch(r"[0-9]{1,6}", size)):
            raise Refused(411, "That request can't be used.")
        if int(size) > self.limit:
            raise Refused(413, "That is too long.")
        if self._one("Content-Type") != "application/json":
            raise Refused(415, "That request can't be used.")
        try:
            body = json.loads(self.rfile.read(int(size)).decode("utf-8"))
        except (ValueError, RecursionError):
            body = None
        if not isinstance(body, dict):
            raise Refused(400, "That request can't be used.")
        return body

    def _check_signed_in(self):
        cookies = re.findall(r"(?:^|;\s*){}=([^;]*)".format(self.server.cookie), self._one("Cookie") or "")
        if len(cookies) != 1 or not self.server.signin.allows(
                cookies[0], self._one("X-Nova-Token"), used=self._one("X-Nova-Auto") is None):
            raise Refused(401, "Sign in first.")
        self.owner = cookies[0]

    def sign_in(self, body):
        needed = {"password", "code"} if self.server.outside else {"password"}
        if set(body) != needed or not all(isinstance(value, str) for value in body.values()):
            raise Refused(400, "That request can't be used.")
        found = self.server.signin.sign_in(**body)
        if found is None and self.server.outside:  # and not which of the two
            raise Refused(403, "That is not right. Check the password, and wait for a new code.")
        if found is None:
            raise Refused(403, "That is not the password.")
        if not isinstance(found, tuple):
            wait = int(found) + 1
            raise Refused(429, "Too many wrong tries. Try again in {} seconds.".format(wait),
                          Retry_After=str(wait))
        self.server.desk.close()
        self._send(200, {"token": found[1]}, **{
            "Set-Cookie": "{}={}; {}".format(self.server.cookie, found[0], self.server.flags)})

    def sign_out(self, body):
        self.server.signin.sign_out()
        self.server.desk.close()
        self._send(200, {}, **{"Set-Cookie": "{}=; {}; Max-Age=0".format(
            self.server.cookie, self.server.flags)})

    def health(self, body):
        found = health.look(self.server.provider, self.server.data)
        self._send(200, {**found, "space": self.server.space})

    def activity(self, body):
        show, skip = body.get("show"), body.get("skip")
        if (set(body) != {"show", "skip"} or not isinstance(show, str)
                or show not in history.SHOWS or type(skip) is not int or not 0 <= skip < 10 ** 9):
            raise Refused(400, "That request can't be used.")
        self._send(200, history.activity(self.server.data, self.server.space, show, skip))

    def records(self, body):
        self._send(200, history.kept(self.server.data, self.server.space))

    def cie(self, body):
        self._send(200, history.cie(self.server.data))

    def ask(self, body):
        kind, request, about = (body.get(name) for name in ("kind", "request", "about"))
        if (set(body) != {"kind", "request", "about"} or not isinstance(kind, str)
                or kind not in KINDS or not isinstance(request, str)
                or not isinstance(about, str) or len(about) > MAX_ABOUT
                or KINDS[kind][0] == NO and about or KINDS[kind][1] == NO and request):
            raise Refused(400, "That request can't be used.")
        if KINDS[kind][1] == MUST and not request.strip():
            raise Refused(400, "Say what you want first.")
        if KINDS[kind][0] == MUST and not about.strip():
            raise Refused(400, "Fill in the other box too.")
        try:
            work = self.server.desk.start(
                self.owner, lambda: self.server.signin.holds(self.owner), kind, request, about)
        except Unusable as exc:
            raise Refused(400, str(exc)) from None
        except Busy:
            raise Refused(409, "Five requests are waiting already. Let one finish first."
                          ) from None
        if work is None:
            raise Refused(401, "Sign in first.")
        self._send(200, {"id": work})

    def work(self, body):
        work, after = body.get("id"), body.get("after")
        if (set(body) != {"id", "after"} or not isinstance(work, (str, type(None)))
                or type(after) is not int or not 0 <= after < 10 ** 9):
            raise Refused(400, "That request can't be used.")
        self._send(200, self.server.desk.look(self.owner, work, after))

    def answer(self, body):
        question, reply = body.get("question"), body.get("reply")
        if set(body) != {"question", "reply"} or not isinstance(question, str) or not isinstance(
                reply, str):
            raise Refused(400, "That request can't be used.")
        if not self.server.desk.answer(self.owner, question, reply):
            raise Refused(409, "NOVA is no longer asking that.")
        self._send(200, {})

    def stop(self, body):
        work = body.get("id")
        if set(body) != {"id"} or not isinstance(work, str):
            raise Refused(400, "That request can't be used.")
        if not self.server.desk.stop(self.owner, work):
            raise Refused(409, "That has ended already.")
        self._send(200, {})

    def models(self, body):
        provider = self.server.provider
        try:
            found, note = provider.models(), ""
        except ProviderError as exc:
            found, note = [], health.CHECKS.get(type(exc), health.UNREADABLE)
        self._send(200, {"model": provider.model, "models": found, "note": note})

    def model(self, body):
        name = body.get("name")
        if set(body) != {"name"} or not isinstance(name, str):
            raise Refused(400, "That request can't be used.")
        try:
            if name not in self.server.provider.models():
                raise Refused(409, "That model isn't on this computer.")
            provider = self.server.provider.using(name)
            provider.check()
        except ProviderError as exc:
            raise Refused(409, "That model can't be used: {}".format(
                health.CHECKS.get(type(exc), health.UNREADABLE))) from None
        self.server.provider = provider
        self.server.desk.use(provider)
        self._send(200, {"model": provider.model})

    def forget(self, body):
        try:
            self.server.desk.forget()
        except Busy:
            raise Refused(409, "NOVA is still working. Stop that first.") from None
        self._send(200, {})


ACTIONS = {("POST", "/api/sign-in"): Handler.sign_in, ("POST", "/api/sign-out"): Handler.sign_out,
           ("GET", "/api/health"): Handler.health, ("POST", "/api/activity"): Handler.activity,
           ("GET", "/api/records"): Handler.records, ("GET", "/api/cie"): Handler.cie,
           ("POST", "/api/ask"): Handler.ask, ("POST", "/api/work"): Handler.work,
           ("POST", "/api/answer"): Handler.answer, ("POST", "/api/stop"): Handler.stop,
           ("POST", "/api/forget"): Handler.forget,
           ("GET", "/api/models"): Handler.models, ("POST", "/api/model"): Handler.model}


def run(server):
    """Serve until Ctrl+C."""
    command_log.recorded("dashboard-outside" if server.outside else "dashboard", server.space,
                         lambda: 0)
    if server.outside:
        print("Your other devices can reach the dashboard at {}/ while your connection service "
              "passes it on to {}:{}. Use that address here too.".format(
                  server.origin, HOST, server.server_port))
    print("The dashboard is at {}/\nKeep this window open. Press Ctrl+C here to stop it.".format(
        server.origin), flush=True)
    if not server.outside:  # the service may not be running yet
        webbrowser.open(server.origin + "/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nThe dashboard has stopped.")
    return 0
