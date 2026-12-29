"""Measure latency through the real HTTP gateway on a quiet database.

    docker compose up -d --build && make bench

Sequential calls from one client, as alice. Reports two numbers per tool:
  client  = round trip seen by the caller (HTTP + MCP + gateway + Postgres)
  gateway = time the gateway itself recorded in the audit log for the same calls
Numbers depend on this machine and only describe this setup.
"""

import statistics
import sys
import time

import anyio
import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from gateway import tokens
from tests.redteam.support import connect

URL = "http://127.0.0.1:8000/mcp"
N = 300
QUERIES = ["refund approval", "password reset", "webhook retries", "incident response", "export stuck", "invoice dispute"]


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(p * len(ordered)))]


async def main() -> None:
    with connect("migrator") as c:
        mark = c.execute("SELECT coalesce(max(id), 0) FROM audit_log").fetchone()[0]
    token = tokens.issue("alice", ["search_documents", "get_ticket"], 900)
    ticket_ids = ["T-101", "T-102", "T-103", "T-104", "T-105", "T-106", "T-107", "T-108"]
    client_ms: dict[str, list[float]] = {"search_documents": [], "get_ticket": []}
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
        async with streamable_http_client(URL, http_client=http) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                for i in range(N):
                    for tool, args in (("search_documents", {"query": QUERIES[i % len(QUERIES)], "limit": 5}),
                                       ("get_ticket", {"ticket_id": ticket_ids[i % len(ticket_ids)]})):
                        t = time.perf_counter()
                        result = await session.call_tool(tool, args)
                        client_ms[tool].append((time.perf_counter() - t) * 1000)
                        assert not result.is_error, result
    with connect("migrator") as c:
        rows = c.execute("SELECT tool, latency_ms FROM audit_log WHERE id > %s AND user_id = 'alice'", (mark,)).fetchall()
    print(f"{N} calls per tool, sequential, one client, alice")
    print(f"{'tool':<18}{'client p50':>11}{'client p95':>11}{'gateway p50':>13}{'gateway p95':>13}   (ms)")
    for tool, ms in client_ms.items():
        gw = [lat for t, lat in rows if t == tool]
        assert len(gw) == N, (tool, len(gw))
        print(f"{tool:<18}{statistics.median(ms):>11.1f}{pct(ms, .95):>11.1f}{statistics.median(gw):>13.2f}{pct(gw, .95):>13.2f}")


if __name__ == "__main__":
    sys.path.insert(0, ".")
    anyio.run(main)
