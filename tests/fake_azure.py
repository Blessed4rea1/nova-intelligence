"""A stand-in for Azure. It answers over a real connection on this computer, so NOVA's own
sending, reading and error handling are tried, and it costs nothing."""
import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from nova_intelligence.providers import azure
from nova_intelligence.providers.transport import post_json

API_KEY = "k3Y" * 15 + "JQQJ9" + "9Zx" * 9  # made up, and refused


def token(audience="https://ai.azure.com", minutes=600, **claims):
    """A made-up sign-in token. Nobody signed it, and only its shape is real."""
    def part(found):
        return base64.urlsafe_b64encode(json.dumps(found).encode()).decode().rstrip("=")
    return ".".join((part({"typ": "JWT", "alg": "none"}), part(
        {"aud": audience, "exp": int(time.time()) + minutes * 60, **claims}), "bWFkZS11cA"))


KEY = token()
RESOURCE = "made-up-resource"
URL = "https://{}.openai.azure.com/openai/v1/chat/completions".format(RESOURCE)


def answer(text="Hello", tokens=(20, 30), ended="stop", hidden=10):
    found = {"choices": [{"message": {"role": "assistant", "content": text},
                          "finish_reason": ended}]}
    if tokens:
        found["usage"] = {"prompt_tokens": tokens[0], "completion_tokens": tokens[1],
                          "completion_tokens_details": {"reasoning_tokens": hidden}}
    return found


class FakeAzure:
    """``reply`` is given each request's body and returns an answer, or ``(status, headers,
    body)``, or None to drop the connection. NOVA still believes it sends to Azure's address,
    which is kept in ``urls``."""

    def __init__(self, case, reply=lambda body: answer()):
        self.reply, self.urls, self.bodies, self.keys = reply, [], [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.bodies.append(body)
                outer.keys.append(self.headers["Authorization"])
                found = outer.reply(body)
                if found is None:
                    return
                status, headers, found = found if isinstance(found, tuple) else (200, {}, found)
                data = found if isinstance(found, bytes) else json.dumps(found).encode()
                self.send_response(status)
                for name, value in {"Content-Length": str(len(data)), **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                try:
                    self.wfile.write(data)
                except ConnectionError:
                    pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        case.addCleanup(server.server_close)
        case.addCleanup(server.shutdown)
        self.address = here = "http://127.0.0.1:{}/".format(server.server_port)

        def post(url, body, headers, timeout):
            self.urls.append(url)
            return post_json(here, body, headers, timeout, use_environment_proxy=False)

        patch = mock.patch.object(azure, "post_json", post)
        patch.start()
        case.addCleanup(patch.stop)
