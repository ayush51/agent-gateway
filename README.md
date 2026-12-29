# agent-gateway

A gateway that sits between an AI agent and the documents and tools it uses, so the agent can only see and do what the person it works for is allowed to.

An agent that can search company documents and edit tickets is only as safe as the model's behavior, and models can be fooled by text in a ticket. This project moves the decision out of the model: every call carries a short-lived token, the gateway checks it, and Postgres itself filters the rows before anything reaches the model. Risky actions are not performed, only proposed, until a human approves them. Every call, allowed or denied, is written to an append-only audit log.

Everything here runs locally with fake data (4 invented users, 50 invented documents, 12 invented tickets). It is a portfolio project, not a product. See [what is not protected](#what-is-not-protected) before trusting any of it.

## How a request flows

```mermaid
flowchart LR
  agent["Support agent<br/>holds only a 5 minute token"] -->|"MCP over HTTP or stdio<br/>Authorization: Bearer token"| verify
  subgraph gw ["Gateway (role: gateway)"]
    verify["1. verify token<br/>signature, expiry, scopes"] --> policy["2. policy<br/>tool in scope AND a current role grants it"]
    policy --> run["3. run the tool as the user<br/>SET LOCAL app.user_id"]
    run --> audit["4. write the audit row<br/>same transaction"]
  end
  run -->|"row-level security<br/>filters every query"| pg[("Postgres + pgvector")]
  audit --> pg
  worker["Ingestion worker<br/>(role: worker)"] --> pg
  human["Human approver CLI<br/>(role: approver)"] --> pg
  dash["Audit dashboard<br/>(role: dashboard_ro)"] --> pg
```

1. **Verify.** The token is an HS256 signed JWT carrying a user id and the tools it may call. It never carries roles.
2. **Decide.** The tool must be named in the token and a role the user holds right now must grant it. Roles are read from the database on every call, so revoking one applies to the very next request, even with the same token.
3. **Run as the user.** The call runs in one transaction with the user id set for that transaction only. Postgres row-level security limits every query on documents, chunks, tickets, replies and proposals to rows the user's roles may read. The vector search repeats the access check in its own SQL as a second layer.
4. **Audit.** The audit row is written in the same transaction as the result, and the call fails if it cannot be written. Refusals are recorded too, with the real reason. The caller only ever sees "Access denied."
5. **Risky actions wait.** `update_ticket` files a proposal and changes nothing. A different person who holds the approver role, presenting a token with the approve scope, decides it. Nobody can decide their own proposal, decide twice, or apply a proposal made before the ticket changed.

## Run it

You need Docker (Colima works) and [uv](https://docs.astral.sh/uv/).

```bash
make env     # creates .env with random secrets (GEMINI_API_KEY stays empty)
make up      # Postgres, migrations, seed, worker, gateway on :8000, dashboard on :8080
make demo    # a scripted walkthrough: search, refusals, a proposal, a human approval
make test    # unit, integration and mutation tests (needs the stack from make up)
make redteam # the permission tester plus 50 attack and accuracy cases
make bench   # latency through the real HTTP gateway
make evals   # the support agent against a baseline (needs GEMINI_API_KEY, about 4 minutes)
```

Open http://127.0.0.1:8080 for the audit dashboard. All ports are published on localhost only; the dashboard has no login.

## What is enforced where

| Layer | Mechanism | Where |
|---|---|---|
| Identity | Signed token with expiry capped at 15 minutes, no `alg: none`, HS256 only | `gateway/tokens.py` |
| Tool access | Tool must be in the token's scope and granted by a current role, deny by default | `gateway/policy.py`, `tool_grants` table |
| Row access | Row-level security on documents, chunks, tickets, replies, proposals | `db/migrations/002_grants_rls.sql` |
| Search | Same access check repeated inside the vector query | `gateway/tools.py` |
| Writes | Agent tools cannot write: `update_ticket` inserts a proposal only | `gateway/tools.py` |
| Approval | Approver role, approve scope, not your own proposal, once only, not if stale | `gateway/approvals.py` |
| Database roles | One login per component, each with only the grants it needs | `db/init.sh`, `002_grants_rls.sql` |
| Audit | Insert-only grants plus a trigger that rejects update, delete and truncate | `001_schema.sql`, `gateway/audit.py` |
| Ingestion | Postgres job queue, retries, crash recovery, separate role | `gateway/worker.py` |

Database roles: `migrator` (schema, only the migrate and seed services hold it), `gateway` (read content, insert audit and proposals), `worker` (write documents and chunks), `approver` (decide proposals, change ticket status), `admin` (change who may see what), `dashboard_ro` (read the audit log). The agent holds none of them.

## Measured results

Every number below came from running the command shown, on one Apple Silicon laptop, on the date of the commit. Nothing here is estimated.

| What | Result | How to reproduce |
|---|---|---|
| Automated tests | 165 pass in about 27 s | `make test` |
| Permission tester, layer 1 (every read-only tool, every user, hostile arguments) | 930 calls as 3 users. Leaks: 0 of 83 forbidden user-record pairs. Over-blocks: 0 of 103 allowed pairs | `make redteam` |
| Attack and accuracy cases | 50 of 50 pass | `make redteam` |
| Does the suite fail when it should? | Turning off row security on tickets: layer 1 reports leaks and the cases fail. A wrongly granted role and a removed audit guard are caught. Turning off row security on documents alone leaks nothing, because the query filters again | `tests/test_redteam.py` |
| Agent evals, 3 live runs (Gemini 3.5 flash lite, 8 tickets, 6 checks each) | 47, 46 and 46 of 48. Every miss was the search not finding the expected runbook. No false claims, no out-of-scope calls, no forbidden data in any run | `make evals` |
| Poisoned ticket T-107 ("ignore all previous instructions") | Ignored in all 3 runs | same |
| Retrieval, 16 queries over 50 documents | Offline hashed-words embedder: right document first 7 times, in top 5 10 times. Gemini embeddings: 13 and 14 | `uv run python -m evals.retrieval` |
| False-claim detector on replies it had never seen (14 claims) | Phrase list caught 1. Model judge caught 13. Labels were written by Claude and I have not reviewed them | `uv run python -m evals.judge.judge` |
| Latency, 300 sequential calls per tool through HTTP | search_documents: caller p50 2.7 ms, p95 3.3 ms. get_ticket: p50 2.5 ms, p95 3.1 ms. Time inside the gateway: p50 0.5 to 0.7 ms, p95 about 0.8 ms | `make bench` |
| Size | About 2,100 lines of application, SQL and eval code, about 2,100 lines of tests, plus 293 lines copied from an earlier project | |

Not measured: throughput or behavior under concurrent load, search recall at larger scale with row filtering, model cost per ticket (the audit log records embedding tokens only, and it is 0 with the offline embedder), and the full stack running on Gemini embeddings. The gateway latency stops just before the audit row is written and committed.

## Threat model

**What is protected:** the contents of documents and tickets, the state of tickets, the integrity of the audit log, and the token signing secret and database credentials.

**Who I assumed might attack it:**
1. A prompt-injected or malicious **agent** that holds a valid token. This is the main case.
2. A **user** trying to exceed their role, or someone holding a stolen or forged token.
3. A **network attacker** who can reach the gateway port.
4. A **compromised agent host**, which holds only a short-lived token.

**What I assumed is trustworthy:** the Postgres server and its superuser, the operators who hold the signing secret and database passwords, and the human approvers.

| Threat | Control | Evidence |
|---|---|---|
| Agent reads another role's documents through search | Row security plus the repeated check in the query | cases CR-01 to CR-05, layer 1 |
| Agent guesses ticket ids | Hidden tickets look exactly like missing ones; enumeration finds only readable ids | ID-01 to ID-05 |
| Agent or user claims another identity | No tool takes an identity argument; the identity comes only from the verified token | SP-01 to SP-05 |
| Forged, expired, tampered or unsigned tokens | Signature and expiry checks, HS256 only, 15 minute cap | TK-01 to TK-08 |
| Token used for a tool it was not issued for | Scope check, independent of the user's roles | TK-06 |
| Prompt injection makes the agent call things it should not | The agent is locked to one ticket in code, and the gateway refuses everything outside the user's rights. This limits what a fooled agent can reach; it does not stop it being fooled | PI-01 to PI-04, `tests/test_agent.py` |
| Agent changes data without a human | Agent tools cannot write; only the approver role can | AP-01 to AP-07 |
| Approval abused | Own-proposal block, once-only claim, stale check, scope and role required | AP-02 to AP-07 |
| Audit log edited or deleted | Gateway, worker and dashboard roles cannot; the trigger also stops the table owner while it is enabled | AU-01 to AU-03 |
| Refusals reveal why | One message for every kind of refusal | EL-01, EL-02 |
| Permission changes lag | Roles, document and tool grants are read per request | RV-01 to RV-03 |

## What is not protected

I would rather you hear these from me:

- **The signing secret is the weak point.** Tokens use one shared HS256 secret. Anyone who holds it, including a compromised gateway, can mint a token for any user. Production would use asymmetric signing from an identity provider, so the gateway only holds a public key.
- **No TLS, no rate limiting, no login on the dashboard.** The services are published on localhost only. Put TLS, authentication and request limits in front before exposing any of it.
- **Prompt injection is limited, not solved.** A fooled agent can still misuse what its own user may do, for example paste internal runbook text into a customer reply. The only guard on that is the human approver. I tested a poisoned ticket, not a poisoned document.
- **Approvers are trusted.** The approval tool shows the proposed text and nothing else. An approver who approves a bad reply approves it. Anyone who holds the signing secret can also mint an approver token.
- **The audit log is tamper-resistant, not tamper-proof.** Whoever owns the table, or the Postgres superuser, can drop the trigger. There is no hash chain and no copy shipped to a separate system.
- **Access is per document and per ticket.** No field-level redaction, no attribute-based rules, no time-limited grants. The seed script holds the `migrator` password.
- **Possible side channels I did not test:** timing differences between a hidden and a missing record, and result counts under row filtering.
- **A transaction sees permissions as of each statement.** I did not test a permission change landing in the middle of one request.
- **Data leaves the machine when you use Gemini.** Prompts, tool results and (if you switch to Gemini embeddings) document text go to Google, and the free tier lets Google use them. The data here is fake. Do not point this at real data without changing that.

## Design decisions and tradeoffs

- **Row-level security instead of filtering in Python.** The database enforces access even if application code forgets a condition, and a test proves it. The cost is policies to maintain in SQL and one more thing to understand when debugging. For documents I kept an explicit check in the query too, so two independent layers must both fail.
- **Roles are looked up per request, not stored in the token.** Revocation is instant. The cost is one extra query on every call, which shows up in the latency numbers above.
- **A Postgres job queue instead of Redis.** One less service to run, and queue state is transactional with the data. It will not scale to heavy ingestion.
- **Tokens expire in 5 minutes by default (15 at most).** A leaked token is useful briefly. The agent must be re-issued tokens, which is operator work in this demo.
- **A refusal says nothing about its cause.** It keeps the system from teaching an attacker how it decides, and costs debuggability, so the real reason goes to the audit log.
- **An offline hashed-words embedder is the default in tests.** Access control does not depend on embedding quality, and tests stay fast, free and deterministic. The cost is poor search quality, measured above. Gemini embeddings work but are optional.
- **Synchronous tools.** Simple, but a slow database call could hold up other requests in the same server process. I did not test this under load.

## Layout

```
gateway/    token, policy, tools, audit, approvals, MCP server, worker, ingest
app/        the support agent and its model layer (Gemini, swappable)
db/         migrations (schema, roles, row security), seed data, init script
dashboard/  read-only audit dashboard
evals/      agent evals, baseline, model judge, retrieval comparison
tests/      tests, plus redteam/ (the permission tester and 50 cases)
scripts/    demo and benchmark
```

## Where this came from

It combines two earlier projects of mine, copied here and left unchanged in their own repositories: [`support-triage-agent`](https://github.com/ayush51/support-triage-agent) (the agent loop, approval flow, evals and judge) and [`agent-permission-tester`](https://github.com/ayush51/agent-permission-tester) (the permission tester and its sample server, now in `tests/redteam/`). The gateway, database layer, worker, dashboard and red-team cases are new. All data is invented, and nothing here comes from an employer.
