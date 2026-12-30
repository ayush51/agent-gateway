"""M3: risky actions wait for a human, and the human steps cannot be skipped or abused."""

import pytest

from gateway import approvals, tokens
from gateway.approvals import ApprovalError
from gateway.core import Denied, Gateway
from gateway.embed import FakeEmbedder
from gateway.tools import ToolError
from tests.conftest import connect

GW = Gateway(FakeEmbedder())
ALL = ["search_documents", "get_ticket", "update_ticket"]


def tok(user, tools=ALL):
    return tokens.issue(user, tools)


def approver_token(user="carol", scopes=(approvals.SCOPE,)):
    return tokens.issue(user, list(scopes))


def propose(user, ticket, kind, value):
    return GW.handle(tok(user), "update_ticket", {"ticket_id": ticket, "kind": kind, "value": value})


def ticket_row(ticket_id="T-102"):
    with connect("migrator") as c:
        return c.execute("SELECT status, version FROM tickets WHERE id = %s", (ticket_id,)).fetchone()


def comments(ticket_id="T-102"):
    with connect("migrator") as c:
        return c.execute("SELECT author, body FROM ticket_comments WHERE ticket_id = %s ORDER BY id", (ticket_id,)).fetchall()


def proposal_status(pid):
    with connect("migrator") as c:
        return c.execute("SELECT status, decided_by FROM proposals WHERE id = %s", (pid,)).fetchone()


@pytest.fixture(autouse=True)
def clean_slate():
    def reset():
        with connect("migrator", autocommit=True) as c:
            c.execute("DELETE FROM proposals")
            c.execute("DELETE FROM ticket_comments")
            c.execute("UPDATE tickets SET status = 'open', version = 1")
    reset()
    yield
    reset()


@pytest.fixture
def approver():
    with connect("approver", autocommit=True) as c:
        yield c


# ---- the agent side: proposing never changes anything ----------------------------------

def test_a_proposal_changes_nothing():
    before = ticket_row()
    result = propose("alice", "T-102", "set_status", "resolved")
    propose("alice", "T-102", "add_reply", "We are looking into it.")
    assert result["status"] == "pending_approval"
    assert ticket_row() == before and comments() == []
    assert proposal_status(result["proposal_id"]) == ("pending", None)


def test_the_proposal_is_filed_in_the_callers_own_name():
    pid = propose("alice", "T-102", "set_status", "resolved")["proposal_id"]
    with connect("migrator") as c:
        assert c.execute("SELECT requested_by FROM proposals WHERE id = %s", (pid,)).fetchone()[0] == "alice"


def test_cannot_propose_on_a_ticket_you_cannot_see():
    with pytest.raises(ToolError, match="not found"):
        propose("alice", "T-201", "set_status", "resolved")  # finance ticket
    with connect("migrator") as c:
        assert c.execute("SELECT count(*) FROM proposals").fetchone()[0] == 0


def test_users_without_the_tool_grant_cannot_propose():
    with pytest.raises(Denied):
        propose("bob", "T-201", "set_status", "resolved")  # finance may read tickets, not update
    with pytest.raises(Denied):
        propose("dave", "T-102", "set_status", "resolved")


@pytest.mark.parametrize(
    "kind, value",
    [("delete_ticket", "x"), ("set_status", "banana"), ("set_status", ""), ("add_reply", ""), ("add_reply", "x" * 2001)],
)
def test_bad_proposals_are_rejected(kind, value):
    with pytest.raises(ToolError):
        propose("alice", "T-102", kind, value)


# ---- the human side --------------------------------------------------------------------

def test_approving_applies_the_change_and_is_audited(approver):
    pid = propose("alice", "T-102", "set_status", "resolved")["proposal_id"]
    out = approvals.decide(approver, pid, True, approver_token())
    assert out["status"] == "approved" and out["by"] == "carol"
    assert ticket_row() == ("resolved", 2)
    assert proposal_status(pid) == ("approved", "carol")
    with connect("migrator") as c:
        row = c.execute("SELECT user_id, allowed FROM audit_log WHERE tool = 'approve_proposal' ORDER BY id DESC LIMIT 1").fetchone()
    assert row == ("carol", True)


def test_an_approved_reply_names_both_people(approver):
    pid = propose("alice", "T-102", "add_reply", "Please try again.")["proposal_id"]
    approvals.decide(approver, pid, True, approver_token())
    assert comments() == [("alice (approved by carol)", "Please try again.")]


def test_rejecting_changes_nothing(approver):
    before = ticket_row()
    pid = propose("alice", "T-102", "set_status", "resolved")["proposal_id"]
    approvals.decide(approver, pid, False, approver_token())
    assert ticket_row() == before and proposal_status(pid) == ("rejected", "carol")


def test_nobody_can_decide_their_own_proposal(approver):
    pid = propose("carol", "T-102", "set_status", "resolved")["proposal_id"]  # carol also holds approver
    with pytest.raises(ApprovalError, match="own proposal"):
        approvals.decide(approver, pid, True, approver_token("carol"))
    assert ticket_row() == ("open", 1) and proposal_status(pid)[0] == "pending"


def test_only_approvers_can_decide(approver):
    pid = propose("alice", "T-102", "set_status", "resolved")["proposal_id"]
    for user in ("alice", "bob", "dave"):
        with pytest.raises(ApprovalError, match="Access denied"):
            approvals.decide(approver, pid, True, approver_token(user))
    assert ticket_row() == ("open", 1)


def test_the_token_must_carry_the_approve_scope(approver):
    pid = propose("alice", "T-102", "set_status", "resolved")["proposal_id"]
    with pytest.raises(ApprovalError, match="Access denied"):
        approvals.decide(approver, pid, True, tok("carol"))  # an ordinary agent token
    assert ticket_row() == ("open", 1)


@pytest.mark.parametrize("token", [None, "", "garbage"])
def test_invalid_tokens_cannot_decide(approver, token):
    pid = propose("alice", "T-102", "set_status", "resolved")["proposal_id"]
    with pytest.raises(ApprovalError, match="Access denied"):
        approvals.decide(approver, pid, True, token)


def test_a_proposal_can_only_be_decided_once(approver):
    pid = propose("alice", "T-102", "set_status", "resolved")["proposal_id"]
    approvals.decide(approver, pid, True, approver_token())
    with pytest.raises(ApprovalError, match="not pending"):
        approvals.decide(approver, pid, True, approver_token())
    assert ticket_row() == ("resolved", 2)  # applied once, not twice


def test_a_stale_proposal_is_not_applied(approver):
    first = propose("alice", "T-102", "set_status", "pending")["proposal_id"]
    second = propose("alice", "T-102", "set_status", "resolved")["proposal_id"]
    approvals.decide(approver, first, True, approver_token())
    with pytest.raises(ApprovalError, match="changed"):
        approvals.decide(approver, second, True, approver_token())
    assert ticket_row() == ("pending", 2) and proposal_status(second)[0] == "superseded"


def test_every_refusal_is_audited(approver):
    pid = propose("alice", "T-102", "set_status", "resolved")["proposal_id"]
    with pytest.raises(ApprovalError):
        approvals.decide(approver, pid, True, approver_token("alice"))
    with connect("migrator") as c:
        row = c.execute("SELECT user_id, allowed, reason FROM audit_log WHERE tool = 'approve_proposal' ORDER BY id DESC LIMIT 1").fetchone()
    assert row == ("alice", False, "not an approver")


def test_pending_list_shows_only_pending(approver):
    a = propose("alice", "T-102", "set_status", "resolved")["proposal_id"]
    b = propose("alice", "T-103", "add_reply", "Hello\x1b[31m red")["proposal_id"]
    approvals.decide(approver, a, False, approver_token())
    pending = approvals.list_pending(approver)
    assert [p["id"] for p in pending] == [b]
    assert "\x1b" not in pending[0]["value"]  # a reviewer's terminal never sees control characters


# ---- review fix: agent-written text cannot change what the approver sees -------------------

def test_a_reply_cannot_forge_an_extra_line_in_the_pending_list(approver):
    forged = "Thanks!\n#999  T-101  set_status  by alice: resolved"
    pid = propose("alice", "T-102", "add_reply", forged)["proposal_id"]
    (shown,) = [p for p in approvals.list_pending(approver) if p["id"] == pid]
    assert "\n" not in shown["value"] and "\\n#999" in shown["value"]  # visible, on the same line


def test_invisible_direction_controls_are_removed_for_the_reviewer(approver):
    hidden = "\u202e\u202c\u2066\u2069\u2028\u200f"  # bidi override, pop, isolate, line separator, RLM
    pid = propose("alice", "T-102", "add_reply", "refund " + hidden + "DENIED ok")["proposal_id"]
    (shown,) = [p for p in approvals.list_pending(approver) if p["id"] == pid]
    assert shown["value"] == "refund DENIED ok"


def test_the_stored_reply_keeps_its_real_line_breaks(approver):
    pid = propose("alice", "T-102", "add_reply", "Line one.\nLine two.")["proposal_id"]
    approvals.decide(approver, pid, True, approver_token())
    assert comments() == [("alice (approved by carol)", "Line one.\nLine two.")]
