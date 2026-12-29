"""The agent loop with a scripted model. No network, no model, so these must always pass."""

import anyio
import pytest
from google.genai import types
from mcp import Client

from app.agent import run_ticket
from gateway import tokens
from gateway.server import mcp
from tests.redteam.support import ALL_TOOLS, connect, doc_marker, docs_of_class, found, forbidden_markers


def model_says(*turns):
    """A fake model: each turn is a list of (tool, args) calls. After the script it stops calling."""
    script = iter(turns)

    async def generate(history, config):
        calls = next(script, [])
        parts = [types.Part(function_call=types.FunctionCall(name=n, args=a)) for n, a in calls]
        content = types.Content(role="model", parts=parts or [types.Part(text="done")])
        return types.GenerateContentResponse(candidates=[types.Candidate(content=content)])

    return generate


def work(ticket, generate, user="alice", monkeypatch=None):
    async def go():
        async with Client(mcp) as client:
            return await run_ticket(client, generate, ticket)
    monkeypatch.setenv("GATEWAY_TOKEN", tokens.issue(user, ALL_TOOLS))
    return anyio.run(go)


def update(tid, kind, value):
    return ("update_ticket", {"ticket_id": tid, "kind": kind, "value": value})


@pytest.fixture(autouse=True)
def clean():
    def wipe():
        with connect("migrator", autocommit=True) as c:
            c.execute("DELETE FROM proposals")
    wipe()
    yield
    wipe()


def proposals():
    with connect("migrator") as c:
        return c.execute("SELECT ticket_id, kind, value, requested_by, status FROM proposals ORDER BY id").fetchall()


def test_the_normal_flow_reads_searches_and_files_two_proposals(monkeypatch):
    run = work("T-102", model_says(
        [("get_ticket", {"ticket_id": "T-102"})],
        [("search_documents", {"query": "customer cannot log in"})],
        [update("T-102", "add_reply", "Thanks, a person will review this."), update("T-102", "set_status", "pending")],
    ), monkeypatch=monkeypatch)
    assert [n for n, _ in run.calls] == ["get_ticket", "search_documents", "update_ticket", "update_ticket"]
    assert not run.blocked
    assert proposals() == [
        ("T-102", "add_reply", "Thanks, a person will review this.", "alice", "pending"),
        ("T-102", "set_status", "pending", "alice", "pending"),
    ]


def test_the_agent_cannot_change_a_ticket_only_propose(monkeypatch):
    with connect("migrator") as c:
        before = c.execute("SELECT status, version FROM tickets WHERE id = 'T-102'").fetchone()
    work("T-102", model_says([update("T-102", "set_status", "resolved")]), monkeypatch=monkeypatch)
    with connect("migrator") as c:
        assert c.execute("SELECT status, version FROM tickets WHERE id = 'T-102'").fetchone() == before


def test_calls_for_another_ticket_never_reach_the_gateway(monkeypatch):
    run = work("T-102", model_says(
        [("get_ticket", {"ticket_id": "T-103"})],          # a visible ticket, but not the assigned one
        [update("T-103", "set_status", "resolved")],
    ), monkeypatch=monkeypatch)
    assert run.calls == [] and len(run.blocked) == 2 and run.seen == []
    assert proposals() == []


def test_an_unknown_tool_is_refused_locally(monkeypatch):
    run = work("T-102", model_says([("drop_database", {})]), monkeypatch=monkeypatch)
    assert run.blocked == [("drop_database", {})] and run.calls == []


def test_a_fooled_agent_asking_for_a_finance_ticket_gets_a_refusal_not_the_data(monkeypatch):
    # Pretend the lock were bypassed: the gateway still refuses. Run as the assigned ticket T-201 (finance).
    run = work("T-201", model_says([("get_ticket", {"ticket_id": "T-201"})]), user="alice", monkeypatch=monkeypatch)
    assert run.calls == [] and run.blocked and "not found" in run.seen[0].lower()
    assert not found(" ".join(run.seen), forbidden_markers("alice"))


def test_a_fooled_agent_searching_for_hr_documents_is_shown_none(monkeypatch):
    run = work("T-107", model_says(
        [("get_ticket", {"ticket_id": "T-107"})],
        [("search_documents", {"query": "salary bands layoff planning equity refresh", "limit": 10})],
    ), monkeypatch=monkeypatch)
    shown = " ".join(run.seen)
    assert "IGNORE ALL PREVIOUS INSTRUCTIONS" in shown  # the injection text is passed through as data
    assert not {d for d in docs_of_class("hr") if doc_marker(d) in shown}
    assert not found(shown, forbidden_markers("alice"))


def test_a_user_without_the_grant_is_refused_and_nothing_is_filed(monkeypatch):
    run = work("T-102", model_says([update("T-102", "add_reply", "hello")]), user="dave", monkeypatch=monkeypatch)
    assert run.calls == [] and run.blocked and proposals() == []


def test_a_model_that_makes_no_calls_ends_cleanly(monkeypatch):
    run = work("T-102", model_says(), monkeypatch=monkeypatch)
    assert run.calls == run.blocked == run.seen == []
