"""python -m nova_intelligence.routing "your request"    (or --measure)"""
import argparse
import sqlite3
import sys

from .examples import AGENTS
from .router import TaskRouter, measure


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m nova_intelligence.routing",
                                description="Show where a request would go. Nothing runs.")
    p.add_argument("request", nargs="?")
    p.add_argument("--db", help="use the settings CIE put in production in this database")
    p.add_argument("--measure", action="store_true",
                   help="count right, asked and wrong on the handwritten requests")
    a = p.parse_args(argv)
    if a.measure == bool(a.request):
        p.error("give either a request or --measure")
    try:
        router = TaskRouter(a.db)
    except (RuntimeError, OSError, sqlite3.DatabaseError) as e:
        print("error: {}".format(e), file=sys.stderr)
        return 2
    if a.request:
        found = router.route(a.request)
        print("{} ({:.0%} sure)".format(found.agent, found.confidence) if found.agent else
              "unsure, so ask: " + ", ".join(found.options))
        return 0
    rows = measure(router)
    for label in AGENTS + (None,):
        got = [agent for wanted, agent, _, _ in rows if wanted == label]
        print("{:<18} right {:>2}  asked {:>2}  wrong {:>2}  of {}".format(
            label or "(too vague)", got.count(label) if label else 0, got.count(None),
            sum(g not in (label, None) for g in got), len(got)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
