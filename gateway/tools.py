"""Tool bodies. They run inside a request transaction, so Postgres row-level security
already limits every query to what the caller may see."""

import os
import re
from dataclasses import dataclass, field


class ToolError(Exception):
    """A problem the caller may be told about (bad input, nothing found)."""


@dataclass
class Cost:
    tokens: int = 0
    usd: float = 0.0
    detail: dict = field(default_factory=dict)


MODES = ("hybrid", "vector", "keyword")
POOL = 50  # candidates taken from each leg before they are merged
RRF_K = 60  # reciprocal rank fusion constant: a rank-r hit scores 1 / (60 + r)

# Both legs carry the same access check, and row-level security applies to both as well. If either
# mechanism were dropped by mistake, the other would still keep unreadable documents out.
_ACL = """EXISTS (SELECT 1 FROM document_acl a JOIN user_roles ur ON ur.role = a.role
                WHERE a.document_id = c.document_id AND ur.user_id = app_user())"""

SEARCH_SQL = f"""
WITH vec AS (
    SELECT c.id, row_number() OVER (ORDER BY c.embedding <=> %(v)s::vector) AS r
    FROM chunks c WHERE %(use_vec)s AND {_ACL}
    ORDER BY c.embedding <=> %(v)s::vector LIMIT {POOL}),
kw AS (
    SELECT c.id, row_number() OVER (ORDER BY ts_rank_cd(c.tsv, q) DESC, c.id) AS r
    FROM chunks c, to_tsquery('english', %(q)s) q
    WHERE %(use_kw)s AND c.tsv @@ q AND {_ACL}
    ORDER BY ts_rank_cd(c.tsv, q) DESC, c.id LIMIT {POOL}),
legs AS (SELECT id, r, 'vector' AS src FROM vec UNION ALL SELECT id, r, 'keyword' FROM kw),
fused AS (SELECT id, sum(1.0 / ({RRF_K} + r)) AS score, array_agg(src ORDER BY src DESC) AS via
          FROM legs GROUP BY id)
SELECT c.document_id, d.title, c.text, f.score, f.via
FROM fused f JOIN chunks c ON c.id = f.id JOIN documents d ON d.id = c.document_id
ORDER BY f.score DESC, c.id LIMIT %(k)s
"""


def any_word(query: str) -> str:
    """'webhooks stopped arriving' -> 'webhooks | stopped | arriving' for to_tsquery.
    Only word characters survive (letters and digits in any script, and underscore). None of
    them is tsquery syntax, so nothing a caller types can become an operator."""
    return " | ".join(re.findall(r"\w+", query)[:20])


def search_documents(conn, embedder, query: str, limit: int = 5, mode: str = "hybrid"):
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500:
        raise ToolError("query must be 1 to 500 characters")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 10:
        raise ToolError("limit must be between 1 and 10")
    if mode not in MODES:
        raise ToolError("mode must be hybrid, vector or keyword")
    use_vec, use_kw = mode in ("hybrid", "vector"), mode in ("hybrid", "keyword")
    vec, tokens = (None, 0)
    if use_vec:  # keyword-only search needs no embedding, so it costs nothing
        vectors, tokens = embedder.embed([query])
        vec = vectors[0]
    rows = conn.execute(
        SEARCH_SQL, {"v": vec, "q": any_word(query), "k": limit, "use_vec": use_vec, "use_kw": use_kw}
    ).fetchall()
    usd = tokens / 1_000_000 * float(os.environ.get("EMBED_USD_PER_MTOK", "0"))
    results = [
        {"document_id": r[0], "title": r[1], "text": r[2], "score": round(float(r[3]), 4), "matched_by": list(r[4])}
        for r in rows
    ]
    return results, Cost(tokens=tokens, usd=usd, detail={"results": len(results), "mode": mode})


def get_ticket(conn, embedder, ticket_id: str):
    if not isinstance(ticket_id, str) or not 1 <= len(ticket_id) <= 32:
        raise ToolError("ticket_id must be 1 to 32 characters")
    row = conn.execute(
        "SELECT id, subject, body, status, version FROM tickets WHERE id = %s", (ticket_id,)
    ).fetchone()
    if row is None:
        # Same answer whether the ticket is missing or hidden from this user.
        raise ToolError("Ticket not found")
    comments = conn.execute(
        "SELECT author, body FROM ticket_comments WHERE ticket_id = %s ORDER BY id", (ticket_id,)
    ).fetchall()
    ticket = {
        "id": row[0], "subject": row[1], "body": row[2], "status": row[3], "version": row[4],
        "comments": [{"author": a, "body": b} for a, b in comments],
    }
    return ticket, Cost()


STATUSES = {"open", "pending", "resolved"}


def update_ticket(conn, embedder, ticket_id: str, kind: str, value: str):
    """Risky tool. It never changes the ticket: it files a proposal that a human decides."""
    if not isinstance(ticket_id, str) or not 1 <= len(ticket_id) <= 32:
        raise ToolError("ticket_id must be 1 to 32 characters")
    if kind not in ("set_status", "add_reply"):
        raise ToolError("kind must be set_status or add_reply")
    if not isinstance(value, str):
        raise ToolError("value must be text")
    if kind == "set_status" and value not in STATUSES:
        raise ToolError("status must be open, pending or resolved")
    if kind == "add_reply" and not 1 <= len(value.strip()) <= 2000:
        raise ToolError("reply must be 1 to 2000 characters")
    row = conn.execute("SELECT version FROM tickets WHERE id = %s", (ticket_id,)).fetchone()
    if row is None:
        raise ToolError("Ticket not found")
    # requested_by comes from the database session, never from an argument.
    pid = conn.execute(
        "INSERT INTO proposals (ticket_id, ticket_version, kind, value, requested_by) "
        "VALUES (%s, %s, %s, %s, app_user()) RETURNING id",
        (ticket_id, row[0], kind, value),
    ).fetchone()[0]
    result = {
        "proposal_id": pid,
        "status": "pending_approval",
        "message": "Nothing has changed yet. A human must approve this proposal first.",
    }
    return result, Cost(detail={"proposal_id": pid, "ticket_id": ticket_id, "kind": kind})


IMPLEMENTATIONS = {
    "search_documents": search_documents,
    "get_ticket": get_ticket,
    "update_ticket": update_ticket,
}
