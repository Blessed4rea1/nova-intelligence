"""Benchmark data, evaluation and metrics.

Data is generated deterministically from seeds, so every split is
reproducible and the Critic can draw unlimited *fresh* held-out samples.
Split ownership (never shared):
  train      -> fitting agents
  dev        -> Proposer / experiment screening
  critic     -> fresh seed per review, owned by the Critic
  golden     -> clean regression suite
  benchmark  -> fixed final baseline-vs-current report only
"""
import random
import time

VOCAB = {
    "campaign_inquiry": ["campaign", "brief", "launch", "creators", "reach", "audience",
                         "tiktok", "instagram", "budget", "promote", "product", "brand"],
    "payment": ["invoice", "payment", "paid", "transfer", "bank", "overdue", "fee",
                "receipt", "amount", "refund", "billing", "remittance"],
    "partnership": ["partner", "collaborate", "agency", "long-term", "joint", "venture",
                    "affiliate", "network", "alliance", "referral", "cooperation", "together"],
    "complaint": ["unhappy", "delay", "late", "poor", "refund", "issue", "problem",
                  "disappointed", "missed", "wrong", "escalate", "unacceptable"],
    "spam": ["winner", "free", "crypto", "click", "prize", "offer", "urgent", "lottery",
             "guaranteed", "bonus", "limited", "exclusive"],
}
CATEGORIES = list(VOCAB)
FILLER = ["hi", "hello", "team", "please", "thanks", "regarding", "our", "your", "the",
          "we", "would", "like", "to", "about", "this", "next", "week", "nova", "links",
          "media", "kind", "regards"]
SEEDS = {"train": 101, "dev": 202, "golden": 303, "benchmark": 909, "live": 5000}


def _message(rng, label, noisy=True):
    words = rng.sample(VOCAB[label], rng.randint(2, 4))
    if noisy:
        other = rng.choice([c for c in CATEGORIES if c != label])
        words += rng.sample(VOCAB[other], rng.randint(1, 2))
    words += [rng.choice(FILLER) for _ in range(rng.randint(4, 8))]
    rng.shuffle(words)
    if not noisy:
        return " ".join(words)
    out = []
    for w in words:
        r = rng.random()
        if r < 0.2:
            w = w.upper()
        elif r < 0.4:
            w = w.capitalize()
        if rng.random() < 0.3:
            w += rng.choice("!?.,:")
        out.append(w)
    return " ".join(out)


def generate(n, seed, noisy=True):
    rng = random.Random(seed)
    cases = []
    for i in range(n):
        label = CATEGORIES[i % len(CATEGORIES)]
        cases.append({"id": f"{seed}-{i}", "text": _message(rng, label, noisy), "label": label})
    return cases


def golden(n=60):
    return generate(n, SEEDS["golden"], noisy=False)


class InquiryData:
    """The data CIE uses for the inquiry router. An agent class can name another
    source in ``DATA``, with these same methods."""

    @staticmethod
    def train():
        return generate(400, SEEDS["train"])

    @staticmethod
    def dev():
        return generate(300, SEEDS["dev"])

    @staticmethod
    def golden():
        return golden()

    @staticmethod
    def benchmark(n):
        return generate(n, SEEDS["benchmark"])

    @staticmethod
    def live(n, cycle):
        return generate(n, SEEDS["live"] + cycle)

    @staticmethod
    def fresh(n, seed):
        return generate(n, seed)


def data_for(agent_cls):
    return getattr(agent_cls, "DATA", InquiryData)


def evaluate(agent, cases):
    rows = []
    for c in cases:
        t0 = time.perf_counter()
        err = None
        try:
            pred, conf = agent.predict(c["text"])
        except Exception as e:  # agent faults are telemetry, not crashes
            pred, conf, err = None, 0.0, repr(e)
        ms = (time.perf_counter() - t0) * 1000
        ok = int(pred == c["label"])
        if err is None and pred is None:
            err = "abstain"
        rows.append({"task_id": c["id"], "category": c["label"], "success": ok,
                     "score": conf if ok else 0.0, "latency_ms": ms, "error": err})
    return rows


def _pct(vals, p):
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[min(len(s) - 1, int(p * len(s)))]


def summarize(rows):
    n = len(rows)
    if n == 0:
        return {"n": 0, "accuracy": 0.0, "abstain_rate": 0.0, "error_rate": 0.0,
                "recall": {}, "p95_ms": 0.0, "mean_ms": 0.0}
    rec = {}
    for cat in sorted({r["category"] for r in rows}):
        sub = [r for r in rows if r["category"] == cat]
        rec[cat] = sum(r["success"] for r in sub) / len(sub)
    lat = [r["latency_ms"] for r in rows]
    return {
        "n": n,
        "accuracy": sum(r["success"] for r in rows) / n,
        "abstain_rate": sum(r["error"] == "abstain" for r in rows) / n,
        "error_rate": sum(bool(r["error"]) and r["error"] != "abstain" for r in rows) / n,
        "recall": rec,
        "p95_ms": _pct(lat, 0.95),
        "mean_ms": sum(lat) / n,
    }


def paired_bootstrap(a, b, n_boot=2000, seed=0):
    """CI for mean(b - a) over paired 0/1 outcomes."""
    rng = random.Random(seed)
    d = [y - x for x, y in zip(a, b)]
    n = len(d)
    means = sorted(sum(d[rng.randrange(n)] for _ in range(n)) / n for _ in range(n_boot))
    return sum(d) / n, means[int(0.025 * n_boot)], means[int(0.975 * n_boot) - 1]
