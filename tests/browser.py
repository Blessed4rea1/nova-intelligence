"""A real browser without a window, for testing the dashboard's page.

It drives the Edge or Chrome on this Windows computer over the browser's own debugging connection
(the Chrome DevTools Protocol), which listens only on 127.0.0.1. Every page gets a session of
its own, and the browser's folder is thrown away.
"""
import base64
import itertools
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time

from nova_intelligence.alia.process import _start_tied_to_nova
from nova_intelligence.orchestration.sandbox import _api

PLACES = (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe")
SECONDS = 20


def find():
    for root in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        for place in PLACES:
            path = os.path.join(os.environ.get(root, ""), place)
            if os.environ.get(root) and os.path.isfile(path):
                return path
    return None


class PageError(AssertionError):
    """The page's code failed, or never got to the state a test waits for."""


class Browser:
    def __init__(self, program, *more):
        self._folder = tempfile.mkdtemp(prefix="nova-browser-")
        self._numbers, self._link, self.events = itertools.count(1), None, []
        # Or a test run that is cut short would leave it running.
        self._process, self._job = _start_tied_to_nova(
            [program, "--headless=new", "--remote-debugging-port=0", "--no-first-run",
             "--no-default-browser-check", "--disable-extensions", "--disable-sync",
             "--disable-background-networking", "--disable-component-update", "--disable-gpu",
             "--user-data-dir=" + self._folder, *more, "about:blank"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={k: v for k, v in os.environ.items() if not k.upper().endswith("_KEY")})
        try:
            self._connect()
        except BaseException:
            self.close()
            raise

    def _connect(self):
        ready, end = os.path.join(self._folder, "DevToolsActivePort"), time.monotonic() + SECONDS
        while True:
            try:
                with open(ready) as file:
                    port, path = file.read().split("\n")[:2]
                break
            except (OSError, ValueError):
                if time.monotonic() > end or self._process.poll() is not None:
                    raise PageError("The browser did not start")
                threading.Event().wait(0.05)
        self._link = socket.create_connection(("127.0.0.1", int(port)), timeout=SECONDS)
        self._in = self._link.makefile("rb")
        self._link.sendall("GET {} HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nUpgrade: websocket\r\n"
                           "Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                           "Sec-WebSocket-Key: {}\r\n\r\n".format(
                               path, port, base64.b64encode(os.urandom(16)).decode()).encode())
        if b" 101 " not in self._in.readline():
            raise PageError("The browser refused the connection")
        while self._in.readline().strip():
            pass

    def _write(self, text):
        data, mask = text.encode("utf-8"), os.urandom(4)
        size = len(data)
        head = (struct.pack("!BB", 0x81, 0x80 | size) if size < 126 else
                struct.pack("!BBH", 0x81, 0xFE, size) if size < 65536 else
                struct.pack("!BBQ", 0x81, 0xFF, size))
        self._link.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _read(self):
        """One whole message."""
        whole = b""
        while True:
            first, size = self._in.read(2)
            if size > 125:
                size, = struct.unpack("!H" if size == 126 else "!Q",
                                      self._in.read(2 if size == 126 else 8))
            data = self._in.read(size)
            if first & 0x0F in (0, 1):
                whole += data
                if first & 0x80:
                    return json.loads(whole.decode("utf-8"))
            elif first & 0x0F == 8:
                raise PageError("The browser closed the connection")

    def send(self, method, session=None, **params):
        number = next(self._numbers)
        self._write(json.dumps({"id": number, "method": method, "params": params,
                                **({"sessionId": session} if session else {})}))
        while True:
            message = self._read()
            if message.get("id") == number:
                if "error" in message:
                    raise PageError("{}: {}".format(method, message["error"]["message"]))
                return message["result"]
            self.events.append(message)

    def page(self, address, before="", width=1000, height=900):
        """Open a page as a new visitor. ``before`` runs ahead of the page's own code."""
        context = self.send("Target.createBrowserContext")["browserContextId"]
        target = self.send("Target.createTarget", url="about:blank",
                           browserContextId=context)["targetId"]
        session = self.send("Target.attachToTarget", targetId=target,
                            flatten=True)["sessionId"]
        page = Page(self, context, session)
        for domain in ("Page", "Runtime", "Log"):
            page.send(domain + ".enable")
        page.send("Emulation.setDeviceMetricsOverride", width=width, height=height,
                  deviceScaleFactor=1, mobile=width < 768)
        if before:
            page.send("Page.addScriptToEvaluateOnNewDocument", source=before)
        page.go(address)
        return page

    def close(self):
        try:
            if self._link:
                self.send("Browser.close")
        except (OSError, PageError, ValueError):
            pass
        finally:
            if self._link:
                self._in.close()
                self._link.close()
            try:
                self._process.wait(10)
            except subprocess.TimeoutExpired:
                pass
            _api()["CloseHandle"](self._job)  # ends whatever of it is left
            self._process.wait(60)  # a busy computer can take long over it
            for _ in range(40):  # Windows holds the files for a moment
                shutil.rmtree(self._folder, ignore_errors=True)
                if not os.path.exists(self._folder):
                    break
                threading.Event().wait(0.1)


class Page:
    def __init__(self, browser, context, session):
        self._browser, self._context, self._session = browser, context, session

    def send(self, method, **params):
        return self._browser.send(method, self._session, **params)

    def go(self, address):
        self.send("Page.navigate", url=address)
        self.wait("document.readyState === 'complete' && location.href.startsWith({})".format(
            json.dumps(address)))

    def run(self, code):
        """Run code in the page, wait if it takes a while, and return its value."""
        found = self.send("Runtime.evaluate", expression=code, awaitPromise=True,
                          returnByValue=True, userGesture=True)
        if "exceptionDetails" in found:
            told = found["exceptionDetails"]
            raise PageError(told.get("exception", {}).get("description") or told["text"])
        return found["result"].get("value")

    def wait(self, code, seconds=SECONDS):
        """Wait until the code gives something true, and return it."""
        end = time.monotonic() + seconds
        while True:
            try:
                found = self.run(code)
            except PageError:  # the page is changing under us
                found = None
            if found:
                return found
            if time.monotonic() > end:
                raise PageError("Still not so: {}\nThe page: {}".format(
                    code, self.run("document.body.innerText")))
            threading.Event().wait(0.03)

    def faults(self):
        """What went wrong in the page's code, or was blocked by its own rules."""
        self.run("1")  # whatever has happened by now has been told
        found = []
        for event in self._browser.events:
            told = event.get("params", {})
            if event.get("sessionId") != self._session:
                continue
            if event["method"] == "Runtime.exceptionThrown":
                about = told["exceptionDetails"]
                found.append(about.get("exception", {}).get("description") or about["text"])
            elif (event["method"] == "Log.entryAdded" and told["entry"]["level"] == "error"
                  and told["entry"]["source"] != "network"):  # a refusal is no fault
                found.append(told["entry"]["text"])
        return found

    def close(self):
        self._browser.send("Target.disposeBrowserContext", browserContextId=self._context)
        self._browser.events = [e for e in self._browser.events
                                if e.get("sessionId") != self._session]
