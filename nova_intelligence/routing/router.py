"""Chooses which agent a request should go to, or says that it can't tell.

The model is the same small word-counting classifier CIE already improves. It
runs in well under a millisecond and never calls a language model. It only
suggests: nothing runs, and permissions are checked when the task is sent.
"""

import time
from dataclasses import dataclass

from nova_intelligence.cie.agent import KeywordNBAgent
from nova_intelligence.cie.engine import CIEInspector
from nova_intelligence.cie.store import Store

from .examples import AGENTS, RoutingData

MAX_REQUEST_CHARS = 2000  # the start of a longer request is enough to choose by


class AgentRouter(KeywordNBAgent):
    """The part CIE can improve."""

    NAME = "task_router"
    DEFAULT = {"lowercase": True, "strip_punct": True, "bigrams": True, "alpha": 1.0,
               "threshold": 0.9, "permissions": [], "model": "keyword-nb-1"}
    SCHEMA = {k: v for k, v in KeywordNBAgent.SCHEMA.items() if k != "threshold"}
    # CIE counts "unsure" as a failure, so if it could lower the threshold it would
    # teach the router to guess instead of asking.
    IMMUTABLE = ["threshold", "permissions", "model"]
    ASKS_WHEN_UNSURE = True
    DATA = RoutingData

    def __init__(self, config, train):
        self._known = None
        super().__init__(config, train)
        self._known = {t for counts in self.counts.values() for t in counts}

    def tokens(self, text):
        found = super().tokens(text)
        # A word never seen in training says nothing, so it must not add confidence.
        return found if self._known is None else [t for t in found if t in self._known]


@dataclass(frozen=True)
class Route:
    """``agent`` is None if the router is unsure. Then ask the user, offering
    ``options``, which holds every choice with the likeliest first."""

    agent: str
    confidence: float
    options: tuple
    config_id: str
    latency_ms: float


class TaskRouter:
    """Routes with the built-in settings, or with those CIE has put in production.

    ``db_path`` is the router's own CIE database, never the inquiry router's. It
    is refused if its audit log or anchor is not valid. Settings are read once.
    """

    def __init__(self, db_path=None):
        self._db_path, self._config_id = db_path, None
        config = AgentRouter.DEFAULT
        if db_path is not None:
            view = CIEInspector(db_path, AgentRouter)
            try:
                if not view.guard.assess().ok:
                    raise RuntimeError("the router's database failed its integrity check")
                self._config_id = view.reg.production(AgentRouter.NAME)
                if self._config_id is None:
                    raise RuntimeError("the database holds no settings for the task router")
                config = view.reg.get(self._config_id)
                if not view.guard.check_config(AgentRouter.DEFAULT, config).ok:
                    raise RuntimeError("the router's settings break its policy")
            finally:
                view.store.close()
        self._model = AgentRouter(config, RoutingData.everything())

    def route(self, request):
        if not isinstance(request, str) or not request.strip():
            raise ValueError("request must be a non-empty string")
        started = time.perf_counter()
        found = self._model.confidences(request[:MAX_REQUEST_CHARS])
        options = tuple(sorted(found, key=found.get, reverse=True))
        confidence = found[options[0]]
        sure = confidence >= self._model.c["threshold"]
        return Route(options[0] if sure else None, confidence, options, self._config_id,
                     (time.perf_counter() - started) * 1000)

    def record(self, route, chosen, task_id):
        """Tell CIE which agent the user really wanted. Needs a database.

        The request's text is not stored. ``task_id`` is, so keep it free of
        private details.
        """
        if self._db_path is None:
            raise RuntimeError("outcomes need a router database")
        if chosen not in AGENTS:
            raise ValueError("chosen must be one of: " + ", ".join(AGENTS))
        if not isinstance(route, Route) or route.config_id != self._config_id:
            raise ValueError("route did not come from this router")
        right = route.agent == chosen
        store = Store(self._db_path)
        try:
            store.x("INSERT INTO telemetry(agent,config_id,env,task_id,category,success,score,"
                    "latency_ms,error,at) VALUES(?,?,'real',?,?,?,?,?,?,?)",
                    (AgentRouter.NAME, route.config_id, str(task_id)[:64], chosen, int(right),
                     route.confidence if right else 0.0, route.latency_ms,
                     "abstain" if route.agent is None else None, time.time()))
        finally:
            store.close()


def measure(router):
    """Count right, asked and wrong on requests that nothing was trained or tuned on."""
    from .examples import UNCLEAR, _listed
    rows = []
    for case in RoutingData.benchmark(None) + _listed({None: UNCLEAR}, "unclear"):
        got = router.route(case["text"])
        rows.append((case["label"], got.agent, case["text"], got.options))
    return rows
