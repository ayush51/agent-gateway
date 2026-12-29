"""Read-only views of the audit log. Runs as dashboard_ro, which can read audit_log and nothing else."""

MAX_ROWS = 500


def summary(conn, since_hours: int | None = None) -> dict:
    since = "AND ts > now() - make_interval(hours => %(h)s)" if since_hours else ""
    params = {"h": since_hours}
    totals = conn.execute(
        f"SELECT count(*), count(*) FILTER (WHERE allowed), coalesce(sum(cost_tokens), 0), "
        f"coalesce(sum(cost_usd), 0) FROM audit_log WHERE tool <> 'ingest_document' {since}", params
    ).fetchone()
    per_tool = conn.execute(
        f"""SELECT tool, count(*), count(*) FILTER (WHERE NOT allowed),
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms),
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms),
                   coalesce(sum(cost_tokens), 0)
            FROM audit_log WHERE latency_ms IS NOT NULL {since}
            GROUP BY tool ORDER BY count(*) DESC""", params
    ).fetchall()
    reasons = conn.execute(
        f"""SELECT reason, count(*) FROM audit_log WHERE NOT allowed AND reason <> '' {since}
            GROUP BY reason ORDER BY count(*) DESC LIMIT 8""", params
    ).fetchall()
    shadow = conn.execute(
        f"""SELECT detail->>'shadow', tool, count(*), count(DISTINCT user_id)
            FROM audit_log WHERE detail ? 'shadow' {since}
            GROUP BY 1, 2 ORDER BY count(*) DESC""", params
    ).fetchall()
    return {
        "calls": totals[0], "allowed": totals[1], "denied": totals[0] - totals[1],
        "cost_tokens": int(totals[2]), "cost_usd": float(totals[3]),
        "tools": [
            {"tool": t, "calls": n, "denied": d, "p50_ms": round(p50, 2), "p95_ms": round(p95, 2), "tokens": int(tok)}
            for t, n, d, p50, p95, tok in per_tool
        ],
        "denial_reasons": [{"reason": r, "count": n} for r, n in reasons],
        # Calls a log-only deny rule let through but would have refused if it were enforced.
        "shadow": [{"rule": r, "tool": t, "calls": n, "users": u} for r, t, n, u in shadow],
    }


def audit(conn, user: str | None = None, tool: str | None = None, allowed: bool | None = None,
          limit: int = 100) -> list[dict]:
    """Newest first. Every filter is a bound parameter, never part of the SQL text."""
    limit = max(1, min(int(limit), MAX_ROWS))
    rows = conn.execute(
        """SELECT id, ts, user_id, tool, allowed, reason, latency_ms, cost_tokens, cost_usd
           FROM audit_log
           WHERE (%(user)s::text IS NULL OR user_id = %(user)s)
             AND (%(tool)s::text IS NULL OR tool = %(tool)s)
             AND (%(allowed)s::boolean IS NULL OR allowed = %(allowed)s)
           ORDER BY id DESC LIMIT %(limit)s""",
        {"user": user, "tool": tool, "allowed": allowed, "limit": limit},
    ).fetchall()
    return [
        {"id": r[0], "ts": r[1].isoformat(timespec="seconds"), "user": r[2], "tool": r[3], "allowed": r[4],
         "reason": r[5], "latency_ms": None if r[6] is None else round(r[6], 2), "tokens": r[7], "usd": float(r[8])}
        for r in rows
    ]
