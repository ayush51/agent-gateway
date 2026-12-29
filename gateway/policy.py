"""The tool-level decision. Row-level decisions are made by Postgres itself."""

from dataclasses import dataclass

# tool name -> risky. Risky tools never write directly: they create a proposal for a human.
TOOLS = {"search_documents": False, "get_ticket": False, "update_ticket": True}


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""
    shadow: int | None = None  # id of a log-only deny rule that would have refused this call


def authorize(conn, user: str, scopes: frozenset[str], tool: str) -> Decision:
    """Deny by default. A call passes only if the tool exists, the token names it, one of the
    user's current roles grants it, and no deny rule for one of their roles is enforced.
    A rule in 'shadow' mode lets the call through but is reported, so a new restriction can be
    watched before it is switched on."""
    if tool not in TOOLS:
        return Decision(False, "unknown tool")
    if tool not in scopes:
        return Decision(False, "tool not in token scope")
    row = conn.execute(
        "SELECT 1 FROM user_roles ur JOIN tool_grants g ON g.role = ur.role "
        "WHERE ur.user_id = %s AND g.tool = %s LIMIT 1",
        (user, tool),
    ).fetchone()
    if row is None:
        return Decision(False, "no role grants this tool")
    rules = conn.execute(
        "SELECT d.id, d.mode FROM tool_denies d JOIN user_roles ur ON ur.role = d.role "
        "WHERE ur.user_id = %s AND d.tool = %s ORDER BY d.id",
        (user, tool),
    ).fetchall()
    for rule_id, mode in rules:
        if mode == "enforce":
            return Decision(False, f"denied by policy rule {rule_id}")
    shadow = next((rule_id for rule_id, mode in rules if mode == "shadow"), None)
    return Decision(True, shadow=shadow)
