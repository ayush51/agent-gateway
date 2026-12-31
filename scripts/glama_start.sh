#!/bin/sh
# Starts the demo image built by scripts/glama_setup.sh: Postgres, then the gateway over stdio
# acting for one invented user (alice, support role by default; GATEWAY_USER changes it).
# Nothing may be written to stdout before the gateway starts: stdout carries the MCP protocol.
set -eu
cd "$(dirname "$0")/.."

PGDATA=/var/lib/postgresql/agent-gateway
su postgres -c "/usr/lib/postgresql/17/bin/pg_ctl -D $PGDATA -o '-c listen_addresses=127.0.0.1' -w start" >&2

# A token is the only identity the gateway accepts. Tokens last at most 15 minutes by design,
# so a session in this container ends with it; start a new one to continue.
GATEWAY_TOKEN=$(uv run --no-sync python -c "
import sys
from gateway import tokens
print(tokens.issue(sys.argv[1], ['search_documents', 'get_ticket', 'update_ticket'], ttl=900))
" "${GATEWAY_USER:-alice}")
export GATEWAY_TOKEN

# The gateway is pointed at the public key only, as in Compose. Unlike Compose, this one-container
# demo keeps the private key on the same disk, so it does not show the key separation.
export TOKEN_PUBLIC_KEY_FILE=keys/token-public.pem
exec uv run --no-sync python -m gateway.server
