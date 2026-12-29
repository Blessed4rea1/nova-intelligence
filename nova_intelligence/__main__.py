"""python -m nova_intelligence "your request" [--file FILE | --read FILE | --edit FILE]
python -m nova_intelligence --test FILE
python -m nova_intelligence --undo
python -m nova_intelligence --defend FOLDER
python -m nova_intelligence --operate "your question"
python -m nova_intelligence --web ADDRESS "your question"
python -m nova_intelligence --remember "something about you" | --recall "your question"
python -m nova_intelligence --memories | --forget NUMBER
python -m nova_intelligence --connect [PROGRAM] | --use PROGRAM "your request"
python -m nova_intelligence --do "a job of several steps"
python -m nova_intelligence --status | --verify
python -m nova_intelligence --backup FOLDER | --restore BACKUP --data NEW_FOLDER
python -m nova_intelligence --alia PATH_TO_ALIA "your question"
python -m nova_intelligence --dashboard

Suggests an agent, runs nothing until you confirm or change it, then shows the
answer with Critic's label. It uses the local Ollama model only.

With --read, NOVA opens the file itself, once you approve it, and Document Reader
answers from it. Unlike --file, the file can be longer than the model can take.

With --edit, the model rewrites a small file, and NOVA shows every changed line and
saves it only if you approve. --undo puts the file back the same way.

With --test, the model writes tests for a Python file, and NOVA runs them in a sandbox
if you approve.

With --defend, NOVA looks for known weaknesses in one project folder of yours, without a
model. It can fix the simplest ones. You approve each change, and it then checks again.

With --operate, the model picks one command from a short fixed list, such as Git's status
or the free disk space, and NOVA runs it if you approve. None of them changes anything.

With --web, NOVA fetches the one public page you name, once you approve it, and Researcher
answers from it. It follows no links, and asks again if the page moved to another site.

With --remember, NOVA saves your exact words if you approve. --recall answers from them,
--memories lists them and --forget deletes one if you approve. They stay on this computer.

With --connect, NOVA starts an MCP program you listed in nova_programs.json and shows you
its tools. With --use, the model picks one of them and NOVA uses it. Each asks you first.

With --do, NOVA suggests up to five steps and runs them only once you accept the whole list,
or type your own. They only look and write answers, and opening a file or page still asks.

With --backup, NOVA copies its own data to a new folder and proves that the copy can be
restored. --restore puts one into a new folder. Neither changes or overwrites anything.

With --space personal or --space commercial, a command uses only that space's own data and
folders. You set them up in a file, and then no command without --space can use either.

With --alia, NOVA starts the sandbox copy of ALIA, asks for its password, and passes on
your questions until you press Enter alone. Then it logs out and stops ALIA.

With --dashboard, NOVA shows a page in your browser, on this computer only. You choose its
password the first time. So far it shows whether NOVA is well.
"""

import argparse
import contextlib
import getpass
import os
import sqlite3
import statistics
import sys
import time
import unicodedata
import uuid
from collections import Counter

from nova_intelligence import backup, command_log, health, records, spaces
from nova_intelligence.alia.client import ALIAAuthenticationError, ALIAClientError
from nova_intelligence.alia.sandbox import DEFAULT_MODEL
from nova_intelligence.alia.session import ALIASession, sandbox_manager
from nova_intelligence.cie.engine import CIE
from nova_intelligence.dashboard import server, signin
from nova_intelligence.orchestration import (AcceptProgram, Backups, CallProgram, ChangeFile,
                                             CheckProject, ContextAuthority, FetchPage,
                                             FixWeakness, ForgetMemory,
                                             InspectProgram, Memories, Programs, ReadFile,
                                             ReadMemories, ReviewedTools, RunCommand,
                                             RunTests, SaveMemory, Task, TaskLog, ToolRefused,
                                             ToolRegistry, UndoChange, ask_at_terminal)
from nova_intelligence.orchestration import jobs
from nova_intelligence.orchestration.defence import ALL_RULES
from nova_intelligence.orchestration.specialists import (MAX_INPUT_BYTES, MAX_PLAN_STEPS,
                                                         EditorAgent, TesterAgent)
from nova_intelligence.orchestration.workflows import (ConnectProgram, EditDocument,
                                                       FindWeaknesses, FixOneWeakness, Forget,
                                                       ListMemories, Operate, ReadDocument,
                                                       ReadPage, Recall, Remember, TestCode,
                                                       UndoEdit, UseProgram)
from nova_intelligence.providers import OllamaProvider, ProviderError, ProviderRouter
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
# Whoever is at the keyboard may use these agents, --read, --edit, --undo, --test,
# --defend, --operate, --web, --connect, --use, --do and NOVA's memory, and nothing else: no cloud
# model and no ALIA.
USER = "local-user"
ALIA_POLICY = {USER: ["alia:chat"]}  # with --alia, and nothing else
POLICY = {USER: ["llm:chat"] + ["agent:" + name for name in AGENTS if name != "llm"]
          + ["tool:read_file", "agent:reader", "tool:change_file", "agent:editor",
             "tool:undo_change", "tool:check_project", "tool:fix_weakness", "agent:tester", "tool:run_tests",
             "agent:operator", "tool:run_command",
             "agent:researcher", "tool:fetch_page",
             "tool:save_memory", "tool:read_memories", "tool:forget_memory",
             "agent:memory-keeper", "tool:inspect_program", "tool:accept_program",
             "tool:reviewed_tools", "tool:call_program", "agent:connector", "agent:planner"]}
NEWEST = "newest"
ALL = ""
CONFIRM_TRIES = 3
RETRY_AFTER_SECONDS = 2.0
NO_MEMORIES = "NOVA remembers nothing yet. Use --remember to save something."
MAX_SITES = 4  # when a page keeps moving to another site
LABELS = {
    "failed": "FAILED. An automatic check proved something wrong. Not true of this answer:",
    "unproven": "UNPROVEN. It passed the automatic checks but may still be wrong.",
    "unchecked": "UNCHECKED. No automatic check applies, so check it yourself.",
}
HINTS = {
    "PROVIDER_NOT_LOCAL": "NOVA uses only models that run here. Choose one with --model.",
    "PROVIDER_UNREACHABLE": "Is Ollama running?",
    "PROVIDER_REQUEST_FAILED": "Check that the model is installed: ollama list",
    "PROVIDER_TIMEOUT": "It was not tried again. Try a shorter request.",
    "TASK_TIMEOUT": "It was not tried again. Try a shorter request.",
    "INPUT_TOO_LONG": "analyst takes at most 1,500 bytes, editor {:,}, tester {:,}, "
                      "the others {:,}. "
                      "That counts the request and the file.".format(
                          EditorAgent.MAX_INPUT_BYTES, TesterAgent.MAX_INPUT_BYTES,
                          MAX_INPUT_BYTES),
}


STATUS_RUNS = 50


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
    """Without characters that can't be seen. They could change what the terminal shows, or
    hide text in an answer that someone copies. Some languages and emoji need the two kept."""
    return "".join(c for c in text if c in "\n\t\u200c\u200d"
                   or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co"))


def present(result):
    if not result.success:
        print("Not done: {} ({})".format(printable(result.error_message), result.error_code))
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


@contextlib.contextmanager
def runtime_with(args, ask, provider, tools, others=()):
    """A runtime and its authority. tools may open files in the chosen folders. others
    are tools that open none."""
    registry = ToolRegistry()
    try:
        for tool, extra in tools:
            registry.register(tool(args.folder or ["."], *extra))
    except ValueError as exc:
        raise Problem("{}. Use --folder to choose where NOVA may look".format(exc)) from exc
    for tool in others:
        registry.register(tool)
    registry.seal()
    authority = ContextAuthority(POLICY)
    with TaskLog(os.path.join(args.data, "nova_tasks.db")) as log:
        runtime = NovaRuntime(ProviderRouter({"ollama": provider}), authority=authority,
                              task_log=log, tools=registry,
                              ask=lambda request: ask_at_terminal(request, ask))
        yield runtime, authority


def run_with_tools(args, ask, provider, tools, workflow, task_input, others=()):
    with runtime_with(args, ask, provider, tools, others) as (runtime, authority):
        return runtime.execute(Task(workflow.NAME + "-" + uuid.uuid4().hex[:12],
                                    workflow.NAME, task_input, {}), authority.issue(USER))


def backups(args):
    return Backups(os.path.join(args.data, ".nova-backups"))


def edit_document(args, ask, provider):
    request = args.request if args.request is not None else ask("What should change? ")
    check_input(request, None)
    print("You will be asked twice: to read the file, then to make the change.", flush=True)
    result = run_with_tools(args, ask, provider, [(ReadFile, ()), (ChangeFile, (backups(args),))],
                            EditDocument, {"request": request, "path": os.path.abspath(args.edit)})
    if not result.success:
        return present(result)
    print("Changed {}\nTo put it back, use --undo {}".format(
        printable(result.output["path"]), result.output["change"]))
    return 0


def undo(args, ask, provider):
    if args.request is not None:
        raise Problem("--undo takes no request")
    kept = backups(args)
    change = kept.latest() if args.undo == NEWEST else args.undo
    if change is None:
        raise Problem("there is no change to undo. A file edited since NOVA changed it is left "
                      "alone, but its earlier version is still in {}".format(kept.folder))
    result = run_with_tools(args, ask, provider, [(UndoChange, (kept,))], UndoEdit,
                            {"change": change})
    if not result.success:
        return present(result)
    print("Put back {}\nTo bring the change back, use --undo {}".format(
        printable(result.output["path"]), result.output["change"]))
    return 0


def defend(args, ask, provider):
    if args.request is not None:
        raise Problem("--defend takes no request")
    result = run_with_tools(args, ask, provider, [(CheckProject, ())], FindWeaknesses, {})
    if not result.success:
        return present(result)
    checked = result.output
    found, prints = checked["found"], dict(checked["sha256"])
    print("Checked {:,} files. {}".format(checked["files"], "Found {:,}:".format(
        len(found) + checked["more"]) if found else "None of the checks found anything."))
    for rule in dict.fromkeys(f["rule"] for f in found):
        print("\n{} ({})\nWhat to do: {}".format(
            ALL_RULES[rule].title, ALL_RULES[rule].cwe, ALL_RULES[rule].advice))
        for f in found:
            if f["rule"] == rule:
                print("  {}, line {}".format(printable(f["path"]), f["line"]))
    if checked["more"]:
        print("{:,} more are not shown.".format(checked["more"]))
    if checked["skipped"]:
        print("\nNot fully checked:")
        for path, reason in checked["skipped"]:
            print("  {}: {}".format(printable(path), printable(reason)))
    print("\nThese checks know a few common weaknesses, so {}.".format(
        "there may be others. Some of these may be harmless" if found
        else "this doesn't prove the project is safe"))
    left = len(found) + checked["more"]
    fixes = list(dict.fromkeys((f["path"], f["rule"]) for f in found if f["fix"]))
    if fixes:
        print("\nNOVA can make {} simple fix{}. You see each change first, and nothing changes "
              "unless you approve it.".format(len(fixes), "" if len(fixes) == 1 else "es"),
              flush=True)
    for path, rule in fixes:
        result = run_with_tools(args, ask, provider, [(FixWeakness, (backups(args),))],
                                FixOneWeakness, {"path": path, "rule": rule,
                                                 "sha256": prints[path]})
        if not result.success:
            print("Left as it was: {}".format(printable(result.error_message)))
            continue
        done = result.output
        prints[path] = done["sha256"]  # for the next fix in the same file
        left -= sum((f["path"], f["rule"]) == (path, rule) for f in found) - len(done["left"])
        print({"fixed": "FIXED. The same check no longer finds it, and still finds a test case "
                        "that has it.",
               "partly": "PARTLY FIXED. Line {} still needs you.".format(
                   ", ".join(map(str, done["left"]))),
               "inconclusive": "NOT PROVED. The file was changed, but checking it again gave no "
                               "clear result."}[done["status"]])
        print("Run your own tests. To put it back, use --undo {} --folder \"{}\"".format(
            done["change"], printable(os.path.abspath(args.defend))))
        if done["status"] == "inconclusive":
            left += 1
    return 1 if left else 0


def test_code(args, ask, provider):
    request = args.request if args.request is not None else "Test that this code works."
    check_input(request, None)
    if not args.test.lower().endswith(".py"):
        raise Problem("--test needs a Python file")
    print("You will be asked twice: to read the file, then to run the tests.", flush=True)
    result = run_with_tools(args, ask, provider, [(ReadFile, ())], TestCode,
                            {"request": request, "path": os.path.abspath(args.test)},
                            [RunTests(os.path.join(args.data, ".nova-sandbox"))])
    if not result.success:
        return present(result)
    found = result.output
    if found["status"] == "not_run":
        print("NO RESULT. {}".format(printable(found["problem"])))
        return 1
    print("{} of {} tests passed.".format(found["passed"], found["ran"]))
    for failure in found["failures"]:
        print("  - {}: {}\n      {}".format(*(printable(failure[k]) for k in (
            "test", "message", "line"))))
    if found["status"] == "passed":
        print("UNPROVEN. The model chose these tests, so the code may still be wrong.")
        return 0
    print("CHECK IT YOURSELF. Either the code is wrong or the test expects the wrong thing.")
    return 1


def operate(args, ask, provider):
    request = args.request if args.request is not None else ask("What do you want to know? ")
    check_input(request, None)
    if len(args.folder or ()) > 1:
        raise Problem("--operate looks at one folder at a time")
    try:
        tool = RunCommand((args.folder or ["."])[0])
    except ValueError as exc:
        raise Problem("{}. Use --folder to choose a project".format(exc)) from exc
    result = run_with_tools(args, ask, provider, [], Operate, {"request": request}, [tool])
    if not result.success:
        return present(result)
    found = result.output
    print("\n{}\n".format(printable(found["output"]) or "(It had nothing to show.)"))
    if not found["complete"]:
        print("There was more, but only the first part is shown.")
    if not found["worked"]:
        print("The command reported a problem, so this may not be the answer.")
        return 1
    print("This is {}'s own output. The model chose the command, so check that it answers "
          "your question.".format("Git" if found["command"].startswith("git_") else "Windows"))
    return 0


def read_document(args, ask, provider):
    request = args.request if args.request is not None else ask("What do you want to know? ")
    check_input(request, None)
    if len(request.encode("utf-8")) > ReadDocument.MAX_REQUEST_BYTES:
        raise Problem("the question is over {:,} bytes".format(ReadDocument.MAX_REQUEST_BYTES))
    result = run_with_tools(args, ask, provider, [(ReadFile, ())], ReadDocument,
                            {"request": request, "path": os.path.abspath(args.read)})
    code = present(result)
    if result.success and not result.output["complete"]:
        print("The file is long, so the model saw only the parts that share the most "
              "words with your question.\nThe answer may miss something.")
    return code


def read_page(args, ask, provider):
    request = args.request if args.request is not None else ask("What do you want to know? ")
    check_input(request, None)
    if len(request.encode("utf-8")) > ReadPage.MAX_REQUEST_BYTES:
        raise Problem("the question is over {:,} bytes".format(ReadPage.MAX_REQUEST_BYTES))
    address = args.web if "://" in args.web else "https://" + args.web
    for _ in range(MAX_SITES):
        result = run_with_tools(args, ask, provider, [], ReadPage,
                                {"request": request, "address": address}, [FetchPage()])
        if not result.success or not result.output["moved"]:
            break
        address = result.output["moved"]
        print("The page has moved to another site, so NOVA asks again.\n", flush=True)
    else:
        print("Not done: the page keeps moving to other sites.")
        return 1
    code = present(result)
    if result.success:
        print("From {}\nThe page itself may be wrong or out of date.".format(
            printable(result.output["address"])))
        if not result.output["complete"]:
            print("The page is long, so the model saw only the parts that share the most "
                  "words with your question.\nThe answer may miss something.")
    return code


def memories(args):
    return Memories(os.path.join(args.data, "nova_memory.db"))


def remember(args, ask, provider):
    text = args.request if args.request is not None else ask("What should NOVA remember? ")
    result = run_with_tools(args, ask, provider, [], Remember, {"text": text},
                            [SaveMemory(memories(args))])
    if not result.success:
        return present(result)
    print("Saved as memory {0}. To delete it, use --forget {0}".format(result.output["id"]))
    return 0


def list_memories(args, ask, provider):
    if args.request is not None:
        raise Problem("--memories takes no request. To ask about them, use --recall")
    result = run_with_tools(args, ask, provider, [], ListMemories, {},
                            [ReadMemories(memories(args))])
    if not result.success:
        return present(result)
    for note in result.output["memories"]:
        print("{:>4}  {}  {}".format(note["id"], note["saved"], printable(note["text"])))
    if not result.output["memories"]:
        print(NO_MEMORIES)
    return 0


def forget(args, ask, provider):
    if args.request is not None:
        raise Problem("--forget takes only a number. --memories shows them")
    result = run_with_tools(args, ask, provider, [], Forget, {"id": args.forget},
                            [ForgetMemory(memories(args))])
    if not result.success:
        return present(result)
    print("Forgotten.")
    return 0


def recall(args, ask, provider):
    request = args.request if args.request is not None else ask("What do you want to know? ")
    check_input(request, None)
    if len(request.encode("utf-8")) > Recall.MAX_REQUEST_BYTES:
        raise Problem("the question is over {:,} bytes".format(Recall.MAX_REQUEST_BYTES))
    result = run_with_tools(args, ask, provider, [], Recall, {"request": request},
                            [ReadMemories(memories(args))])
    if result.success and result.output["response"] is None:
        print(NO_MEMORIES)
        return 1
    code = present(result)
    if result.success and not result.output["complete"]:
        print("NOVA remembers more than the model can use at once, so it saw only the "
              "memories that share the most words with your question.\n"
              "The answer may miss something.")
    return code


def programs(args):
    return Programs(os.path.join(args.data, "nova_programs.json"),
                    os.path.join(args.data, "nova_programs_reviewed.json"))


def connect(args, ask, provider):
    if args.request is not None:
        raise Problem("--connect takes no request. To use a program, use --use")
    listed = programs(args)
    if args.connect == ALL:
        for name in listed.names:
            try:
                state = "ready, {} tools".format(len(listed.reviewed(name)))
            except ToolRefused as exc:
                state = str(exc)
            print("{}: {}".format(printable(name), state))
        if not listed.names:
            print("No programs are listed in {}".format(listed.settings))
        return 0
    print("You will be asked twice: to start the program, then to accept its tools.", flush=True)
    result = run_with_tools(args, ask, provider, [], ConnectProgram, {"program": args.connect},
                            [InspectProgram(listed), AcceptProgram(listed)])
    if not result.success:
        return present(result)
    print("Its tools are the same as when you reviewed them." if result.output["tools"] is None
          else "Accepted: {}".format(", ".join(result.output["tools"])))
    return 0


def use(args, ask, provider):
    request = args.request if args.request is not None else ask("What should it do? ")
    check_input(request, None)
    if len(request.encode("utf-8")) > UseProgram.MAX_REQUEST_BYTES:
        raise Problem("the request is over {:,} bytes".format(UseProgram.MAX_REQUEST_BYTES))
    listed = programs(args)
    result = run_with_tools(args, ask, provider, [], UseProgram,
                            {"request": request, "program": args.use},
                            [ReviewedTools(listed), CallProgram(listed)])
    if not result.success:
        return present(result)
    found = result.output
    print("\n{}\n".format(printable(found["text"]).strip() or "(It had nothing to show.)"))
    if not found["complete"]:
        print("The program has many tools, so the model chose only from those that share the "
              "most words with your request.")
    if not found["worked"]:
        print("The program says this did not work.")
        return 1
    print("This is what {} answered through {}. NOVA has not checked it.".format(
        args.use, found["tool"]))
    return 0


def require_local_model(provider):
    """ALIA sends its questions to Ollama itself, so NOVA checks the model first."""
    try:
        provider.check()
    except ProviderError as exc:
        raise Problem("ALIA's model can't be used: {}".format(health.CHECKS.get(
            type(exc), health.UNREADABLE))) from exc


def log_in(session):
    """Ask for the password until it is right. It is never shown, saved or logged."""
    for _ in range(CONFIRM_TRIES):
        password = getpass.getpass("ALIA sandbox password (hidden): ")
        if not password:
            break
        try:
            return session.login(password)
        except ALIAAuthenticationError:
            print("ALIA did not accept that password.")
    raise Problem("you are not logged in to ALIA")


def ask_alia(args, ask, provider):
    """Talk to the sandbox copy of ALIA until the user presses Enter alone."""
    question = args.request if args.request is not None else ask("What do you want to ask ALIA? ")
    check_input(question, None)
    if provider.model != DEFAULT_MODEL:
        raise Problem("ALIA's sandbox uses only {}, so leave out --model".format(DEFAULT_MODEL))
    require_local_model(provider)
    manager = sandbox_manager(args.alia)
    if not manager._password_is_configured():
        raise Problem("ALIA's sandbox has no password yet. Set one up with: python -m "
                      "nova_intelligence.alia.live_test --alia PATH_TO_ALIA")
    authority, session, answered = ContextAuthority(ALIA_POLICY), ALIASession(manager), False
    with TaskLog(os.path.join(args.data, "nova_tasks.db")) as log:
        try:
            print("Starting the sandbox copy of ALIA. It doesn't know what your own ALIA "
                  "remembers.", flush=True)
            session.start()
            log_in(session)
            runtime = NovaRuntime(ProviderRouter({"ollama": provider}), session.client,
                                  authority=authority, task_log=log)

            def execute(messages):
                return runtime.execute(Task("alia-" + uuid.uuid4().hex[:12], "alia",
                                            {"messages": messages}, {}), authority.issue(USER))
            while question.strip():
                try:
                    check_input(question, None)
                    require_local_model(provider)
                    print("Asking ALIA...", flush=True)
                    result, restarted = session.ask(question, execute)
                    answered = present(result) == 0 or answered
                    if restarted:
                        print("ALIA had stopped or was stuck, so NOVA started it again. Your "
                              "question was not sent again.")
                except Problem as exc:
                    print("Not sent: {}".format(exc))
                question = ask("\nAsk ALIA something else, or press Enter to finish: ")
        finally:
            session.close()
    print("ALIA has been stopped.")
    return 0 if answered else 1


def show_plan(plan):
    print("\nThe steps. Nothing has run yet.")
    for number, step in enumerate(plan, 1):
        print("  {}. {}: {}{}".format(
            number, step.helper, printable(step.job),
            " (uses {})".format(", ".join(map(str, step.uses))) if step.uses else ""))


def type_plan(ask):
    """The user's own steps, or None if they type none."""
    print("\nType one step on each line, such as \"writer: shorten it\". Enter alone ends the "
          "list.\nNOVA passes on what each step needs, and shows it. To choose yourself, end a "
          "step with\n(uses 1, 2).")
    for name, about in jobs.HELPERS.items():
        print("  {:<9} {}".format(name, about))
    steps = []
    while len(steps) < MAX_PLAN_STEPS:
        line = ask("Step {}: ".format(len(steps) + 1))
        if not line.strip():
            break
        try:
            step = jobs.read_step(line)
            jobs.make_plan(steps + [step], finished=False)
        except jobs.PlanProblem as exc:
            print("That can't be used: {}.".format(exc))
            continue
        steps.append(step)
    return jobs.make_plan(steps) if steps else None


def suggest_plan(args, ask, provider, request):
    """The model's plan for a request, or None if it can't be used."""
    print("Planning...", flush=True)
    opened = jobs.sources_in(request)
    with runtime_with(args, ask, provider, []) as (runtime, authority):
        result = run_task(runtime, authority, Task(
            "plan-" + uuid.uuid4().hex[:12], "planner", {"request": jobs.short_names(request)}, {}))
    if not result.success:
        if not result.error_code.startswith("PLAN_"):
            raise Problem("no plan was made. {} {}".format(
                result.error_message, HINTS.get(result.error_code, "")).strip())
        print("The model's plan can't be used: {}.".format(result.error_message))
        return None
    steps = [(s["agent"], s["job"], None) for s in result.output["steps"]
             if not (opened and jobs.only_opens(s["job"]))]
    if len(steps) == 1:  # the user's own words: the model may shorten them to "fix it"
        steps = [(steps[0][0], " ".join(jobs.short_names(request).split()), None)]
    try:
        plan = jobs.make_plan([(kind, value, None) for kind, value in opened] + steps)
    except jobs.PlanProblem as exc:
        print("The model's plan can't be used: {}.".format(exc))
        return None
    words = jobs.not_possible(request)
    if words:
        print("Your job mentions: {}. These steps only look and write answers, so NOVA won't "
              "send, save, change or run anything.".format(", ".join(words)))
    return plan


def do_job(args, ask, provider):
    request = args.request if args.request is not None else ask(
        "What is the job? (Enter alone to type the steps yourself) ")
    plan = None
    try:
        if request.strip():
            check_input(request, None)
            if len(request.encode("utf-8")) > jobs.MAX_JOB_BYTES:
                raise Problem("the job is over {:,} bytes".format(jobs.MAX_JOB_BYTES))
            plan = suggest_plan(args, ask, provider, request)
        plan = accept_plan(plan, ask)
    except jobs.PlanProblem as exc:
        raise Problem(str(exc)) from exc
    if plan is None:
        print("Cancelled. Nothing was run.")
        return 1
    return run_job(args, ask, provider, plan)


def accept_plan(plan, ask):
    """Return the plan the user accepts, which may be their own, or None."""
    if plan is None:
        plan = type_plan(ask)
    for _ in range(CONFIRM_TRIES):
        if plan is None:
            return None
        show_plan(plan)
        reply = ask("Type y to run these steps, e to type your own, or q to cancel: "
                    ).strip().lower()
        if reply in ("y", "yes"):
            return plan
        if reply in ("q", "quit"):
            return None
        if reply == "e":
            plan = type_plan(ask)
        else:
            print("That is not one of the choices.")
    return None


def run_job(args, ask, provider, plan):
    kinds = {step.helper for step in plan}
    job, labels, number = "job-" + uuid.uuid4().hex[:12], {}, 0
    with runtime_with(args, ask, provider, [(ReadFile, ())] if "read" in kinds else [],
                      ([FetchPage()] if "web" in kinds else [])
                      + ([ReadMemories(memories(args))] if "notes" in kinds else [])
                      ) as (runtime, authority):
        def execute(agent, task_input):
            return run_task(runtime, authority, Task(
                "{}-{}".format(job, number), agent, task_input, {}))
        try:
            for number, result, complete in jobs.run_plan(plan, execute):
                step = plan[number - 1]
                if result is None:
                    print("\n--- Step {} of {}: {} ---".format(number, len(plan), step.helper),
                          flush=True)
                elif step.helper in jobs.OPENS:
                    print("Opened {}: {:,} characters.".format(
                        printable(step.job), len(result.output["text"])))
                else:
                    present(result)
                    labels[number] = result.critic["status"]
                if not complete and result is not None:
                    print("It was too long, so the model saw only the parts that share the most "
                          "words with this step.\nThe answer may miss something.")
        except jobs.JobStopped as exc:
            print("\nStopped at step {} of {}: {}.\n{}".format(
                number, len(plan), printable(str(exc)).rstrip("."),
                "The answers above are all there is." if labels else "There is no answer."))
            return 1
    print("\nThe job is done.")
    if len(labels) > 1:
        print("The last answer builds on the ones before it, so read those too.")
        unchecked = [str(n) for n, label in labels.items() if label == "unchecked"]
        if unchecked:
            print("No automatic check applies to step {}.".format(" or ".join(unchecked)))
    return 0


def status(args, provider):
    """Whether the local model is ready, and how its last answers went."""
    if args.request is not None:
        raise Problem("--status takes no request")
    ready, text = health.model(provider)
    print(text)
    path = os.path.join(args.data, "nova_tasks.db")
    if not os.path.exists(path):
        print("No tasks are recorded in this folder yet.")
        return 0 if ready else 1
    with TaskLog(path) as log:
        runs = log.recent(health.MODEL_AGENTS, STATUS_RUNS)
    print("The task log is intact.")
    if runs:
        answered = [seconds for _, error, seconds in runs if error is None]
        print("Of the model's last {} tasks, {} gave an answer{}.".format(
            len(runs), len(answered), ", in {:.0f} s at the median and {:.0f} s at most".format(
                statistics.median(answered), max(answered)) if answered else ""))
        for error, count in Counter(e for _, e, _ in runs if e is not None).most_common():
            print("  {} x {}".format(count, error))
    return 0 if ready else 1


def verify_records(args):
    """Check everything NOVA recorded in the folder. Changes nothing, uses no model."""
    if args.request is not None:
        raise Problem("--verify takes no request")
    checks, did = records.verify(args.data)
    for name, ok, text in checks:
        print("{:8}{}: {}".format("-" if ok and text is None else "OK" if ok else "PROBLEM", name,
                                  printable(text or "none in this folder")))
    for line in records.summary(did):
        print(printable(line))
    if not all(ok for _, ok, _ in checks):
        print("Something is wrong. Change nothing, copy the folder first, and compare it with "
              "an older copy.")
        return 1
    if not any(text for _, _, text in checks):
        print("There is nothing to check here. Name NOVA's folder with --data.")
        return 1
    print("Every record NOVA keeps here passed its check.")
    return 0


def make_backup(args):
    if args.request is not None:
        raise Problem("--backup takes no request")
    path, held = backup.back_up(args.data, args.backup, args.space)
    print("Backed up: {}.".format(", ".join(held)))
    print("Drill passed: a throwaway copy was restored, checked and written to, then deleted.")
    print("The backup is in {}".format(printable(path)))
    print("It is not encrypted, and it can hold your notes and earlier versions of your files.")
    if os.stat(path).st_dev == os.stat(args.data).st_dev:
        print("It is on the same drive as NOVA's data. Copy it to another one, in case this "
              "drive fails.")
    return 0


def restore_backup(args):
    if args.request is not None:
        raise Problem("--restore takes no request")
    made, held = backup.restore(args.restore, args.data, args.space)
    print("Restored and checked: {}.".format(", ".join(held)))
    print("This is NOVA's data as it was on {}. Anything newer is not in it.".format(
        time.strftime("%Y-%m-%d at %H:%M", time.localtime(made))))
    print("To use it, add this to your commands: " + (
        "--space " + args.space if args.space else "--data \"{}\"".format(
            printable(os.path.abspath(args.data)))))
    return 0


def show_dashboard(args, provider):
    if args.request is not None:
        raise Problem("--dashboard takes no request")
    if not signin.is_set():
        print("Choose a password for the dashboard, with at least {} characters. Don't use one "
              "you use elsewhere.".format(signin.MIN_LENGTH))
        password = getpass.getpass("New dashboard password (hidden): ")
        if getpass.getpass("The same again (hidden): ") != password:
            raise Problem("the two were not the same, so no password was set")
        signin.set_password(password)
        print("Saved. If you forget it, delete {} and choose a new one.".format(signin.path()))
    try:
        found = server.Dashboard(provider, args.data, args.space)
    except OSError as exc:
        raise Problem("the dashboard can't use {}:{}. Another NOVA may be showing it. If not, "
                      "another program has taken its address, so don't type your password "
                      "there".format(server.HOST, server.PORT)) from exc
    with found:
        return server.run(found)


# What the record of a refused command calls it. Any other is "ask".
COMMANDS = ("status", "verify", "backup", "restore", "alia", "read", "edit", "undo", "defend",
            "test", "operate", "web", "remember", "memories", "forget", "recall", "connect",
            "use", "do", "dashboard")


def handle(args, ask, provider):
    if args.defend is not None:  # the folder you name is the only one it may look in
        if args.folder:
            raise Problem("--defend names its folder itself, so leave out --folder")
        args.folder = [args.defend]
    try:
        spaces.choose(args, uses_folders=args.operate or args.do or any(
            given is not None for given in (args.read, args.edit, args.undo, args.test)))
    except (spaces.SpaceProblem, ToolRefused):  # or spaces.json can't be read
        given = [name for name in COMMANDS
                 if getattr(args, name) is not None and getattr(args, name) is not False]
        command_log.refused((given or ["ask"])[0], args.space)
        raise
    if args.space is not None:
        print("Space: {}".format(args.space))
    if args.restore is not None:  # the one command whose folder must not exist yet
        return command_log.recorded("restore", args.space, lambda: restore_backup(args))
    if not os.path.isdir(args.data):
        raise Problem("{} is not a folder".format(args.data))
    if args.status:
        return status(args, provider)
    if args.verify:
        return command_log.recorded("verify", args.space, lambda: verify_records(args))
    if args.backup is not None:
        return command_log.recorded("backup", args.space, lambda: make_backup(args))
    if args.dashboard:
        return show_dashboard(args, provider)
    if args.alia is not None:
        return ask_alia(args, ask, provider)
    if args.read is not None:
        return read_document(args, ask, provider)
    if args.edit is not None:
        return edit_document(args, ask, provider)
    if args.undo is not None:
        return undo(args, ask, provider)
    if args.defend is not None:
        return defend(args, ask, provider)
    if args.test is not None:
        return test_code(args, ask, provider)
    if args.operate:
        return operate(args, ask, provider)
    if args.web is not None:
        return read_page(args, ask, provider)
    if args.remember:
        return remember(args, ask, provider)
    if args.memories:
        return list_memories(args, ask, provider)
    if args.forget is not None:
        return forget(args, ask, provider)
    if args.recall:
        return recall(args, ask, provider)
    if args.connect is not None:
        return connect(args, ask, provider)
    if args.use is not None:
        return use(args, ask, provider)
    if args.do:
        return do_job(args, ask, provider)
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
    files.add_argument("--edit", metavar="FILE",
                       help="a small file to change. You see every changed line first")
    files.add_argument("--undo", nargs="?", const=NEWEST, metavar="CHANGE",
                       help="put a file back as it was before a change (default: the newest)")
    files.add_argument("--test", metavar="FILE",
                       help="a small Python file to write tests for and run in a sandbox")
    files.add_argument("--defend", metavar="FOLDER",
                       help="look for known weaknesses in a project of yours. You approve each "
                            "fix")
    files.add_argument("--operate", action="store_true",
                       help="answer from one command that only looks, such as Git's status or "
                            "the free disk space. You see the exact command first")
    files.add_argument("--web", metavar="ADDRESS",
                       help="a public web page to answer from. NOVA opens it after you approve")
    files.add_argument("--remember", action="store_true",
                       help="save your exact words in NOVA's memory, after you approve")
    files.add_argument("--recall", action="store_true",
                       help="answer from what NOVA remembers")
    files.add_argument("--memories", action="store_true", help="list what NOVA remembers")
    files.add_argument("--forget", type=int, metavar="NUMBER",
                       help="delete one memory for good, after you approve")
    files.add_argument("--connect", nargs="?", const=ALL, metavar="PROGRAM",
                       help="start an MCP program you listed and review its tools (default: "
                            "show which are listed)")
    files.add_argument("--use", metavar="PROGRAM",
                       help="have the model pick one of a program's tools. You see the exact "
                            "input first")
    files.add_argument("--do", action="store_true",
                       help="do a job of up to five steps. You see and accept them all first")
    files.add_argument("--status", action="store_true",
                       help="show whether the local model is ready and how its last tasks went")
    files.add_argument("--verify", action="store_true",
                       help="check every record NOVA keeps and list what it did. Changes "
                            "nothing")
    files.add_argument("--backup", metavar="FOLDER",
                       help="copy NOVA's own data into a new folder inside this one, and prove "
                            "that the copy can be restored")
    files.add_argument("--restore", metavar="BACKUP",
                       help="put a backup into the new folder named with --data")
    files.add_argument("--alia", metavar="FOLDER",
                       help="ask the sandbox copy of ALIA, given your ALIA project folder. You "
                            "type its password at a hidden prompt")
    files.add_argument("--dashboard", action="store_true",
                       help="show NOVA in your browser, on this computer only, after you sign in")
    parser.add_argument("--folder", action="append",
                        help="where --read, --do, --edit, --undo and --test may look, or the "
                             "Git project for --operate (default: the current folder). Repeat "
                             "it for more")
    parser.add_argument("--model", default="qwen2.5-coder:3b", help="a model Ollama has")
    parser.add_argument("--data", metavar="FOLDER",
                        help="where nova_tasks.db, nova_router.db, nova_memory.db and "
                             "backups are kept (default: the current folder)")
    parser.add_argument("--space", choices=spaces.NAMES,
                        help="use only this space's own data and folders, instead of --data")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # an old console can't show every character
            stream.reconfigure(errors="backslashreplace")
    try:
        return handle(args, ask, provider or OllamaProvider(args.model, temperature=0))
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.")
        return 1
    except (Problem, ToolRefused, ALIAClientError, RuntimeError, OSError,
            sqlite3.DatabaseError) as exc:
        print("error: {}".format(printable(str(exc))), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
