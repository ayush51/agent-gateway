.PHONY: env up down reset test redteam evals demo bench

# Creates .env with random secrets. GEMINI_API_KEY is only needed for the agent and the evals.
env:
	@test -f .env && echo ".env already exists" || { \
	  for v in POSTGRES MIGRATOR_DB GATEWAY_DB WORKER_DB APPROVER_DB ADMIN_DB DASHBOARD_DB; do \
	    echo "$${v}_PASSWORD=$$(openssl rand -hex 16)"; done > .env; \
	  echo "TOKEN_SECRET=$$(openssl rand -hex 32)" >> .env; echo "GEMINI_API_KEY=" >> .env; \
	  chmod 600 .env; echo "created .env"; }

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

bench:  # latency through the real HTTP gateway
	uv run python -m scripts.bench
