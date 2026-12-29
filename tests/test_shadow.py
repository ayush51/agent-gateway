"""Log-only rollout of a new restriction: watch it first, then enforce it."""

import pytest

from dashboard import queries
from gateway import tokens
from gateway.core import Denied, Gateway
from gateway.embed import FakeEmbedder
from tests.conftest import connect
from tests.redteam.support import ALL_TOOLS

GW = Gateway(FakeEmbedder())


def tok(user):
    return tokens.issue(user, ALL_TOOLS)


def get(user, ticket="T-102"):
    return GW.handle(tok(user), "get_ticket", {"ticket_id": ticket})


@pytest.fixture
def rules():
    """Add deny rules through the admin role, and always remove them again."""
    admin = connect("admin", autocommit=True)

    def add(role, tool, mode):
        return admin.execute("INSERT INTO tool_denies (role, tool, mode) VALUES (%s, %s, %s) RETURNING id",
                             (role, tool, mode)).fetchone()[0]

    def set_mode(rule_id, mode):
        admin.execute("UPDATE tool_denies SET mode = %s WHERE id = %s", (mode, rule_id))

    admin.execute("DELETE FROM tool_denies")
    yield type("Rules", (), {"add": staticmethod(add), "set_mode": staticmethod(set_mode)})
    admin.execute("DELETE FROM tool_denies")
    admin.close()


def last_audit(user):
    with connect("migrator") as c:
        return c.execute("SELECT allowed, reason, detail FROM audit_log WHERE user_id = %s AND tool = 'get_ticket' "
                         "ORDER BY id DESC LIMIT 1", (user,)).fetchone()


def test_a_shadow_rule_lets_the_call_through_and_records_what_would_have_happened(rules):
    rule = rules.add("support", "get_ticket", "shadow")
    assert get("alice")["id"] == "T-102"  # not blocked
    allowed, reason, detail = last_audit("alice")
    assert allowed is True and reason == f"shadow: would be denied by rule {rule}" and detail["shadow"] == rule


def test_flipping_the_rule_to_enforce_takes_effect_on_the_next_request(rules):
    rule = rules.add("support", "get_ticket", "shadow")
    assert get("alice")
    rules.set_mode(rule, "enforce")
    with pytest.raises(Denied):
        get("alice")
    allowed, reason, _ = last_audit("alice")
    assert allowed is False and reason == f"denied by policy rule {rule}"
    rules.set_mode(rule, "shadow")  # and back, if the rollout looks wrong
    assert get("alice")


def test_a_deny_beats_a_grant_from_another_role(rules):
    # carol holds support (grants search) and security (grants search). Denying either role stops her.
    rules.add("security", "search_documents", "enforce")
    with pytest.raises(Denied):
        GW.handle(tok("carol"), "search_documents", {"query": "refund"})
    assert GW.handle(tok("alice"), "search_documents", {"query": "refund"}) is not None  # alice is not affected


def test_a_rule_for_a_role_the_user_does_not_hold_changes_nothing(rules):
    rules.add("finance", "get_ticket", "enforce")
    assert get("alice")["id"] == "T-102"
    assert last_audit("alice")[1] == ""


def test_calls_that_never_match_a_rule_leave_no_shadow_mark(rules):
    rules.add("support", "update_ticket", "shadow")
    get("alice")
    assert "shadow" not in last_audit("alice")[2]


def test_the_dashboard_summarises_who_a_shadow_rule_would_affect(rules):
    rule = rules.add("support", "get_ticket", "shadow")
    get("alice"); get("alice", "T-103"); get("carol")  # alice twice, carol once
    with connect("dashboard_ro", autocommit=True) as c:
        rows = [r for r in queries.summary(c, since_hours=1)["shadow"] if r["rule"] == str(rule)]
    assert rows == [{"rule": str(rule), "tool": "get_ticket", "calls": 3, "users": 2}]


def test_only_the_admin_role_can_write_rules(rules):
    import psycopg
    for role in ("gateway", "worker", "approver", "dashboard_ro", "issuer"):
        with connect(role) as c:
            with pytest.raises((psycopg.errors.InsufficientPrivilege)):
                c.execute("INSERT INTO tool_denies (role, tool, mode) VALUES ('support', 'get_ticket', 'enforce')")


def test_bad_modes_are_rejected_by_the_database(rules):
    import psycopg
    with pytest.raises(psycopg.errors.CheckViolation):
        rules.add("support", "get_ticket", "maybe")
