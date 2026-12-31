"""Headers for an MCP client such as Claude Code: sign a demo user in and print a fresh access token.

    uv run python -m scripts.mcp_headers alice   ->   {"Authorization": "Bearer ..."}

Used as a headersHelper in .mcp.json, so Claude Code asks for a new 5 minute token whenever it
connects or the gateway rejects an expired one. It goes through the real issuer as the
support-agent client: sign in, then token exchange. No signing key is involved, and the demo
password and client secret come from your local .env, never from the committed config.
"""

import json
import os
import sys

from app import auth
from gateway import policy
from gateway.config import load_env


def main() -> None:
    load_env()
    user = sys.argv[1] if len(sys.argv) > 1 else "alice"
    issuer = os.environ.get("ISSUER_URL", "http://127.0.0.1:9000")
    session = auth.login(issuer, user, os.environ["DEMO_PASSWORD"])
    token = auth.exchange(issuer, session, " ".join(sorted(policy.TOOLS)), "support-agent", os.environ["AGENT_CLIENT_SECRET"])
    print(json.dumps({"Authorization": f"Bearer {token}"}))


if __name__ == "__main__":
    main()
