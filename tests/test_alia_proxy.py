"""NOVA must never send ALIA traffic, above all the password, through a proxy.

Two throwaway servers on loopback stand in for ALIA and for a system proxy.
The real ALIA is never contacted.
"""
import http.server
import os
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from nova_intelligence.alia.client import ALIAHTTPClient
from nova_intelligence.alia.process import ALIAProcessManager
from nova_intelligence.alia.sandbox import SandboxPaths

PASSWORD = "test-only-password"
LOGIN = b'<input name="csrf_token" value="login-token">'
DASHBOARD = b'<meta name="csrf-token" content="dashboard-token">'


class Server:
    """Records every request and answers like ALIA's login and chat pages."""

    def __init__(self):
        self.requests = requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                requests.append((self.command, self.path, body.decode()))
                if self.command == "POST" and self.path == "/login":
                    self.send_response(302)
                    self.send_header("Location", "/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                page = {"/login": LOGIN, "/api/chat": b'{"reply": "hello"}'}.get(
                    self.path, DASHBOARD)
                self.send_response(200)
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.http.shutdown()
        self.thread.join()
        self.http.server_close()


class TestNoProxy(unittest.TestCase):
    def setUp(self):
        self.alia, self.proxy = Server(), Server()
        self.addCleanup(self.alia.close)
        self.addCleanup(self.proxy.close)

    def proxy_sources(self):
        """The two places urllib finds a proxy: the environment, and Windows
        settings (where 127.0.0.1 is not always exempt)."""
        settings = {"http": self.proxy.url, "https": self.proxy.url}
        names = {n: self.proxy.url for n in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")}
        clean = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        yield "environment", [patch.dict(os.environ, {**clean, **names}, clear=True)]
        yield "system settings", [
            patch.dict(os.environ, clean, clear=True),
            patch.object(urllib.request, "getproxies", return_value=settings),
            patch.object(urllib.request, "proxy_bypass", return_value=False)]

    def for_each_source(self, action):
        for name, patches in self.proxy_sources():
            with self.subTest(source=name):
                for p in patches:
                    p.start()
                try:
                    # Prove that the proxy really is active for ordinary requests.
                    urllib.request.build_opener().open(self.alia.url + "/probe", timeout=5).close()
                    self.assertEqual(len(self.proxy.requests), 1)
                    self.proxy.requests.clear()
                    self.alia.requests.clear()
                    action()
                    self.assertEqual(self.proxy.requests, [])
                    self.assertTrue(self.alia.requests)
                finally:
                    for p in reversed(patches):
                        p.stop()
                self.proxy.requests.clear()

    def test_login_and_chat_go_directly_to_alia(self):
        def action():
            client = ALIAHTTPClient(self.alia.url, PASSWORD, timeout=5)
            client.login()
            self.assertEqual(client.chat([{"role": "user", "content": "hi"}]), "hello")
            client.close()
            self.assertTrue(any(PASSWORD in body for _, _, body in self.alia.requests))

        self.for_each_source(action)

    def test_health_check_goes_directly_to_alia(self):
        with tempfile.TemporaryDirectory() as folder:
            nova, alia = Path(folder) / "nova", Path(folder) / "alia"
            nova.mkdir()
            (alia / "alia" / "security").mkdir(parents=True)
            for name in ("python.exe", "app.py", "alia/security/setup_password.py"):
                (alia / name).write_text("", encoding="utf-8")
            manager = ALIAProcessManager(
                SandboxPaths.create(nova, alia, nova / ".sandbox"), alia / "python.exe",
                port=self.alia.http.server_port)
            self.for_each_source(lambda: self.assertTrue(manager._healthy()))


if __name__ == "__main__":
    unittest.main()
