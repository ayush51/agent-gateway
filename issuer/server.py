"""The token issuer: the only component that can sign tokens.

  POST /login   username, password            -> a session token (10 minutes, only good here)
  POST /token   RFC 8693 token exchange       -> an access token for the gateway (5 minutes)

A client (the support agent) proves who it is with its own secret AND presents a session token
from a user who signed in. It gets back a token for that user, limited to the scopes the client
is registered for. So the agent can never act for a user who did not hand it a session, and can
never obtain a scope, like approving proposals, that it was not registered for.

Brute force is slowed two ways. Five wrong passwords for a username within 15 minutes lock that
username until the oldest failure ages out; a locked username gets the same answer as a wrong
password, and the slow hash still runs. Client secrets are not locked out: they are long and
random, and locking one would let anyone who knows a client id shut that application out. Every
caller IP is also limited to ISSUER_RATE_PER_MIN requests a minute, kept in this process's memory.
"""

import os
import threading
import time
from collections import deque
from urllib.parse import parse_qs

import psycopg
import uvicorn
from psycopg.types.json import Jsonb
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from gateway import tokens
from gateway.config import conninfo
from issuer import hashing

SESSION_TTL = 600
EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
MAX_BODY = 8192
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}  # RFC 6749 for token responses
LOCK_AFTER = 5
LOCK_WINDOW = "15 minutes"


class RateLimit:
    """At most `per_minute` requests per key in any 60 seconds. In memory, so per process."""

    def __init__(self, per_minute: int):
        self.per_minute, self.hits, self.lock = per_minute, {}, threading.Lock()

    def retry_after(self, key: str, now: float | None = None) -> int:
        """0 if the request may go ahead (and counts it), else seconds until it may."""
        now = time.monotonic() if now is None else now
        with self.lock:
            if len(self.hits) > 10_000:  # forget idle callers so many addresses cannot grow this forever
                self.hits = {k: q for k, q in self.hits.items() if q and q[-1] > now - 60}
            q = self.hits.setdefault(key, deque())
            while q and q[0] <= now - 60:
                q.popleft()
            if len(q) >= self.per_minute:
                return max(1, int(q[0] + 60 - now) + 1)
            q.append(now)
            return 0


LIMIT = RateLimit(int(os.environ.get("ISSUER_RATE_PER_MIN", "60")))


def _db():
    return psycopg.connect(conninfo("issuer"), autocommit=True)


def _audit(conn, user, tool, allowed, reason, started, detail) -> None:
    conn.execute(
        "INSERT INTO audit_log (user_id, tool, allowed, reason, latency_ms, detail) VALUES (%s, %s, %s, %s, %s, %s)",
        (user, tool, allowed, reason, round((time.perf_counter() - started) * 1000, 2), Jsonb(detail)),
    )


def _error(code: str, status: int) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers=NO_STORE)  # a code, never a reason


def _limited(request: Request) -> JSONResponse | None:
    wait = LIMIT.retry_after(request.client.host if request.client else "unknown")
    if wait:
        return JSONResponse({"error": "rate_limited"}, status_code=429, headers={**NO_STORE, "Retry-After": str(wait)})
    return None


async def _form(request: Request) -> dict[str, str] | None:
    """Read at most MAX_BODY bytes. A declared or actual larger body is refused before it is buffered."""
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY):
        return None
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > MAX_BODY:
            return None
    return {k: v[0] for k, v in parse_qs(bytes(body).decode(errors="replace")).items()}


async def login(request: Request):
    if (refused := _limited(request)) is not None:
        return refused
    form = await _form(request)
    if form is None:
        return _error("invalid_request", 413)
    return await run_in_threadpool(_login, form)  # scrypt and the database must not block the event loop


def _login(form: dict) -> JSONResponse:
    started = time.perf_counter()
    user, password = form.get("username", ""), form.get("password", "")
    key = user[:64]
    with _db() as conn:
        failures = conn.execute(
            f"SELECT count(*) FROM login_failures WHERE username = %s AND ts > now() - interval '{LOCK_WINDOW}'", (key,)
        ).fetchone()[0]
        if failures >= LOCK_AFTER:
            hashing.verify_secret(password, hashing.DUMMY)  # same work, same answer as a wrong password
            _audit(conn, None, "login", False, "locked out", started, {"attempted": key})
            return _error("invalid_grant", 401)
        row = conn.execute("SELECT password_hash FROM credentials WHERE user_id = %s", (user,)).fetchone()
        ok = hashing.verify_secret(password, row[0] if row else hashing.DUMMY) and row is not None
        if ok:
            conn.execute("DELETE FROM login_failures WHERE username = %s", (key,))
        else:
            conn.execute("INSERT INTO login_failures (username) VALUES (%s)", (key,))
            conn.execute(f"DELETE FROM login_failures WHERE ts < now() - interval '{LOCK_WINDOW}'")
        _audit(conn, user if ok else None, "login", ok, "" if ok else "bad credentials", started,
               {} if ok else {"attempted": key})
    if not ok:
        return _error("invalid_grant", 401)  # the same answer for an unknown user and a wrong password
    token = tokens.issue(user, ["session"], SESSION_TTL, audience=tokens.SESSION_AUDIENCE)
    return JSONResponse({"session_token": token, "expires_in": SESSION_TTL}, headers=NO_STORE)


async def token(request: Request):
    if (refused := _limited(request)) is not None:
        return refused
    form = await _form(request)
    if form is None:
        return _error("invalid_request", 413)
    return await run_in_threadpool(_token, form)


def _token(form: dict) -> JSONResponse:
    started = time.perf_counter()
    client_id, secret = form.get("client_id", ""), form.get("client_secret", "")
    with _db() as conn:
        row = conn.execute("SELECT secret_hash, allowed_scopes FROM oauth_clients WHERE client_id = %s", (client_id,)).fetchone()
        if not (hashing.verify_secret(secret, row[0] if row else hashing.DUMMY) and row):
            _audit(conn, None, "issue_token", False, "bad client credentials", started, {"client": client_id[:64]})
            return _error("invalid_client", 401)
        allowed = set(row[1])
        detail = {"client": client_id}

        def refuse(code: str, reason: str, user=None, status=400):
            _audit(conn, user, "issue_token", False, reason, started, detail)
            return _error(code, status)

        if form.get("grant_type") != EXCHANGE:
            return refuse("unsupported_grant_type", "wrong grant type")
        try:
            session = tokens.verify(form.get("subject_token", ""), audience=tokens.SESSION_AUDIENCE)
        except tokens.TokenError as e:
            return refuse("invalid_grant", f"bad subject token: {e}")
        if "session" not in session.scopes:
            return refuse("invalid_grant", "not a session token", session.user)
        if conn.execute("SELECT 1 FROM users WHERE id = %s", (session.user,)).fetchone() is None:
            return refuse("invalid_grant", "unknown user")
        wanted = set(form.get("scope", "").split())
        if not wanted or not wanted <= allowed:
            return refuse("invalid_scope", f"scope outside client's registration: {sorted(wanted - allowed)}", session.user)
        access = tokens.issue(session.user, sorted(wanted), tokens.DEFAULT_TTL, client=client_id)
        _audit(conn, session.user, "issue_token", True, "", started, {**detail, "scopes": sorted(wanted)})
    return JSONResponse(
        {"access_token": access, "token_type": "Bearer", "expires_in": tokens.DEFAULT_TTL,
         "scope": " ".join(sorted(wanted)), "issued_token_type": "urn:ietf:params:oauth:token-type:access_token"},
        headers=NO_STORE,
    )


app = Starlette(routes=[Route("/login", login, methods=["POST"]), Route("/token", token, methods=["POST"])])

if __name__ == "__main__":
    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "9000")))
