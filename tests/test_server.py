"""The MCP surface: what a client can see and do through the protocol."""

import anyio
import pytest
from mcp import Client

from gateway import tokens
from gateway.server import mcp


def call(name, args=None, token=None, monkeypatch=None):
    async def run():
        async with Client(mcp) as client:
            return await client.call_tool(name, args or {})
    if monkeypatch is not None:
        if token is None:
            monkeypatch.delenv("GATEWAY_TOKEN", raising=False)
        else:
            monkeypatch.setenv("GATEWAY_TOKEN", token)
    return anyio.run(run)


def text(result) -> str:
    return " ".join(getattr(c, "text", "") for c in result.content)


def test_server_exposes_only_the_known_tools():
    async def run():
        async with Client(mcp) as client:
            return {t.name for t in (await client.list_tools()).tools}
    # Adding a tool fails this test, which forces a deliberate review.
    assert anyio.run(run) == {"search_documents", "get_ticket", "update_ticket"}


def test_no_tool_accepts_an_identity_argument():
    async def run():
        async with Client(mcp) as client:
            return (await client.list_tools()).tools
    for tool in anyio.run(run):
        assert not {"user", "user_id", "as_user", "role"} & set(tool.input_schema["properties"])


def test_ticket_through_the_protocol(monkeypatch):
    token = tokens.issue("alice", ["get_ticket"])
    result = call("get_ticket", {"ticket_id": "T-102"}, token, monkeypatch)
    assert not result.is_error and "T-102" in text(result)


def test_denial_through_the_protocol_reveals_nothing(monkeypatch):
    result = call("get_ticket", {"ticket_id": "T-102"}, tokens.issue("dave", ["get_ticket"]), monkeypatch)
    assert result.is_error and text(result).strip().endswith("Access denied.")
    assert "role" not in text(result).lower()


def test_no_token_means_denied(monkeypatch):
    assert call("get_ticket", {"ticket_id": "T-102"}, None, monkeypatch).is_error


def test_out_of_range_limit_is_rejected_by_the_schema(monkeypatch):
    token = tokens.issue("alice", ["search_documents"])
    assert call("search_documents", {"query": "refund", "limit": 500}, token, monkeypatch).is_error


def test_in_http_mode_the_process_environment_is_never_an_identity(monkeypatch):
    import gateway.server as server
    monkeypatch.setattr(server, "_HTTP", True)
    # A token sits in the environment, and the in-process client sends no headers at all.
    result = call("get_ticket", {"ticket_id": "T-102"}, tokens.issue("alice", ["get_ticket"]), monkeypatch)
    assert result.is_error and "Access denied." in text(result)


def test_first_requests_in_parallel_share_one_pool_and_one_gateway(monkeypatch):
    import threading
    from gateway import db
    import gateway.server as server
    monkeypatch.setattr(db, "_pool", None)
    monkeypatch.setattr(server, "_gateway", None)
    pools, gateways, start = [], [], threading.Barrier(16)

    def first_request():
        start.wait()
        pools.append(id(db.pool()))
        gateways.append(id(server.gateway()))
    threads = [threading.Thread(target=first_request) for _ in range(16)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    try:
        assert len(set(pools)) == 1 and len(set(gateways)) == 1
    finally:
        db._pool.close()
