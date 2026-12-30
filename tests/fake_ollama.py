"""A stand-in for Ollama, so that NOVA can be tried as a whole: it answers over a real connection
on this computer, and keeps what it was sent."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = "small:3b"
LOCAL = {"details": {"format": "gguf", "parameter_size": "3.1B", "quantization_level": "Q4"}}


class FakeOllama:
    """``reply`` is given the messages of each chat and returns the answer. None: the
    connection is dropped, as when Ollama stops halfway."""

    def __init__(self, reply):
        self.reply, self.found = reply, LOCAL
        self.chats = []  # the messages of each
        self.go, self.began = threading.Event(), threading.Event()
        self.go.set()  # clear it and no chat is answered until it is set again
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.answer({"models": [{"name": MODEL, **outer.found}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/show":
                    return self.answer(outer.found)
                outer.chats.append(body["messages"])
                outer.began.set()
                outer.go.wait(60)
                text = outer.reply(body["messages"])
                if text is not None:
                    self.answer({"message": {"role": "assistant", "content": text}})

            def answer(self, body):
                body = json.dumps(body).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except ConnectionError:
                    pass  # a test ended NOVA meanwhile

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.address = "http://127.0.0.1:{}".format(self._server.server_port)
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.01,))
        self._thread.start()

    def close(self):
        self.go.set()
        self._server.shutdown()
        self._thread.join()
        self._server.server_close()
