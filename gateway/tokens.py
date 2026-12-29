"""Short-lived signed tokens. A token says who the caller is and which tools it may ask for.

Signed with RS256: the issuer holds the private key, the gateway holds only the public key.
A compromised gateway can read tokens but cannot mint them, which was the weak point of the
earlier shared-secret design.

A token deliberately does not carry roles. Roles are read from the database on every request,
so revoking a role takes effect on the next call instead of when the token expires.
"""

import time
from dataclasses import dataclass
from functools import lru_cache

import jwt
from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key

from gateway.config import key_file

ALGORITHM = "RS256"
ISSUER = "agent-gateway-issuer"
AUDIENCE = "agent-gateway"        # access tokens: presented to the gateway
SESSION_AUDIENCE = "issuer-login"  # session tokens: presented to the issuer only
DEFAULT_TTL = 300
MAX_TTL = 900  # nobody gets a long-lived token, whatever they ask for


class TokenError(Exception):
    pass


@dataclass(frozen=True)
class Claims:
    user: str
    scopes: frozenset[str]
    expires: int
    client: str | None = None  # the application acting for the user, when there is one


@lru_cache
def _key(path: str, private: bool):
    """Read and parse a key once. Parsing a PEM on every call would dominate the cost of a token."""
    try:
        with open(path, "rb") as f:
            data = f.read()
        return load_pem_private_key(data, password=None) if private else load_pem_public_key(data)
    except (OSError, ValueError, TypeError) as e:
        raise TokenError(f"cannot load key file {path}") from e


def issue(user: str, scopes: list[str], ttl: int = DEFAULT_TTL, now: float | None = None,
          client: str | None = None, audience: str = AUDIENCE) -> str:
    """Only an issuer can call this: it needs the private key."""
    now = int(now if now is not None else time.time())
    ttl = max(1, min(ttl, MAX_TTL))
    payload = {"iss": ISSUER, "aud": audience, "sub": user, "scopes": sorted(scopes),
               "iat": now, "exp": now + ttl}
    if client:
        payload["act"] = {"sub": client}  # RFC 8693: who is acting on the user's behalf
    return jwt.encode(payload, _key(str(key_file("private")), True), algorithm=ALGORITHM)


def verify(token: str, now: float | None = None, audience: str = AUDIENCE) -> Claims:
    """Return the claims or raise TokenError. Only RS256 is accepted, so 'alg: none' and
    the classic trick of signing with the public key as an HMAC secret both fail."""
    try:
        data = jwt.decode(
            token,
            _key(str(key_file("public")), False),
            algorithms=[ALGORITHM],
            audience=audience,
            issuer=ISSUER,
            options={"require": ["sub", "scopes", "iat", "exp", "iss", "aud"], "verify_exp": now is None},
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
    act = data.get("act")
    client = act.get("sub") if isinstance(act, dict) and isinstance(act.get("sub"), str) else None
    return Claims(user=data["sub"], scopes=frozenset(scopes), expires=data["exp"], client=client)
