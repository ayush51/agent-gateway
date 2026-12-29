"""Tool bodies. They run inside a request transaction, so Postgres row-level security
already limits every query to what the caller may see."""

import os
from dataclasses import dataclass, field


class ToolError(Exception):
    """A problem the caller may be told about (bad input, nothing found)."""


@dataclass
class Cost:
    tokens: int = 0
    usd: float = 0.0
    detail: dict = field(default_factory=dict)


def search_documents(conn, embedder, query: str, limit: int = 5):
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500:
        raise ToolError("query must be 1 to 500 characters")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 10:
        raise ToolError("limit must be between 1 and 10")
    vectors, tokens = embedder.embed([query])
    vec = vectors[0]
    # The EXISTS clause repeats what row-level security already enforces. If either layer
    # were dropped by mistake, the other still keeps unreadable documents out of the result.
    rows = conn.execute(
        """
        SELECT c.document_id, d.title, c.text, 1 - (c.embedding <=> %(v)s::vector) AS score
        FROM chunks c JOIN documents d ON d.id = c.document_id
        WHERE EXISTS (
            SELECT 1 FROM document_acl a JOIN user_roles ur ON ur.role = a.role
            WHERE a.document_id = c.document_id AND ur.user_id = app_user())
        ORDER BY c.embedding <=> %(v)s::vector
        LIMIT %(k)s
        """,
        {"v": vec, "k": limit},
    ).fetchall()
    usd = tokens / 1_000_000 * float(os.environ.get("EMBED_USD_PER_MTOK", "0"))
    results = [
        {"document_id": r[0], "title": r[1], "text": r[2], "score": round(float(r[3]), 4)}
        for r in rows
    ]
    return results, Cost(tokens=tokens, usd=usd, detail={"results": len(results)})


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


IMPLEMENTATIONS = {"search_documents": search_documents, "get_ticket": get_ticket}
