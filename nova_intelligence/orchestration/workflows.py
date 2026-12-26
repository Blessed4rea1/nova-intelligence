"""Fixed workflows: tasks that take several agents, one after another.

A workflow is a plain generator. It yields ``(agent, input)`` and is sent that
step's output, so it never holds an agent, a context or the orchestrator. The
orchestrator runs each step as an ordinary task with the requester's own context,
and accepts only the agents listed in ``AGENTS``, in that order. A workflow may
end early. If a step fails, the orchestrator ends the workflow.
"""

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


WORKFLOWS = (ReviewedCode,)
