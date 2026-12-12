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

## Usage
```bash
python -m nova_intelligence.cie cycle -n 6     # run improvement cycles
python -m nova_intelligence.cie report         # baseline vs current, held-out
python -m nova_intelligence.cie status
python -m nova_intelligence.cie rollback --reason "manual"
python -m nova_intelligence.cie verify         # audit chain integrity
python -m unittest discover -s tests           # 15 tests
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
