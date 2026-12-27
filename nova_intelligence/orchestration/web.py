"""Fetches one public web page that a person named and approved. See web_text.py for
how a page becomes text.

Only plain https pages: no sign-in, cookies, forms, scripts or downloads. The name is
looked up once, every address it gives must be a public one, and NOVA connects to that
same address, so a site can't point NOVA at this computer or the home network. The
site learns the user's internet address and which page was asked for, nothing else.
"""

import http.client
import ipaddress
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from .task_guardian import SECRETS
from .tools import Tool, ToolRefused

CONVERTER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web_text.py")

SECONDS = 20.0          # for the whole page, however slowly it arrives
CONVERT_SECONDS = 10.0  # to turn it into text
MAX_PAGE_BYTES = 2_000_000
MAX_TEXT_CHARACTERS = 200_000
MAX_ADDRESS = 2000
MAX_MOVES = 3
TYPES = ("text/html", "application/xhtml+xml", "text/plain")
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; NOVA)", "Accept": ", ".join(TYPES),
           "Accept-Encoding": "identity", "Connection": "close"}
# The last part has to start with a letter, so 127.1 and 0x7f.1 are not names.
HOST = re.compile(r"(?=.{4,253}$)(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?\.)+"
                  r"[a-z][a-z0-9-]{0,61}[a-z0-9]", re.A)
SECRET_FIELD = re.compile(r"[?&;][^=&;]*(?:token|passw|pwd|secret|api_?key|session|signature|"
                          r"auth|credential)[^=&;]*=[^&;]", re.I)
MOVED = (301, 302, 303, 307, 308)


def web_address(text):
    """The exact address NOVA would use, or ToolRefused. Looks nothing up."""
    if not text or len(text) > MAX_ADDRESS or not text.isprintable() or re.search(
            r"[\s\\]", text):
        raise ToolRefused("That is not a web address NOVA can use")
    try:
        parts = urlsplit(text)
        port = parts.port
        # A name in another alphabet is shown as xn--..., so it can't pass for another.
        host = (parts.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
    except ValueError:  # UnicodeError is one too
        raise ToolRefused("That is not a web address NOVA can use")
    if parts.scheme != "https":
        raise ToolRefused("NOVA only opens addresses that start with https://")
    if "@" in parts.netloc or port not in (None, 443):
        raise ToolRefused("NOVA can't use an address with a sign-in or port number in it")
    if not HOST.fullmatch(host):
        raise ToolRefused("Give the name of a public website, such as example.com")
    # quote leaves what is already encoded alone.
    address = urlunsplit(("https", host, quote(parts.path or "/", "%/:@!$&'()*+,;=~"),
                          quote(parts.query, "%/:@!$&'()*+,;=~?"), ""))
    if SECRETS.search(text) or SECRET_FIELD.search(address):
        raise ToolRefused("The address seems to hold a password or key")
    return address


def _is_public(ip):
    ip = ipaddress.ip_address(ip)
    if ip.version == 6:
        # Newer internet addresses can hold an older one, which must be public as well.
        held = ip.sixtofour or (ip.teredo or (None, None))[1]
        if ip in ipaddress.ip_network("64:ff9b::/96"):
            held = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
        if held is not None:
            return _is_public(str(held))
    return ip.is_global and not ip.is_multicast


def _look_up(host):
    """Every address of a site, or ToolRefused if any of them is not public."""
    try:
        found = [entry[4][0] for entry in socket.getaddrinfo(
            host, 443, type=socket.SOCK_STREAM)]
    except (OSError, UnicodeError):
        found = []
    if not found:
        raise ToolRefused("There is no website called {}, or there is no connection".format(host))
    if not all(map(_is_public, found)):
        raise ToolRefused("{} leads to a private network, so it was not opened".format(host))
    return found


def _context():
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class _Connection(http.client.HTTPSConnection):
    """Connects to an address that was checked, instead of looking the name up again."""

    def __init__(self, host, ip, deadline):
        super().__init__(host, timeout=SECONDS, context=_context())
        self._ip, self._deadline = ip, deadline

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host,
                                              do_handshake_on_connect=False)
        self._deadline.watch(self.sock)
        self.sock.do_handshake()  # this checks the site's certificate and name


class _Deadline:
    """Ends a connection when the time is up, even if the site keeps sending slowly."""

    def __init__(self, seconds):
        self._timer = threading.Timer(seconds, self._end)
        self._timer.daemon = True
        self._lock = threading.Lock()
        self._sock = None
        self.passed = False

    def __enter__(self):
        self._timer.start()
        return self

    def __exit__(self, *_error):
        self._timer.cancel()

    def watch(self, sock):
        """The socket itself: http.client lets go of it while a page still arrives."""
        with self._lock:
            self._sock = sock
        if self.passed:
            self._end()

    def _end(self):
        with self._lock:
            self.passed = True
            if self._sock:
                try:
                    self._sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # it has just ended


def _get(address, deadline):
    """Return ``(status, headers, body)``. The body is read only for a normal answer."""
    parts, problem = urlsplit(address), None
    for ip in _look_up(parts.hostname)[:4]:
        if deadline.passed:
            break
        connection = _Connection(parts.hostname, ip, deadline)
        try:
            connection.connect()
            deadline.watch(connection.sock)
        except OSError as exc:  # try the site's next address
            connection.close()
            problem = exc
            continue
        try:
            connection.request("GET", urlunsplit(("", "", parts.path, parts.query, "")),
                               headers=HEADERS)
            response = connection.getresponse()
            body = response.read(MAX_PAGE_BYTES + 1) if response.status == 200 else b""
            if response.length and len(body) <= MAX_PAGE_BYTES and response.status == 200:
                raise http.client.IncompleteRead(body, response.length)  # cut off half-way
            return response.status, response.headers, body
        finally:
            connection.close()
    if isinstance(problem, ssl.SSLCertVerificationError):
        raise ToolRefused("The site could not prove that it is {}, so it was not "
                          "opened".format(parts.hostname))
    raise problem or socket.timeout()


def _to_text(body, kind, charset):
    """Convert a page in a process of its own, which gets none of NOVA's environment."""
    if not re.fullmatch(r"[\w.:-]{1,40}", charset or "", re.A):
        charset = ""  # then the page itself says, or it is UTF-8
    keep = {k: v for k, v in os.environ.items() if k.upper() == "SYSTEMROOT"}
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-S", CONVERTER, kind, charset, str(MAX_TEXT_CHARACTERS)],
            input=body, env=keep, timeout=CONVERT_SECONDS, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return done.stdout.decode("utf-8").replace("\r\n", "\n")
    except (OSError, subprocess.SubprocessError):
        raise ToolRefused("NOVA could not turn that page into text")


class FetchPage(Tool):
    """Returns the text of one page, or the new address if it moved to another site."""

    NAME = "fetch_page"
    DESCRIPTION = ("Opens one public web page and reads its text. The site sees your internet "
                   "address, but not your question")
    FIELDS = {"address": str}
    TIME_LIMIT = SECONDS + CONVERT_SECONDS + 10.0

    def check(self, args):
        return {"address": web_address(args["address"])}

    def preview(self, args):
        return ["The site: " + urlsplit(args["address"]).hostname,
                "The exact address: " + args["address"]]

    def run(self, args):
        address = args["address"]
        with _Deadline(SECONDS) as deadline:
            try:
                for _ in range(MAX_MOVES + 1):
                    status, headers, body = _get(address, deadline)
                    if status not in MOVED:
                        break
                    moved = web_address(urljoin(address, headers.get("Location", "")))
                    if urlsplit(moved).hostname != urlsplit(address).hostname:
                        # Another site needs an approval of its own.
                        return {"address": address, "moved": moved, "text": ""}
                    address = moved
                else:
                    raise ToolRefused("The page kept sending NOVA to another address")
            except (OSError, http.client.HTTPException, ValueError, AttributeError):
                if not deadline.passed:
                    raise ToolRefused("The site did not answer in a way NOVA can use")
            if deadline.passed:  # also when it cut a page short without an error
                raise ToolRefused("The site took longer than {:.0f} seconds".format(SECONDS))
        return {"address": address, "moved": "", "text": self._text(status, headers, body)}

    @staticmethod
    def _text(status, headers, body):
        if status != 200:
            raise ToolRefused("The site did not give the page (its answer was {}){}".format(
                status, {404: ". There is no such page", 401: ". It needs a sign-in",
                         403: ". It may not allow programs like NOVA"}.get(status, "")))
        kind = headers.get_content_type()
        if (kind not in TYPES or "Content-Type" not in headers
                or headers.get_content_disposition() == "attachment"):
            raise ToolRefused("That address gives a file, not a web page")
        if headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ToolRefused("The site sent the page in a form NOVA can't read")
        if len(body) > MAX_PAGE_BYTES:
            raise ToolRefused("The page is over {:,} bytes".format(MAX_PAGE_BYTES))
        text = _to_text(body, "plain" if kind == "text/plain" else "html",
                        headers.get_content_charset())
        if not text.strip():
            raise ToolRefused("The page has no text NOVA can read. It may need a full browser")
        return text
