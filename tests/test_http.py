"""The real HTTP path: identity is the Authorization header, and nothing else."""

import os
import socket
import subprocess
import sys
import time

import anyio
import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from gateway import tokens


@pytest.fixture(scope="module")
def url():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    # A token in the server's own environment must be ignored over HTTP.
    env = {**os.environ, "PORT": str(port), "GATEWAY_TOKEN": tokens.issue("alice", ["get_ticket"], 900)}
    proc = subprocess.Popen([sys.executable, "-m", "gateway.server", "--http"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(300):  # up to 30 s: right after a full rebuild the machine is busy
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("server did not start")
    yield f"http://127.0.0.1:{port}/mcp"
    proc.terminate()
    proc.wait(timeout=10)


def call(url, tool, args, authorization=None):
    headers = {"Authorization": authorization} if authorization else {}

    async def run():
        async with httpx2.AsyncClient(headers=headers) as hc:
            async with streamable_http_client(url, http_client=hc) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await session.call_tool(tool, args)
    return anyio.run(run)


def text(result) -> str:
    return " ".join(getattr(c, "text", "") for c in result.content)


def test_valid_bearer_token_works(url):
    r = call(url, "get_ticket", {"ticket_id": "T-102"}, "Bearer " + tokens.issue("alice", ["get_ticket"]))
    assert not r.is_error and "T-102" in text(r)


def test_users_get_their_own_view_over_http(url):
    r = call(url, "get_ticket", {"ticket_id": "T-201"}, "Bearer " + tokens.issue("bob", ["get_ticket"]))
    assert not r.is_error and "T-201" in text(r)
    r = call(url, "get_ticket", {"ticket_id": "T-201"}, "Bearer " + tokens.issue("alice", ["get_ticket"]))
    assert r.is_error and "not found" in text(r)


@pytest.mark.parametrize("header", [None, "", "Bearer", "Basic abc", "Bearer garbage"])
def test_missing_or_malformed_authorization_is_denied(url, header):
    r = call(url, "get_ticket", {"ticket_id": "T-102"}, header)
    assert r.is_error and "Access denied." in text(r)


def test_the_servers_own_environment_token_is_never_used_over_http(url):
    r = call(url, "get_ticket", {"ticket_id": "T-102"})  # no header, but the server env has alice's token
    assert r.is_error and "Access denied." in text(r)
