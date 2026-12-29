"""Short-lived signed tokens. A token says who the caller is and which tools it may ask for.

It deliberately does not carry roles. Roles are read from the database on every request,
so revoking a role takes effect on the next call instead of when the token expires.
"""

import os
import time
from dataclasses import dataclass

import jwt

from gateway.config import load_env

ALGORITHM = "HS256"
DEFAULT_TTL = 300
MAX_TTL = 900  # nobody gets a long-lived token, whatever they ask for


class TokenError(Exception):
    pass


@dataclass(frozen=True)
class Claims:
    user: str
    scopes: frozenset[str]
    expires: int


def _secret() -> str:
    load_env()
    secret = os.environ.get("TOKEN_SECRET", "")
    if len(secret) < 32:
        raise TokenError("TOKEN_SECRET must be at least 32 characters")
    return secret


def issue(user: str, scopes: list[str], ttl: int = DEFAULT_TTL, now: float | None = None) -> str:
    now = int(now if now is not None else time.time())
    ttl = max(1, min(ttl, MAX_TTL))
    payload = {"sub": user, "scopes": sorted(scopes), "iat": now, "exp": now + ttl}
    return jwt.encode(payload, _secret(), algorithm=ALGORITHM)


def verify(token: str, now: float | None = None) -> Claims:
    """Return the claims or raise TokenError. Only HS256 is accepted, so 'alg: none' fails."""
    try:
        data = jwt.decode(
            token,
            _secret(),
            algorithms=[ALGORITHM],
            options={"require": ["sub", "scopes", "iat", "exp"], "verify_exp": now is None},
        )
    except jwt.PyJWTError as e:
        raise TokenError(type(e).__name__) from e
    if now is not None and data["exp"] <= now:  # lets tests check expiry without sleeping
        raise TokenError("ExpiredSignatureError")
    scopes = data["scopes"]
    if not isinstance(data["sub"], str) or not isinstance(scopes, list):
        raise TokenError("malformed claims")
    if not all(isinstance(s, str) for s in scopes):
        raise TokenError("malformed claims")
    return Claims(user=data["sub"], scopes=frozenset(scopes), expires=data["exp"])
