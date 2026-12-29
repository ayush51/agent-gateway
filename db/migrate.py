"""Apply db/migrations/*.sql in order, once each, as the migrator role."""

import os
import pathlib

import psycopg

MIGRATIONS = pathlib.Path(__file__).parent / "migrations"


def dsn() -> str:
    return (
        f"host={os.environ.get('DB_HOST', 'localhost')} port={os.environ.get('DB_PORT', '5433')} "
        f"dbname={os.environ.get('POSTGRES_DB', 'agent_gateway')} user=migrator "
        f"password={os.environ['MIGRATOR_DB_PASSWORD']}"
    )


def main() -> None:
    with psycopg.connect(dsn(), autocommit=True) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)")
        done = {r[0] for r in conn.execute("SELECT name FROM schema_migrations")}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name in done:
                continue
            with conn.transaction():
                conn.execute(path.read_text())
                conn.execute("INSERT INTO schema_migrations VALUES (%s)", (path.name,))
            print(f"applied {path.name}")


if __name__ == "__main__":
    main()
