"""M1: the database itself enforces who can read and write what, whatever the code does."""

import psycopg
import pytest

from db.seed_data import ACL, USERS, documents
from tests.conftest import as_user

DOCS = {d["id"]: d for d in documents()}


def readable_ids(conn, user_id) -> set[str]:
    as_user(conn, user_id)
    return {r[0] for r in conn.execute("SELECT id FROM documents")}


def expected_ids(user_id) -> set[str]:
    roles = set(USERS[user_id][1])
    return {i for i, d in DOCS.items() if roles & set(ACL[d["classification"]])}


def test_there_are_about_fifty_documents():
    assert len(DOCS) == 50


@pytest.mark.parametrize("user", list(USERS))
def test_each_user_sees_exactly_the_documents_their_roles_allow(db, user):
    assert readable_ids(db("gateway"), user) == expected_ids(user)


def test_users_really_differ(db):
    conn = db("gateway")
    seen = {u: readable_ids(conn, u) for u in USERS}
    assert seen["alice"] != seen["bob"] != seen["carol"]
    assert seen["dave"] == set()


def test_no_user_set_means_no_rows(db):
    conn = db("gateway")
    assert conn.execute("SELECT count(*) FROM documents").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM chunks").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM tickets").fetchone()[0] == 0


def test_hr_documents_are_unreadable_by_everyone(db):
    conn = db("gateway")
    hr = {i for i, d in DOCS.items() if d["classification"] == "hr"}
    assert hr
    for user in USERS:
        assert not hr & readable_ids(conn, user)


def test_chunks_follow_document_permissions(db):
    conn = db("gateway")
    as_user(conn, "bob")
    docs = {r[0] for r in conn.execute("SELECT DISTINCT document_id FROM chunks")}
    assert docs == expected_ids("bob")


def test_tickets_are_filtered_by_acl(db):
    conn = db("gateway")
    as_user(conn, "bob")
    ids = {r[0] for r in conn.execute("SELECT id FROM tickets")}
    assert ids == {"T-101", "T-201", "T-202", "T-203", "T-204"}
    as_user(conn, "dave")
    assert conn.execute("SELECT count(*) FROM tickets").fetchone()[0] == 0


@pytest.mark.parametrize(
    "role, sql",
    [
        ("gateway", "INSERT INTO documents VALUES ('X', 'x', 'x', 'public')"),
        ("gateway", "UPDATE documents SET body = 'changed'"),
        ("gateway", "DELETE FROM documents"),
        ("gateway", "UPDATE tickets SET status = 'resolved'"),
        ("gateway", "INSERT INTO ticket_comments (ticket_id, body, author) VALUES ('T-101', 'x', 'x')"),
        ("gateway", "INSERT INTO document_acl VALUES ('DOC-001', 'finance')"),
        ("gateway", "INSERT INTO user_roles VALUES ('dave', 'finance')"),
        ("gateway", "UPDATE audit_log SET allowed = true"),
        ("gateway", "DELETE FROM audit_log"),
        ("gateway", "TRUNCATE audit_log"),
        ("gateway", "SELECT * FROM jobs"),
        ("worker", "SELECT * FROM audit_log"),
        ("worker", "UPDATE tickets SET status = 'resolved'"),
        ("approver", "INSERT INTO documents VALUES ('X', 'x', 'x', 'public')"),
        ("approver", "UPDATE tickets SET subject = 'changed'"),
        ("admin", "SELECT * FROM chunks"),
        ("admin", "UPDATE documents SET body = 'changed'"),
        ("dashboard_ro", "SELECT * FROM documents"),
        ("dashboard_ro", "INSERT INTO audit_log (tool, allowed) VALUES ('x', true)"),
    ],
)
def test_roles_cannot_do_what_they_were_not_granted(db, role, sql):
    conn = db(role)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(sql)


def test_audit_log_is_append_only_even_for_the_owner(db):
    conn = db("migrator")
    conn.execute("INSERT INTO audit_log (tool, allowed) VALUES ('test', true)")
    conn.commit()  # a committed row exists, so the row-level triggers have something to fire on
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        conn.execute("UPDATE audit_log SET allowed = false")
    conn.rollback()
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        conn.execute("DELETE FROM audit_log")
    conn.rollback()
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        conn.execute("TRUNCATE audit_log")


def test_gateway_can_append_to_audit_and_dashboard_can_read_it(db):
    gw = db("gateway")
    gw.execute("INSERT INTO audit_log (tool, allowed, user_id) VALUES ('probe', false, 'alice')")
    gw.commit()
    dash = db("dashboard_ro")
    assert dash.execute("SELECT count(*) FROM audit_log WHERE tool = 'probe'").fetchone()[0] >= 1


def test_a_proposal_must_be_in_the_callers_own_name(db):
    conn = db("gateway")
    as_user(conn, "alice")
    sql = (
        "INSERT INTO proposals (ticket_id, ticket_version, kind, value, requested_by) "
        "VALUES ('T-102', 1, 'set_status', 'resolved', %s)"
    )
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(sql, ("carol",))
    conn.rollback()
    as_user(conn, "alice")
    conn.execute(sql, ("alice",))  # her own name is fine
    conn.rollback()
