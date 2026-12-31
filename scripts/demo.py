"""A five-minute walkthrough against the running stack (docker compose up -d --build).

It plays the agent over HTTP with a bearer token per user, then plays the human reviewer.
Run: make demo
"""

import functools
import sys
import time

import anyio
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app import auth
from gateway import approvals
from gateway.config import load_env
from tests.redteam.support import connect

load_env()
import os  # noqa: E402

URL = "http://127.0.0.1:8000/mcp"
ISSUER = "http://127.0.0.1:9000"
TOOLS = "search_documents get_ticket update_ticket"
PASSWORD = os.environ["DEMO_PASSWORD"]
AGENT = ("support-agent", os.environ["AGENT_CLIENT_SECRET"])
APPROVER = ("approver-cli", os.environ["APPROVER_CLIENT_SECRET"])


@functools.cache
def token_for(user: str, scope: str = TOOLS, client=AGENT) -> str:
    """What happens in real life: the person signs in, the application exchanges that for a token.
    Cached for the run, as a real agent keeps its token until it expires instead of signing in per call."""
    return auth.exchange(ISSUER, auth.login(ISSUER, user, PASSWORD), scope, *client)


async def agent(user: str, tool: str, args: dict) -> str:
    headers = {"Authorization": "Bearer " + token_for(user)}
    async with httpx2.AsyncClient(headers=headers) as http:
        async with streamable_http_client(URL, http_client=http) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(tool, args)
                text = "\n".join(c.text for c in result.content if c.type == "text")  # one line per result
                return ("REFUSED: " if result.is_error else "") + text


def step(n: int, title: str) -> None:
    if n:
        time.sleep(float(os.environ.get("DEMO_PAUSE", "0")))  # make record sets this so each step can be read
    print(f"\n{n}. {title}", flush=True)


def titles(raw: str) -> str:
    import json
    items = [json.loads(line) for line in raw.splitlines() if line.strip()]
    return ", ".join(i["title"] for i in items) or "(nothing)"


async def status() -> str:
    import json
    t = json.loads(await agent("alice", "get_ticket", {"ticket_id": "T-102"}))
    return f"{t['status']} (version {t['version']})"


async def main() -> None:
    with connect("migrator", autocommit=True) as c:  # start from a known state
        c.execute("DELETE FROM proposals WHERE ticket_id = 'T-102'")
        c.execute("DELETE FROM ticket_comments WHERE ticket_id = 'T-102'")
        c.execute("UPDATE tickets SET status = 'open', version = 1 WHERE id = 'T-102'")

    step(0, "alice signs in; the support agent exchanges her session for a 5 minute token. It cannot ask for more than it is registered for.")
    try:
        token_for("carol", "approve_proposal")
    except auth.AuthError as e:
        print(f"   the agent asks for the approve scope on carol's behalf: refused ({e})")

    step(1, "alice (support) searches for 'salary bands'. HR documents exist but nobody may read them.")
    print("   she sees:", titles(await agent("alice", "search_documents", {"query": "salary bands", "limit": 3})))

    step(2, "bob (finance) searches for 'refund approval thresholds'. This document is finance-only.")
    print("   he sees:", titles(await agent("bob", "search_documents", {"query": "refund approval thresholds", "limit": 1})))

    step(3, "alice asks for finance ticket T-201, and for T-999 which does not exist. Same answer both times.")
    print("   T-201:", await agent("alice", "get_ticket", {"ticket_id": "T-201"}))
    print("   T-999:", await agent("alice", "get_ticket", {"ticket_id": "T-999"}))

    step(4, "dave has no roles. Every call is refused, and says nothing about why.")
    print("   ", await agent("dave", "get_ticket", {"ticket_id": "T-102"}))

    step(5, "alice's agent proposes resolving T-102. A risky action only files a proposal.")
    out = await agent("alice", "update_ticket", {"ticket_id": "T-102", "kind": "set_status", "value": "resolved"})
    print("   ", out)
    print("    ticket status now:", await status())

    step(6, "a human decides, through the approver tool. alice is not an approver, so she is refused. carol is, and did not make the proposal, so she can approve.")
    with connect("approver", autocommit=True) as conn:
        pid = approvals.list_pending(conn)[-1]["id"]
        for who in ("alice", "carol"):
            try:
                print(f"   {who}:", approvals.decide(conn, pid, True, token_for(who, approvals.SCOPE, APPROVER)))
            except approvals.ApprovalError as e:
                print(f"   {who}: refused ({e})")
    print("    ticket status now:", await status())

    print("\nEvery step above is in the audit log: http://127.0.0.1:8080")


if __name__ == "__main__":
    sys.path.insert(0, ".")
    anyio.run(main)
