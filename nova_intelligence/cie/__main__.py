"""CLI: python -m nova_intelligence.cie <command>"""
import argparse

from .engine import CIE, dumps


def main(argv=None):
    p = argparse.ArgumentParser(prog="nova-cie", description="NOVA INTELLIGENCE - Continuous Intelligence Evolution")
    p.add_argument("--db", default="nova_cie.db")
    p.add_argument("--accept-policy-change", action="store_true",
                   help="human acknowledgement that the Guardian policy changed")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cycle", help="run N improvement cycles")
    c.add_argument("-n", type=int, default=1)
    sub.add_parser("status")
    sub.add_parser("report", help="baseline vs current on held-out benchmark")
    r = sub.add_parser("rollback", help="human-initiated rollback")
    r.add_argument("--reason", required=True)
    sub.add_parser("verify", help="verify audit hash chain")
    a = p.parse_args(argv)

    cie = CIE(a.db, accept_policy_change=a.accept_policy_change)
    if a.cmd == "cycle":
        for out in cie.run(a.n):
            print(dumps(out))
    elif a.cmd == "status":
        print(dumps(cie.status()))
    elif a.cmd == "report":
        print(dumps(cie.report()))
    elif a.cmd == "rollback":
        print("now serving", cie.reg.rollback(cie.name, "human: " + a.reason))
    elif a.cmd == "verify":
        ok = cie.guard.verify_audit()
        print("audit chain OK" if ok else "AUDIT CHAIN TAMPERED")
        raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
