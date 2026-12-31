#!/bin/sh
# Builds a self-contained demo of the gateway into one image, for Glama's automated checks.
# Runs once at image build, as root. Production uses docker-compose.yml instead.
#
# Postgres runs inside the container with the same roles, migrations, row security and invented
# seed data as the Compose stack. Every secret here is random, generated at build time, and good
# only inside this container.
set -eu
cd "$(dirname "$0")/.."
# Meant for a fresh clone inside an image. Never overwrite a real checkout's secrets.
if [ -e .env ] || [ -e keys/token-private.pem ]; then echo "refusing: .env or keys already exist" >&2; exit 1; fi

apt-get update
apt-get install -y --no-install-recommends postgresql-17 postgresql-17-pgvector openssl
rm -rf /var/lib/apt/lists/*

# Throwaway secrets and signing keys, read by gateway/config.py from .env.
{
  for v in MIGRATOR_DB GATEWAY_DB WORKER_DB APPROVER_DB ADMIN_DB DASHBOARD_DB ISSUER_DB; do
    echo "${v}_PASSWORD=$(openssl rand -hex 16)"
  done
  for v in DEMO_PASSWORD AGENT_CLIENT_SECRET APPROVER_CLIENT_SECRET; do echo "$v=$(openssl rand -hex 12)"; done
  echo "DB_HOST=127.0.0.1"
  echo "DB_PORT=5432"
} > .env
mkdir -p keys
openssl genrsa -out keys/token-private.pem 2048 2>/dev/null
openssl rsa -in keys/token-private.pem -pubout -out keys/token-public.pem 2>/dev/null

# Local superuser over the socket only; every application role signs in with its password.
PGDATA=/var/lib/postgresql/agent-gateway
PGBIN=/usr/lib/postgresql/17/bin
install -d -o postgres -g postgres "$PGDATA"
su postgres -c "$PGBIN/initdb -D $PGDATA --auth-local=peer --auth-host=scram-sha-256 -U postgres -E UTF8 --locale=C.UTF-8" >/dev/null
su postgres -c "$PGBIN/pg_ctl -D $PGDATA -o '-c listen_addresses=127.0.0.1' -w start" >/dev/null
su postgres -c "createdb agent_gateway"

set -a; . ./.env; set +a
POSTGRES_USER=postgres POSTGRES_DB=agent_gateway su postgres -p -c "sh db/init.sh" >/dev/null
uv run python -m db.migrate
uv run python -m db.seed
uv run python -m gateway.worker --drain
docs=$(su postgres -c "psql -tAc 'SELECT count(*) FROM documents' agent_gateway")
[ "$docs" -gt 0 ] || { echo "no documents were ingested" >&2; exit 1; }
echo "$docs documents ingested"

su postgres -c "$PGBIN/pg_ctl -D $PGDATA -w stop" >/dev/null
echo "demo database built"
