"""CLI: python -m nova_intelligence.cie <command>"""
import argparse
import sqlite3
import sys

from .agent import KeywordNBAgent
from .engine import CIE, CIEInspector, dumps
from .integrity import AcknowledgementRequired
from .migrate import DISCLOSURE, migrate_anchor
from .recover import DISCLOSURE as RECOVERY_DISCLOSURE
from .recover import RESOLVE_DISCLOSURE, recover_anchor, resolve_staged_anchor

DEFAULT_DB = "nova_cie.db"
ROUTER_DB = "nova_router.db"
READ_ONLY = ("status", "report", "verify")
# command: (function, acknowledgement flag, disclosure, help)
ANCHOR_COMMANDS = {
    "migrate-anchor": (migrate_anchor, "--acknowledge-unauthenticated-history", DISCLOSURE,
                       "baseline an established database whose anchor is missing (writes)"),
    "recover-anchor": (recover_anchor, "--acknowledge-interrupted-write", RECOVERY_DISCLOSURE,
                       "finish one audit write interrupted before its anchor update (writes)"),
    "resolve-staged-anchor": (resolve_staged_anchor, "--acknowledge-staged-evidence",
                              RESOLVE_DISCLOSURE,
                              "archive a staged anchor left by an unsaved audit write (writes)"),
}


def build_parser():
    p = argparse.ArgumentParser(
        prog="nova-cie", description="NOVA INTELLIGENCE - Continuous Intelligence Evolution",
        epilog="status, report and verify are read-only. The other commands write.")
    p.add_argument("--db", help=f"database path (default: {DEFAULT_DB}; "
                                "the anchor commands require it to be given)")
    p.add_argument("--agent", choices=("inquiry_router", "task_router"),
                   default="inquiry_router", help="what to improve. task_router has its own "
                                                  f"database (default: {ROUTER_DB})")
    p.add_argument("--accept-policy-change", action="store_true",
                   help="human acknowledgement that the Guardian policy changed "
                        "(cycle and rollback only)")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cycle", help="run N improvement cycles (writes)")
    c.add_argument("-n", type=int, default=1)
    sub.add_parser("status", help="production config and integrity state (read-only)")
    sub.add_parser("report", help="baseline vs current on held-out benchmark (read-only)")
    r = sub.add_parser("rollback", help="human-initiated rollback (writes)")
    r.add_argument("--reason", required=True)
    sub.add_parser("verify", help="verify audit hash chain and external anchor (read-only)")
    for name, (_, flag, disclosure, text) in ANCHOR_COMMANDS.items():
        m = sub.add_parser(name, description=disclosure, help=text)
        m.add_argument("--operator", required=True, help="who is taking responsibility (recorded)")
        m.add_argument("--reason", required=True, help="what happened (recorded)")
        m.add_argument(flag, dest="acknowledged", action="store_true",
                       help="confirm that you accept the limitation described above")
    return p


def agent_class(name):
    if name == KeywordNBAgent.NAME:
        return KeywordNBAgent
    from nova_intelligence.routing import AgentRouter  # which itself needs this package
    return AgentRouter


def inspect(cmd, db, agent_cls):
    view = CIEInspector(db, agent_cls)
    try:
        if cmd != "verify":
            out = getattr(view, cmd)()
            print(dumps(out))
            if not out["integrity"]["ok"]:
                print("WARNING: audit integrity is not confirmed; run verify", file=sys.stderr)
            return 0
        a = view.guard.assess()
    finally:
        view.store.close()
    if a.ok:
        print("audit chain OK")
    elif not a.chain_valid:
        print("AUDIT CHAIN TAMPERED")
    elif a.anchor not in ("valid", "not_used"):
        print(f"AUDIT ANCHOR {a.anchor.upper()}")
    elif a.staged_evidence:
        print("STAGED ANCHOR UNRESOLVED")
    else:
        print("ANCHOR OPERATION UNFINISHED")
    print(f"internal chain: {'valid' if a.chain_valid else 'INVALID'} - {a.chain_detail}")
    print(f"external anchor: {a.anchor} - {a.anchor_detail}")
    print(f"staged anchor: {'PRESENT, unresolved' if a.staged_evidence else 'none'}")
    if a.unfinished:
        print(f"unfinished operation: run '{a.unfinished}' again")
    print(f"records: {a.records}, head: {a.head}")
    return 0 if a.ok else 1


def run(a):
    db = a.db or (DEFAULT_DB if a.agent == KeywordNBAgent.NAME else ROUTER_DB)
    if a.cmd in READ_ONLY:
        return inspect(a.cmd, db, agent_class(a.agent))
    if a.cmd in ANCHOR_COMMANDS:
        operation = ANCHOR_COMMANDS[a.cmd][0]
        print(dumps(operation(db, acknowledged=a.acknowledged, operator=a.operator,
                              reason=a.reason)))
        return 0
    cie = CIE(db, agent_class(a.agent), accept_policy_change=a.accept_policy_change)
    try:
        if a.cmd == "cycle":
            for out in cie.run(a.n):
                print(dumps(out))
        else:
            print("now serving", cie.reg.rollback(cie.name, "human: " + a.reason))
    finally:
        cie.store.close()
    return 0


def main(argv=None):
    p = build_parser()
    a = p.parse_args(argv)
    if a.accept_policy_change and a.cmd not in ("cycle", "rollback"):
        p.error("--accept-policy-change only applies to cycle and rollback")
    if a.cmd in ANCHOR_COMMANDS and not a.db:
        p.error(f"{a.cmd} requires an explicit --db")
    try:
        code = run(a)
    except AcknowledgementRequired as e:
        print(f"refused, nothing was changed: {e}", file=sys.stderr)
        if not a.acknowledged:
            print(f"To proceed, add {ANCHOR_COMMANDS[a.cmd][1]}", file=sys.stderr)
        code = 2
    except (RuntimeError, OSError, sqlite3.DatabaseError) as e:
        print(f"error: {e}", file=sys.stderr)
        code = 2
    if code:
        raise SystemExit(code)


if __name__ == "__main__":
    main()
