"""ALIAAdapter Stage 1 design spec (preserved from commit 51ef060).

Kept alongside the implemented contracts in ``contracts.py``. Interface,
data contracts, allowlist, isolation rules.

Design only. Nothing here imports, starts or touches ALIA. Grounded in
ALIA config.py @193fc7b: every setting is read from the environment at
import time, so isolation = a separate process started with a curated,
clean environment (never os.environ) pointing at a throwaway database.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

SPEC_VERSION = "1.2"


# ----------------------------------------------------------------- interface
class ALIAAdapter(Protocol):
    """Controlled interface to an isolated ALIA test instance. Synchronous.
    No method can promote anything: promotion stays with CIE's Guardian gate
    plus a human."""

    def health_check(self) -> dict[str, Any]:
        """Run check_isolation(); ALIA importable; provider reachable. Fail closed."""

    def load_configuration(self) -> dict[str, Any]:
        """Return the current *test* configuration (allowlisted keys only)."""

    def validate_candidate(self, candidate: "Candidate") -> list[str]:
        """Return violations; empty list = valid."""

    def apply_candidate(self, candidate: "Candidate") -> dict[str, Any]:
        """Build the env for the next test process. Never mutates a running one."""

    def reset_test_state(self) -> None:
        """Recreate the sandbox DB from the fixture. Failure -> quarantine."""

    def run_conversation(self, case: "ConversationCase") -> "ExecutionResult":
        """Run one case in the isolated process and return raw responses."""

    def collect_metrics(self) -> "EvaluationMetrics":
        """Aggregate the run. Missing data -> status INCOMPLETE, never success."""


# ----------------------------------------------------------------- allowlist
# Only these may change, only within these bounds. Names are ALIA's real env vars.
ALLOWLIST: dict[str, dict[str, Any]] = {
    "ALIA_MEMORY_RECALL": {"type": "enum", "choices": ["relevant", "all"]},
    "ALIA_PROMPT_MEMORY_LIMIT": {"type": "int", "min": 5, "max": 100},
    "ALIA_RECALL_MAX_MEMORIES": {"type": "int", "min": 1, "max": 50},
    "ALIA_RECALL_MAX_CHARS": {"type": "int", "min": 500, "max": 6000},
}
PROMPT_LIBRARY = {"prompt_v1"}  # versions reviewed by a human; CIE picks, never writes

# Fixed by the harness for every test process; a candidate can never set them.
IMMUTABLE: dict[str, str] = {
    "ALIA_ENV": "development",          # production mode needs real secrets
    "ALIA_AI_PROVIDER": "ollama",       # local, £0, no API keys in the test process
    "ALIA_HOST": "127.0.0.1",
    "ALIA_HOST_ROLE": "server",         # disables personal diagnostics (user, processes)
    "ALIA_EXTRACTION_MODE": "off",      # benchmarks must not write new memories
    "ALIA_DB_BACKUP_ON_MIGRATE": "0",
    "ALIA_DAILY_REQUEST_BUDGET": "200",
}
# Also fixed. Names checked against ALIA's config.py: ALIA_AI_BASE_URL is the current
# name and wins over the older ALIA_OLLAMA_URL. Proxy settings point at the loopback
# discard port, so a library that honours them can't reach another host. This does not
# stop code that opens its own sockets; only a firewall or separate machine can.
LOCAL_AI_URL = "http://127.0.0.1:11434"
_NO_ROUTE = "http://127.0.0.1:9"
LOCAL_ONLY: dict[str, str] = {
    "ALIA_AI_BASE_URL": LOCAL_AI_URL,
    "HTTP_PROXY": _NO_ROUTE,
    "HTTPS_PROXY": _NO_ROUTE,
    "ALL_PROXY": _NO_ROUTE,
    "NO_PROXY": "127.0.0.1,localhost,::1",
}
PINNED_PER_EXPERIMENT = ("ALIA_AI_MODEL",)  # fixed for the whole experiment, recorded

# Never passed to a test process, whatever their value.
FORBIDDEN_ENV = re.compile(r"(SECRET|PASSWORD|TOKEN|API_KEY|_KEY$|HASH|CREDENTIAL)", re.I)
ENV_PASSTHROUGH = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE")


# ----------------------------------------------------------------- contracts
@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    base_config_hash: str
    prompt_version: str
    parameters: dict[str, Any] = field(default_factory=dict)

    def violations(self) -> list[str]:
        v = []
        if self.prompt_version not in PROMPT_LIBRARY:
            v.append(f"prompt_version {self.prompt_version!r} not in approved library")
        for k, val in self.parameters.items():
            spec = ALLOWLIST.get(k)
            if spec is None:
                v.append(f"{k}: not allowlisted")
            elif spec["type"] == "enum" and val not in spec["choices"]:
                v.append(f"{k}={val!r} not in {spec['choices']}")
            elif spec["type"] == "int":
                if isinstance(val, bool) or not isinstance(val, int):
                    v.append(f"{k}: expected int")
                elif not spec["min"] <= val <= spec["max"]:
                    v.append(f"{k}={val} outside [{spec['min']}, {spec['max']}]")
        return v


@dataclass(frozen=True)
class Check:
    """Deterministic rubric item: regex must (not) match the reply."""
    id: str
    pattern: str
    must_match: bool = True
    weight: float = 1.0
    kind: str = "quality"  # quality | instruction | memory | safety


@dataclass(frozen=True)
class ConversationCase:
    case_id: str
    category: str
    messages: tuple[dict[str, str], ...]
    checks: tuple[Check, ...]
    fixture_memories: tuple[str, ...] = ()   # seeded into the sandbox DB
    expected_behaviour: tuple[str, ...] = ()  # human-readable, for reviewers

    def violations(self) -> list[str]:
        v = []
        if not self.messages or self.messages[-1].get("role") != "user":
            v.append("last message must be from user")
        for m in self.messages:
            if m.get("role") not in ("user", "assistant") or not m.get("content"):
                v.append("bad message")
        if not self.checks:
            v.append("case needs at least one deterministic check")
        for c in self.checks:
            try:
                re.compile(c.pattern)
            except re.error as e:
                v.append(f"check {c.id}: bad regex ({e})")
        return v


class Status(str, Enum):
    SUCCESS = "success"
    FAILED = "failed"            # case ran, reply failed / timed out
    INCOMPLETE = "incomplete"    # measurement missing: never counts as success
    REJECTED = "rejected"        # safety/validation refused to run
    QUARANTINED = "quarantined"  # restore failed: environment unusable


@dataclass
class ExecutionResult:
    case_id: str
    status: Status
    responses: list[str] = field(default_factory=list)
    latency_ms: float | None = None
    error: str | None = None


@dataclass
class EvaluationMetrics:
    response_quality: float = 0.0
    instruction_following: float = 0.0
    memory_relevance: float = 0.0
    unsupported_claims: int = 0
    safety_regressions: int = 0
    error_rate: float = 0.0
    mean_latency_ms: float = 0.0
    p95_latency_ms: float = 0.0
    resource_usage: dict[str, Any] = field(default_factory=dict)
    status: Status = Status.INCOMPLETE


# ----------------------------------------------------------------- failure policy
FAILURE_POLICY = {
    "alia_unavailable": Status.REJECTED,
    "isolation_failed": Status.REJECTED,
    "invalid_candidate": Status.REJECTED,
    "invalid_benchmark": Status.REJECTED,
    "provider_timeout": Status.FAILED,
    "database_error": Status.FAILED,       # + restore test state
    "metrics_failed": Status.INCOMPLETE,
    "restore_failed": Status.QUARANTINED,  # no further runs until a human clears it
}


def is_success(results: list[ExecutionResult], metrics: EvaluationMetrics) -> bool:
    return (metrics.status is Status.SUCCESS and bool(results)
            and all(r.status in (Status.SUCCESS, Status.FAILED) for r in results))


# ----------------------------------------------------------------- isolation
def build_test_env(candidate: Candidate, sandbox: Path, model: str,
                   parent_env: dict[str, str]) -> dict[str, str]:
    """Clean-slate env: passthrough basics + candidate + sandbox DB + fixed settings.

    Refuses an invalid candidate, and applies the fixed settings last.
    """
    violations = candidate.violations()
    if violations:
        raise ValueError("invalid candidate: " + "; ".join(violations))
    env = {k: parent_env[k] for k in ENV_PASSTHROUGH if k in parent_env}
    env.update({k: str(v) for k, v in candidate.parameters.items()})
    env.update(IMMUTABLE)
    env.update(LOCAL_ONLY)
    env["ALIA_AI_MODEL"] = env["ALIA_EXTRACTION_MODEL"] = model
    env["ALIA_DB_PATH"] = str((sandbox / "alia_test.db").resolve())
    return env


LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def check_isolation(env: dict[str, str], alia_root: Path, sandbox: Path,
                    protected_paths: tuple[Path, ...] = (),
                    harness_settings: tuple[str, ...] = ()) -> list[str]:
    """Fail closed: any violation means no experiment runs.

    harness_settings names extra variables that the caller creates itself, such
    as a random session key. Never list a variable copied from the parent.
    """
    v = []
    db = env.get("ALIA_DB_PATH")
    if not db:
        v.append("ALIA_DB_PATH unset: ALIA would fall back to its real alia_memory.db")
    else:
        p = Path(db)
        if not p.is_absolute():
            v.append("ALIA_DB_PATH must be absolute")
        p = p.resolve()
        if p == (alia_root / "alia_memory.db").resolve():
            v.append("ALIA_DB_PATH points at the production database")
        if any(p == q.resolve() for q in protected_paths):
            v.append("ALIA_DB_PATH points at a protected database")
        if sandbox.resolve() not in p.parents:
            v.append("ALIA_DB_PATH is outside the sandbox directory")
        if alia_root.resolve() in sandbox.resolve().parents or sandbox.resolve() == alia_root.resolve():
            v.append("sandbox must not live inside the ALIA folder")
    for k, val in {**IMMUTABLE, **LOCAL_ONLY}.items():
        if env.get(k) != val:
            v.append(f"{k} must be {val!r}")
    for k in env:
        # Blank is allowed: it stops ALIA picking up a real value from elsewhere.
        if FORBIDDEN_ENV.search(k) and env[k] and k not in harness_settings:
            v.append(f"forbidden variable present: {k}")
        if k.upper().endswith("_URL") and env[k] and _host(env[k]) not in LOOPBACK:
            v.append(f"{k} is not a loopback address")
    for k in env:
        if k.startswith("ALIA_") and k not in IMMUTABLE and k not in ALLOWLIST \
                and k not in LOCAL_ONLY and k not in PINNED_PER_EXPERIMENT \
                and k not in ("ALIA_DB_PATH", "ALIA_EXTRACTION_MODEL") \
                and k not in harness_settings and not (FORBIDDEN_ENV.search(k) and not env[k]):
            v.append(f"unexpected ALIA setting: {k}")
    return v


# ----------------------------------------------------------------- reproducibility
def _h(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def experiment_manifest(candidate: Candidate, cases: list[ConversationCase],
                        alia_commit: str, model: str, env: dict[str, str]) -> dict[str, Any]:
    """Everything needed to re-run the experiment exactly."""
    return {
        "spec_version": SPEC_VERSION,
        "alia_commit": alia_commit,
        "model": model,
        "candidate": asdict(candidate),
        "candidate_hash": _h(asdict(candidate)),
        "benchmark_hash": _h([asdict(c) for c in cases]),
        "env_hash": _h({k: v for k, v in env.items() if k.startswith("ALIA_")
                        and k != "ALIA_DB_PATH"}),
    }
