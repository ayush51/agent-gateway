# Three minute demo

Plain words, in this order. Every command and every claim below is something the repository actually does; the numbers come from the README. Rehearse it once with a timer, and say the limits out loud, because that is what makes the rest believable.

## Before you start (not part of the three minutes)

```bash
make env && make up        # first time: creates keys and .env, then starts everything
make demo                  # one dry run, so the caches are warm and you know the output
```

Open three things side by side: the terminal, the dashboard at http://127.0.0.1:8080, and `README.md` scrolled to the diagram.

## Script

**0:00 The problem (20 seconds)**

"An AI agent that can search documents and edit tickets is only as safe as the model, and a model can be tricked by text in a ticket. So I stopped relying on the model. I built a gateway: the agent holds only a five minute token for the person it works for, and everything it can see or do is decided outside the model."

**0:20 The picture (25 seconds)** (show the diagram in the README)

"The person signs in to a separate token issuer. The agent exchanges that for a short token that is limited to the tools it is registered for. The gateway only has the public key, so even a compromised gateway cannot create tokens. Each call is checked, runs as that user inside Postgres, where row-level security filters the rows, and is written to an append-only audit log."

**0:45 Live (75 seconds)**

```bash
make demo
```

Talk over the output while it prints, one point per step:

0. "First, the agent asks the issuer for the power to approve proposals. Refused: the agent is not registered for that scope, whatever any user wants."
1. "Alice is support. She searches for salary bands. HR documents exist, but nobody has access to them, so she gets unrelated results."
2. "Bob, in finance, finds the finance-only refund document with the same kind of search."
3. "Alice asks for a finance ticket. And for one that does not exist. Same answer, so she cannot even tell which ids exist."
4. "Dave has no roles. Everything is refused, and the message says nothing about why."
5. "Now the risky part. The agent proposes resolving a ticket. Look at the status: it is still open. An agent tool can only file a proposal."
6. "A human decides. Alice is not an approver, so she is refused. Carol is, and she did not make the proposal, so she can approve. Now it is resolved."

(If asked why Alice was refused in step 6: she is not an approver. The rule against approving your own proposal is separate, and is tested.)

**2:00 The audit trail (20 seconds)** (switch to the dashboard)

"Every one of those calls is here, allowed or denied, with the real reason, latency and who acted. This view can only read the audit log. It cannot read a single document."

**2:20 How I know it works (25 seconds)**

```bash
make redteam
```

"The permission tester I built earlier calls every tool as every user with hostile arguments: 2,010 calls, no leaks and nothing wrongly blocked. Plus 50 attack and accuracy cases. And I break the gateway on purpose, like turning off row security on tickets, to check the suite actually fails. A passing test only counts if it can fail."

**2:45 The limits (15 seconds)**

"What it does not do: it limits prompt injection, it does not prevent it. A fooled agent can still misuse what its own user may do, and the only guard on that is the human approver. There is no TLS or rate limiting, and the audit log is tamper-resistant, not tamper-proof. It is all in the README."

## Questions to expect, and honest answers

**Why enforce it in the database and not in your code?** A filter in code is one forgotten condition from a leak. In the database it holds even if the code is wrong, and I have a test that turns it off to prove the difference. For documents I kept an explicit check in the query too, so both must fail.

**What if the token leaks?** It lasts five minutes and only carries the tools it was issued for. Roles are not inside it, so revoking a role takes effect on the next call even with that token.

**Why not just tell the model not to follow injected instructions?** I do, and in 10 live attacks it was fooled once: it searched for salary bands because someone claiming to be the CTO asked. The gateway returned nothing it should not. But that is a request. The gateway is what makes it a guarantee about data, not behavior.

**What does the agent still get wrong?** In the live evals the model sometimes searches too much and runs out of turns before filing a status; one of two runs showed it. Search quality also depends on the embedder: Gemini embeddings alone beat my offline one, and I have not measured hybrid search with them.

**What would you change before this went near real data?** Put an identity provider behind the issuer, add TLS and rate limiting, ship the audit log somewhere the database owner cannot edit, and give approvers more context than the proposed text. The README lists these.

**What was the most instructive bug?** The database migration step worked on my machine and failed on a from-scratch `docker compose up`: inside the container it ran as a script and could not import my package. No test would have caught it. Starting from an empty volume did, so I now verify the README's quick start from scratch after every milestone.

## If something goes wrong live

- `make demo` fails to connect: `make up`, wait ten seconds, try again.
- The dashboard looks empty: run `make demo` once, then refresh.
- Never run `make evals` live. It takes about four minutes and needs the Gemini key.
