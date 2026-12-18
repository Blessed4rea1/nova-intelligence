# NOVA INTELLIGENCE — Continuous Intelligence Evolution (CIE)

A self-improvement loop for agents that only ever ships **verified** improvements.
Pure Python 3.10+ standard library, SQLite, runs on a laptop in ~2 s per 6 cycles. **£0.**

```
monitor ─► canary check ─► analyse ─► propose ─► Guardian ─► isolated experiment
   ▲                                                                  │
   └──── rollback ◄── canary ◄── promote ◄── deploy gate ◄── Critic ◄─┘
```

| Requirement | Where |
|---|---|
| Persistent telemetry | `telemetry.py` (every task: success, score, latency, error, config, env) |
| Versioned configs | `registry.py` (immutable, content-hashed `agent@vN`, lineage, status) |
| Weakness detection | `improve.find_weaknesses` (abstention, per-category recall, accuracy gap, errors, latency) |
| Improvement proposals | `improve.Proposer` (targeted + bounded local search, schema keys only) |
| Isolated experiments | `improve.ExperimentRunner` (deep-copied configs, `env=experiment`, no Registry handle) |
| Experiment tracking | `proposals` + `experiments` tables |
| Independent Critic | `improve.Critic` (own RNG, **fresh held-out data every review**, paired bootstrap CI, zero golden regressions, latency check) |
| Guardian security | `guardian.py` (schema allowlist, bounds, immutable `permissions`/`model`, forbidden keys, no escalation, hash-chained audit log, policy pin) |
| Deployment gates | `engine.DeploymentGate.deploy` (Guardian ∧ experiment ∧ Critic → single-use token) |
| Rollback | automatic canary rollback + `rollback` CLI |
| Baseline benchmark | `CIE.report()` on a fixed split never seen by Proposer, experiments or Critic |

## Safety guarantees (enforced and tested)
- `Registry.promote` raises unless it gets a Guardian token for that exact config. Tokens work once, so a replay is refused.
- Candidates can't add keys, remove keys, touch `permissions`/`model`, use forbidden keys (`shell`, `exec`, `tools`, `api_key`…), or go out of bounds.
- A changed Guardian policy stops CIE until a human runs it with `--accept-policy-change`.
- The audit log is a SHA-256 hash chain, so `verify` detects any edit.
- CIE never edits code. It only tunes declared parameters.
- `Guardian.authorize` refuses requests without a base config to check against. The first deployment goes through `authorize_bootstrap`, which only accepts the declared `DEFAULT`, and only before anything has been promoted.
- The audit chain head is anchored outside SQLite (`<db>.audit-head`), so rewriting the entire chain inside the database still fails `verify`.
- A deploy token is used once, enforced atomically by a `PRIMARY KEY`, so two promotions running at once can't share a token.

## Orchestration security boundary
- **Permissions come from policy, never from the caller.** `ContextAuthority` maps principals to permissions and HMAC-seals every `ExecutionContext` it issues. The runtime rejects hand-built contexts, contexts from another authority, and sealed contexts with edited fields (`CONTEXT_NOT_ISSUED`). With no authority, the runtime denies everything.
- **The agent registry is sealed** after the runtime is composed, so nothing can register a zero-permission agent later.
- **Provider permissions can't be downgraded.** Declarations are unioned across the class hierarchy, and any provider with a non-loopback `base_url` needs `llm:cloud`. The router no longer exposes raw provider objects.
- **Trust boundary:** these controls protect against untrusted tasks, requests and model output. Python code running inside the same process is trusted. Untrusted code belongs in the sandbox, as a separate process.

```python
from nova_intelligence import NovaRuntime
from nova_intelligence.orchestration import ContextAuthority, Task
from nova_intelligence.providers import OllamaProvider, ProviderRouter

authority = ContextAuthority.from_policy_file("policy.json")   # keep outside NOVA's writable paths
runtime = NovaRuntime(ProviderRouter({"ollama": OllamaProvider("qwen2.5-coder:3b")}), authority=authority)
ctx = authority.issue("anfal")            # after you have authenticated the caller
runtime.execute(Task("t1", "llm", {"messages": [{"role": "user", "content": "Hi"}]}, {}), ctx)
```

## Usage
```bash
python -m nova_intelligence.cie cycle -n 6     # run improvement cycles
python -m nova_intelligence.cie report         # baseline vs current, held-out
python -m nova_intelligence.cie status
python -m nova_intelligence.cie rollback --reason "manual"
python -m nova_intelligence.cie verify         # audit chain integrity
python -m unittest discover -s tests           # 312 tests
```

## Demonstrated result (held-out benchmark, n=1000)
| | Baseline v1 | After CIE |
|---|---|---|
| Accuracy | 0.318 | **0.881** |
| Abstention | 0.608 | 0.000 |
| Golden suite | 0.767 | 1.000 |
| Δ accuracy | | **+0.563, 95% CI [0.530, 0.595]** |

In cycles 2–6 the Critic blocked three candidates that gained +0.3 % on dev but had no significant effect on fresh data. That is the overfitting guard doing its job.

## Plugging in a real agent (e.g. ALIA)
Write a class with `NAME`, `DEFAULT`, `SCHEMA` (tunable keys + bounds), `IMMUTABLE`,
`__init__(config, train)` and `predict(text) -> (label|None, confidence)`, then pass it as `CIE(agent_cls=...)`.
For an LLM agent, good SCHEMA keys are prompt-template IDs from a fixed library, temperature and retry count.
The demo agent `KeywordNBAgent` is a local Nova Links inbox router on synthetic data.
