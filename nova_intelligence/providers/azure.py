"""Chat provider for one model deployment in the user's own Azure account.

It costs money and sends text to Microsoft, so three things can't be left out: a limit on what
it may spend, the approval of a person for each exact request, and a sign-in token. It sends
nothing without all three. It takes no API key, because one works until somebody renews it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
import time
from collections import namedtuple
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Optional

from .contracts import (
    ChatProvider,
    ProviderAnswerCutOff,
    ProviderAuthenticationError,
    ProviderBudgetReached,
    ProviderConfigurationError,
    ProviderConnectionError,
    ProviderContentRefused,
    ProviderLimitReached,
    ProviderNotApproved,
    ProviderRateLimitError,
    completion_text,
    validate_messages,
)
from .transport import MAX_TIMEOUT_SECONDS, post_json
from .usage import SpendLimit

AZURE_PERMISSION = "llm:azure"  # besides llm:cloud, so neither alone opens Azure
# What the model's own format may add, to all and to each message. A token is at least a byte.
OVERHEAD_TOKENS, MESSAGE_TOKENS = 256, 16
RESOURCE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}[a-z0-9]")
DEPLOYMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
APPROVED_SECONDS = 300.0
LARGEST_COUNT = 10_000_000  # a larger number of tokens is no count
OPTIONS = {"temperature": lambda v: type(v) in (int, float) and 0 <= v <= 2,
           "reasoning_effort": lambda v: v in ("low", "medium", "high")}

# What a token may be for. Azure's own command gives one that manages the whole account unless
# it is told otherwise, and that one must never go to a model.
AUDIENCES = ("https://ai.azure.com", "https://cognitiveservices.azure.com")

Tokens = namedtuple("Tokens", "input output reasoning")


def check_token(token: str) -> None:
    """Refuse what must not be sent. Azure checks the signature, and this doesn't."""
    try:
        _head, body, _signature = token.split(".")
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        audience, ends = claims["aud"], claims["exp"]
    except (ValueError, LookupError, TypeError, RecursionError):
        raise ProviderConfigurationError(
            "Azure needs a sign-in token here, not an API key") from None
    if not isinstance(audience, str) or audience.rstrip("/") not in AUDIENCES:
        raise ProviderConfigurationError("This sign-in token is not for Azure's AI services")
    if type(ends) is not int or ends <= time.time():
        raise ProviderConfigurationError("The Azure sign-in has ended. Use --cloud setup")


class Approvals:
    """What a person has just approved: each exact request, once, for a short time."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock, self._lock = clock, threading.Lock()
        self._given = {}  # fingerprint -> (until, more tries)

    @staticmethod
    def fingerprint(url: str, body: Mapping[str, Any]) -> str:
        return hashlib.sha256(json.dumps([url, body], ensure_ascii=False, allow_nan=False)
                              .encode("utf-8", "surrogatepass")).hexdigest()

    def give(self, url, body, seconds: float = APPROVED_SECONDS, tries: int = 1) -> None:
        """tries: more than one allows another, but only if Azure turned the last one away."""
        with self._lock:
            self._given[self.fingerprint(url, body)] = (self._clock() + seconds, tries - 1)

    def use(self, url, body) -> tuple:
        """Use up the approval, or raise ProviderNotApproved."""
        with self._lock:
            found = self._given.pop(self.fingerprint(url, body), None)
        if found is None or self._clock() > found[0]:
            raise ProviderNotApproved("This exact request has not just been approved")
        return found

    def turned_away(self, url, body, found) -> None:
        until, more = found
        if more:
            with self._lock:
                self._given[self.fingerprint(url, body)] = (until, more - 1)


class AzureProvider(ChatProvider):
    """One deployment, through Azure's Chat Completions.

    The address is made from the resource's name, so the token can't be sent anywhere else.
    """

    REQUIRED_PERMISSIONS = frozenset({"llm:cloud", AZURE_PERMISSION})

    def __init__(
        self,
        resource: str,
        deployment: str,
        limit: SpendLimit,
        approvals: Approvals,
        key: Callable[[], str],
        max_input_bytes: int = 8000,
        max_output_tokens: int = 4096,
        options: Optional[Mapping[str, Any]] = None,
        timeout: float = 120.0,
    ):
        if not isinstance(resource, str) or not RESOURCE.fullmatch(resource):
            raise ProviderConfigurationError("Invalid name of an Azure resource")
        if not isinstance(deployment, str) or not DEPLOYMENT.fullmatch(deployment):
            raise ProviderConfigurationError("Invalid name of an Azure deployment")
        if not isinstance(limit, SpendLimit):
            raise ProviderConfigurationError("Azure needs a SpendLimit")
        if not isinstance(approvals, Approvals):
            raise ProviderConfigurationError("Azure needs Approvals")
        if not callable(key):
            raise ProviderConfigurationError("Azure needs a way to read its sign-in token")
        for most in (max_input_bytes, max_output_tokens):
            if type(most) is not int or most < 1:
                raise ProviderConfigurationError("The most of a request must be a positive number")
        options = dict(options or {})
        if not all(name in OPTIONS and OPTIONS[name](value) for name, value in options.items()):
            raise ProviderConfigurationError("Invalid option for the Azure model")
        if type(timeout) not in (int, float) or not 0 < timeout <= MAX_TIMEOUT_SECONDS:
            raise ProviderConfigurationError(
                "Timeout must be positive, finite and at most 300 seconds")

        self.resource, self.deployment = resource, deployment
        self.base_url = "https://{}.openai.azure.com/openai/v1".format(resource)
        self.url = self.base_url + "/chat/completions"
        self.limit, self.approvals, self._key = limit, approvals, key
        self.max_input_bytes, self.max_output_tokens = max_input_bytes, max_output_tokens
        self._options, self.timeout = options, float(timeout)
        self.last = None  # the Tokens of the last answer, or None if Azure didn't say

    def body(self, messages: Sequence[Mapping[str, Any]]) -> dict:
        """Exactly what ``chat`` would send. Approve this."""
        return {"model": self.deployment, "messages": validate_messages(messages),
                "stream": False, "max_completion_tokens": self.max_output_tokens,
                **self._options}

    def most(self, body: Mapping[str, Any]) -> tuple:
        """The most tokens in and out that this could use. Raises ProviderLimitReached if the
        text is too long."""
        size = sum(len(m["content"].encode("utf-8", "surrogatepass")) for m in body["messages"])
        if size > self.max_input_bytes:
            raise ProviderLimitReached(
                "The text is {:,} bytes, over NOVA's limit of {:,} for one request to Azure, "
                "so nothing was sent".format(size, self.max_input_bytes))
        return (size + OVERHEAD_TOKENS + MESSAGE_TOKENS * len(body["messages"]),
                self.max_output_tokens)

    def _checked_key(self):
        key = self._key()
        # Python's own error for a header it can't send would hold the whole key.
        if not isinstance(key, str) or not re.fullmatch(r"[!-~]+", key):
            raise ProviderConfigurationError("There is no usable Azure sign-in. Use --cloud setup")
        check_token(key)
        return key

    def chat(self, messages: Sequence[Mapping[str, Any]]) -> str:
        self.last = None
        body = self.body(messages)
        most = self.most(body)
        key = self._checked_key()
        approval = self.approvals.use(self.url, body)
        held = self.limit.reserve(*most)
        try:
            result = post_json(self.url, body, {"Authorization": "Bearer " + key}, self.timeout)
        except ProviderConnectionError:  # it never fully got there
            self.limit.settle(held, 0, 0, sent=False)
            raise
        except (ProviderAuthenticationError, ProviderBudgetReached):  # turned away
            self.limit.settle(held, 0, 0)
            raise
        except ProviderRateLimitError:
            self.limit.settle(held, 0, 0)
            self.approvals.turned_away(self.url, body, approval)
            raise

        self.last = _tokens(result.get("usage"))
        if self.last is not None:
            self.limit.settle(held, self.last.input, self.last.output)

        choices = result.get("choices")
        first = choices[0] if isinstance(choices, list) and choices else None
        ended = first.get("finish_reason") if isinstance(first, dict) else None
        if ended == "length":  # with hidden reasoning there may be no text at all
            raise ProviderAnswerCutOff("Azure's answer was cut off at the token limit")
        if ended == "content_filter":
            raise ProviderContentRefused("Azure's filter stopped the answer")
        return completion_text(result, "Azure")


def _tokens(usage) -> Optional[Tokens]:
    def count(value):
        return type(value) is int and 0 <= value <= LARGEST_COUNT

    if not isinstance(usage, dict):
        return None
    sent, answered = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if not count(sent) or not count(answered) or not sent:
        return None
    details = usage.get("completion_tokens_details")
    # OpenAI's models put it in the details. gpt-oss-120b, seen on 2 January 2027, beside them.
    hidden = (details if isinstance(details, dict) else usage).get("reasoning_tokens")
    return Tokens(sent, answered, hidden if count(hidden) else None)
