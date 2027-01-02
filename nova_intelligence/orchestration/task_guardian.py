"""Checks every task, and every step of a workflow, before it runs.

The orchestrator already checks who is asking and what they may do. Guardian
checks what is about to be sent, and where. Its rules are plain code: no model
is asked, and no agent or workflow can change them.

This is not CIE's Guardian, which judges changes to an agent's configuration.
"""

import re
from collections.abc import Mapping

from nova_intelligence.providers.azure import AZURE_PERMISSION
from nova_intelligence.providers.contracts import ProviderConfigurationError
from nova_intelligence.providers.router import CLOUD_PERMISSION

from .llm_agent import LLMAgent

# Common shapes of real credentials. This catches accidents. It can't recognise
# every secret, so it is no reason to send private material to a cloud model.
SECRETS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:sk|rk|pk)[-_][A-Za-z0-9_-]{20,}"           # OpenAI, Anthropic, Stripe
    r"|\bnvapi-[A-Za-z0-9_-]{20,}|\bgsk_[A-Za-z0-9]{20,}"  # NVIDIA, Groq
    # Azure: the key in a connection string, and AI service keys, which hold this mark.
    # Its older keys are 32 plain hex digits, like any checksum, so they aren't recognised.
    r"|(?i:\b(?:Account|SharedAccess)Key)=[A-Za-z0-9+/]{40,}"
    r"|\b[A-Za-z0-9]{40,60}JQQJ9[A-Za-z0-9]{20,40}\b"
    r"|\bgh[a-z]_[A-Za-z0-9]{30,}|\bgithub_pat_\w{20,}"
    r"|\bAKIA[A-Z0-9]{16}\b|\bAIza[A-Za-z0-9_-]{30,}|\bxox[a-z]-[A-Za-z0-9-]{10,}"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\."   # signed web tokens
    # A name such as api_key given a quoted value, or a line of an .env file.
    r"|(?i:api_?key|password|passwd|secret|token)[\"']?\s*[:=]\s*[\"'][^\s\"']{8,}[\"']"
    r"|(?m:^[A-Z0-9_]*(?:KEY|PASSWORD|SECRET|TOKEN)=[^\s\"'(]{8,}\s*$)"
)

# The agents that may send Azure what you typed. The others work with files, pages, memories or
# this computer. NOVA's fixed test questions may use any agent that isn't LOCAL_ONLY.
TYPED_AGENTS = frozenset({"llm", "coder", "debugger", "reviewer", "writer", "analyst", "planner"})


def _texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, tuple):
        for item in value:
            yield from _texts(item)


class TaskGuardian:
    """Returns ``(error_code, error_message)`` to refuse a task, or None to allow it."""

    def check(self, agent, task, origin=None):
        """origin: for a workflow's step, the task the requester actually sent."""
        if not isinstance(agent, LLMAgent):
            return None
        provider = task.input.get("provider")

        # Holding llm:cloud is not enough: the requester must have chosen it here.
        if origin is not None and provider != origin.input.get("provider"):
            return ("GUARDIAN_PROVIDER_CHANGED",
                    "The step would use a provider the requester did not choose")

        try:
            needs = agent.router.required_permissions_for(provider)
        except (ProviderConfigurationError, TypeError):
            return None  # nothing can be sent, and the agent gives the exact error
        if CLOUD_PERMISSION in needs and agent.LOCAL_ONLY:
            return ("GUARDIAN_LOCAL_ONLY",
                    "NOVA's memories stay on this computer, so they were not sent to a "
                    "cloud provider")
        # NOVA's own code says where the text came from. Steps of a workflow never carry it.
        source = task.metadata.get("source")
        if AZURE_PERMISSION in needs and source != "fixed" and not (
                source == "typed" and agent.NAME in TYPED_AGENTS):
            return ("GUARDIAN_SOURCE_NOT_ALLOWED",
                    "This text may not go to Azure, so it was not sent")
        if CLOUD_PERMISSION in needs and any(map(SECRETS.search, _texts(task.input))):
            return ("GUARDIAN_SECRET_TO_CLOUD",
                    "The input seems to hold a password or key, so it was not sent to a "
                    "cloud provider")
        return None
