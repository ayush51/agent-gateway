"""Small operator commands: python -m gateway.cli token alice [--tools a,b] [--ttl 300]"""

import argparse

from gateway import policy, tokens


def main() -> None:
    ap = argparse.ArgumentParser(prog="gateway.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("token", help="print a short-lived token for a user")
    t.add_argument("user")
    t.add_argument("--tools", default=",".join(policy.TOOLS))
    t.add_argument("--ttl", type=int, default=tokens.DEFAULT_TTL)
    args = ap.parse_args()
    if args.cmd == "token":
        print(tokens.issue(args.user, args.tools.split(","), args.ttl))


if __name__ == "__main__":
    main()
