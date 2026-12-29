"""The one path every tool call takes: verify token, authorize, run, audit."""

import inspect
import logging
import time

from gateway import audit, db, policy, tokens
from gateway.tools import IMPLEMENTATIONS, ToolError

log = logging.getLogger("gateway")


class Denied(Exception):
    """Raised for every refusal. The message is the same for all causes, so a caller
    learns nothing about why. The real reason goes to the audit log."""

    def __init__(self) -> None:
        super().__init__("Access denied.")


class Gateway:
    def __init__(self, embedder) -> None:
        self.embedder = embedder

    def handle(self, token: str | None, tool: str, args: dict):
        start = time.perf_counter()

        def ms() -> float:
            return round((time.perf_counter() - start) * 1000, 2)

        try:
            claims = tokens.verify(token) if token else _missing()
        except tokens.TokenError as e:
            audit.record(None, tool, False, f"invalid token: {e}", ms())
            raise Denied() from None

        impl = IMPLEMENTATIONS.get(tool)
        reason = None
        error = None
        try:
            with db.request(claims.user) as conn:
                decision = policy.authorize(conn, claims.user, claims.scopes, tool)
                if not decision.allowed or impl is None:
                    reason = decision.reason or "tool not implemented"
                else:
                    try:
                        inspect.signature(impl).bind(conn, self.embedder, **args)
                        result, cost = impl(conn, self.embedder, **args)
                    except TypeError as e:
                        if "argument" not in str(e):
                            raise
                        error = "invalid arguments"
                    except ToolError as e:
                        error = str(e)
                    else:
                        audit.record_in(
                            conn, claims.user, tool, True, "", ms(), cost.tokens, cost.usd,
                            {**cost.detail, **_via(claims)},
                        )
                        return result
        except Exception as e:  # unexpected: audit it, tell the caller nothing specific
            log.exception("tool %s failed", tool)
            audit.record(claims.user, tool, False, f"internal error: {type(e).__name__}", ms(), detail=_via(claims))
            raise RuntimeError("Internal error.") from None
        if reason is not None:
            audit.record(claims.user, tool, False, reason, ms(), detail=_via(claims))
            raise Denied()
        audit.record(claims.user, tool, True, f"tool error: {error}", ms(), detail={"error": error, **_via(claims)})
        raise ToolError(error)


def _via(claims) -> dict:
    return {"client": claims.client} if claims.client else {}


def _missing():
    raise tokens.TokenError("missing token")
