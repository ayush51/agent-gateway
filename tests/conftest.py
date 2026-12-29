"""Shared test setup. Tests run against the Compose Postgres (docker compose up -d db migrate)."""

import os
import pathlib

import psycopg
import pytest

from db.seed import seed_reference
from db.seed_data import documents
from gateway.embed import FakeEmbedder
from gateway.ingest import ingest_document


def _load_env() -> None:
    env = pathlib.Path(__file__).parent.parent / ".env"
    for line in env.read_text().splitlines() if env.exists() else []:
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


_load_env()

ROLE_PASSWORD_VARS = {
    "migrator": "MIGRATOR_DB_PASSWORD",
    "gateway": "GATEWAY_DB_PASSWORD",
    "worker": "WORKER_DB_PASSWORD",
    "approver": "APPROVER_DB_PASSWORD",
    "admin": "ADMIN_DB_PASSWORD",
    "dashboard_ro": "DASHBOARD_DB_PASSWORD",
}


def connect(role: str, **kw) -> psycopg.Connection:
    return psycopg.connect(
        host=os.environ.get("DB_HOST", "localhost"),
        port=os.environ.get("DB_PORT", "5433"),
        dbname=os.environ.get("POSTGRES_DB", "agent_gateway"),
        user=role,
        password=os.environ[ROLE_PASSWORD_VARS[role]],
        **kw,
    )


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
