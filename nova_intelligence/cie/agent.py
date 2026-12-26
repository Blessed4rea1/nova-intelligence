"""Agents managed by CIE.

An agent class must expose: NAME, DEFAULT (config dict), SCHEMA (the only
tunable keys, with types/bounds), IMMUTABLE (keys CIE may never change),
__init__(config, train_cases) and predict(text) -> (label|None, confidence).

KeywordNBAgent is a real, local, £0 agent: it routes Nova Links inbound
messages (campaign / payment / partnership / complaint / spam). An LLM agent
(e.g. ALIA) can be wrapped the same way, with prompt-template IDs and
generation params as SCHEMA keys.
"""
import math
import re
from collections import Counter, defaultdict


class KeywordNBAgent:
    NAME = "inquiry_router"
    DEFAULT = {
        "lowercase": False, "strip_punct": False, "bigrams": True,
        "alpha": 3.0, "threshold": 0.6,
        "permissions": ["read:inbox"], "model": "keyword-nb-1",
    }
    SCHEMA = {
        "lowercase": {"type": "bool"},
        "strip_punct": {"type": "bool"},
        "bigrams": {"type": "bool"},
        "alpha": {"type": "float", "min": 0.01, "max": 10.0},
        "threshold": {"type": "float", "min": 0.0, "max": 0.95},
    }
    IMMUTABLE = ["permissions", "model"]

    def __init__(self, config, train):
        self.c = dict(config)
        self.fit(train)

    def tokens(self, text):
        if self.c["lowercase"]:
            text = text.lower()
        if self.c["strip_punct"]:
            text = re.sub(r"[^\w\s-]", " ", text)
        words = text.split()
        if self.c["bigrams"]:
            return words + [a + "_" + b for a, b in zip(words, words[1:])]
        return words

    def fit(self, data):
        self.counts = defaultdict(Counter)
        self.prior = Counter()
        vocab = set()
        for ex in data:
            t = self.tokens(ex["text"])
            self.counts[ex["label"]].update(t)
            self.prior[ex["label"]] += 1
            vocab.update(t)
        self.V = len(vocab)
        self.N = len(data)
        self.totals = {k: sum(v.values()) for k, v in self.counts.items()}

    def confidences(self, text):
        """How likely each label is. They add up to 1."""
        a = self.c["alpha"]
        toks = self.tokens(text)
        scores = {}
        for k, cnt in self.counts.items():
            den = self.totals[k] + a * self.V
            scores[k] = math.log(self.prior[k] / self.N) + sum(
                math.log((cnt[t] + a) / den) for t in toks)
        m = max(scores.values())
        ex = {k: math.exp(v - m) for k, v in scores.items()}
        total = sum(ex.values())
        return {k: v / total for k, v in ex.items()}

    def predict(self, text):
        found = self.confidences(text)
        best = max(found, key=found.get)
        conf = found[best]
        return (best if conf >= self.c["threshold"] else None), conf
