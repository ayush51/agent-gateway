"""The one path every tool call takes: verify token, authorize, run, audit, log."""

import inspect
import logging
import time
import uuid

from gateway import audit, db, logs, policy, tokens
from gateway.tools import IMPLEMENTATIONS, ToolError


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
        request_id = uuid.uuid4().hex[:16]

        def ms() -> float:
            return round((time.perf_counter() - start) * 1000, 2)

        def detail(claims=None, shadow=None, **more) -> dict:
            d = {"request_id": request_id, **more}
            if claims is not None and claims.client:
                d["client"] = claims.client
            if shadow is not None:
                d["shadow"] = shadow
            return d

        def emit(claims, allowed, outcome, reason="", cost=None, shadow=None, level=logging.INFO, **more):
            logs.event("request", level, request_id=request_id, user=claims.user if claims else None,
                       client=claims.client if claims else None, tool=tool, outcome=outcome,
                       allowed=allowed, reason=reason, latency_ms=ms(),
                       cost_tokens=cost.tokens if cost else 0, cost_usd=cost.usd if cost else 0,
                       shadow=shadow, **more)

        try:
            claims = tokens.verify(token) if token else _missing()
        except tokens.TokenError as e:
            audit.record(None, tool, False, f"invalid token: {e}", ms(), detail=detail())
            emit(None, False, "denied", f"invalid token: {e}")
            raise Denied() from None

        impl = IMPLEMENTATIONS.get(tool)
        reason = None
        error = None
        shadow = None
        result = cost = None
        try:
            with db.request(claims.user) as conn:
                decision = policy.authorize(conn, claims.user, claims.scopes, tool)
                shadow = decision.shadow
                if not decision.allowed or impl is None:
                    reason = decision.reason or "tool not implemented"
                else:
                    try:
                        inspect.signature(impl).bind(conn, self.embedder, **args)
                    except TypeError:
                        error = "invalid arguments"  # the caller's mistake: wrong or extra arguments
                    else:
                        try:
                            result, cost = impl(conn, self.embedder, **args)
                        except ToolError as e:
                            error = str(e)
                        # anything else raised inside the tool, TypeError included, is a crash
                    if error is None and cost is not None:
                        note = f"shadow: would be denied by rule {shadow}" if shadow is not None else ""
                        audit.record_in(
                            conn, claims.user, tool, True, note, ms(), cost.tokens, cost.usd,
                            detail(claims, shadow, **cost.detail),
                        )
        except Exception as e:  # unexpected: audit it, tell the caller nothing specific
            audit.record(claims.user, tool, False, f"internal error: {type(e).__name__}", ms(), detail=detail(claims))
            # The exception type only: a database error message can quote the data it choked on.
            emit(claims, False, "error", "internal error", level=logging.ERROR, error_type=type(e).__name__)
            raise RuntimeError("Internal error.") from None
        if cost is not None:
            emit(claims, True, "ok", f"shadow rule {shadow}" if shadow is not None else "", cost, shadow)
            return result
        if reason is not None:
            audit.record(claims.user, tool, False, reason, ms(), detail=detail(claims))
            emit(claims, False, "denied", reason)
            raise Denied()
        audit.record(claims.user, tool, True, f"tool error: {error}", ms(), detail=detail(claims, shadow, error=error))
        emit(claims, True, "tool_error", error, shadow=shadow)
        raise ToolError(error)


def _missing():
    raise tokens.TokenError("missing token")
