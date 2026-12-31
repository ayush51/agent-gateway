"""The token issuer: who can get which token, and what a token can and cannot be used for."""

import base64
import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from app import auth
from gateway import approvals, tokens
from gateway.config import key_file, load_env
from gateway.core import Denied, Gateway
from gateway.embed import FakeEmbedder
from tests.conftest import connect
from tests.redteam.support import raw

load_env()
GW = Gateway(FakeEmbedder())
PASSWORD = os.environ["DEMO_PASSWORD"]
AGENT = ("support-agent", os.environ["AGENT_CLIENT_SECRET"])
APPROVER = ("approver-cli", os.environ["APPROVER_CLIENT_SECRET"])
ALL = "search_documents get_ticket update_ticket"


def start_issuer(**env):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-m", "issuer.server"], env={**os.environ, "PORT": str(port), **env},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(300):  # up to 30 s: right after a full rebuild the machine is busy
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("issuer did not start")
    return proc, f"http://127.0.0.1:{port}"


@pytest.fixture(scope="module")
def url():
    proc, base = start_issuer(ISSUER_RATE_PER_MIN="100000")  # the rate limit has its own tests below
    yield base
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture(autouse=True)
def no_lockouts():
    """Several tests send wrong passwords on purpose; never leave a demo user locked for later runs."""
    def clear():
        with connect("migrator", autocommit=True) as c:
            c.execute("DELETE FROM login_failures")
    clear()
    yield
    clear()


def post(url, fields=None, body=None):
    data = body if body is not None else urllib.parse.urlencode(fields).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, method="POST"), timeout=15) as r:
            return r.status, json.loads(r.read()), r.headers
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}"), e.headers


def session(url, user="alice", password=PASSWORD):
    return post(f"{url}/login", {"username": user, "password": password})


def exchange(url, sess, scope=ALL, client=AGENT, grant=auth.EXCHANGE):
    return post(f"{url}/token", {"grant_type": grant, "subject_token": sess, "scope": scope,
                                 "client_id": client[0], "client_secret": client[1]})


def last_audit(tool, n=1):
    with connect("migrator") as c:
        return c.execute("SELECT user_id, allowed, reason, detail::text FROM audit_log WHERE tool = %s ORDER BY id DESC LIMIT %s",
                         (tool, n)).fetchall()


# ---- signing keys ---------------------------------------------------------------------------

def test_a_process_without_the_private_key_cannot_mint_tokens(monkeypatch):
    monkeypatch.setenv("TOKEN_PRIVATE_KEY_FILE", "/nonexistent/private.pem")
    with pytest.raises(tokens.TokenError):
        tokens.issue("alice", ["get_ticket"])


def test_the_public_key_is_not_the_private_key():
    assert b"PRIVATE" not in key_file("public").read_bytes()
    assert b"PRIVATE" in key_file("private").read_bytes()


def test_signing_with_the_public_key_as_an_hmac_secret_is_refused():
    """The classic algorithm-confusion attack: a gateway that trusted the token's own 'alg' header
    would verify an HMAC made with the (public) key. This one only accepts RS256."""
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
    now = int(time.time())
    head = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = b64(json.dumps({"iss": tokens.ISSUER, "aud": tokens.AUDIENCE, "sub": "carol", "scopes": ["get_ticket"],
                           "iat": now, "exp": now + 300}).encode())
    sig = b64(hmac.new(key_file("public").read_bytes(), f"{head}.{body}".encode(), hashlib.sha256).digest())
    with pytest.raises(tokens.TokenError, match="InvalidAlgorithm"):
        tokens.verify(f"{head}.{body}.{sig}")


# ---- sign in ---------------------------------------------------------------------------------

def test_sign_in_returns_a_session_token_that_is_not_an_access_token(url):
    status, body, headers = session(url)
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert tokens.verify(body["session_token"], audience=tokens.SESSION_AUDIENCE).user == "alice"
    with pytest.raises(tokens.TokenError):
        tokens.verify(body["session_token"])  # wrong audience for the gateway
    with pytest.raises(Denied):
        GW.handle(body["session_token"], "get_ticket", {"ticket_id": "T-102"})


def test_wrong_password_and_unknown_user_look_identical(url):
    wrong = session(url, "alice", "nope")
    unknown = session(url, "nobody", "nope")
    assert wrong[:2] == unknown[:2] == (401, {"error": "invalid_grant"})


def test_sign_in_failures_are_audited_without_the_password(url):
    session(url, "alice", "my-secret-guess-123")
    rows = last_audit("login", 1)
    assert rows[0][1] is False and "my-secret-guess-123" not in str(rows)


# ---- token exchange ----------------------------------------------------------------------------

def test_the_agent_gets_a_token_for_the_user_who_signed_in_and_the_gateway_accepts_it(url):
    _, s, _ = session(url, "alice")
    status, body, headers = exchange(url, s["session_token"])
    assert status == 200 and body["token_type"] == "Bearer" and body["expires_in"] == 300
    assert headers["Cache-Control"] == "no-store"
    claims = tokens.verify(body["access_token"])
    assert (claims.user, claims.client, claims.scopes) == ("alice", "support-agent", frozenset(ALL.split()))
    assert GW.handle(body["access_token"], "get_ticket", {"ticket_id": "T-102"})["id"] == "T-102"


def test_the_audit_log_shows_which_application_acted_for_the_user(url):
    _, s, _ = session(url)
    token = exchange(url, s["session_token"])[1]["access_token"]
    GW.handle(token, "get_ticket", {"ticket_id": "T-102"})
    with connect("migrator") as c:
        detail = c.execute("SELECT detail FROM audit_log WHERE tool = 'get_ticket' AND user_id = 'alice' ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert detail["client"] == "support-agent"


def test_the_agent_cannot_obtain_a_scope_it_was_not_registered_for(url):
    _, s, _ = session(url, "carol")
    for scope in ("approve_proposal", "get_ticket approve_proposal", "everything", ""):
        status, body, _ = exchange(url, s["session_token"], scope=scope)
        assert (status, body) == (400, {"error": "invalid_scope"}), scope
    assert last_audit("issue_token")[0][1] is False


def test_the_approver_tool_gets_the_approve_scope_and_it_works(url):
    _, s, _ = session(url, "carol")
    status, body, _ = exchange(url, s["session_token"], scope="approve_proposal", client=APPROVER)
    assert status == 200
    claims = tokens.verify(body["access_token"])
    assert claims.scopes == {approvals.SCOPE} and claims.client == "approver-cli"
    # ...but the approver tool cannot be used to call the agent's tools
    status, body, _ = exchange(url, s["session_token"], scope="get_ticket", client=APPROVER)
    assert (status, body) == (400, {"error": "invalid_scope"})


@pytest.mark.parametrize("client", [("support-agent", "wrong"), ("nobody", "x"), ("", "")])
def test_bad_client_credentials_are_refused_identically(url, client):
    _, s, _ = session(url)
    assert exchange(url, s["session_token"], client=client)[:2] == (401, {"error": "invalid_client"})


def test_the_subject_token_must_be_a_genuine_session(url):
    _, s, _ = session(url)
    access = exchange(url, s["session_token"])[1]["access_token"]
    expired = tokens.issue("alice", ["session"], ttl=1, now=time.time() - 100, audience=tokens.SESSION_AUDIENCE)
    bad = ["", "garbage", access,                                      # an access token is not a session
           tokens.issue("alice", ["session"], audience=tokens.AUDIENCE),   # wrong audience
           tokens.issue("alice", ["get_ticket"], audience=tokens.SESSION_AUDIENCE),  # not a session scope
           expired]
    for subject in bad:
        assert exchange(url, subject)[:2] == (400, {"error": "invalid_grant"}), subject[:20]


def test_a_session_for_a_user_that_no_longer_exists_is_refused(url):
    ghost = tokens.issue("ghost", ["session"], audience=tokens.SESSION_AUDIENCE)
    assert exchange(url, ghost)[:2] == (400, {"error": "invalid_grant"})


def test_only_token_exchange_is_supported(url):
    _, s, _ = session(url)
    assert exchange(url, s["session_token"], grant="password")[:2] == (400, {"error": "unsupported_grant_type"})


def test_an_oversized_request_is_rejected(url):
    assert post(f"{url}/login", body=b"username=" + b"a" * 20000)[0] == 413


def test_issuance_is_audited_and_never_records_a_token_or_secret(url):
    _, s, _ = session(url)
    token = exchange(url, s["session_token"])[1]["access_token"]
    exchange(url, s["session_token"], client=("support-agent", "wrong-secret-xyz"))
    text = str(last_audit("issue_token", 3)) + str(last_audit("login", 3))
    assert token not in text and s["session_token"] not in text and "wrong-secret-xyz" not in text and PASSWORD not in text
    assert last_audit("issue_token", 2)[0][2] == "bad client credentials"


def test_the_agent_helper_runs_the_whole_flow(url):
    sess = auth.login(url, "bob", PASSWORD)
    access = auth.exchange(url, sess, "get_ticket", *AGENT)
    assert GW.handle(access, "get_ticket", {"ticket_id": "T-201"})["id"] == "T-201"
    with pytest.raises(auth.AuthError, match="invalid_scope"):
        auth.exchange(url, sess, "approve_proposal", *AGENT)


def test_a_full_approval_with_real_tokens_from_the_issuer(url):
    with connect("migrator", autocommit=True) as c:
        c.execute("DELETE FROM proposals"); c.execute("UPDATE tickets SET status = 'open', version = 1")
    alice = auth.exchange(url, auth.login(url, "alice", PASSWORD), ALL, *AGENT)
    pid = GW.handle(alice, "update_ticket", {"ticket_id": "T-102", "kind": "set_status", "value": "pending"})["proposal_id"]
    carol = auth.exchange(url, auth.login(url, "carol", PASSWORD), "approve_proposal", *APPROVER)
    with connect("approver", autocommit=True) as c:
        assert approvals.decide(c, pid, True, carol)["by"] == "carol"
        with pytest.raises(approvals.ApprovalError):  # the agent's token is not an approval token
            approvals.decide(c, pid, True, alice)
    with connect("migrator", autocommit=True) as c:
        c.execute("DELETE FROM proposals"); c.execute("UPDATE tickets SET status = 'open', version = 1")


def raw_post(url, head: bytes, body_parts=()):
    """Send a request by hand, to control exactly what the issuer receives."""
    host, port = url.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), timeout=10) as s:
        s.sendall(head)
        for part in body_parts:
            s.sendall(part)
        return s.recv(4096).split(b"\r\n", 1)[0]


def test_a_declared_huge_body_is_refused_before_anything_is_read(url):
    status = raw_post(url, b"POST /login HTTP/1.1\r\nHost: x\r\nContent-Type: application/x-www-form-urlencoded\r\n"
                           b"Content-Length: 2000000000\r\n\r\n")
    assert b"413" in status


def test_an_undeclared_huge_body_is_cut_off_once_it_passes_the_limit(url):
    chunk = b"a" * 4096
    parts = [b"%x\r\n%s\r\n" % (len(chunk), chunk)] * 4  # 16 KB, chunked, no Content-Length
    status = raw_post(url, b"POST /token HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n", parts)
    assert b"413" in status


# ---- brute force: lockout and rate limiting ----------------------------------------------------

def test_five_wrong_passwords_lock_the_username_even_against_the_right_one(url):
    for _ in range(5):
        assert session(url, "alice", "guess")[0] == 401
    locked = session(url, "alice", PASSWORD)
    assert locked[:2] == (401, {"error": "invalid_grant"})  # the same answer as a wrong password
    assert last_audit("login")[0][:3] == (None, False, "locked out")


def test_a_correct_password_resets_the_count(url):
    for _ in range(4):
        session(url, "alice", "guess")
    assert session(url, "alice", PASSWORD)[0] == 200
    for _ in range(4):
        session(url, "alice", "guess")
    assert session(url, "alice", PASSWORD)[0] == 200


def test_the_lock_lifts_once_the_failures_age_out(url):
    for _ in range(5):
        session(url, "alice", "guess")
    assert session(url, "alice", PASSWORD)[0] == 401
    with connect("migrator", autocommit=True) as c:
        c.execute("UPDATE login_failures SET ts = ts - interval '16 minutes'")
    assert session(url, "alice", PASSWORD)[0] == 200


def test_unknown_usernames_lock_the_same_way_so_lockout_reveals_nothing(url):
    for _ in range(5):
        session(url, "no-such-user", "guess")
    assert session(url, "no-such-user", "guess")[:2] == (401, {"error": "invalid_grant"})
    assert last_audit("login")[0][2] == "locked out"


def test_one_locked_user_does_not_affect_another(url):
    for _ in range(5):
        session(url, "alice", "guess")
    assert session(url, "bob", PASSWORD)[0] == 200


def test_client_secrets_are_not_locked_out_so_nobody_can_shut_the_agent_out(url):
    s = session(url)[1]["session_token"]
    for _ in range(8):
        assert exchange(url, s, client=("support-agent", "guess"))[0] == 401
    assert exchange(url, s)[0] == 200


def test_too_many_requests_from_one_address_get_429_with_retry_after():
    proc, base = start_issuer(ISSUER_RATE_PER_MIN="3")
    try:
        assert [session(base, "alice", "guess")[0] for _ in range(3)] == [401, 401, 401]
        status, body, headers = session(base, "alice", PASSWORD)
        assert (status, body) == (429, {"error": "rate_limited"})
        assert 1 <= int(headers["Retry-After"]) <= 61
        assert post(f"{base}/token", {"grant_type": "x"})[0] == 429  # both endpoints share the budget
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_the_rate_limit_window_slides():
    from issuer.server import RateLimit
    limit = RateLimit(2)
    assert [limit.retry_after("ip", now=t) for t in (0, 1)] == [0, 0]
    assert limit.retry_after("ip", now=30) == 31          # the first hit frees up at t=60
    assert limit.retry_after("other-ip", now=30) == 0     # per address
    assert limit.retry_after("ip", now=60.5) == 0
