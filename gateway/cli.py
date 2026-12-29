"""Operator commands.

  python -m gateway.cli token carol --tools approve_proposal   print a short-lived token
  python -m gateway.cli pending                                list proposals waiting for a human
  python -m gateway.cli approve 7 --token T                    approve one (reject works the same)
"""

import argparse
import os

import psycopg

from gateway import approvals, policy, tokens
from gateway.config import conninfo


def main() -> None:
    ap = argparse.ArgumentParser(prog="gateway.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("token", help="print a short-lived token for a user")
    t.add_argument("user")
    t.add_argument("--tools", default=",".join(policy.TOOLS), help="comma-separated scopes")
    t.add_argument("--ttl", type=int, default=tokens.DEFAULT_TTL)
    sub.add_parser("pending", help="list proposals waiting for approval")
    for name in ("approve", "reject"):
        d = sub.add_parser(name)
        d.add_argument("proposal_id", type=int)
        d.add_argument("--token", default=os.environ.get("APPROVER_TOKEN"))
    args = ap.parse_args()

    if args.cmd == "token":
        print(tokens.issue(args.user, args.tools.split(","), args.ttl))
        return
    with psycopg.connect(conninfo("approver"), autocommit=True) as conn:
        if args.cmd == "pending":
            for p in approvals.list_pending(conn):
                print(f"#{p['id']}  {p['ticket_id']}  {p['kind']}  by {p['requested_by']}: {p['value']}")
        else:
            try:
                print(approvals.decide(conn, args.proposal_id, args.cmd == "approve", args.token))
            except approvals.ApprovalError as e:
                raise SystemExit(str(e))


if __name__ == "__main__":
    main()
