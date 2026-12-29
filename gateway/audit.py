"""Append-only audit trail. If the audit row cannot be written, the call fails."""

from psycopg.types.json import Jsonb

from gateway import db

INSERT = (
    "INSERT INTO audit_log (user_id, tool, allowed, reason, latency_ms, cost_tokens, cost_usd, detail) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
)


def record_in(conn, user, tool, allowed, reason="", latency_ms=None, tokens=0, usd=0, detail=None):
    """Write inside the caller's transaction, so an allowed call and its audit row commit together."""
    conn.execute(INSERT, (user, tool, allowed, reason, latency_ms, tokens, usd, Jsonb(detail or {})))


def record(user, tool, allowed, reason="", latency_ms=None, tokens=0, usd=0, detail=None):
    """Write in its own transaction. Used for denials, which have nothing else to commit."""
    with db.plain() as conn:
        record_in(conn, user, tool, allowed, reason, latency_ms, tokens, usd, detail)
