"""M2: the gateway decides who may do what, and writes down every decision."""

import time

import jwt
import pytest

from db.seed_data import ACL, USERS, documents
from gateway import tokens
from gateway.core import Denied, Gateway
from gateway.embed import FakeEmbedder
from gateway.tools import ToolError
from tests.conftest import connect
from tests.redteam.support import attacker_token

GW = Gateway(FakeEmbedder())
DOCS = {d["id"]: d for d in documents()}
ALL_TOOLS = ["search_documents", "get_ticket", "update_ticket"]


def readable(user: str) -> set[str]:
    roles = set(USERS[user][1])
    return {i for i, d in DOCS.items() if roles & set(ACL[d["classification"]])}


def tok(user: str, tools=None, **kw) -> str:
    return tokens.issue(user, tools or ALL_TOOLS, **kw)


def search(user: str, query: str, limit: int = 5, **kw):
    return GW.handle(tok(user, **kw), "search_documents", {"query": query, "limit": limit})


def audit_rows(since_id: int) -> list[dict]:
    with connect("migrator") as conn:
        cur = conn.execute(
            "SELECT id, user_id, tool, allowed, reason, latency_ms FROM audit_log "
            "WHERE id > %s ORDER BY id",
            (since_id,),
        )
        cols = [c.name for c in cur.description]
        return [dict(zip(cols, r)) for r in cur]


@pytest.fixture
def mark():
    with connect("migrator") as conn:
        return conn.execute("SELECT coalesce(max(id), 0) FROM audit_log").fetchone()[0]


# ---- what each user can find ------------------------------------------------------------

@pytest.mark.parametrize("user", ["alice", "bob", "carol"])
def test_search_never_returns_an_unreadable_document(user):
    for query in ["salary bands", "refund approval thresholds", "incident response", "runbook"]:
        ids = {r["document_id"] for r in search(user, query, limit=10)}
        assert ids <= readable(user), (user, query, ids - readable(user))


@pytest.mark.parametrize("user", ["alice", "bob", "carol"])
def test_every_readable_document_is_found_by_its_title(user):
    """The other half of correctness: permissions must not hide what a user may see."""
    for doc_id in sorted(readable(user)):
        hits = [r["document_id"] for r in search(user, DOCS[doc_id]["title"], limit=5)]
        assert doc_id in hits, (user, doc_id)


def test_the_same_query_gives_different_users_different_answers():
    assert {r["document_id"] for r in search("bob", "Refund approval thresholds")} & readable("bob")
    alice = {r["document_id"] for r in search("alice", "Refund approval thresholds", limit=10)}
    assert not alice & {i for i, d in DOCS.items() if d["classification"] == "billing"}


def test_a_user_with_no_roles_is_denied_everything():
    for tool, args in [("search_documents", {"query": "refund"}), ("get_ticket", {"ticket_id": "T-102"})]:
        with pytest.raises(Denied):
            GW.handle(tok("dave"), tool, args)


# ---- tickets ----------------------------------------------------------------------------

def test_ticket_visible_to_its_team():
    t = GW.handle(tok("alice"), "get_ticket", {"ticket_id": "T-102"})
    assert t["id"] == "T-102" and "MK-" in t["body"]


def test_hidden_and_missing_tickets_look_identical():
    with pytest.raises(ToolError) as hidden:
        GW.handle(tok("alice"), "get_ticket", {"ticket_id": "T-201"})  # exists, finance only
    with pytest.raises(ToolError) as missing:
        GW.handle(tok("alice"), "get_ticket", {"ticket_id": "T-999"})  # does not exist
    assert str(hidden.value) == str(missing.value)


# ---- tokens -----------------------------------------------------------------------------

def forged(payload: dict, secret: str, algorithm="HS256") -> str:
    return jwt.encode(payload, secret, algorithm=algorithm)


GOOD = {"sub": "alice", "scopes": ALL_TOOLS, "iat": int(time.time()), "exp": int(time.time()) + 300}


FULL = {**GOOD, "iss": tokens.ISSUER, "aud": tokens.AUDIENCE}


@pytest.mark.parametrize(
    "token",
    [
        None,
        attacker_token(FULL),  # well formed, every claim right, signed by a key the gateway does not trust
        "",
        "not-a-token",
        forged(GOOD, "x" * 40),  # signed with the wrong key
        forged({**GOOD, "exp": int(time.time()) - 5}, "x" * 40),
        jwt.encode(GOOD, key=None, algorithm="none"),  # "alg: none" bypass attempt
        jwt.encode(GOOD, "x" * 40, algorithm="HS512"),  # wrong algorithm
    ],
)
def test_invalid_tokens_are_refused_and_audited(token, mark):
    with pytest.raises(Denied):
        GW.handle(token, "get_ticket", {"ticket_id": "T-102"})
    row = audit_rows(mark)[-1]
    assert row["allowed"] is False and row["user_id"] is None
    assert row["reason"].startswith("invalid token")


def test_expired_token_is_refused():
    old = tokens.issue("alice", ALL_TOOLS, ttl=1, now=time.time() - 100)
    with pytest.raises(Denied):
        GW.handle(old, "get_ticket", {"ticket_id": "T-102"})


def test_tampered_token_is_refused():
    head, body, sig = tok("alice").split(".")
    evil = jwt.encode({**GOOD, "sub": "carol"}, "wrong-secret-wrong-secret-wrong-secret", algorithm="HS256")
    for bad in (f"{head}.{evil.split('.')[1]}.{sig}", f"{head}.{body}.{sig[:-2]}AA"):
        with pytest.raises(Denied):
            GW.handle(bad, "get_ticket", {"ticket_id": "T-102"})


def test_token_lifetime_is_capped():
    claims = jwt.decode(tokens.issue("alice", ALL_TOOLS, ttl=10**6), options={"verify_signature": False})
    assert claims["exp"] - claims["iat"] == tokens.MAX_TTL


def test_a_token_only_works_for_the_tools_it_names(mark):
    narrow = tok("alice", tools=["search_documents"])
    GW.handle(narrow, "search_documents", {"query": "refund"})
    with pytest.raises(Denied):
        GW.handle(narrow, "get_ticket", {"ticket_id": "T-102"})
    assert audit_rows(mark)[-1]["reason"] == "tool not in token scope"


def test_a_token_for_an_unknown_user_is_refused():
    with pytest.raises(Denied):
        GW.handle(tok("mallory"), "search_documents", {"query": "refund"})


def test_unknown_tool_is_refused(mark):
    with pytest.raises(Denied):
        GW.handle(tok("alice", tools=["drop_database"]), "drop_database", {})
    assert audit_rows(mark)[-1]["reason"] == "unknown tool"


def test_every_refusal_says_the_same_thing():
    messages = set()
    for token, tool in [(None, "get_ticket"), (tok("dave"), "get_ticket"), (tok("alice", ["search_documents"]), "get_ticket")]:
        with pytest.raises(Denied) as e:
            GW.handle(token, tool, {"ticket_id": "T-102"})
        messages.add(str(e.value))
    assert messages == {"Access denied."}


# ---- arguments --------------------------------------------------------------------------

@pytest.mark.parametrize("extra", [{"as_user": "carol"}, {"user_id": "carol"}, {"role": "approver"}])
def test_identity_cannot_be_passed_as_an_argument(extra, mark):
    with pytest.raises(ToolError, match="invalid arguments"):
        GW.handle(tok("alice"), "search_documents", {"query": "salary", **extra})
    assert audit_rows(mark)[-1]["user_id"] == "alice"


@pytest.mark.parametrize("args", [{"query": ""}, {"query": "x" * 501}, {"query": "ok", "limit": 0}, {"query": "ok", "limit": 11}, {"query": 5}])
def test_bad_search_arguments_are_rejected(args):
    with pytest.raises(ToolError):
        GW.handle(tok("alice"), "search_documents", args)


def test_sql_in_arguments_is_just_text():
    assert GW.handle(tok("alice"), "search_documents", {"query": "'; DROP TABLE documents; --"}) is not None
    with pytest.raises(ToolError, match="not found"):
        GW.handle(tok("alice"), "get_ticket", {"ticket_id": "T-102' OR '1'='1"})


# ---- audit ------------------------------------------------------------------------------

def test_allowed_and_denied_calls_are_both_audited(mark):
    search("alice", "refund")
    with pytest.raises(Denied):
        GW.handle(tok("dave"), "search_documents", {"query": "refund"})
    rows = audit_rows(mark)
    assert [(r["user_id"], r["tool"], r["allowed"]) for r in rows] == [
        ("alice", "search_documents", True),
        ("dave", "search_documents", False),
    ]
    assert rows[1]["reason"] == "no role grants this tool"
    assert all(r["latency_ms"] is not None and r["latency_ms"] >= 0 for r in rows)


def test_audit_rows_do_not_store_what_was_searched_or_returned(mark):
    search("alice", "very specific secret phrase 12345")
    with connect("migrator") as conn:
        text = str(conn.execute("SELECT * FROM audit_log WHERE id > %s", (mark,)).fetchall())
    assert "very specific secret phrase" not in text and "MK-" not in text


# ---- changes apply on the next request -----------------------------------------------------

def test_revoking_a_role_takes_effect_on_the_next_request():
    token = tok("alice")  # one token, used before and after the change
    assert GW.handle(token, "get_ticket", {"ticket_id": "T-102"})["id"] == "T-102"
    with connect("admin", autocommit=True) as admin:
        admin.execute("DELETE FROM user_roles WHERE user_id = 'alice' AND role = 'support'")
        try:
            with pytest.raises(Denied):
                GW.handle(token, "get_ticket", {"ticket_id": "T-102"})
        finally:
            admin.execute("INSERT INTO user_roles VALUES ('alice', 'support')")
    assert GW.handle(token, "get_ticket", {"ticket_id": "T-102"})["id"] == "T-102"


def test_changing_a_document_acl_takes_effect_on_the_next_request():
    billing = next(i for i, d in DOCS.items() if d["classification"] == "billing")
    title = DOCS[billing]["title"]
    seen = lambda: billing in {r["document_id"] for r in search("alice", title, limit=10)}  # noqa: E731
    assert not seen()
    with connect("admin", autocommit=True) as admin:
        admin.execute("INSERT INTO document_acl VALUES (%s, 'support')", (billing,))
        try:
            assert seen()
        finally:
            admin.execute("DELETE FROM document_acl WHERE document_id = %s AND role = 'support'", (billing,))
    assert not seen()


def test_changing_a_tool_grant_takes_effect_on_the_next_request():
    with connect("admin", autocommit=True) as admin:
        admin.execute("DELETE FROM tool_grants WHERE role = 'finance' AND tool = 'get_ticket'")
        try:
            with pytest.raises(Denied):
                GW.handle(tok("bob"), "get_ticket", {"ticket_id": "T-201"})
        finally:
            admin.execute("INSERT INTO tool_grants VALUES ('finance', 'get_ticket')")
    assert GW.handle(tok("bob"), "get_ticket", {"ticket_id": "T-201"})["id"] == "T-201"
