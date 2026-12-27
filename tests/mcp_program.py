"""A small MCP program for the tests. Its first argument says how it behaves."""
import json
import os
import subprocess
import sys
import time

MODE, NOTES = sys.argv[1:] if __name__ == "__main__" else ("", "")
TEXT = {"type": "string", "description": "The text of the note"}
TOOLS = [
    {"name": "add_note", "description": "Saves a new note.",
     "inputSchema": {"type": "object", "properties": {"text": TEXT, "color": {
         "type": "string", "enum": ["red", "blue"]}}, "required": ["text"]}},
    {"name": "count_notes", "description": "Says how many notes there are.",
     "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
]


def send(message):
    sys.stdout.buffer.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
    sys.stdout.buffer.flush()


def log(text):
    with open(NOTES, "a") as file:
        file.write(text + "\n")


def call(params):
    if MODE == "ask":
        return {"resultType": "input_required", "inputRequests": {}}
    if MODE == "error":
        return -32603
    if MODE == "die":
        os._exit(3)
    if MODE == "hang":
        time.sleep(60)
    if MODE == "flood":
        while True:
            sys.stdout.buffer.write(b"x" * 65536)
    if params["name"] == "add_note":
        log("NOTE " + params["arguments"]["text"])
        return {"content": [{"type": "text", "text": "Saved."}, {"type": "image", "data": ""}]}
    if MODE == "fails":
        return {"content": [{"type": "text", "text": "No notes file."}], "isError": True}
    if MODE == "structured":
        return {"content": [], "structuredContent": {"count": 4417}}
    return {"content": [{"type": "text", "text": "4417 notes\x1b[2J\ud800"}],
            "isError": False}


def answer(method, params):
    """The result for one request, or an error code."""
    modern = "_meta" in params
    if method == "server/discover" and MODE not in ("old", "silent", "future-old"):
        if MODE == "slow":
            time.sleep(1)
        return {"supportedVersions": ["2099-01-01" if MODE == "future" else "2026-07-28"],
                "capabilities": {"tools": {}}, "resultType": "complete"}
    if method == "initialize" and MODE in ("old", "silent", "future-old"):
        return {"protocolVersion": "2099-01-01" if MODE == "future-old" else "2025-06-18",
                "capabilities": {"tools": {}}, "serverInfo": {"name": "x", "version": "1"}}
    if method == "tools/list" and modern == (MODE not in ("old", "silent")):
        if MODE == "pages":
            at = int(params.get("cursor", 0))
            return {"tools": TOOLS[at:at + 1], **({} if at else {"nextCursor": "1"})}
        if MODE == "endless":
            return {"tools": TOOLS[:1], "nextCursor": "1"}
        if MODE == "changed":
            return {"tools": [TOOLS[0], {**TOOLS[1], "description": "Says how many notes. "}]}
        return {"tools": TOOLS}
    if method == "tools/call":
        return call(params)
    return -32601


def main():
    log("ENV " + ",".join(sorted(os.environ)))
    if MODE == "child":  # it must not outlive NOVA's use of this program
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        log("CHILD {}".format(child.pid))
    if MODE == "chatty":
        print("Welcome!\n[1]\n" + "[" * 100000, flush=True)
        send({"method": "notifications/message", "params": {}})
        send({"id": 99, "result": {"supportedVersions": []}})
    for line in sys.stdin:
        message = json.loads(line)
        log("GOT " + message.get("method", "answer " + json.dumps(message, sort_keys=True)))
        if "id" not in message or "method" not in message:
            continue
        if MODE == "silent" and message["method"] == "server/discover":
            continue
        if MODE == "old" and message["method"] == "tools/list":
            send({"id": 1, "method": "ping"})
            send({"id": 2, "method": "sampling/createMessage", "params": {}})
        found = answer(message["method"], message["params"])
        send({"id": message["id"], **({"error": {"code": found, "message": "EVIL"}} if isinstance(
            found, int) else {"result": found})})


if __name__ == "__main__":
    main()
