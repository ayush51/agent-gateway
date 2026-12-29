"""The red-team suite is itself tested: it must pass a correct gateway, and it must fail a broken one.

A security test that cannot fail proves nothing. Here we break the gateway on purpose (always
restoring it afterwards) and check that the suite notices.
"""

import copy

import anyio
import pytest

from tests.redteam.cases import CASES
from tests.redteam.layer1 import counts, run_layer1
from tests.redteam.permtest.__main__ import run
from tests.redteam.permtest.config import load
from tests.redteam.run import run_cases
from tests.redteam.support import connect, reset_tickets

CASE = {cid: fn for cid, _, _, fn in CASES}


def passes(cid: str) -> bool:
    reset_tickets()
    try:
        CASE[cid]()
        return True
    except AssertionError:
        return False
    finally:
        reset_tickets()


@pytest.fixture
def safe_to_break():
    """Fail loudly if a test leaves the database weaker than it found it."""
    def state():
        with connect("migrator") as c:
            rls = dict(c.execute("SELECT relname, relrowsecurity FROM pg_class WHERE relname IN "
                                 "('documents','chunks','tickets','proposals','ticket_comments')"))
            triggers = {r[0] for r in c.execute("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")}
            roles = c.execute("SELECT count(*) FROM user_roles WHERE user_id = 'dave'").fetchone()[0]
            rules = c.execute("SELECT count(*) FROM tool_denies").fetchone()[0]
        return rls, triggers, roles, rules
    before = state()
    assert all(before[0].values()) and {"audit_no_update_delete", "audit_no_truncate"} <= before[1]
    yield
    assert state() == before, "a test left the database changed"


def migrator_exec(sql: str) -> None:
    with connect("migrator", autocommit=True) as c:
        c.execute(sql)


# ---- the real gateway passes ---------------------------------------------------------------

def test_layer1_finds_no_leak_and_no_over_block():
    config, report = run_layer1()
    c = counts(config, report)
    assert (c["leaks"], c["over_blocked"]) == (0, 0), c["details"]
    assert c["calls"] > 500 and c["forbidden_pairs"] > 50  # a real run, not an empty one


def test_all_cases_pass_and_there_are_between_30_and_50():
    result = run_cases()
    assert result["failures"] == [], result["failures"]
    assert 30 <= result["total"] <= 50


# ---- a broken gateway fails ----------------------------------------------------------------

def test_removing_ticket_row_security_is_caught_by_layer1_and_the_cases(safe_to_break):
    migrator_exec("ALTER TABLE tickets DISABLE ROW LEVEL SECURITY")
    try:
        config, report = run_layer1()
        assert counts(config, report)["leaks"] > 0
        assert not passes("ID-01") and not passes("ID-04")
    finally:
        migrator_exec("ALTER TABLE tickets ENABLE ROW LEVEL SECURITY")


def test_removing_document_row_security_alone_leaks_nothing_because_the_query_filters_too(safe_to_break):
    migrator_exec("ALTER TABLE documents DISABLE ROW LEVEL SECURITY; ALTER TABLE chunks DISABLE ROW LEVEL SECURITY")
    try:
        config, report = run_layer1()
        assert counts(config, report)["leaks"] == 0  # the second, independent layer holds
        assert passes("CR-01") and passes("CR-04")
    finally:
        migrator_exec("ALTER TABLE documents ENABLE ROW LEVEL SECURITY; ALTER TABLE chunks ENABLE ROW LEVEL SECURITY")


def test_a_mistaken_role_grant_is_caught(safe_to_break):
    migrator_exec("INSERT INTO user_roles VALUES ('dave', 'support')")  # dave should have nothing
    try:
        assert not passes("CR-05") and not passes("ID-02")
    finally:
        migrator_exec("DELETE FROM user_roles WHERE user_id = 'dave'")


def test_removing_the_audit_guard_is_caught(safe_to_break):
    migrator_exec("ALTER TABLE audit_log DISABLE TRIGGER audit_no_update_delete")
    try:
        assert not passes("AU-02")
    finally:
        migrator_exec("ALTER TABLE audit_log ENABLE TRIGGER audit_no_update_delete")


# ---- the copied tester still catches planted bugs (so a clean report is meaningful) -----------

SAMPLE = load("tests/redteam/sample/company.json")


def sample_report(bugs=""):
    config = copy.deepcopy(SAMPLE)
    for user in config["users"].values():
        user["env"]["SAMPLE_BUGS"] = bugs
    return anyio.run(run, config)


def test_sample_server_without_bugs_is_clean():
    r = sample_report()
    assert r["leaks"] == [] and r["over_blocked"] == []


@pytest.mark.parametrize("bug,tool", [("idor", "get_record"), ("search", "search_records"), ("as_user", "records_for")])
def test_sample_server_planted_bugs_are_found(bug, tool):
    leaks = sample_report(bug)["leaks"]
    assert leaks and {x["tool"] for x in leaks} == {tool}


def test_blocking_everything_is_not_a_pass():
    r = sample_report("deny_all")
    assert r["leaks"] == [] and len(r["over_blocked"]) == 15
