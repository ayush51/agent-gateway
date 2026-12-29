"""The audit dashboard is read-only, takes untrusted filters safely, and never builds HTML from data."""

import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from dashboard import queries
from tests.conftest import connect
from tests.redteam.support import call, raw, search


@pytest.fixture(scope="module", autouse=True)
def some_traffic():
    search("alice", "refund")
    call("alice", "get_ticket", {"ticket_id": "T-102"})
    call("dave", "get_ticket", {"ticket_id": "T-102"})
    raw(None, "get_ticket", {"ticket_id": "T-102"})


@pytest.fixture
def conn():
    with connect("dashboard_ro", autocommit=True) as c:
        yield c


def test_summary_counts_calls_and_explains_denials(conn):
    s = queries.summary(conn)
    assert s["calls"] == s["allowed"] + s["denied"] and s["denied"] > 0
    assert {t["tool"] for t in s["tools"]} >= {"search_documents", "get_ticket"}
    assert all(t["p95_ms"] >= t["p50_ms"] >= 0 for t in s["tools"])
    assert {"no role grants this tool"} <= {r["reason"] for r in s["denial_reasons"]}


def test_summary_can_be_limited_to_recent_hours(conn):
    assert queries.summary(conn, since_hours=1)["calls"] <= queries.summary(conn)["calls"]


def test_audit_filters_combine_and_are_newest_first(conn):
    rows = queries.audit(conn, user="dave", tool="get_ticket", allowed=False, limit=5)
    assert rows and all(r["user"] == "dave" and not r["allowed"] and r["tool"] == "get_ticket" for r in rows)
    ids = [r["id"] for r in queries.audit(conn, limit=20)]
    assert ids == sorted(ids, reverse=True)


def test_requests_with_no_valid_token_are_shown_without_a_user(conn):
    assert any(r["user"] is None and r["reason"].startswith("invalid token") for r in queries.audit(conn, limit=50))


@pytest.mark.parametrize("hostile", ["x' OR '1'='1", "'; DROP TABLE audit_log; --", "%", "alice\u0000"])
def test_filters_are_parameters_not_sql(conn, hostile):
    try:
        assert queries.audit(conn, user=hostile) == []
        assert queries.audit(conn, tool=hostile) == []
    except Exception as e:  # a NUL byte may be refused by the driver, which is also safe
        assert "NUL" in str(e) or "null" in str(e).lower()
    assert queries.summary(conn)["calls"] > 0  # the table is still there


def test_row_limit_is_capped(conn):
    assert len(queries.audit(conn, limit=10**9)) <= queries.MAX_ROWS


def test_the_dashboard_role_cannot_write_or_read_content(conn):
    import psycopg
    for sql in ("INSERT INTO audit_log (tool, allowed) VALUES ('x', true)", "SELECT * FROM documents", "SELECT * FROM tickets"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql)


def test_the_page_never_builds_html_from_log_data():
    page = (pathlib.Path(__file__).parent.parent / "dashboard" / "index.html").read_text()
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert banned not in page


@pytest.fixture(scope="module")
def base_url():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-m", "dashboard.server"], env={**os.environ, "PORT": str(port)},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(300):  # up to 30 s: right after a full rebuild the machine is busy
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("dashboard did not start")
    yield f"http://127.0.0.1:{port}"
    proc.terminate()
    proc.wait(timeout=10)


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_http_endpoints(base_url):
    status, page = get(base_url + "/")
    assert status == 200 and "Agent gateway audit" in page
    status, body = get(base_url + "/api/summary")
    assert status == 200 and json.loads(body)["calls"] > 0
    status, body = get(base_url + "/api/audit?user=dave&allowed=false&limit=3")
    assert status == 200 and all(r["user"] == "dave" for r in json.loads(body))
    assert get(base_url + "/api/audit?limit=abc")[0] == 400
    assert get(base_url + "/api/summary?hours=abc")[0] == 400
