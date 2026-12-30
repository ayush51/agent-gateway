"""One structured log line per request, joinable to its audit row, with nothing sensitive in it."""

import json
import logging

import pytest

from gateway import logs, tokens
from gateway.core import Denied, Gateway
from gateway.embed import FakeEmbedder
from gateway.tools import IMPLEMENTATIONS, ToolError
from tests.conftest import connect
from tests.redteam.support import ALL_TOOLS, doc_marker, docs_of_class

GW = Gateway(FakeEmbedder())


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(json.loads(logs.JsonFormatter().format(record)))


@pytest.fixture
def lines():
    handler = Capture()
    logs.log.addHandler(handler)
    old = logs.log.level
    logs.log.setLevel(logging.INFO)
    yield handler.lines
    logs.log.removeHandler(handler)
    logs.log.setLevel(old)


def tok(user="alice", tools=None, **kw):
    return tokens.issue(user, tools or ALL_TOOLS, **kw)


def audit_detail(request_id):
    with connect("migrator") as c:
        return c.execute("SELECT user_id, tool, allowed, latency_ms, detail FROM audit_log WHERE detail->>'request_id' = %s",
                         (request_id,)).fetchall()


def test_an_allowed_call_logs_every_field_and_joins_to_its_audit_row(lines):
    GW.handle(tok(), "search_documents", {"query": "refund", "limit": 3})
    (line,) = lines
    assert line["event"] == "request" and line["outcome"] == "ok" and line["allowed"] is True
    assert (line["user"], line["tool"], line["client"]) == ("alice", "search_documents", None)
    assert isinstance(line["latency_ms"], float) and line["latency_ms"] > 0
    assert {"request_id", "cost_tokens", "cost_usd", "reason", "shadow", "ts", "level"} <= set(line)
    rows = audit_detail(line["request_id"])
    assert len(rows) == 1 and rows[0][:3] == ("alice", "search_documents", True)
    assert rows[0][3] == pytest.approx(line["latency_ms"], abs=5)


def test_every_outcome_is_logged_once_with_the_real_reason(lines):
    with pytest.raises(Denied):
        GW.handle(tok("dave"), "get_ticket", {"ticket_id": "T-102"})
    with pytest.raises(Denied):
        GW.handle(None, "get_ticket", {"ticket_id": "T-102"})
    with pytest.raises(ToolError):
        GW.handle(tok(), "get_ticket", {"ticket_id": "T-999"})
    assert [(l["outcome"], l["allowed"]) for l in lines] == [("denied", False), ("denied", False), ("tool_error", True)]
    assert lines[0]["reason"] == "no role grants this tool" and lines[0]["user"] == "dave"
    assert lines[1]["reason"] == "invalid token: missing token" and lines[1]["user"] is None
    assert len({l["request_id"] for l in lines}) == 3  # each request has its own id


def test_the_application_acting_for_the_user_is_logged(lines):
    GW.handle(tokens.issue("alice", ALL_TOOLS, client="support-agent"), "get_ticket", {"ticket_id": "T-102"})
    assert lines[0]["client"] == "support-agent"


def test_nothing_sensitive_is_ever_logged(lines):
    token = tok()
    hr_marker = doc_marker(docs_of_class("hr")[0])
    GW.handle(token, "search_documents", {"query": "a very particular phrase 4711"})
    GW.handle(token, "get_ticket", {"ticket_id": "T-102"})
    with pytest.raises(ToolError):
        GW.handle(token, "get_ticket", {"ticket_id": "T-999-needle"})
    text = json.dumps(lines)
    for secret in (token, token.split(".")[1], "4711", "T-999-needle", "password reset", "MK-", hr_marker):
        assert secret not in text, secret


def test_a_crash_logs_the_exception_type_and_never_its_message(lines, monkeypatch):
    def boom(conn, embedder, **kw):
        raise RuntimeError("row contained SECRET-VALUE-123")
    monkeypatch.setitem(IMPLEMENTATIONS, "get_ticket", boom)
    with pytest.raises(RuntimeError, match="Internal error"):
        GW.handle(tok(), "get_ticket", {"ticket_id": "T-102"})
    (line,) = lines
    assert line["level"] == "ERROR" and line["outcome"] == "error" and line["error_type"] == "RuntimeError"
    assert "SECRET-VALUE-123" not in json.dumps(line)
    rows = audit_detail(line["request_id"])
    assert rows and "SECRET-VALUE-123" not in str(rows)


def test_importing_the_library_does_not_configure_logging():
    assert logs.log.handlers == [] or all(isinstance(h, Capture) for h in logs.log.handlers)


def test_a_type_error_inside_a_tool_is_a_crash_not_the_callers_mistake(lines, monkeypatch):
    def buggy(conn, embedder, ticket_id):
        raise TypeError("unsupported argument type for adapter")
    monkeypatch.setitem(IMPLEMENTATIONS, "get_ticket", buggy)
    with pytest.raises(RuntimeError, match="Internal error"):
        GW.handle(tok(), "get_ticket", {"ticket_id": "T-102"})
    assert lines[-1]["outcome"] == "error" and lines[-1]["error_type"] == "TypeError"


def test_wrong_arguments_are_still_the_callers_mistake(lines):
    with pytest.raises(ToolError, match="invalid arguments"):
        GW.handle(tok(), "get_ticket", {"ticket_id": "T-102", "as_user": "carol"})
    assert lines[-1]["outcome"] == "tool_error"
