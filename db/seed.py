"""Seed users, roles, tickets, and queue the documents for the ingestion worker.

Runs as the migrator role. Documents are not inserted here: they go through the job
queue, exactly like a real upload would.
"""

import json
import os

import psycopg

from db.migrate import dsn
from db.seed_data import CLIENTS, ROLES, TOOL_GRANTS, USERS, documents, tickets
from issuer.hashing import hash_secret


def seed_reference(conn) -> None:
    """Users, roles, tickets and their ACLs. Safe to run repeatedly."""
    for role in ROLES:
        conn.execute("INSERT INTO roles VALUES (%s) ON CONFLICT DO NOTHING", (role,))
    for uid, (name, roles) in USERS.items():
        conn.execute(
            "INSERT INTO users VALUES (%s, %s) ON CONFLICT DO NOTHING", (uid, name)
        )
        for role in roles:
            conn.execute(
                "INSERT INTO user_roles VALUES (%s, %s) ON CONFLICT DO NOTHING", (uid, role)
            )
    for role, tools in TOOL_GRANTS.items():
        for tool in tools:
            conn.execute(
                "INSERT INTO tool_grants VALUES (%s, %s) ON CONFLICT DO NOTHING", (role, tool)
            )
    for t in tickets():
        conn.execute(
            "INSERT INTO tickets (id, subject, body) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (t["id"], t["subject"], t["body"]),
        )
        for role in t["roles"]:
            conn.execute(
                "INSERT INTO ticket_acl VALUES (%s, %s) ON CONFLICT DO NOTHING", (t["id"], role)
            )


def seed_credentials(conn) -> None:
    """Demo passwords and OAuth clients. Skipped when the secrets are not in the environment."""
    password = os.environ.get("DEMO_PASSWORD")
    if password:
        for uid in USERS:
            conn.execute(
                "INSERT INTO credentials VALUES (%s, %s) ON CONFLICT (user_id) DO UPDATE SET password_hash = EXCLUDED.password_hash",
                (uid, hash_secret(password)),
            )
    for client_id, (env_var, scopes) in CLIENTS.items():
        if os.environ.get(env_var):
            conn.execute(
                "INSERT INTO oauth_clients VALUES (%s, %s, %s) ON CONFLICT (client_id) DO UPDATE "
                "SET secret_hash = EXCLUDED.secret_hash, allowed_scopes = EXCLUDED.allowed_scopes",
                (client_id, hash_secret(os.environ[env_var]), scopes),
            )


def main() -> None:
    with psycopg.connect(dsn()) as conn:
        seed_reference(conn)
        seed_credentials(conn)
        queued = 0
        for doc in documents():
            cur = conn.execute(
                "INSERT INTO jobs (kind, payload) SELECT 'ingest_document', %s::jsonb "
                "WHERE NOT EXISTS (SELECT 1 FROM documents WHERE id = %s) "
                "AND NOT EXISTS (SELECT 1 FROM jobs WHERE kind = 'ingest_document' "
                "AND payload->>'id' = %s AND status IN ('queued', 'running'))",
                (json.dumps(doc), doc["id"], doc["id"]),
            )
            queued += cur.rowcount
    print(f"seeded {len(USERS)} users, {len(tickets())} tickets, queued {queued} documents")


if __name__ == "__main__":
    main()
