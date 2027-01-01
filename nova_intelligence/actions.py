"""What NOVA's commands do, whoever asks for them.

Nothing here prints, reads the keyboard or knows whether a terminal or the dashboard asked.
That is the ``User``'s part, so both go through the same checks and approvals.
"""

import contextlib
import os
import sqlite3
import statistics
import time
import unicodedata
import uuid
from collections import Counter
from types import SimpleNamespace

from nova_intelligence import (backup, cloud, command_log, health, records, releases,
                               spaces)
from nova_intelligence.alia.client import ALIAAuthenticationError, ALIAClientError
from nova_intelligence.alia.sandbox import DEFAULT_MODEL
from nova_intelligence.alia.session import ALIASession, sandbox_manager
from nova_intelligence.cie.engine import CIE
from nova_intelligence.orchestration import (AcceptProgram, Backups, CallProgram, ChangeFile,
                                             CheckProject, ContextAuthority, FetchPage,
                                             FixWeakness, ForgetMemory,
                                             InspectProgram, Memories, Programs, ReadFile,
                                             ReadMemories, ReviewedTools, RunCommand,
                                             RunTests, SaveMemory, Task, TaskLog, ToolRefused,
                                             ToolRegistry, UndoChange)
from nova_intelligence.orchestration import jobs
from nova_intelligence.orchestration.defence import ALL_RULES
from nova_intelligence.orchestration.specialists import (MAX_INPUT_BYTES, MAX_PLAN_STEPS,
                                                         EditorAgent, TesterAgent)
from nova_intelligence.orchestration.workflows import (ConnectProgram, EditDocument,
                                                       FindWeaknesses, FixOneWeakness, Forget,
                                                       ListMemories, Operate, ReadDocument,
                                                       ReadPage, Recall, Remember, TestCode,
                                                       UndoEdit, UseProgram)
from nova_intelligence.orchestration.task_guardian import TaskGuardian
from nova_intelligence.providers import ProviderError, ProviderLimitReached, ProviderRouter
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
             "tool:undo_change", "tool:check_project", "tool:fix_weakness", "agent:tester",
             "tool:run_tests",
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
CLOUD_HINTS = {  # with --mode azure or hybrid. Nothing is tried again, here or elsewhere
    "PROVIDER_UNREACHABLE": "Nothing was sent. Are you online?",
    "PROVIDER_NOT_APPROVED": "An approval lasts five minutes from when you are asked. Ask again.",
    "PROVIDER_KEY_REFUSED": "Use --cloud setup to sign in again. Your account also needs a role that may "
                            "use the model.",
    "PROVIDER_RATE_LIMITED": "Wait a minute, then ask again.",
    "PROVIDER_BUDGET_REACHED": "The limit you set in Azure is reached. NOVA won't try again.",
    "PROVIDER_CONTENT_REFUSED": "Azure decides this. NOVA didn't change the text or try again.",
    "PROVIDER_TIMEOUT": "It was not tried again. Its highest cost stays counted.",
    "TASK_TIMEOUT": "It was not tried again. Its highest cost stays counted.",
    "PROVIDER_REQUEST_FAILED": "It was not tried again. Its highest cost stays counted.",
    "INPUT_TOO_LONG": HINTS["INPUT_TOO_LONG"],
}


STATUS_RUNS = 50


class Problem(Exception):
    """Something the user has to put right first."""


class User:
    """Whoever a command works for. Anything a front end leaves out is refused, not assumed."""

    def say(self, text):
        raise NotImplementedError

    def problem(self, text):
        """Say why the command could not be done."""
        raise NotImplementedError

    def ask(self, prompt):
        """Return what the user types. EOFError or KeyboardInterrupt stops the command."""
        raise NotImplementedError

    def list_options(self, options):
        """Show each name in ``options`` with what it is for."""
        for name, about in options.items():
            self.say("  {:<9} {}".format(name, about))

    def pick(self, prompt, options, title):
        """Return the user's choice: a name in ``options`` or "q". A front end that can show
        them needs only the title. The prompt says it all, and may offer short forms."""
        return self.ask(prompt)

    def folder(self):
        """Where a file is that the user names without its folder."""
        return "."

    def steps(self, names):
        """The user accepted these steps, and they are about to run."""

    def at(self, number):
        """Step ``number`` begins, counted from 1. One past the last: all are done."""

    def secret(self, prompt):
        """Like ``ask``, for a password. It must never be shown or kept."""
        raise NotImplementedError

    def approve(self, request):
        """Return True only if the user has just allowed this ApprovalRequest."""
        raise NotImplementedError

    def earlier(self):
        """What this conversation held so far, as ``(question, answer)`` pairs."""
        return []

    def answered(self, question, answer):
        """The general assistant answered. A front end may keep it for ``earlier``."""

    def dashboard(self, args, provider):
        raise Problem("the dashboard can only be started in a terminal")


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


def choose(route, user):
    """Return the agent the user names, or None if they cancel.

    Enter alone never confirms: the rest of a pasted request arrives here as
    replies, and it must not start anything.
    """
    user.say("Suggested agent: {}".format(route.agent) if route.agent
             else "I can't tell which agent fits. The likeliest come first.")
    user.list_options({name: AGENTS[name] for name in route.options})
    prompt = ("Type y to use {}, or another agent's name, or q to cancel: ".format(route.agent)
              if route.agent else "Type an agent's name, or q to cancel: ")
    for _ in range(CONFIRM_TRIES):
        reply = user.pick(prompt, {name: AGENTS[name] for name in (
            *route.options, *AGENTS)}, "Which agent should do it?").strip().lower()
        if reply in ("q", "quit"):
            return None
        if reply in ("y", "yes") and route.agent:
            return route.agent
        if reply in AGENTS:
            return reply
        user.say("That is not one of the choices.")
    return None


def _size(text):
    return len(text.encode("utf-8", "replace"))


def build_task(agent, request, material, earlier=()):
    if agent == "llm":
        text = request if material is None else request + "\n\n" + material
        messages, room = [{"role": "user", "content": text}], MAX_INPUT_BYTES - _size(text)
        for question, answer in reversed(earlier):  # the newest that fit
            room -= _size(question) + _size(answer)
            if room < 0:
                break
            messages[:0] = [{"role": "user", "content": question},
                            {"role": "assistant", "content": answer}]
        task_input = {"messages": messages}
    else:
        task_input = {"request": request}
        if material is not None:
            task_input["material"] = material
    return Task("ask-" + uuid.uuid4().hex[:12], agent, task_input, {})


def run_task(runtime, authority, task, user):
    """Run it, and once more only if the request never reached the model."""
    result = runtime.execute(task, authority.issue(USER))
    if result.error_code == "PROVIDER_UNREACHABLE":
        user.say("Could not reach the model. Trying once more...")
        time.sleep(RETRY_AFTER_SECONDS)
        result = runtime.execute(task, authority.issue(USER))
    return result


def printable(text):
    """Without characters that can't be seen. They could change what the terminal shows, or
    hide text in an answer that someone copies. Some languages and emoji need the two kept."""
    return "".join(c for c in text if c in "\n\t\u200c\u200d"
                   or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co"))


def present(result, user, hints=HINTS):
    if not result.success:
        user.say("Not done: {} ({})".format(printable(result.error_message), result.error_code))
        if result.error_code in hints:
            user.say(hints[result.error_code])
        return 1
    user.say("\nAnswer from {} in {:.0f} s\n\n{}\n".format(
        result.agent, result.duration_ms / 1000, printable(result.output["response"]).strip()))
    user.say("Critic: " + LABELS[result.critic["status"]])
    for check in result.critic["checks"]:
        if not check["passed"]:
            detail = " ({})".format(printable(check["detail"])) if check["detail"] else ""
            user.say("  - {}{}".format(check["check"], detail))
    if result.agent in ("coder", "debugger"):
        user.say("The code has not been run.")
    return 0


@contextlib.contextmanager
def runtime_with(args, user, provider, tools, others=()):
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
                              ask=user.approve)
        yield runtime, authority


def run_with_tools(args, user, provider, tools, workflow, task_input, others=()):
    with runtime_with(args, user, provider, tools, others) as (runtime, authority):
        return runtime.execute(Task(workflow.NAME + "-" + uuid.uuid4().hex[:12],
                                    workflow.NAME, task_input, {}), authority.issue(USER))


def backups(args):
    return Backups(os.path.join(args.data, ".nova-backups"))


def edit_document(args, user, provider):
    request = args.request if args.request is not None else user.ask("What should change? ")
    check_input(request, None)
    user.say("You will be asked twice: to read the file, then to make the change.")
    result = run_with_tools(args, user, provider, [(ReadFile, ()), (ChangeFile, (backups(args),))],
                            EditDocument, {"request": request, "path": os.path.abspath(args.edit)})
    if not result.success:
        return present(result, user)
    user.say("Changed {}\nTo put it back, use --undo {}".format(
        printable(result.output["path"]), result.output["change"]))
    return 0


def undo(args, user, provider):
    if args.request is not None:
        raise Problem("--undo takes no request")
    kept = backups(args)
    change = kept.latest() if args.undo == NEWEST else args.undo
    if change is None:
        raise Problem("there is no change to undo. A file edited since NOVA changed it is left "
                      "alone, but its earlier version is still in {}".format(kept.folder))
    result = run_with_tools(args, user, provider, [(UndoChange, (kept,))], UndoEdit,
                            {"change": change})
    if not result.success:
        return present(result, user)
    user.say("Put back {}\nTo bring the change back, use --undo {}".format(
        printable(result.output["path"]), result.output["change"]))
    return 0


def defend(args, user, provider):
    if args.request is not None:
        raise Problem("--defend takes no request")
    result = run_with_tools(args, user, provider, [(CheckProject, ())], FindWeaknesses, {})
    if not result.success:
        return present(result, user)
    checked = result.output
    found, prints = checked["found"], dict(checked["sha256"])
    user.say("Checked {:,} files. {}".format(checked["files"], "Found {:,}:".format(
        len(found) + checked["more"]) if found else "None of the checks found anything."))
    for rule in dict.fromkeys(f["rule"] for f in found):
        user.say("\n{} ({})\nWhat to do: {}".format(
            ALL_RULES[rule].title, ALL_RULES[rule].cwe, ALL_RULES[rule].advice))
        for f in found:
            if f["rule"] == rule:
                user.say("  {}, line {}".format(printable(f["path"]), f["line"]))
    if checked["more"]:
        user.say("{:,} more are not shown.".format(checked["more"]))
    if checked["skipped"]:
        user.say("\nNot fully checked:")
        for path, reason in checked["skipped"]:
            user.say("  {}: {}".format(printable(path), printable(reason)))
    user.say("\nThese checks know a few common weaknesses, so {}.".format(
        "there may be others. Some of these may be harmless" if found
        else "this doesn't prove the project is safe"))
    left = len(found) + checked["more"]
    fixes = list(dict.fromkeys((f["path"], f["rule"]) for f in found if f["fix"]))
    if fixes:
        user.say("\nNOVA can make {} simple fix{}. You see each change first, and nothing changes "
                 "unless you approve it.".format(len(fixes), "" if len(fixes) == 1 else "es"))
    for path, rule in fixes:
        result = run_with_tools(args, user, provider, [(FixWeakness, (backups(args),))],
                                FixOneWeakness, {"path": path, "rule": rule,
                                                 "sha256": prints[path]})
        if not result.success:
            user.say("Left as it was: {}".format(printable(result.error_message)))
            continue
        done = result.output
        prints[path] = done["sha256"]  # for the next fix in the same file
        left -= sum((f["path"], f["rule"]) == (path, rule) for f in found) - len(done["left"])
        user.say({"fixed": "FIXED. The same check no longer finds it, and still finds a test case "
                        "that has it.",
               "partly": "PARTLY FIXED. Line {} still needs you.".format(
                   ", ".join(map(str, done["left"]))),
               "inconclusive": "NOT PROVED. The file was changed, but checking it again gave no "
                               "clear result."}[done["status"]])
        user.say("Run your own tests. To put it back, use --undo {} --folder \"{}\"".format(
            done["change"], printable(os.path.abspath(args.defend))))
        if done["status"] == "inconclusive":
            left += 1
    return 1 if left else 0


def test_code(args, user, provider):
    request = args.request if args.request is not None else "Test that this code works."
    check_input(request, None)
    if not args.test.lower().endswith(".py"):
        raise Problem("--test needs a Python file")
    user.say("You will be asked twice: to read the file, then to run the tests.")
    result = run_with_tools(args, user, provider, [(ReadFile, ())], TestCode,
                            {"request": request, "path": os.path.abspath(args.test)},
                            [RunTests(os.path.join(args.data, ".nova-sandbox"))])
    if not result.success:
        return present(result, user)
    found = result.output
    if found["status"] == "not_run":
        user.say("NO RESULT. {}".format(printable(found["problem"])))
        return 1
    user.say("{} of {} tests passed.".format(found["passed"], found["ran"]))
    for failure in found["failures"]:
        user.say("  - {}: {}\n      {}".format(*(printable(failure[k]) for k in (
            "test", "message", "line"))))
    if found["status"] == "passed":
        user.say("UNPROVEN. The model chose these tests, so the code may still be wrong.")
        return 0
    user.say("CHECK IT YOURSELF. Either the code is wrong or the test expects the wrong thing.")
    return 1


def operate(args, user, provider):
    request = args.request if args.request is not None else user.ask("What do you want to know? ")
    check_input(request, None)
    if len(args.folder or ()) > 1:
        raise Problem("--operate looks at one folder at a time")
    try:
        tool = RunCommand((args.folder or ["."])[0])
    except ValueError as exc:
        raise Problem("{}. Use --folder to choose a project".format(exc)) from exc
    result = run_with_tools(args, user, provider, [], Operate, {"request": request}, [tool])
    if not result.success:
        return present(result, user)
    found = result.output
    user.say("\n{}\n".format(printable(found["output"]) or "(It had nothing to show.)"))
    if not found["complete"]:
        user.say("There was more, but only the first part is shown.")
    if not found["worked"]:
        user.say("The command reported a problem, so this may not be the answer.")
        return 1
    user.say("This is {}'s own output. The model chose the command, so check that it answers "
             "your question.".format("Git" if found["command"].startswith("git_") else "Windows"))
    return 0


def read_document(args, user, provider):
    request = args.request if args.request is not None else user.ask("What do you want to know? ")
    check_input(request, None)
    if len(request.encode("utf-8")) > ReadDocument.MAX_REQUEST_BYTES:
        raise Problem("the question is over {:,} bytes".format(ReadDocument.MAX_REQUEST_BYTES))
    result = run_with_tools(args, user, provider, [(ReadFile, ())], ReadDocument,
                            {"request": request, "path": os.path.abspath(args.read)})
    code = present(result, user)
    if result.success and not result.output["complete"]:
        user.say("The file is long, so the model saw only the parts that share the most "
                 "words with your question.\nThe answer may miss something.")
    return code


def read_page(args, user, provider):
    request = args.request if args.request is not None else user.ask("What do you want to know? ")
    check_input(request, None)
    if len(request.encode("utf-8")) > ReadPage.MAX_REQUEST_BYTES:
        raise Problem("the question is over {:,} bytes".format(ReadPage.MAX_REQUEST_BYTES))
    address = args.web if "://" in args.web else "https://" + args.web
    for _ in range(MAX_SITES):
        result = run_with_tools(args, user, provider, [], ReadPage,
                                {"request": request, "address": address}, [FetchPage()])
        if not result.success or not result.output["moved"]:
            break
        address = result.output["moved"]
        user.say("The page has moved to another site, so NOVA asks again.\n")
    else:
        user.say("Not done: the page keeps moving to other sites.")
        return 1
    code = present(result, user)
    if result.success:
        user.say("From {}\nThe page itself may be wrong or out of date.".format(
            printable(result.output["address"])))
        if not result.output["complete"]:
            user.say("The page is long, so the model saw only the parts that share the most "
                     "words with your question.\nThe answer may miss something.")
    return code


def memories(args):
    return Memories(os.path.join(args.data, "nova_memory.db"))


def remember(args, user, provider):
    text = args.request if args.request is not None else user.ask("What should NOVA remember? ")
    result = run_with_tools(args, user, provider, [], Remember, {"text": text},
                            [SaveMemory(memories(args))])
    if not result.success:
        return present(result, user)
    user.say("Saved as memory {0}. To delete it, use --forget {0}".format(result.output["id"]))
    return 0


def list_memories(args, user, provider):
    if args.request is not None:
        raise Problem("--memories takes no request. To ask about them, use --recall")
    result = run_with_tools(args, user, provider, [], ListMemories, {},
                            [ReadMemories(memories(args))])
    if not result.success:
        return present(result, user)
    for note in result.output["memories"]:
        user.say("{:>4}  {}  {}".format(note["id"], note["saved"], printable(note["text"])))
    if not result.output["memories"]:
        user.say(NO_MEMORIES)
    return 0


def forget(args, user, provider):
    if args.request is not None:
        raise Problem("--forget takes only a number. --memories shows them")
    result = run_with_tools(args, user, provider, [], Forget, {"id": args.forget},
                            [ForgetMemory(memories(args))])
    if not result.success:
        return present(result, user)
    user.say("Forgotten.")
    return 0


def recall(args, user, provider):
    request = args.request if args.request is not None else user.ask("What do you want to know? ")
    check_input(request, None)
    if len(request.encode("utf-8")) > Recall.MAX_REQUEST_BYTES:
        raise Problem("the question is over {:,} bytes".format(Recall.MAX_REQUEST_BYTES))
    result = run_with_tools(args, user, provider, [], Recall, {"request": request},
                            [ReadMemories(memories(args))])
    if result.success and result.output["response"] is None:
        user.say(NO_MEMORIES)
        return 1
    code = present(result, user)
    if result.success and not result.output["complete"]:
        user.say("NOVA remembers more than the model can use at once, so it saw only the "
                 "memories that share the most words with your question.\n"
                 "The answer may miss something.")
    return code


def programs(args):
    return Programs(os.path.join(args.data, "nova_programs.json"),
                    os.path.join(args.data, "nova_programs_reviewed.json"))


def connect(args, user, provider):
    if args.request is not None:
        raise Problem("--connect takes no request. To use a program, use --use")
    listed = programs(args)
    if args.connect == ALL:
        for name in listed.names:
            try:
                state = "ready, {} tools".format(len(listed.reviewed(name)))
            except ToolRefused as exc:
                state = str(exc)
            user.say("{}: {}".format(printable(name), state))
        if not listed.names:
            user.say("No programs are listed in {}".format(listed.settings))
        return 0
    user.say("You will be asked twice: to start the program, then to accept its tools.")
    result = run_with_tools(args, user, provider, [], ConnectProgram, {"program": args.connect},
                            [InspectProgram(listed), AcceptProgram(listed)])
    if not result.success:
        return present(result, user)
    user.say("Its tools are the same as when you reviewed them." if result.output["tools"] is None
             else "Accepted: {}".format(", ".join(result.output["tools"])))
    return 0


def use(args, user, provider):
    request = args.request if args.request is not None else user.ask("What should it do? ")
    check_input(request, None)
    if len(request.encode("utf-8")) > UseProgram.MAX_REQUEST_BYTES:
        raise Problem("the request is over {:,} bytes".format(UseProgram.MAX_REQUEST_BYTES))
    listed = programs(args)
    result = run_with_tools(args, user, provider, [], UseProgram,
                            {"request": request, "program": args.use},
                            [ReviewedTools(listed), CallProgram(listed)])
    if not result.success:
        return present(result, user)
    found = result.output
    user.say("\n{}\n".format(printable(found["text"]).strip() or "(It had nothing to show.)"))
    if not found["complete"]:
        user.say("The program has many tools, so the model chose only from those that share the "
                 "most words with your request.")
    if not found["worked"]:
        user.say("The program says this did not work.")
        return 1
    user.say("This is what {} answered through {}. NOVA has not checked it.".format(
        args.use, found["tool"]))
    return 0


def require_local_model(provider):
    """ALIA sends its questions to Ollama itself, so NOVA checks the model first."""
    try:
        provider.check()
    except ProviderError as exc:
        raise Problem("ALIA's model can't be used: {}".format(health.CHECKS.get(
            type(exc), health.UNREADABLE))) from exc


def log_in(session, user):
    """Ask for the password until it is right. It is never shown, saved or logged."""
    for _ in range(CONFIRM_TRIES):
        password = user.secret("ALIA sandbox password (hidden): ")
        if not password:
            break
        try:
            return session.login(password)
        except ALIAAuthenticationError:
            user.say("ALIA did not accept that password.")
    raise Problem("you are not logged in to ALIA")


def ask_alia(args, user, provider):
    """Talk to the sandbox copy of ALIA until the user presses Enter alone."""
    question = args.request if args.request is not None else user.ask(
        "What do you want to ask ALIA? ")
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
            user.say("Starting the sandbox copy of ALIA. It doesn't know what your own ALIA "
                     "remembers.")
            session.start()
            log_in(session, user)
            runtime = NovaRuntime(ProviderRouter({"ollama": provider}), session.client,
                                  authority=authority, task_log=log)

            def execute(messages):
                return runtime.execute(Task("alia-" + uuid.uuid4().hex[:12], "alia",
                                            {"messages": messages}, {}), authority.issue(USER))
            while question.strip():
                try:
                    check_input(question, None)
                    require_local_model(provider)
                    user.say("Asking ALIA...")
                    result, restarted = session.ask(question, execute)
                    answered = present(result, user) == 0 or answered
                    if restarted:
                        user.say("ALIA had stopped or was stuck, so NOVA started it again. Your "
                                 "question was not sent again.")
                except Problem as exc:
                    user.say("Not sent: {}".format(exc))
                question = user.ask("\nAsk ALIA something else, or press Enter to finish: ")
        finally:
            session.close()
    user.say("ALIA has been stopped.")
    return 0 if answered else 1


def show_plan(plan, user):
    user.say("\nThe steps. Nothing has run yet.")
    for number, step in enumerate(plan, 1):
        user.say("  {}. {}: {}{}".format(
            number, step.helper, printable(step.job),
            " (uses {})".format(", ".join(map(str, step.uses))) if step.uses else ""))


def type_plan(user):
    """The user's own steps, or None if they type none."""
    user.say("\nType one step on each line, such as \"writer: shorten it\". Enter alone ends the "
             "list.\nNOVA passes on what each step needs, and shows it. To choose yourself, end a "
             "step with\n(uses 1, 2).")
    for name, about in jobs.HELPERS.items():
        user.say("  {:<9} {}".format(name, about))
    steps = []
    while len(steps) < MAX_PLAN_STEPS:
        line = user.ask("Step {}: ".format(len(steps) + 1))
        if not line.strip():
            break
        try:
            step = jobs.read_step(line)
            jobs.make_plan(steps + [step], finished=False)
        except jobs.PlanProblem as exc:
            user.say("That can't be used: {}.".format(exc))
            continue
        steps.append(step)
    return jobs.make_plan(steps, folder=user.folder()) if steps else None


def suggest_plan(args, user, provider, request):
    """The model's plan for a request, or None if it can't be used."""
    user.say("Planning...")
    opened = jobs.sources_in(request)
    with runtime_with(args, user, provider, []) as (runtime, authority):
        result = run_task(runtime, authority, Task(
            "plan-" + uuid.uuid4().hex[:12], "planner",
            {"request": jobs.short_names(request)}, {}), user)
    if not result.success:
        if not result.error_code.startswith("PLAN_"):
            raise Problem("no plan was made. {} {}".format(
                result.error_message, HINTS.get(result.error_code, "")).strip())
        user.say("The model's plan can't be used: {}.".format(result.error_message))
        return None
    steps = [(s["agent"], s["job"], None) for s in result.output["steps"]
             if not (opened and jobs.only_opens(s["job"]))]
    if len(steps) == 1:  # the user's own words: the model may shorten them to "fix it"
        steps = [(steps[0][0], " ".join(jobs.short_names(request).split()), None)]
    try:
        plan = jobs.make_plan([(kind, value, None) for kind, value in opened] + steps,
                              folder=user.folder())
    except jobs.PlanProblem as exc:
        user.say("The model's plan can't be used: {}.".format(exc))
        return None
    words = jobs.not_possible(request)
    if words:
        user.say("Your job mentions: {}. These steps only look and write answers, so NOVA won't "
                 "send, save, change or run anything.".format(", ".join(words)))
    return plan


def do_job(args, user, provider):
    request = args.request if args.request is not None else user.ask(
        "What is the job? (Enter alone to type the steps yourself) ")
    plan = None
    try:
        if request.strip():
            check_input(request, None)
            if len(request.encode("utf-8")) > jobs.MAX_JOB_BYTES:
                raise Problem("the job is over {:,} bytes".format(jobs.MAX_JOB_BYTES))
            plan = suggest_plan(args, user, provider, request)
        plan = accept_plan(plan, user)
    except jobs.PlanProblem as exc:
        raise Problem(str(exc)) from exc
    if plan is None:
        user.say("Cancelled. Nothing was run.")
        return 1
    return run_job(args, user, provider, plan)


def accept_plan(plan, user):
    """Return the plan the user accepts, which may be their own, or None."""
    if plan is None:
        plan = type_plan(user)
    for _ in range(CONFIRM_TRIES):
        if plan is None:
            return None
        show_plan(plan, user)
        reply = user.pick(
            "Type y to run these steps, e to type your own, or q to cancel: ",
            {"y": "Run these steps", "e": "Type my own steps"},
            "Should NOVA run these steps?").strip().lower()
        if reply in ("y", "yes"):
            return plan
        if reply in ("q", "quit"):
            return None
        if reply == "e":
            plan = type_plan(user)
        else:
            user.say("That is not one of the choices.")
    return None


def run_job(args, user, provider, plan):
    kinds = {step.helper for step in plan}
    job, labels, number = "job-" + uuid.uuid4().hex[:12], {}, 0
    with runtime_with(args, user, provider, [(ReadFile, ())] if "read" in kinds else [],
                      ([FetchPage()] if "web" in kinds else [])
                      + ([ReadMemories(memories(args))] if "notes" in kinds else [])
                      ) as (runtime, authority):
        def execute(agent, task_input):
            return run_task(runtime, authority, Task(
                "{}-{}".format(job, number), agent, task_input, {}), user)
        user.steps(["{}: {}".format(step.helper, printable(step.job)) for step in plan])
        try:
            for number, result, complete in jobs.run_plan(plan, execute):
                step = plan[number - 1]
                if result is None:
                    user.at(number)
                    user.say("\n--- Step {} of {}: {} ---".format(number, len(plan), step.helper))
                elif step.helper in jobs.OPENS:
                    user.say("Opened {}: {:,} characters.".format(
                        printable(step.job), len(result.output["text"])))
                else:
                    present(result, user)
                    labels[number] = result.critic["status"]
                if not complete and result is not None:
                    user.say("It was too long, so the model saw only the parts that share the most "
                             "words with this step.\nThe answer may miss something.")
        except jobs.JobStopped as exc:
            user.say("\nStopped at step {} of {}: {}.\n{}".format(
                number, len(plan), printable(str(exc)).rstrip("."),
                "The answers above are all there is." if labels else "There is no answer."))
            return 1
    user.at(len(plan) + 1)
    user.say("\nThe job is done.")
    if len(labels) > 1:
        user.say("The last answer builds on the ones before it, so read those too.")
        unchecked = [str(n) for n, label in labels.items() if label == "unchecked"]
        if unchecked:
            user.say("No automatic check applies to step {}.".format(" or ".join(unchecked)))
    return 0


def status(args, user, provider):
    """Whether the local model is ready, and how its last answers went."""
    if args.request is not None:
        raise Problem("--status takes no request")
    ready, text = health.model(provider)
    user.say(text)
    path = os.path.join(args.data, "nova_tasks.db")
    if not os.path.exists(path):
        user.say("No tasks are recorded in this folder yet.")
        return 0 if ready else 1
    with TaskLog(path) as log:
        runs = log.recent(health.MODEL_AGENTS, STATUS_RUNS)
    user.say("The task log is intact.")
    if runs:
        answered = [seconds for _, error, seconds in runs if error is None]
        user.say("Of the model's last {} tasks, {} gave an answer{}.".format(
            len(runs), len(answered), ", in {:.0f} s at the median and {:.0f} s at most".format(
                statistics.median(answered), max(answered)) if answered else ""))
        for error, count in Counter(e for _, e, _ in runs if e is not None).most_common():
            user.say("  {} x {}".format(count, error))
    return 0 if ready else 1


def verify_records(args, user):
    """Check everything NOVA recorded in the folder. Changes nothing, uses no model."""
    if args.request is not None:
        raise Problem("--verify takes no request")
    checks, did = records.verify(args.data)
    for name, ok, text in checks:
        user.say("{:8}{}: {}".format(
            "-" if ok and text is None else "OK" if ok else "PROBLEM", name,
            printable(text or "none in this folder")))
    for line in records.summary(did):
        user.say(printable(line))
    if not all(ok for _, ok, _ in checks):
        user.say("Something is wrong. Change nothing, copy the folder first, and compare it with "
                 "an older copy.")
        return 1
    if not any(text for _, _, text in checks):
        user.say("There is nothing to check here. Name NOVA's folder with --data.")
        return 1
    user.say("Every record NOVA keeps here passed its check.")
    return 0


def make_backup(args, user):
    if args.request is not None:
        raise Problem("--backup takes no request")
    path, held = backup.back_up(args.data, args.backup, args.space)
    user.say("Backed up: {}.".format(", ".join(held)))
    user.say("Drill passed: a throwaway copy was restored, checked and written to, then deleted.")
    user.say("The backup is in {}".format(printable(path)))
    user.say("It is not encrypted, and it can hold your notes and earlier versions of your files.")
    if os.stat(path).st_dev == os.stat(args.data).st_dev:
        user.say("It is on the same drive as NOVA's data. Copy it to another one, in case this "
                 "drive fails.")
    return 0


def restore_backup(args, user):
    if args.request is not None:
        raise Problem("--restore takes no request")
    made, held = backup.restore(args.restore, args.data, args.space)
    user.say("Restored and checked: {}.".format(", ".join(held)))
    user.say("This is NOVA's data as it was on {}. Anything newer is not in it.".format(
        time.strftime("%Y-%m-%d at %H:%M", time.localtime(made))))
    user.say("To use it, add this to your commands: " + (
        " ".join((["--env " + spaces.copy()] if spaces.copy() != spaces.DEVELOPMENT else [])
                 + (["--space " + args.space] if args.space else []))
        or "--data \"{}\"".format(printable(os.path.abspath(args.data)))))
    return 0


def cloud_command(args, user):
    """--cloud setup, status or off."""
    if args.request is not None:
        raise Problem("--cloud takes no request")
    if args.cloud == "setup":
        settings = cloud.set_up(user.ask, user.secret)
        user.say("Signed in until the token ends, in about an hour. Only your Windows account can "
                 "read it. The limits are in {}".format(
            printable(cloud.settings_path())))
        user.say("NOVA still uses the local model unless you add --mode azure or --mode hybrid, "
                 "and asks before each request to {}.".format(settings.resource))
    elif args.cloud == "off":
        user.say("The sign-in is deleted, so NOVA can't use Azure. Any other copy of the token ends "
                 "by itself." if cloud.turn_off() else
                 "You were not signed in, so Azure was off already.")
    else:
        for line in cloud.status():
            user.say(printable(line))
    return 0


def check_mode(args):
    """Only a plain request may use another mode. Everything else works with local data."""
    given = [name for name in COMMANDS
             if getattr(args, name) is not None and getattr(args, name) is not False]
    if given:
        raise Problem("--mode {} works only with a plain request, not with --{}".format(
            args.mode, given[0]))
    if args.file is not None:
        raise Problem("files don't go to Azure, so leave out --file")
    if args.space == "commercial":
        raise Problem("nothing from the commercial space goes to Azure. The student offer "
                      "doesn't allow commercial work")


def fixed_requests():
    """NOVA's own made-up test questions that are a request and nothing more."""
    from nova_intelligence.quality import QUESTIONS
    return {q.request for q in QUESTIONS if q.material is None}


def run_in_azure(azure, settings, source, runtime, authority, log, task, user):
    """Check, ask and send once. Never tries again and never changes to another model."""
    task = Task(task.task_id, task.agent, {**task.input, "provider": cloud.NAME},
                {"source": source})
    agent, context = runtime.registry.resolve(task.agent), authority.issue(USER)

    def refused(code, text):
        log.refused(task, context, True, code)
        user.say("{} Nothing was sent.".format(text))
        return 1

    found = TaskGuardian().check(agent, task)  # before you read it, and again when it runs
    if found:
        return refused(found[0], found[1] + ".")
    try:
        allowed = cloud.approve(azure, settings, agent.build_messages(task.input), user, USER,
                                task.task_id)
    except ValueError:
        return refused("INPUT_TOO_LONG", "The request is too long for this agent.")
    except ProviderLimitReached as exc:
        log.refused(task, context, True, "PROVIDER_LIMIT_REACHED")
        user.say("{}.".format(exc))
        return 1
    cloud.record(log, context, task.task_id, allowed)
    if not allowed:
        user.say("You didn't allow it. Nothing was sent.")
        return 1
    user.say("Running {} in Azure...".format(task.agent))
    code = present(runtime.execute(task, context), user, CLOUD_HINTS)
    if azure.last is not None:
        user.say("Azure counted {:,} tokens in and {:,} out, which costs about {}.".format(
            azure.last.input, azure.last.output,
            cloud.dollars(azure.limit.cost(azure.last.input, azure.last.output))))
    for line in azure.limit.warnings():
        user.say(line)
    return code


# What the record of a refused command calls it. Any other is "ask".
COMMANDS = ("status", "verify", "backup", "restore", "alia", "read", "edit", "undo", "defend",
            "test", "operate", "web", "remember", "memories", "forget", "recall", "connect",
            "use", "do", "dashboard", "cloud")


def handle(args, user, provider):
    if args.outside is not None and not args.dashboard:
        raise Problem("--outside belongs to --dashboard")
    remote = args.mode not in (None, cloud.LOCAL)
    if remote:
        check_mode(args)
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
    if args.env is not None:
        version = releases.running()
        user.say("Copy: {}{}".format(args.env, (
            ", version " + version if version else
            "" if args.env == spaces.DEVELOPMENT else ", with no release yet")))
    if args.space is not None:
        user.say("Space: {}".format(args.space))
    if args.cloud is not None:
        return command_log.recorded("cloud-" + args.cloud, args.space,
                                    lambda: cloud_command(args, user))
    if args.restore is not None:  # the one command whose folder must not exist yet
        return command_log.recorded("restore", args.space, lambda: restore_backup(args, user))
    if not os.path.isdir(args.data):
        raise Problem("{} is not a folder".format(args.data))
    if args.status:
        return status(args, user, provider)
    if args.verify:
        return command_log.recorded("verify", args.space, lambda: verify_records(args, user))
    if args.backup is not None:
        return command_log.recorded("backup", args.space, lambda: make_backup(args, user))
    if args.dashboard:
        return user.dashboard(args, provider)
    if args.alia is not None:
        if releases.running():  # its sandbox and what that protects are in the project folder
            raise Problem("ALIA works only from NOVA's project folder, not from a release. "
                          "Leave out --env")
        return ask_alia(args, user, provider)
    if args.read is not None:
        return read_document(args, user, provider)
    if args.edit is not None:
        return edit_document(args, user, provider)
    if args.undo is not None:
        return undo(args, user, provider)
    if args.defend is not None:
        return defend(args, user, provider)
    if args.test is not None:
        return test_code(args, user, provider)
    if args.operate:
        return operate(args, user, provider)
    if args.web is not None:
        return read_page(args, user, provider)
    if args.remember:
        return remember(args, user, provider)
    if args.memories:
        return list_memories(args, user, provider)
    if args.forget is not None:
        return forget(args, user, provider)
    if args.recall:
        return recall(args, user, provider)
    if args.connect is not None:
        return connect(args, user, provider)
    if args.use is not None:
        return use(args, user, provider)
    if args.do:
        return do_job(args, user, provider)
    # Read and check everything before asking, so a confirmed task can start.
    material = None if args.file is None else read_material(args.file)
    request = args.request if args.request is not None else user.ask("What do you need? ")
    check_input(request, material)

    authority, providers, azure = ContextAuthority(POLICY), {"ollama": provider}, None
    if remote:
        settings = cloud.load()
        source = cloud.source(request, fixed_requests())
        azure = providers[cloud.NAME] = cloud.provider(settings)
        authority = ContextAuthority({USER: POLICY[USER] + sorted(azure.REQUIRED_PERMISSIONS)})
    with TaskLog(os.path.join(args.data, "nova_tasks.db")) as log:
        runtime = NovaRuntime(
            ProviderRouter(providers), authority=authority, task_log=log,
            task_router=open_router(os.path.join(args.data, "nova_router.db")))
        route = runtime.route(request)
        agent = choose(route, user)
        if agent is None:
            user.say("Cancelled. Nothing was run.")
            return 1
        if azure and args.mode == cloud.HYBRID and agent not in settings.hybrid:
            user.say("{} uses the local model: your hybrid list doesn't name it.".format(agent))
            azure = None
        # Only this request goes to Azure, never what was said before.
        task = build_task(agent, request, material, () if azure else user.earlier())
        try:
            runtime.record_route(route, agent, task.task_id)
        except sqlite3.Error as exc:  # learning is optional, the answer is not
            user.say("Your choice was not saved for CIE ({}).".format(type(exc).__name__))
        if azure:
            return run_in_azure(azure, settings, source, runtime, authority, log, task, user)
        user.say("Running {}...".format(agent))
        result = run_task(runtime, authority, task, user)
        if agent == "llm" and result.success:
            # Only what was shown: the next question sends it to the model again.
            user.answered(task.input["messages"][-1]["content"],
                          printable(result.output["response"]))
        return present(result, user)


def options(**given):
    """What ``run`` takes from a front end that has no command line."""
    return SimpleNamespace(**{**dict.fromkeys(
        (*COMMANDS, "mode", "request", "file", "folder", "data", "space", "env", "outside")),
        **given})


def run(args, user, provider):
    """Do what ``args`` asks for and return the exit code. The user hears of any problem."""
    try:
        with spaces.using(args.env):
            return handle(args, user, provider)
    except (KeyboardInterrupt, EOFError):
        user.say("\nStopped.")
        return 1
    except (Problem, ToolRefused, ALIAClientError, ProviderError, RuntimeError, OSError,
            sqlite3.DatabaseError) as exc:
        user.problem(printable(str(exc)))
        return 2
