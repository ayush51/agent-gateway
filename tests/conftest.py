"""Shared test setup. Tests run against the Compose Postgres (docker compose up -d db migrate)."""

import psycopg
import pytest

from db.seed import seed_reference
from db.seed_data import documents
from gateway.config import conninfo
from gateway.embed import FakeEmbedder
from gateway.ingest import ingest_document


def connect(role: str, **kw) -> psycopg.Connection:
    return psycopg.connect(conninfo(role), **kw)


def as_user(conn: psycopg.Connection, user_id: str) -> None:
    """Run the rest of the current transaction as this user (what the gateway does per request)."""
    conn.execute("SELECT set_config('app.user_id', %s, true)", (user_id,))


@pytest.fixture(scope="session", autouse=True)
def seeded():
    """Reference data plus all documents, ingested directly (the queue has its own test)."""
    with connect("migrator") as conn:
        seed_reference(conn)
    embedder = FakeEmbedder()
    with connect("worker", autocommit=True) as conn:
        for doc in documents():
            ingest_document(conn, doc, embedder)


@pytest.fixture
def db():
    """Factory: db('gateway') returns a connection that is closed after the test."""
    opened = []

    def make(role: str):
        c = connect(role)
        opened.append(c)
        return c

    yield make
    for c in opened:
        c.rollback()
        c.close()
