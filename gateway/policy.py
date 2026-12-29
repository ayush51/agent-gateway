"""The tool-level decision. Row-level decisions are made by Postgres itself."""

from dataclasses import dataclass

# tool name -> risky. Risky tools never write directly: they create a proposal for a human.
TOOLS = {"search_documents": False, "get_ticket": False, "update_ticket": True}


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""


def authorize(conn, user: str, scopes: frozenset[str], tool: str) -> Decision:
    """Deny by default. A call passes only if the tool exists, the token names it,
    and one of the user's current roles grants it."""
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
    return Decision(True)
