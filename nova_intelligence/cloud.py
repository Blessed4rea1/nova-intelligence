"""Azure as an optional, paid model provider: its settings, your sign-in and what may be sent there.

NOVA uses the local model unless a command says --mode azure or --mode hybrid. Nothing here runs
without that, and a mode lasts for one command.

cloud.json, beside spaces.json, holds what you choose: the resource, the model, its prices and
the limits. cloud-key.json holds your sign-in token, which ends by itself after an hour or so,
encrypted for your Windows account, together with the name of the only resource it may be sent to. nova_usage.db there counts what was spent.

What may be sent depends on the copy of NOVA (see PLACES) and on where the text came from. That
is decided by plain code. You then approve the exact text and its highest cost, each time.
"""
import base64
import binascii
import contextlib
import glob
import json
import os
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from . import crypt, spaces
from .cie import durable
from .orchestration.contracts import ExecutionResult, Task
from .orchestration.programs import _load
from .orchestration.task_guardian import SECRETS, TYPED_AGENTS
from .orchestration.tools import APPROVAL_SECONDS, ApprovalRequest, ToolRefused
from .providers import AzureProvider, ProviderConfigurationError, SpendLimit
from .providers.azure import DEPLOYMENT, RESOURCE, Approvals, check_token
from .providers.usage import DOLLAR, dollars

NAME = "azure"
LOCAL, AZURE, HYBRID = MODES = ("local", "azure", "hybrid")
# "fixed": one of the made-up questions in quality.py. "typed": what you wrote in the command.
# A copy that is not here can't use Azure at all.
PLACES = {spaces.DEVELOPMENT: ("fixed",)}
MOST_A_MONTH = Decimal("2.50")  # dollars. cloud.json can't allow more
WARN_DAYS = 90
GET_TOKEN = ("az account get-access-token --resource https://ai.azure.com "
             "--query accessToken --output tsv")
SHAPE = {
    "resource": str, "deployment": str, "model": str, "retires": str, "prices_checked": str,
    "usd_per_million_tokens": {"input": str, "output": str},
    "most": {"input_bytes": int, "output_tokens": int, "usd_a_month": str, "usd_a_day": str,
             "requests_a_day": int, "tokens_a_session": int},
    "options": dict, "hybrid": list,
}
NEW = {
    "deployment": "nova-chat", "model": "gpt-oss-120b", "retires": "2027-09-15",
    "prices_checked": "2027-01-01",
    "usd_per_million_tokens": {"input": "0.15", "output": "0.60"},
    "most": {"input_bytes": 8000, "output_tokens": 4096, "usd_a_month": "1.00",
             "usd_a_day": "0.30", "requests_a_day": 120, "tokens_a_session": 50_000},
    "options": {}, "hybrid": [],
}


class CloudProblem(RuntimeError):
    """Azure can't be used. Nothing was sent."""


def _path(name):
    return os.path.join(spaces.home(), name)


def settings_path():
    return _path("cloud.json")


def key_path():
    return _path("cloud-key.json")


def today():
    return datetime.now(timezone.utc).date()


# ---- settings
def _fits(found, shape):
    if isinstance(shape, dict):
        return isinstance(found, dict) and set(found) == set(shape) and all(
            _fits(found[name], kind) for name, kind in shape.items())
    return type(found) is shape


def _money(text, what, unit):
    """Dollars written as text, in whole units. A price is rounded up and a limit down."""
    with contextlib.suppress(InvalidOperation, ValueError, OverflowError):
        value = Decimal(text)
        if value.is_finite() and 0 < value <= 1000:
            return value, int((value * unit).to_integral_value(
                "ROUND_CEILING" if what == "price" else "ROUND_FLOOR"))
    raise CloudProblem("{}: {!r} is not a {} in dollars".format(settings_path(), text, what))


def _day(text):
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise CloudProblem("{}: {!r} is not a date such as 2027-09-15".format(
            settings_path(), text)) from exc


def load():
    """Your settings, all of them checked. A missing one is an error, never "no limit"."""
    found, listed = _load(settings_path()), settings_path()
    if not found:
        raise CloudProblem("Azure is not set up. Use --cloud setup")
    if not _fits(found, SHAPE):
        raise CloudProblem("{} must hold exactly the settings that --cloud setup writes, each "
                           "of the same kind".format(listed))
    if not RESOURCE.fullmatch(found["resource"]) or not DEPLOYMENT.fullmatch(found["deployment"]):
        raise CloudProblem("{}: the resource or deployment has an invalid name".format(listed))
    if not all(type(name) is str and name in TYPED_AGENTS for name in found["hybrid"]):
        raise CloudProblem("{}: hybrid may list only {}".format(listed, ", ".join(
            sorted(TYPED_AGENTS))))
    most, prices = found["most"], found["usd_per_million_tokens"]
    if min(v for v in most.values() if type(v) is int) < 1:
        raise CloudProblem("{}: every limit must be at least 1".format(listed))
    month, month_cost = _money(most["usd_a_month"], "limit", DOLLAR)
    _, day_cost = _money(most["usd_a_day"], "limit", DOLLAR)
    if month > MOST_A_MONTH:
        raise CloudProblem("{}: NOVA allows at most ${} a month".format(listed, MOST_A_MONTH))
    return SimpleNamespace(
        **{k: found[k] for k in ("resource", "deployment", "model", "options", "hybrid")},
        retires=_day(found["retires"]), prices_checked=_day(found["prices_checked"]),
        price_in=_money(prices["input"], "price", DOLLAR // 10 ** 6)[1],
        price_out=_money(prices["output"], "price", DOLLAR // 10 ** 6)[1],
        month=month_cost, day=day_cost, requests=most["requests_a_day"],
        session=most["tokens_a_session"], input_bytes=most["input_bytes"],
        output_tokens=most["output_tokens"])


def dates(settings):
    """Warnings about old settings. Raises CloudProblem once the model has retired."""
    now, found = today(), []
    if now >= settings.retires:
        raise CloudProblem("{} was retired on {}. Choose another model in {}".format(
            settings.model, settings.retires, settings_path()))
    if settings.retires - now <= timedelta(days=WARN_DAYS):
        found.append("Warning: {} retires on {}.".format(settings.model, settings.retires))
    # A day ahead can be right where you are. Later than that would hide an old price.
    if not timedelta(days=-1) <= now - settings.prices_checked <= timedelta(days=WARN_DAYS):
        found.append("Warning: the prices are marked as checked on {}. Limits are only as right as "
                     "the prices.".format(settings.prices_checked))
    return found


# ---- the sign-in token, called a key where it is used as one
def has_key():
    return os.path.lexists(key_path())


def key(resource):
    """The token, if it was saved for this resource and hasn't ended."""
    found = None
    try:
        saved = json.loads(crypt.unprotect(base64.b64decode(
            _load(key_path())["key"], validate=True)).decode("ascii"))
        if set(saved) == {"resource", "key"} and saved["resource"] == resource:
            found = saved["key"]
    except (KeyError, TypeError, ValueError, binascii.Error, crypt.CryptProblem,
            ToolRefused):
        pass
    if not isinstance(found, str):
        raise ProviderConfigurationError("There is no usable Azure sign-in for this resource")
    check_token(found)
    return found


def _save(path, found):
    """Put a file in place whole, or leave the old one."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    staged = "{}.{}.new".format(path, secrets.token_hex(4))
    try:
        durable.write_new(staged, json.dumps(found, indent=1).encode("ascii"))
        durable.replace(staged, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.remove(staged)


def _here():
    if spaces.copy() not in PLACES:
        raise CloudProblem("the {} copy of NOVA can't use Azure".format(spaces.copy()))


def set_up(ask, secret):
    """Write cloud.json if there is none, and save the token. Return the settings."""
    _here()
    if not _load(settings_path()):
        resource = ask("The name of your Azure resource: ").strip().lower()
        if not RESOURCE.fullmatch(resource):
            raise CloudProblem("that can't be the name of a resource. Give only the name, "
                               "without https:// or .openai.azure.com")
        _save(settings_path(), {"resource": resource, **NEW})
    settings = load()
    given = secret("A sign-in token for {} (hidden): ".format(settings.resource)).strip()
    try:
        check_token(given)
    except ProviderConfigurationError as exc:
        raise CloudProblem("{}. It was not saved. Get one with: {}".format(
            str(exc).split(". ")[0], GET_TOKEN)) from None
    if not SECRETS.match(given) or not given.isascii() or any(c.isspace() for c in given):
        raise CloudProblem("that token is not in the shape NOVA knows, so its own searches for "
                           "leaked keys would miss it. It was not saved")
    _save(key_path(), {"key": base64.b64encode(crypt.protect(json.dumps(
        {"resource": settings.resource, "key": given}).encode("ascii"))).decode("ascii")})
    return settings


def turn_off():
    """Delete the token. Works in every copy and without the internet. False if there was none."""
    # If NOVA was ended while it saved one, that is there too, under a name of its own.
    found = glob.glob(glob.escape(key_path()) + ".*.new") + [key_path()] * has_key()
    for path in found:
        os.remove(path)
    return bool(found)


# ---- use
def spending(settings, session=None):
    """The limit, kept beside the settings so that no other --data folder starts a new count."""
    return SpendLimit(_path("nova_usage.db"), NAME, settings.price_in, settings.price_out,
                      settings.month, settings.day, settings.requests,
                      settings.session if session is None else session)


def provider(settings, limit=None, kind=AzureProvider):
    """Azure, ready to send what ``approve`` allows and nothing else."""
    _here()
    dates(settings)
    if not has_key():
        raise CloudProblem("Azure is off: you are not signed in. Use --cloud setup")
    key(settings.resource)  # so you aren't asked about something that can't be sent
    os.makedirs(spaces.home(), mode=0o700, exist_ok=True)
    return kind(
        settings.resource, settings.deployment, limit or spending(settings), Approvals(),
        lambda: key(settings.resource), settings.input_bytes, settings.output_tokens,
        settings.options)


def source(text, fixed):
    """Where a request typed into a command counts as coming from, or CloudProblem."""
    _here()
    allowed = PLACES[spaces.copy()]
    found = "fixed" if text in fixed else "typed"
    if found not in allowed:
        raise CloudProblem("for now only NOVA's own made-up test questions may go to Azure, and "
                           "this is not one of them. Nothing was sent")
    return found


def where(azure, settings):
    return ("The text goes to your Azure resource {!r}, model {}. Microsoft may process it in "
            "any country where it runs this model.".format(azure.resource, settings.model))


def record(log, context, task_id, allowed):
    """Keep in the task log that a person was asked, and what they said. Raises
    TaskLogUnavailable, and then nothing may be sent."""
    task = Task(task_id, "cloud:" + NAME, {}, {})
    if not allowed:
        return log.refused(task, context, True, "APPROVAL_DENIED")
    log.finished(log.started(task, context, True, None, {"approval": "given"}),
                 ExecutionResult(task_id, task.agent, True))


def approve(azure, settings, messages, user, principal, task_id):
    """Show a person exactly what would be sent and what it can cost. True if they allow it.
    Raises ProviderLimitReached, before asking, if a limit doesn't. An approval lasts
    APPROVAL_SECONDS from when they were asked."""
    body = azure.body(messages)
    most = azure.most(body)
    azure.limit.check(*most)
    cost, used = azure.limit.cost(*most), azure.limit.used()
    lines = ["Cost: at most {}. Used today {} of {}, this month {} of {}.".format(*map(dollars, (
        cost, used.cost, azure.limit.day, used.month, azure.limit.month)))]
    lines += azure.limit.warnings(cost) + dates(settings) + ["", "Everything that is sent:"]
    for message in body["messages"]:
        lines += ["", "[{}]".format(message["role"])] + message["content"].split("\n")
    options = {k: v for k, v in body.items() if k != "messages"}
    lines += ["", "[settings] " + json.dumps(options, sort_keys=True)]
    asked = time.monotonic()
    if user.approve(ApprovalRequest("cloud:" + NAME, where(azure, settings), {}, principal,
                                    task_id, tuple(lines))) is not True:
        return False
    azure.approvals.give(azure.url, body, APPROVAL_SECONDS - (time.monotonic() - asked))
    return True


def signed_in(resource):
    if not has_key():
        return "off, because you are not signed in"
    try:
        key(resource)
    except ProviderConfigurationError:
        return "off, because the sign-in has ended or can't be used"
    return "signed in"


def status():
    """What --cloud status shows, without the token."""
    lines = []
    try:
        settings = load()
    except CloudProblem as exc:
        return ["Azure: {}.".format(exc)]
    lines.append("Azure: {}, model {}, {}.".format(
        settings.resource, settings.model,
        signed_in(settings.resource)))
    limit = spending(settings)
    used = limit.used()
    lines.append("Today: {} of {} requests, {} of {}.".format(
        used.requests, limit.requests, dollars(used.cost), dollars(limit.day)))
    lines.append("This month: {} of {}.".format(dollars(used.month), dollars(limit.month)))
    lines.append("These are NOVA's own counts. Azure's cost page has the last word.")
    lines.append("Hybrid mode offers Azure to: {}.".format(", ".join(settings.hybrid) or "nobody"))
    try:
        return lines + limit.warnings() + dates(settings)
    except CloudProblem as exc:
        return lines + ["Azure can't be used: {}.".format(exc)]
