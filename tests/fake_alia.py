"""A stand-in for ALIA's app.py: login, CSRF, sessions and chat, with faults on request."""
import json
import os
import secrets
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

PASSWORD = "stand-in-password"
SEEN = Path(os.environ["ALIA_DB_PATH"]).parent / "seen.jsonl"  # what reached ALIA
tokens, sessions = {"login-token"}, {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, headers=()):
        body = body.encode("utf-8")
        self.send_response(status)
        for name, value in (("Content-Length", str(len(body))), *headers):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    @property
    def session(self):
        return self.headers.get("Cookie", "").replace("s=", "")

    def do_GET(self):
        if self.path == "/login":
            self.reply(200, '<input name="csrf_token" value="login-token">')
        elif self.session in sessions:
            self.reply(200, '<meta name="csrf-token" content="{}">'.format(sessions[self.session]))
        else:
            self.reply(302, "", [("Location", "/login")])

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/login":
            form = parse_qs(body.decode())
            if form["password"] != [PASSWORD] or form["csrf_token"] != ["login-token"]:
                return self.reply(302, "", [("Location", "/login")])
            session = secrets.token_hex(8)
            sessions[session] = secrets.token_hex(8)
            return self.reply(302, "", [("Location", "/"), ("Set-Cookie", "s=" + session)])
        if self.path == "/logout":
            self.note("logout")
            sessions.pop(self.session, None)
            return self.reply(302, "", [("Location", "/login")])
        if self.session not in sessions:
            return self.reply(401, "{}")
        if self.headers.get("X-CSRF-Token") != sessions[self.session]:
            return self.reply(403, "{}")
        messages = json.loads(body)["messages"]
        question = messages[-1]["content"]
        self.note(question)
        if question == "crash":
            os._exit(3)
        if question == "hang":
            time.sleep(60)
        if question == "error":
            return self.reply(500, "{}")
        if question == "child":
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            return self.reply(200, json.dumps({"reply": "child {}".format(child.pid)}))
        if question == "expire":
            sessions.clear()
        if question == "long":
            return self.reply(200, json.dumps({"reply": "z" * 5000}))
        self.reply(200, json.dumps({"reply": "{} messages, last: {}".format(
            len(messages), question)}))

    @staticmethod
    def note(text):
        with SEEN.open("a", encoding="utf-8") as file:
            file.write(json.dumps(text) + "\n")


ThreadingHTTPServer(("127.0.0.1", int(os.environ["ALIA_PORT"])), Handler).serve_forever()
