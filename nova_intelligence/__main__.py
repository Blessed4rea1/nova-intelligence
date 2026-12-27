"""python -m nova_intelligence "your request" [--file FILE | --read FILE]

Suggests an agent, runs nothing until you confirm or change it, then shows the
answer with Critic's label. It uses the local Ollama model only.

With --read, NOVA opens the file itself, once you approve it, and Document Reader
answers from it. Unlike --file, the file can be longer than the model can take.
"""

import argparse
import os
import re
import sqlite3
import sys
import time
import uuid

from nova_intelligence.cie.engine import CIE
from nova_intelligence.orchestration import (ContextAuthority, ReadFile, Task, TaskLog,
                                             ToolRegistry, ask_at_terminal)
from nova_intelligence.orchestration.specialists import MAX_INPUT_BYTES
from nova_intelligence.orchestration.workflows import ReadDocument
from nova_intelligence.providers import OllamaProvider, ProviderRouter
from nova_intelligence.routing import AgentRouter, TaskRouter
from nova_intelligence.runtime import NovaRuntime

AGENTS = {
    "coder": "writes or changes Python code",
    "debugger": "repairs code that fails",
    "analyst": "answers questions about data or text",
    "reviewer": "looks for mistakes in code",
    "writer": "writes or edits text",
    "llm": "answers general questions",
}
# Whoever is at the keyboard may use these agents and --read, and nothing else: no
# cloud model, no Planner and no ALIA.
USER = "local-user"
POLICY = {USER: ["llm:chat"] + ["agent:" + name for name in AGENTS if name != "llm"]
          + ["tool:read_file", "agent:reader"]}
CONFIRM_TRIES = 3
RETRY_AFTER_SECONDS = 2.0
LABELS = {
    "failed": "FAILED. An automatic check proved something wrong. Not true of this answer:",
    "unproven": "UNPROVEN. It passed the automatic checks but may still be wrong.",
    "unchecked": "UNCHECKED. No automatic check applies, so check it yourself.",
}
HINTS = {
    "PROVIDER_UNREACHABLE": "Is Ollama running?",
    "PROVIDER_REQUEST_FAILED": "Check that the model is installed: ollama list",
    "PROVIDER_TIMEOUT": "It was not tried again. Try a shorter request.",
    "TASK_TIMEOUT": "It was not tried again. Try a shorter request.",
    "INPUT_TOO_LONG": "analyst takes at most 1,500 bytes, the others {:,}.".format(
        MAX_INPUT_BYTES),
}


class Problem(Exception):
    """Something the user has to put right first."""


def read_material(path):
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_INPUT_BYTES + 4)  # enough to see that it is too long
        return data.decode("utf-8-sig")
    except OSError as exc:
        raise Problem("can't read {}: {}".format(path, exc.strerror)) from exc
    except UnicodeDecodeError as exc:
        if len(data) > MAX_INPUT_BYTES:  # the cut may have split a character
            return data.decode("utf-8", "replace")
        raise Problem("{} is not a UTF-8 text file".format(path)) from exc


def check_input(request, material):
    if not request.strip():
        raise Problem("the request is empty")
    if material is not None and not material.strip():
        raise Problem("the file is empty")
    try:
        size = len((request + (material or "")).encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise Problem("the request holds characters that can't be sent") from exc
    # Ollama silently drops what doesn't fit, so "llm" needs this limit too.
    if size > MAX_INPUT_BYTES:
        raise Problem("the request and file together are over {:,} bytes".format(
            MAX_INPUT_BYTES))


def open_router(path):
    """The router's own CIE database, created on first use."""
    if not os.path.exists(path):
        CIE(path, AgentRouter).store.close()
    return TaskRouter(path)


def choose(route, ask):
    """Return the agent the user names, or None if they cancel.

    Enter alone never confirms: the rest of a pasted request arrives here as
    replies, and it must not start anything.
    """
    print("Suggested agent: {}".format(route.agent) if route.agent
          else "I can't tell which agent fits. The likeliest come first.")
    for name in route.options:
        print("  {:<9} {}".format(name, AGENTS[name]))
    prompt = ("Type y to use {}, or another agent's name, or q to cancel: ".format(route.agent)
              if route.agent else "Type an agent's name, or q to cancel: ")
    for _ in range(CONFIRM_TRIES):
        reply = ask(prompt).strip().lower()
        if reply in ("q", "quit"):
            return None
        if reply in ("y", "yes") and route.agent:
            return route.agent
        if reply in AGENTS:
            return reply
        print("That is not one of the choices.")
    return None


def build_task(agent, request, material):
    if agent == "llm":
        text = request if material is None else request + "\n\n" + material
        task_input = {"messages": [{"role": "user", "content": text}]}
    else:
        task_input = {"request": request}
        if material is not None:
            task_input["material"] = material
    return Task("ask-" + uuid.uuid4().hex[:12], agent, task_input, {})


def run_task(runtime, authority, task):
    """Run it, and once more only if the request never reached the model."""
    result = runtime.execute(task, authority.issue(USER))
    if result.error_code == "PROVIDER_UNREACHABLE":
        print("Could not reach the model. Trying once more...", flush=True)
        time.sleep(RETRY_AFTER_SECONDS)
        result = runtime.execute(task, authority.issue(USER))
    return result


def printable(text):
    """Without control characters, which could change what the terminal shows."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "", text)


def present(result):
    if not result.success:
        print("No answer: {} ({})".format(result.error_message, result.error_code))
        if result.error_code in HINTS:
            print(HINTS[result.error_code])
        return 1
    print("\nAnswer from {} in {:.0f} s\n\n{}\n".format(
        result.agent, result.duration_ms / 1000, printable(result.output["response"]).strip()))
    print("Critic: " + LABELS[result.critic["status"]])
    for check in result.critic["checks"]:
        if not check["passed"]:
            detail = " ({})".format(printable(check["detail"])) if check["detail"] else ""
            print("  - {}{}".format(check["check"], detail))
    if result.agent in ("coder", "debugger"):
        print("The code has not been run.")
    return 0


def read_document(args, ask, provider):
    request = args.request if args.request is not None else ask("What do you want to know? ")
    check_input(request, None)
    if len(request.encode("utf-8")) > ReadDocument.MAX_REQUEST_BYTES:
        raise Problem("the question is over {:,} bytes".format(ReadDocument.MAX_REQUEST_BYTES))
    try:
        tools = ToolRegistry()
        tools.register(ReadFile(args.folder or ["."]))
        tools.seal()
    except ValueError as exc:
        raise Problem("{}. Use --folder to choose where NOVA may read".format(exc)) from exc
    authority = ContextAuthority(POLICY)
    with TaskLog(os.path.join(args.data, "nova_tasks.db")) as log:
        runtime = NovaRuntime(ProviderRouter({"ollama": provider}), authority=authority,
                              task_log=log, tools=tools,
                              ask=lambda request: ask_at_terminal(request, ask))
        task = Task("read-" + uuid.uuid4().hex[:12], ReadDocument.NAME,
                    {"request": request, "path": os.path.abspath(args.read)}, {})
        result = runtime.execute(task, authority.issue(USER))
        code = present(result)
        if result.success and not result.output["complete"]:
            print("The file is long, so the model saw only the parts that share the most "
                  "words with your question.\nThe answer may miss something.")
        return code


def handle(args, ask, provider):
    if not os.path.isdir(args.data):
        raise Problem("{} is not a folder".format(args.data))
    if args.read is not None:
        return read_document(args, ask, provider)
    # Read and check everything before asking, so a confirmed task can start.
    material = None if args.file is None else read_material(args.file)
    request = args.request if args.request is not None else ask("What do you need? ")
    check_input(request, material)

    authority = ContextAuthority(POLICY)
    with TaskLog(os.path.join(args.data, "nova_tasks.db")) as log:
        runtime = NovaRuntime(
            ProviderRouter({"ollama": provider}), authority=authority, task_log=log,
            task_router=open_router(os.path.join(args.data, "nova_router.db")))
        route = runtime.route(request)
        agent = choose(route, ask)
        if agent is None:
            print("Cancelled. Nothing was run.")
            return 1
        task = build_task(agent, request, material)
        try:
            runtime.record_route(route, agent, task.task_id)
        except sqlite3.Error as exc:  # learning is optional, the answer is not
            print("Your choice was not saved for CIE ({}).".format(type(exc).__name__))
        print("Running {}...".format(agent), flush=True)
        return present(run_task(runtime, authority, task))


def main(argv=None, ask=input, provider=None):
    parser = argparse.ArgumentParser(
        prog="python -m nova_intelligence",
        description="Ask NOVA. It suggests an agent and runs it only after you confirm.")
    parser.add_argument("request", nargs="?", help="asked for if you leave it out")
    files = parser.add_mutually_exclusive_group()
    files.add_argument("--file", help="a UTF-8 text file to work on, such as code or a table")
    files.add_argument("--read", metavar="FILE",
                       help="a document to answer from. NOVA opens it after you approve")
    parser.add_argument("--folder", action="append",
                        help="where --read may look (default: the current folder). Repeat "
                             "it for more")
    parser.add_argument("--model", default="qwen2.5-coder:3b", help="a model Ollama has")
    parser.add_argument("--data", default=".", metavar="FOLDER",
                        help="where nova_tasks.db and nova_router.db are kept")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # an old console can't show every character
            stream.reconfigure(errors="replace")
    try:
        return handle(args, ask, provider or OllamaProvider(args.model, temperature=0))
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.")
        return 1
    except (Problem, RuntimeError, OSError, sqlite3.DatabaseError) as exc:
        print("error: {}".format(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
