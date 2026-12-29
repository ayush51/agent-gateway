"""Password and client-secret hashing with scrypt (standard library, deliberately slow)."""

import base64
import hashlib
import hmac
import os

N, R, P = 2**14, 8, 1


def _scrypt(secret: str, salt: bytes) -> bytes:
    return hashlib.scrypt(secret.encode(), salt=salt, n=N, r=R, p=P, dklen=32)


def hash_secret(secret: str) -> str:
    salt = os.urandom(16)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(_scrypt(secret, salt)).decode()


def verify_secret(secret: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
        return hmac.compare_digest(_scrypt(secret, base64.b64decode(salt)), base64.b64decode(digest))
    except ValueError:
        return False


# Checked when the user or client does not exist, so "unknown" and "wrong secret" take the same time.
DUMMY = hash_secret("not-a-real-secret")
