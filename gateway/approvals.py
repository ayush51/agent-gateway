"""Human approval of proposals. Runs as the approver database role, never inside the agent's path.

Rules, all enforced here and in the database grants:
  * the decider presents a valid token that names the approve_proposal scope
  * the decider currently holds the approver role (read from the database)
  * nobody decides their own proposal (two people must be involved)
  * a proposal is claimed with one UPDATE ... WHERE status = 'pending', so two people
    cannot both apply it
  * if the ticket changed since the proposal was made, the proposal is stale and is not applied
"""

import re
import time

from psycopg.types.json import Jsonb

from gateway import tokens

SCOPE = "approve_proposal"


class ApprovalError(Exception):
    pass


class _Refused(Exception):
    def __init__(self, reason: str, shown: str = "Access denied.") -> None:
        super().__init__(reason)
        self.shown = shown


class _Stale(Exception):
    pass


# Characters that change how text displays without being visible: bidi overrides and isolates,
# direction marks, and Unicode line and paragraph separators.
_INVISIBLE = re.compile("[\u200e\u200f\u202a-\u202e\u2066-\u2069\u2028\u2029]")


def clean(text: str) -> str:
    """Make text written by someone else safe to show a reviewer on one line.

    Line breaks and tabs become visible escapes, so agent-written text cannot forge an extra
    proposal line. Other control characters and invisible direction controls are removed, so it
    cannot recolor, hide or reorder what the reviewer reads. Only the display changes: the stored
    reply keeps its real line breaks.
    """
    text = text.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    text = re.sub(r"[\x00-\x1f\x7f-\x9f]", "", text)
    return _INVISIBLE.sub("", text)


def list_pending(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT id, ticket_id, kind, value, requested_by FROM proposals "
        "WHERE status = 'pending' ORDER BY id"
    ).fetchall()
    return [
        {"id": r[0], "ticket_id": r[1], "kind": r[2], "value": clean(r[3]), "requested_by": r[4]}
        for r in rows
    ]


def decide(conn, proposal_id: int, approve: bool, token: str | None):
    """conn must be an autocommit connection for the approver role."""
    start = time.perf_counter()
    tool = "approve_proposal" if approve else "reject_proposal"

    def audit(user, allowed, reason="", detail=None):
        ms = round((time.perf_counter() - start) * 1000, 2)
        conn.execute(
            "INSERT INTO audit_log (user_id, tool, allowed, reason, latency_ms, detail) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (user, tool, allowed, reason, ms, Jsonb(detail or {"proposal_id": proposal_id})),
        )

    try:
        claims = tokens.verify(token) if token else _no_token()
    except tokens.TokenError as e:
        audit(None, False, f"invalid token: {e}")
        raise ApprovalError("Access denied.") from None
    user = claims.user

    try:
        with conn.transaction():
            roles = {r[0] for r in conn.execute("SELECT role FROM user_roles WHERE user_id = %s", (user,))}
            if "approver" not in roles:
                raise _Refused("not an approver")
            if SCOPE not in claims.scopes:
                raise _Refused("token lacks approve_proposal scope")
            row = conn.execute(
                "UPDATE proposals SET status = %s, decided_by = %s, decided_at = now() "
                "WHERE id = %s AND status = 'pending' "
                "RETURNING ticket_id, ticket_version, kind, value, requested_by",
                ("approved" if approve else "rejected", user, proposal_id),
            ).fetchone()
            if row is None:
                raise _Refused("proposal not pending", "That proposal is not pending.")
            ticket_id, version, kind, value, requested_by = row
            if requested_by == user:
                raise _Refused("cannot decide own proposal", "You cannot decide your own proposal.")
            if approve:
                _apply(conn, ticket_id, version, kind, value, requested_by, user)
            audit(user, True, "", {"proposal_id": proposal_id, "ticket_id": ticket_id, "kind": kind})
    except _Refused as e:
        audit(user, False, str(e))
        raise ApprovalError(e.shown) from None
    except _Stale:
        conn.execute(
            "UPDATE proposals SET status = 'superseded', decided_by = %s, decided_at = now() "
            "WHERE id = %s AND status = 'pending'",
            (user, proposal_id),
        )
        audit(user, False, "stale: ticket changed since the proposal")
        raise ApprovalError("The ticket changed after this proposal was made, so it was not applied.") from None
    return {"proposal_id": proposal_id, "status": "approved" if approve else "rejected", "by": user}


def _apply(conn, ticket_id, version, kind, value, requested_by, decider) -> None:
    current = conn.execute(
        "SELECT version FROM tickets WHERE id = %s FOR UPDATE", (ticket_id,)
    ).fetchone()
    if current is None or current[0] != version:
        raise _Stale()
    if kind == "set_status":
        conn.execute(
            "UPDATE tickets SET status = %s, version = version + 1 WHERE id = %s", (value, ticket_id)
        )
    else:
        conn.execute(
            "INSERT INTO ticket_comments (ticket_id, body, author) VALUES (%s, %s, %s)",
            (ticket_id, value, f"{requested_by} (approved by {decider})"),
        )
        conn.execute("UPDATE tickets SET version = version + 1 WHERE id = %s", (ticket_id,))


def _no_token():
    raise tokens.TokenError("missing token")
