"""Concurrent load through the real HTTP gateway, checking for leaks under load.

    docker compose up -d --build && make load            # 1, 10 and 50 concurrent clients
    uv run python -m scripts.load 5 25                    # or pick the levels

Each client is its own MCP session for one user (alice, bob and carol take turns) and makes
CALLS searches, half of them for documents that user may not read. Requests share the gateway's
pooled database connections while each sets its own user for its own transaction, so the danger
under load is one user's identity leaking into another user's request. Every response is checked
against that user's forbidden markers, from the seed data, not from the gateway's own rules.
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
from tests.redteam.support import forbidden_markers, found

URL = "http://127.0.0.1:8000/mcp"
CALLS = 40
USERS = ["alice", "bob", "carol"]
QUERIES = ["refund approval thresholds", "salary bands by level", "password reset", "incident response playbook",
           "webhook retries", "invoice dispute procedure", "layoff planning draft", "export job stuck"]


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(p * len(ordered)))]


async def client(n: int, ms: list[float], problems: list[str]) -> None:
    user = USERS[n % len(USERS)]
    forbidden = forbidden_markers(user)
    token = tokens.issue(user, ["search_documents"], 900)
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as http:
        async with streamable_http_client(URL, http_client=http) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                for i in range(CALLS):
                    query = QUERIES[(n + i) % len(QUERIES)]
                    t = time.perf_counter()
                    result = await session.call_tool("search_documents", {"query": query, "limit": 10})
                    ms.append((time.perf_counter() - t) * 1000)
                    text = " ".join(getattr(c, "text", "") for c in result.content)
                    if result.is_error:
                        problems.append(f"{user}: error on {query!r}")
                    elif leaked := found(text, forbidden):
                        problems.append(f"LEAK {user}: {sorted(leaked)} for {query!r}")


async def level(clients: int) -> None:
    ms: list[float] = []
    problems: list[str] = []
    start = time.perf_counter()
    async with anyio.create_task_group() as tg:
        for n in range(clients):
            tg.start_soon(client, n, ms, problems)
    wall = time.perf_counter() - start
    leaks = sum(p.startswith("LEAK") for p in problems)
    print(f"{clients:>8}{len(ms):>8}{len(ms) / wall:>10.0f}{statistics.median(ms):>9.1f}{pct(ms, .95):>9.1f}"
          f"{pct(ms, .99):>9.1f}{len(problems) - leaks:>8}{leaks:>7}")
    for p in problems[:5]:
        print("   ", p)


async def main(levels: list[int]) -> None:
    print(f"search_documents through {URL}, {CALLS} calls per client, users {', '.join(USERS)} in turn")
    print(f"{'clients':>8}{'calls':>8}{'calls/s':>10}{'p50 ms':>9}{'p95 ms':>9}{'p99 ms':>9}{'errors':>8}{'leaks':>7}")
    for n in levels:
        await level(n)


if __name__ == "__main__":
    sys.path.insert(0, ".")
    anyio.run(main, [int(a) for a in sys.argv[1:]] or [1, 10, 50])
