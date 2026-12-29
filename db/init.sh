#!/bin/sh
# Runs once, as the Postgres superuser, when the data volume is first created.
# Creates one login role per component so no component holds more power than it needs.
# Passwords come from the environment; they never appear in a migration file.
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
CREATE ROLE migrator   LOGIN PASSWORD '$MIGRATOR_DB_PASSWORD';
CREATE ROLE gateway    LOGIN PASSWORD '$GATEWAY_DB_PASSWORD';
CREATE ROLE worker     LOGIN PASSWORD '$WORKER_DB_PASSWORD';
CREATE ROLE approver   LOGIN PASSWORD '$APPROVER_DB_PASSWORD';
CREATE ROLE admin      LOGIN PASSWORD '$ADMIN_DB_PASSWORD';
CREATE ROLE dashboard_ro LOGIN PASSWORD '$DASHBOARD_DB_PASSWORD';
CREATE ROLE issuer     LOGIN PASSWORD '$ISSUER_DB_PASSWORD';

-- migrator owns the database and the schema; nobody else gets DDL rights.
ALTER DATABASE $POSTGRES_DB OWNER TO migrator;
CREATE EXTENSION IF NOT EXISTS vector;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO migrator;
SQL
