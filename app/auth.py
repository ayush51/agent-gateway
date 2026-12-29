"""How the agent gets a token: exchange a user's session for an access token, as a registered client.

The agent holds its own client secret and whatever session a signed-in user hands it. It holds
no signing key, so it cannot create a token for anyone else.
"""

import json
import urllib.error
import urllib.parse
import urllib.request

EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"


class AuthError(Exception):
    pass


def _post(url: str, fields: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise AuthError(json.loads(e.read() or b"{}").get("error", f"http {e.code}")) from None


def login(issuer_url: str, username: str, password: str) -> str:
    """What a sign-in page would do. Returns a session token."""
    return _post(f"{issuer_url}/login", {"username": username, "password": password})["session_token"]


def exchange(issuer_url: str, session_token: str, scope: str, client_id: str, client_secret: str) -> str:
    """Returns an access token for the gateway, for the user behind the session token."""
    return _post(f"{issuer_url}/token", {
        "grant_type": EXCHANGE, "subject_token": session_token, "scope": scope,
        "client_id": client_id, "client_secret": client_secret,
    })["access_token"]
