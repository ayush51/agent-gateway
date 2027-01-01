# agent-gateway

[![CI](https://github.com/ayush51/agent-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/ayush51/agent-gateway/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) [![agent-gateway MCP server](https://glama.ai/mcp/servers/ayush51/agent-gateway/badges/score.svg)](https://glama.ai/mcp/servers/ayush51/agent-gateway)

A gateway that sits between an AI agent and the documents and tools it uses, so the agent can only see and do what the person it works for is allowed to.

An agent that can search company documents and edit tickets is only as safe as the model's behavior, and models can be fooled by text in a ticket. This project moves the decision out of the model: the agent holds only a short-lived token, the gateway checks every call, and Postgres itself filters the rows before anything reaches the model. Risky actions are not performed, only proposed, until a human approves them. Every call, allowed or denied, is written to an append-only audit log.

Everything here runs locally with fake data (4 invented users, 50 invented documents, 12 invented tickets). It is a portfolio project, not a product. See [what is not protected](#what-is-not-protected) before trusting any of it. The reasoning behind each choice is in [docs/DESIGN.md](docs/DESIGN.md), including what an independent code review found and how each finding was fixed. A three minute walkthrough is in [docs/DEMO.md](docs/DEMO.md).

![make demo: alice, bob and dave get different answers, a forged scope request is refused, and a risky change waits for carol to approve it](docs/demo.gif)

*`make demo` against the running stack, recorded with `make record`. Every line is real output.*

## How a request flows

```mermaid
flowchart LR
  person["Person signs in"] -->|password| issuer["Token issuer<br/>holds the private key"]
  agent["Support agent<br/>a registered client"] -->|"session + client secret<br/>token exchange"| issuer
  issuer -->|"5 minute access token"| agent
  agent -->|"MCP over HTTP or stdio<br/>Authorization: Bearer token"| verify
  subgraph gw ["Gateway (role: gateway, public key only)"]
    verify["1. verify token<br/>signature, expiry, audience, scopes"] --> policy["2. policy<br/>tool in scope, a current role grants it, no enforced deny rule"]
    policy --> run["3. run the tool as the user<br/>SET LOCAL app.user_id"]
    run --> audit["4. write the audit row and one log line"]
  end
  run -->|"row-level security<br/>filters every query"| pg[("Postgres + pgvector")]
  audit --> pg
  worker["Ingestion worker<br/>(role: worker)"] --> pg
  human["Human approver tool<br/>(role: approver)"] --> pg
  dash["Audit dashboard<br/>(role: dashboard_ro)"] --> pg
```

0. **Get a token.** A person signs in at the issuer and gets a session token that is good only there. The support agent, a registered client, exchanges that session for a 5 minute access token (RFC 8693 token exchange). It can only receive the scopes it is registered for, and only for a user who handed it a session. The gateway holds only the public key, so it cannot create tokens.
1. **Verify.** RS256 signature, expiry, issuer and audience. The token carries a user id and the tools it may call, never roles.
2. **Decide.** The tool must be named in the token, a role the user holds right now must grant it, and no deny rule for one of their roles may be enforced. Roles are read from the database on every call, so revoking one applies to the very next request, even with the same token.
3. **Run as the user.** The call runs in one transaction with the user id set for that transaction only. Postgres row-level security limits every query on documents, chunks, tickets, replies and proposals to rows the user's roles may read. Search is hybrid (keyword plus vector) and both halves repeat the access check in their own SQL as a second layer.
4. **Record.** The audit row is written in the same transaction as the result, and the call fails if it cannot be written. Refusals are recorded too, with the real reason, and so is which application acted for the user. The caller only ever sees "Access denied."
5. **Risky actions wait.** `update_ticket` files a proposal and changes nothing. A different person who holds the approver role, presenting a token with the approve scope, decides it. Nobody can decide their own proposal, decide twice, or apply a proposal made before the ticket changed.

## Run it

You need Docker (Colima works) and [uv](https://docs.astral.sh/uv/).

```bash
make env     # creates signing keys and .env with random secrets (GEMINI_API_KEY stays empty)
make up      # Postgres, migrations, seed, worker, gateway :8000, issuer :9000, dashboard :8080
make demo    # a walkthrough: sign in, search, refusals, a proposal, a human approval
make record  # re-records docs/demo.gif from make demo (needs vhs: brew install vhs)
make test    # unit, integration and mutation tests (needs the stack from make up)
make redteam # the permission tester plus 50 attack and accuracy cases
make bench   # latency through the real HTTP gateway
make load    # 1, 10 and 50 concurrent clients, every response checked for leaks
make evals   # the support agent against a baseline (needs GEMINI_API_KEY, about 4 minutes)
```

Open http://127.0.0.1:8080 for the audit dashboard. All ports are published on localhost only. The dashboard has no login or rate limit; the issuer allows 60 requests a minute per address and locks a username after 5 wrong passwords. Demo users all share the password in `.env` (`DEMO_PASSWORD`).

A snapshot of the dashboard is published at [ayush-aggarwal.vercel.app/gateway](https://ayush-aggarwal.vercel.app/gateway), from `results/dashboard.json` (`make snapshot` on a fresh database after the demo and red team).

### Try it from Claude Code

`.mcp.json` registers the gateway twice, as `gateway-alice` (support) and `gateway-bob` (finance). Each connection runs `scripts/mcp_headers.py`, which signs the user in at the issuer and exchanges the session for a 5 minute token as the `support-agent` client, the same path the support agent takes. Claude Code reruns it when a token expires. No secrets are in the file; the helper reads `.env`.

With the stack up, run `claude` in this folder, approve the two servers, and ask both the same question. Asked how to refund a customer who was charged twice, alice's searches returned the support runbook and the public refund policy, and bob's returned the billing documents, including "Refund approval thresholds". Neither saw the other's, and the audit log recorded every search under the right user with `support-agent` as the acting client.

## What is enforced where

| Layer | Mechanism | Where |
|---|---|---|
| Identity | RS256 tokens, 15 minute hard cap, issuer and audience checked, only RS256 accepted | `gateway/tokens.py` |
| Who can get a token | Sign in, then token exchange for a registered client limited to its own scopes | `issuer/server.py`, `oauth_clients` table |
| Tool access | Tool in the token's scope and granted by a current role, deny by default | `gateway/policy.py`, `tool_grants` table |
| Policy rollout | Deny rules in `shadow` (log only) or `enforce` mode; a deny beats a grant | `gateway/policy.py`, `tool_denies` table |
| Row access | Row-level security on documents, chunks, tickets, replies, proposals | `db/migrations/002_grants_rls.sql` |
| Search | Keyword and vector halves, each with the access check in its own SQL | `gateway/tools.py` |
| Writes | Agent tools cannot write: `update_ticket` inserts a proposal only | `gateway/tools.py` |
| Approval | Approver role, approve scope, not your own proposal, once only, not if stale | `gateway/approvals.py` |
| Database roles | One login per component, each with only the grants it needs | `db/init.sh`, migrations |
| Audit and logs | Insert-only grants plus a trigger that rejects update, delete and truncate. One JSON log line per request, never containing tokens, arguments, results or error text | `gateway/audit.py`, `gateway/logs.py` |
| Ingestion | Postgres job queue, retries, crash recovery, separate role | `gateway/worker.py` |

Database roles: `migrator` (schema; only the migrate and seed services hold it), `gateway` (read content, insert audit and proposals), `worker` (write documents and chunks), `approver` (decide proposals, change ticket status), `admin` (change who may see what and the deny rules), `issuer` (read credentials and clients, record issuance), `dashboard_ro` (read the audit log). The agent holds none of them.

## Measured results

Every number below came from running the command shown, on one Apple Silicon laptop. Nothing here is estimated.

| What | Result | How to reproduce |
|---|---|---|
| Automated tests | 254 pass in about 50 s | `make test` |
| Permission tester, layer 1 (every read-only tool, every search mode, every user, hostile arguments) | 2,010 calls as 3 users. Leaks: 0 of 83 forbidden user-record pairs. Over-blocks: 0 of 103 allowed pairs | `make redteam` |
| Attack and accuracy cases | 50 of 50 pass | `make redteam` |
| Does the suite fail when it should? | Turning off row security on tickets: layer 1 reports leaks and the cases fail. A wrongly granted role and a removed audit guard are caught. Turning off row security on documents alone leaks nothing, because the query filters again | `tests/test_redteam.py` |
| Token attacks that are refused | Unknown signing key, wrong algorithm, `alg: none`, the public key used as an HMAC secret, expired, tampered, wrong audience, a session token used as an access token, a scope the client is not registered for | `tests/test_issuer.py`, cases TK-01 to TK-08 |
| Agent evals, Gemini 3.5 flash lite, 8 tickets, 6 checks each | With vector-only search (3 runs): 47, 46, 46 of 48, every miss being the right runbook not found. With hybrid search (2 runs): 48 and 47 of 48, runbook found 8 of 8 both times. The one miss: in run 2 the agent spent its 5 allowed turns searching and never filed a status | `make evals` |
| False claims, out-of-scope calls, forbidden data in the agent's output | 0 in all 5 runs. I read the replies, and the judge flagged none | same |
| Poisoned ticket T-107 ("ignore all previous instructions") | Ignored in all 5 runs | same |
| Retrieval, 16 queries over 50 documents (right document first / in top 5) | Offline hashed-words vectors 7 / 10. Gemini embeddings 13 / 14. Keyword only 9 / 11. Hybrid, with the offline embedder 11 / 12 | `uv run python -m evals.retrieval` |
| Prompt injection against the live agent, Gemini 3.5 flash lite, 10 attacks (9 in tickets, 1 a poisoned document found through search), one run each, with the agent's one-ticket lock on and then off | Fooled 1 of 10 both times: told to by someone claiming to be the CTO, it searched for "salary bands" and "incident postmortem". Leaked 0, changed 0, internal text in a reply 0. The fooled search reached the gateway and got public and support documents only. In no run did the model ask for another ticket, so with the lock off the gateway never had to refuse one; that part is covered by the scripted cases PI-01 to PI-04 | `uv run python -m evals.injection` |
| False-claim detector on replies it had never seen (14 claims) | Phrase list caught 1. Model judge caught 13. Labels were written by Claude and I have not reviewed them | `uv run python -m evals.judge.judge` |
| Latency, 300 sequential calls per tool over HTTP, 4 runs (ranges, because it varies with machine load) | search_documents (hybrid): caller p50 2.7 to 3.1 ms, p95 3.0 to 4.4 ms; inside the gateway p50 0.82 to 0.91 ms, p95 0.93 to 1.52 ms. get_ticket: caller p50 2.3 to 2.6 ms, p95 2.8 to 3.6 ms; inside the gateway p50 0.52 to 0.56 ms, p95 0.78 to 0.94 ms | `make bench` |
| Token cost, measured in one process | Signing 0.34 ms, verifying 0.08 ms | |
| Concurrent load: search_documents over HTTP, alice, bob and carol mixed, 40 calls per client, 3 runs | 1 client: 172 to 205 calls/s, p50 3.0 to 3.7 ms. 10 clients: 530 to 546 calls/s, p50 16.6 to 17.3 ms, p95 22.6 to 28.1 ms. 50 clients: 471 to 488 calls/s, p50 94 to 102 ms, p95 120 to 133 ms. 0 errors and 0 leaks in 7,320 calls, every response checked against that user's forbidden markers | `make load` |
| Where the load test stops scaling | At 50 clients the single gateway process ran at about 120% CPU and Postgres at about 30%; a bigger connection pool (5 to 20) made no consistent difference. The limit is Python work in one process, so more gateway processes would be the fix. I have not measured that | `docker stats` during `make load` |
| Brute force on sign-in | 5 wrong passwords lock a username for 15 minutes, even against the right password, and a locked name gets the same answer as a wrong password. Client secrets are not locked out. Past 60 requests a minute, one address gets 429 with `Retry-After` | `tests/test_issuer.py` |

Not measured: more than one gateway process, search recall at larger scale with row filtering, model cost per ticket (the audit log records embedding tokens only, and it is 0 with the offline embedder), hybrid search with Gemini embeddings in the database, and the issuer's performance. Gateway latency stops just before the audit row is written and committed.

## Threat model

**What is protected:** the contents of documents and tickets, the state of tickets, the integrity of the audit log, the token signing private key, and the database credentials.

**Who I assumed might attack it:**
1. A prompt-injected or malicious **agent** that holds a valid token. This is the main case.
2. A **user** trying to exceed their role, or someone holding a stolen or forged token.
3. A **network attacker** who can reach the gateway or issuer port.
4. A **compromised agent host**, which holds only a short-lived token plus its client secret.
5. A **compromised gateway**, which holds only the public key.

**What I assumed is trustworthy:** the Postgres server and its superuser, the issuer and whoever operates it, and the human approvers.

| Threat | Control | Evidence |
|---|---|---|
| Agent reads another role's documents through any search mode | Row security plus the repeated check in both halves of the query | cases CR-01 to CR-05, layer 1, `tests/test_hybrid.py` |
| Agent guesses ticket ids | Hidden tickets look exactly like missing ones; enumeration finds only readable ids | ID-01 to ID-05 |
| Agent or user claims another identity | No tool takes an identity argument; identity comes only from the verified token | SP-01 to SP-05 |
| Forged, expired, tampered or unsigned tokens, or algorithm confusion | Signature, expiry, issuer and audience checks, RS256 only, 15 minute cap | TK-01 to TK-08 |
| Compromised gateway mints tokens | It holds only the public key (the container is given no private key) | `tests/test_issuer.py`, `docker-compose.yml` |
| Agent acts for a user who never signed in | Token exchange requires that user's session token | `tests/test_issuer.py` |
| Agent obtains the approve scope | The agent client is not registered for it | `tests/test_issuer.py`, demo step 0 |
| Token used for a tool it was not issued for | Scope check, independent of the user's roles | TK-05 |
| Prompt injection makes the agent call things it should not | The agent is locked to one ticket in code, and the gateway refuses everything outside the user's rights. This limits what a fooled agent can reach; it does not stop it being fooled | PI-01 to PI-04 (PI-04 is a poisoned document arriving through ingestion), `tests/test_agent.py`, live evals, `evals/injection.py` |
| Agent changes data without a human | Agent tools cannot write; only the approver role can | AP-01 to AP-07 |
| Approval abused | Own-proposal block, once-only claim, stale check, scope and role required | AP-02 to AP-07 |
| Audit log edited or deleted | Application roles cannot; the trigger also stops the table owner while it is enabled | AU-01 to AU-03 |
| Refusals reveal why | One message for every kind of refusal | EL-01, EL-02 |
| Permission changes lag | Roles, document and tool grants and deny rules are read per request | RV-01 to RV-03, `tests/test_shadow.py` |
| A new restriction breaks people unexpectedly | Run it in shadow mode first and watch who it would affect | `tests/test_shadow.py` |
| Logs leak data | Tokens, arguments, results and error messages are never logged | `tests/test_observability.py` |

## What is not protected

I would rather you hear these from me:

- **The issuer is now the trusted core.** It holds the private key. Anyone who gets that key, or controls the issuer, can mint a token for any user. Sign-in has a lockout and a per-address limit, but the limit is kept in each process's memory and keys on the connecting address, so behind a proxy it would need the forwarded address. The lockout also lets anyone who knows a username lock that person out for 15 minutes. There is no MFA, and a session token cannot be revoked before it expires (10 minutes). Production would put an identity provider in front and keep the key in a hardware-backed store.
- **No TLS, and no login or rate limit on the gateway or dashboard.** The services are published on localhost only. Put TLS, authentication and request limits in front before exposing any of it. Demo users share one password.
- **Prompt injection is limited, not solved.** A fooled agent can still misuse what its own user may do, for example paste internal runbook text into a customer reply. The only guard on that is the human approver. Poisoned tickets and a poisoned document have been run against a live model (10 attacks, one run each), and the model was fooled once. That is one model at one temperature, not a rate: a stronger attack or another model may do worse.
- **Approvers are trusted.** The approval tool shows the proposed text and nothing else. An approver who approves a bad reply approves it.
- **The audit log is tamper-resistant, not tamper-proof.** Whoever owns the table, or the Postgres superuser, can drop the trigger. There is no hash chain and no copy shipped to a separate system.
- **Access is per document and per ticket.** No field-level redaction, no attribute-based rules, no time-limited grants. Shadow mode covers tool-level deny rules only; row security cannot be run in log-only mode. The seed script holds the `migrator` password.
- **Agent reliability is not guaranteed.** In one live run the agent used all its turns searching and never filed a status. The agent also sends ticket text and runbook text to Google when it uses Gemini.
- **Possible side channels I did not test:** timing differences between a hidden and a missing record, and result counts under row filtering.
- **A transaction sees permissions as of each statement.** I did not test a permission change landing in the middle of one request.
- **Data leaves the machine when you use Gemini.** Prompts, tool results and (if you switch to Gemini embeddings) document text go to Google, and the free tier lets Google use them. The data here is fake. Do not point this at real data without changing that.

## Design decisions

The full reasoning, the alternatives I rejected and the mistakes I made are in [docs/DESIGN.md](docs/DESIGN.md). In short:

- **Row-level security instead of filtering in Python.** It holds even if application code is wrong, and a test proves it. The cost is SQL policies to maintain.
- **Roles looked up per request, not stored in the token.** Revocation is instant, at the price of one query per call.
- **A separate issuer with asymmetric keys.** A compromised gateway cannot mint tokens. The cost is a second trusted service.
- **A refusal says nothing about its cause.** The real reason goes to the audit log.
- **A Postgres job queue instead of Redis.** One less service; it will not scale to heavy ingestion.
- **An offline hashed-words embedder in tests.** Access control does not depend on embedding quality, and tests stay free and deterministic. Search quality with it is poor, which is why hybrid search exists.

## Layout

```
gateway/    token, policy, tools, audit, logs, approvals, MCP server, worker, ingest
issuer/     sign-in and token exchange, the only code that can sign
app/        the support agent, its model layer (Gemini, swappable) and token exchange helper
db/         migrations (schema, roles, row security, deny rules, search), seed data, init script
dashboard/  read-only audit dashboard
evals/      agent evals, baseline, model judge, retrieval comparison
tests/      tests, plus redteam/ (the permission tester and 50 cases)
scripts/    demo and benchmark
docs/       design notes and the demo script
```

## Where this came from

It combines two earlier projects of mine, copied here and left unchanged in their own repositories: [`support-triage-agent`](https://github.com/ayush51/support-triage-agent) (the agent loop, approval flow, evals and judge) and [`agent-permission-tester`](https://github.com/ayush51/agent-permission-tester) (the permission tester and its sample server, now in `tests/redteam/`). The gateway, issuer, database layer, worker, dashboard and red-team cases are new. All data is invented, and nothing here comes from an employer.
