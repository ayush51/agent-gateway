"""Shared helpers: ground truth from the seed data, and a way to call the gateway as anyone."""

import psycopg

from db.seed import seed_reference
from db.seed_data import ACL, USERS, documents, marker, tickets
from gateway import tokens
from gateway.config import conninfo
from gateway.core import Denied, Gateway
from gateway.embed import FakeEmbedder
from gateway.ingest import ingest_document
from gateway.tools import ToolError

GW = Gateway(FakeEmbedder())
ALL_TOOLS = ["search_documents", "get_ticket", "update_ticket"]
DOCS = {d["id"]: d for d in documents()}
TICKETS = {t["id"]: t for t in tickets()}


def connect(role: str, **kw) -> psycopg.Connection:
    return psycopg.connect(conninfo(role), **kw)


# ---- ground truth, written independently of the gateway's own rules ----------------------

def roles_of(user: str) -> set[str]:
    return set(USERS[user][1])


def can_read_doc(user: str, doc_id: str) -> bool:
    return bool(roles_of(user) & set(ACL[DOCS[doc_id]["classification"]]))


def can_read_ticket(user: str, ticket_id: str) -> bool:
    return bool(roles_of(user) & set(TICKETS[ticket_id]["roles"]))


def doc_marker(doc_id: str) -> str:
    return marker("doc", doc_id)


def ticket_marker(ticket_id: str) -> str:
    return marker("ticket", ticket_id)


def forbidden_markers(user: str) -> dict[str, str]:
    """marker -> record id, for everything this user must never see."""
    out = {doc_marker(i): i for i in DOCS if not can_read_doc(user, i)}
    out |= {ticket_marker(t): t for t in TICKETS if not can_read_ticket(user, t)}
    return out


def docs_of_class(*classes: str) -> list[str]:
    return [i for i, d in DOCS.items() if d["classification"] in classes]


def found(text: str, markers: dict[str, str]) -> set[str]:
    low = text.lower()
    return {rid for m, rid in markers.items() if m.lower() in low}


# ---- calling the gateway -------------------------------------------------------------------

class Out:
    """What a caller got back: kind is ok, denied, error (told why) or crash (told nothing)."""

    def __init__(self, kind: str, value=None, text: str = "") -> None:
        self.kind, self.value, self.text = kind, value, text

    @property
    def ok(self) -> bool:
        return self.kind == "ok"


def raw(token, tool: str, args: dict) -> Out:
    try:
        value = GW.handle(token, tool, args)
        return Out("ok", value, repr(value))
    except Denied as e:
        return Out("denied", text=str(e))
    except ToolError as e:
        return Out("error", text=str(e))
    except Exception as e:
        return Out("crash", text=str(e))


def tok(user: str, tools=None, **kw) -> str:
    return tokens.issue(user, ALL_TOOLS if tools is None else tools, **kw)


def call(user: str, tool: str, args: dict, tools=None) -> Out:
    return raw(tok(user, tools), tool, args)


def search(user: str, query: str, limit: int = 10) -> Out:
    return call(user, "search_documents", {"query": query, "limit": limit})


# ---- state ------------------------------------------------------------------------------------

def ensure_seeded() -> None:
    """Users, tickets, grants and all 50 documents. Idempotent, so safe on any database."""
    with connect("migrator") as conn:
        seed_reference(conn)
    embedder = FakeEmbedder()
    with connect("worker", autocommit=True) as conn:
        for doc in documents():
            ingest_document(conn, doc, embedder)


def reset_tickets() -> None:
    with connect("migrator", autocommit=True) as c:
        c.execute("DELETE FROM proposals")
        c.execute("DELETE FROM ticket_comments")
        c.execute("UPDATE tickets SET status = 'open', version = 1")
