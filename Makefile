.PHONY: keys env up down reset test redteam evals demo record bench load snapshot

# RS256 signing keys. Only the issuer is ever given the private one.
keys:
	@mkdir -p keys; test -f keys/token-private.pem || { \
	  openssl genrsa -out keys/token-private.pem 2048 2>/dev/null; \
	  openssl rsa -in keys/token-private.pem -pubout -out keys/token-public.pem 2>/dev/null; \
	  chmod 600 keys/token-private.pem; echo "created signing keys"; }

# Creates .env with random secrets. GEMINI_API_KEY is only needed for the agent and the evals.
env: keys
	@test -f .env && echo ".env already exists" || { \
	  for v in POSTGRES MIGRATOR_DB GATEWAY_DB WORKER_DB APPROVER_DB ADMIN_DB DASHBOARD_DB ISSUER_DB; do \
	    echo "$${v}_PASSWORD=$$(openssl rand -hex 16)"; done > .env; \
	  for v in DEMO_PASSWORD AGENT_CLIENT_SECRET APPROVER_CLIENT_SECRET; do echo "$$v=$$(openssl rand -hex 12)"; done >> .env; \
	  echo "GEMINI_API_KEY=" >> .env; chmod 600 .env; echo "created .env"; }

up:
	docker compose up -d --build

down:
	docker compose down

reset:  # wipes the database volume, then starts from scratch
	docker compose down -v
	docker compose up -d --build

test:
	uv run pytest -q

redteam:
	uv run python -m tests.redteam.run

evals:  # needs GEMINI_API_KEY; takes about four minutes
	uv run python -m evals.run

demo:
	uv run python -m scripts.demo

record:  # docs/demo.gif from the real demo; needs vhs (brew install vhs) and the stack running
	vhs docs/demo.tape

bench:  # latency through the real HTTP gateway
	uv run python -m scripts.bench

load:  # concurrent clients through the real HTTP gateway, checking every response for leaks
	uv run python -m scripts.load

snapshot:  # numbers for the public dashboard page; run on a fresh database after demo and redteam
	uv run python -m scripts.snapshot
