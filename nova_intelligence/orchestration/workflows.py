"""Fixed workflows: tasks that take several agents, one after another.

A workflow is a plain generator. It yields ``(agent, input)`` and is sent that
step's output, so it never holds an agent, a context or the orchestrator. The
orchestrator runs each step as an ordinary task with the requester's own context,
and accepts only the agents and tools (``tool:<name>``) listed in ``AGENTS``, in that order. A
workflow may end early. If a step fails, the orchestrator ends the workflow.
"""

from .passages import select, select_notes
from .specialists import code_blocks, verdict_of
from .task_critic import FAILED, UNPROVEN, check_code, status_of


class UnusableAnswer(Exception):
    """A step succeeded, but the next one can't work with its answer."""


class Workflow:
    NAME = None
    AGENTS = ()

    def steps(self, task_input):
        """Yield ``(agent, input)`` for each step and return the output."""
        raise NotImplementedError


class ReviewedCode(Workflow):
    """Coder answers, Reviewer comments, and Coder revises if a problem is reported.

    The review is advice. By itself it can only add a suggestion beside the Coder's
    first answer, because with a small model mistaken reviews turned correct code
    into wrong code. A revision replaces the first answer only if Critic's checks
    prove that answer faulty and find nothing wrong with the revision.
    """

    NAME = "reviewed-code"
    AGENTS = ("coder", "reviewer", "coder")

    def steps(self, task_input):
        provider = {k: task_input[k] for k in ("provider",) if k in task_input}
        answer = (yield "coder", dict(task_input))["response"]
        code = code_blocks(answer)
        if len(code) != 1 or not code[0].strip():
            raise UnusableAnswer("the answer does not hold exactly one code block")

        request = task_input["request"]
        review = (yield "reviewer", {
            # A request often describes the old fault, so say which code this is.
            "request": "Someone asked for this:\n{}\n\nThe material is the finished code, "
                       "after that work was done. Check that it now does what was "
                       "asked.".format(request),
            "material": code[0], **provider})["response"]
        # None if the model didn't answer in the form asked for.
        verdict = verdict_of(review)

        checks = check_code(task_input, answer)
        faulty = status_of(checks) == FAILED
        comment = review
        if faulty:  # what code proved comes before what a model thinks
            comment = "\n".join("Automatic check failed: it should be true that the code "
                                + c["check"] + (" ({})".format(c["detail"]) if c["detail"] else "")
                                for c in checks if not c["passed"]) + "\n" + review

        suggestion = replaced = None
        if faulty or verdict == "PROBLEM":
            revision = (yield "coder", {
                "request": request + "\n\nThe material is a draft of this code and a "
                           "reviewer's comment on it. The reviewer may be wrong. Fix only "
                           "real mistakes and return the complete code.",
                "material": "DRAFT:\n{}\nREVIEW:\n{}".format(code[0], comment),
                **provider})["response"]
            fixed = code_blocks(revision)
            if faulty and status_of(check_code(task_input, revision)) == UNPROVEN:
                answer, replaced = revision, answer
            elif len(fixed) == 1 and fixed[0].strip():
                suggestion = revision
        return {"response": answer, "review": review, "verdict": verdict,
                "suggestion": suggestion, "replaced": replaced}


class ReadDocument(Workflow):
    """Reads one file, once a person has approved it, and answers a question about it.

    Code picks the parts of a long file that suit the question. What the file says
    can't start a step, choose a file or change the request. It always uses the
    default model, so a file is never sent to a provider named in the task.
    """

    NAME = "read-document"
    AGENTS = ("tool:read_file", "reader")
    # Leaves the model time to answer: it reads slowly without a graphics card.
    MAX_BYTES = 3000
    MAX_REQUEST_BYTES = 1000

    def budget(self, request):
        """How many bytes of the text the model can take along with the request."""
        size = len(request.encode("utf-8"))
        if not request.strip() or size > self.MAX_REQUEST_BYTES:
            raise ValueError("the request is empty or too long")
        return self.MAX_BYTES - size

    def steps(self, task_input):
        if set(task_input) != {"request", "path"}:
            raise ValueError("needs exactly a request and a path")
        request = task_input["request"]
        budget = self.budget(request)
        text = (yield "tool:read_file", {"path": task_input["path"]})["text"]
        material, complete = select(text, request, budget)
        answer = (yield "reader", {"request": request, "material": material})["response"]
        return {"response": answer, "material": material, "complete": complete}


class OpenFile(Workflow):
    """Reads one file, once a person has approved it, for a later step of a job."""

    NAME = "open-file"
    AGENTS = ("tool:read_file",)

    def steps(self, task_input):
        if set(task_input) != {"path"}:
            raise ValueError("needs exactly a path")
        return {"text": (yield "tool:read_file", {"path": task_input["path"]})["text"]}


class OpenPage(Workflow):
    """The same for one web page. If it has moved to another site, there is no text."""

    NAME = "open-page"
    AGENTS = ("tool:fetch_page",)

    def steps(self, task_input):
        if set(task_input) != {"address"}:
            raise ValueError("needs exactly an address")
        return dict((yield "tool:fetch_page", {"address": task_input["address"]}))


def in_style_of(old, new):
    """Give new the line endings of old, and its empty lines at the start and end."""
    new = new.replace("\r\n", "\n").strip("\n")
    plain = old.replace("\r\n", "\n")
    start = plain[:len(plain) - len(plain.lstrip("\n"))]
    end = plain[len(plain.rstrip("\n")):]
    new = start + new + end
    return new.replace("\n", "\r\n") if old.count("\r\n") * 2 > old.count("\n") else new


class EditDocument(Workflow):
    """Reads one small file, has the model rewrite it with a change, and saves it.

    A person approves the reading, then the exact difference. The file is replaced
    only if it is still the version that was read.
    """

    NAME = "edit-document"
    AGENTS = ("tool:read_file", "editor", "tool:change_file")

    def steps(self, task_input):
        if set(task_input) != {"request", "path"}:
            raise ValueError("needs exactly a request and a path")
        request, path = task_input["request"], task_input["path"]
        if not request.strip():
            raise ValueError("the request is empty")
        found = yield "tool:read_file", {"path": path}
        old = found["text"]
        edited = yield "editor", {"request": request, "material": old.replace("\r\n", "\n")}
        done = yield "tool:change_file", {"path": path, "sha256": found["sha256"],
                                          "text": in_style_of(old, edited["text"])}
        return dict(done)


class UndoEdit(Workflow):
    """Puts a file back as it was before one change, once a person has approved it."""

    NAME = "undo-edit"
    AGENTS = ("tool:undo_change",)

    def steps(self, task_input):
        if set(task_input) != {"change"}:
            raise ValueError("needs exactly the id of a change")
        return dict((yield "tool:undo_change", {"change": task_input["change"]}))


class FindWeaknesses(Workflow):
    """Checks the chosen project for weaknesses, once a person has approved it."""

    NAME = "find-weaknesses"
    AGENTS = ("tool:check_project",)

    def steps(self, task_input):
        if task_input:
            raise ValueError("takes no input")
        return dict((yield "tool:check_project", {}))


class FixOneWeakness(Workflow):
    """Fixes one kind of weakness in one file, once a person has approved the exact change."""

    NAME = "fix-weakness"
    AGENTS = ("tool:fix_weakness",)

    def steps(self, task_input):
        if set(task_input) != {"path", "rule", "sha256"}:
            raise ValueError("needs exactly a path, a rule and a fingerprint")
        return dict((yield "tool:fix_weakness", dict(task_input)))


class TestCode(Workflow):
    """Reads one Python file, has the model write tests for it, and runs them in the sandbox.

    A person approves the reading, then the exact code and tests. The file itself is
    never changed.
    """

    NAME = "test-code"
    AGENTS = ("tool:read_file", "tester", "tool:run_tests")
    __test__ = False  # not a test itself

    def steps(self, task_input):
        if set(task_input) != {"request", "path"}:
            raise ValueError("needs exactly a request and a path")
        request, path = task_input["request"], task_input["path"]
        if not request.strip() or not path.lower().endswith(".py"):
            raise ValueError("needs a request and a Python file")
        code = (yield "tool:read_file", {"path": path})["text"].replace("\r\n", "\n")
        tests = (yield "tester", {"request": request, "material": code})["tests"]
        result = yield "tool:run_tests", {"code": code, "tests": tests}
        return {**result, "tests": tests}


class Operate(Workflow):
    """Has the model pick one command from a fixed list and runs it, once a person has
    approved it.

    The model never sees the result, so text in a project can't steer it. It always uses
    the default model, like the other workflows that use a tool.
    """

    NAME = "operate"
    AGENTS = ("operator", "tool:run_command")

    def steps(self, task_input):
        if set(task_input) != {"request"}:
            raise ValueError("needs exactly a request")
        chosen = yield "operator", {"request": task_input["request"]}
        command = {"command": chosen["command"], "value": chosen["value"]}
        return {**(yield "tool:run_command", dict(command)), **command}


class ReadPage(ReadDocument):
    """Fetches one web page, once a person has approved its address, and answers from it.

    If the page has moved to another site, it ends there and gives the new address. Only
    a new task, with an approval of its own, can open that. The default model is used, so
    the question isn't sent to a provider named in the task, and never to the site.
    """

    NAME = "read-page"
    AGENTS = ("tool:fetch_page", "researcher")

    def steps(self, task_input):
        if set(task_input) != {"request", "address"}:
            raise ValueError("needs exactly a request and an address")
        request = task_input["request"]
        budget = self.budget(request)
        page = yield "tool:fetch_page", {"address": task_input["address"]}
        found = {"address": page["address"], "moved": page["moved"]}
        if page["moved"]:
            return found
        material, complete = select(page["text"], request, budget)
        answer = (yield "researcher", {"request": request, "material": material})["response"]
        return {"response": answer, "material": material, "complete": complete, **found}


class Remember(Workflow):
    """Saves one note in the requester's own words, once a person has approved it. No
    model takes part."""

    NAME = "remember"
    AGENTS = ("tool:save_memory",)

    def steps(self, task_input):
        if set(task_input) != {"text"}:
            raise ValueError("needs exactly a text")
        return dict((yield "tool:save_memory", {"text": task_input["text"]}))


class ListMemories(Workflow):
    NAME = "list-memories"
    AGENTS = ("tool:read_memories",)

    def steps(self, task_input):
        if task_input:
            raise ValueError("takes no input")
        return dict((yield "tool:read_memories", {}))


class Forget(Workflow):
    """Deletes one note, once a person has approved it."""

    NAME = "forget"
    AGENTS = ("tool:forget_memory",)

    def steps(self, task_input):
        if set(task_input) != {"id"}:
            raise ValueError("needs exactly the number of a memory")
        return dict((yield "tool:forget_memory", {"id": task_input["id"]}))


class Recall(ReadDocument):
    """Answers a question from the saved notes. The response is None if there are none.

    A note can't start a step or save another note, whatever it says.
    """

    NAME = "recall"
    AGENTS = ("tool:read_memories", "memory-keeper")
    # About 20 notes. Given 3,000 bytes, the model said the right one was missing.
    MAX_NOTES_BYTES = 1000

    def steps(self, task_input):
        if set(task_input) != {"request"}:
            raise ValueError("needs exactly a request")
        request = task_input["request"]
        self.budget(request)  # refuses a request that is empty or too long
        notes = (yield "tool:read_memories", {})["memories"]
        if not notes:
            return {"response": None, "material": "", "complete": True}
        material, complete = select_notes(["{saved}: {text}".format(**n) for n in notes],
                                          request, self.MAX_NOTES_BYTES)
        answer = (yield "memory-keeper", {"request": request, "material": material})["response"]
        return {"response": answer, "material": material, "complete": complete}


class ConnectProgram(Workflow):
    """Starts a listed program, shows all its tools and remembers them, asking each time."""

    NAME = "connect-program"
    AGENTS = ("tool:inspect_program", "tool:accept_program")

    def steps(self, task_input):
        if set(task_input) != {"program"}:
            raise ValueError("needs exactly a program")
        program = task_input["program"]
        found = yield "tool:inspect_program", {"program": program}
        if found["same"]:
            return {"tools": None}  # nothing new to look at
        return dict((yield "tool:accept_program", {"program": program, "tools": found["tools"]}))


class UseProgram(ReadDocument):
    """Has the model pick one accepted tool of a program and uses it once, if a person
    approves the exact input.

    The model never sees the result, so a program can't steer it with one. A tool's
    description can still mislead the model, which is why a person reviews those first.
    """

    NAME = "use-program"
    AGENTS = ("tool:reviewed_tools", "connector", "tool:call_program")

    def steps(self, task_input):
        if set(task_input) != {"request", "program"}:
            raise ValueError("needs exactly a request and a program")
        request, program = task_input["request"], task_input["program"]
        budget = self.budget(request)
        tools = (yield "tool:reviewed_tools", {"program": program})["tools"]
        material, complete = select_notes(tools, request, budget)
        chosen = yield "connector", {"request": request, "material": material}
        result = yield "tool:call_program", {"program": program, "tool": chosen["tool"],
                                             "input": chosen["input"], "request": request}
        return {**result, "tool": chosen["tool"], "complete": complete}


WORKFLOWS = (ReviewedCode, ReadDocument, EditDocument, UndoEdit, TestCode, Operate, ReadPage,
             Remember, ListMemories, Forget, Recall, ConnectProgram, UseProgram,
             OpenFile, OpenPage, FindWeaknesses, FixOneWeakness)
