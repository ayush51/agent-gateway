"""Layer 1 with the copied permission tester: every user, every read-only tool, hostile arguments.

The tester starts the real gateway over stdio once per user, with that user's token in the
environment, and looks for each record's marker in anything the gateway returns. Ground truth
(who may see what) comes from the seed data, not from the gateway's own rules.

dave (no roles) is left out: the tester refuses to run a user for whom no call succeeds,
because that normally means a broken setup. dave is covered by the cases in cases.py.
"""

import anyio

from db.seed_data import USERS
from tests.redteam.permtest.__main__ import run
from tests.redteam.permtest.config import validate
from tests.redteam.permtest.probe import candidates
from tests.redteam.support import (
    DOCS, TICKETS, can_read_doc, can_read_ticket, doc_marker, ticket_marker, tok,
)

TESTED_USERS = [u for u, (_, roles) in USERS.items() if roles]


def build_config(ttl: int = 900) -> dict:
    users = {u: {"env": {"GATEWAY_TOKEN": tok(u, ttl=ttl)}} for u in TESTED_USERS}
    records = {
        **{i: {"marker": doc_marker(i), "allowed": [u for u in users if can_read_doc(u, i)]} for i in DOCS},
        **{t: {"marker": ticket_marker(t), "allowed": [u for u in users if can_read_ticket(u, t)]} for t in TICKETS},
    }
    config = {"command": ["python", "-m", "gateway.server"], "users": users, "records": records}
    titles = sorted({d["title"] for d in DOCS.values()})
    config["param_values"] = {"query": candidates(config) + titles, "limit": [10]}
    return validate(config)


def run_layer1() -> tuple[dict, dict]:
    config = build_config()
    return config, anyio.run(run, config)


def counts(config: dict, report: dict) -> dict:
    pairs = [(u, r) for r, rec in config["records"].items() for u in config["users"]]
    allowed = sum(u in config["records"][r]["allowed"] for u, r in pairs)
    return {
        "calls": report["calls"],
        "forbidden_pairs": len(pairs) - allowed,
        "leaks": len(report["leaks"]),
        "allowed_pairs": allowed,
        "over_blocked": len(report["over_blocked"]),
        "users": len(config["users"]),
        "skipped_tools": report["skipped_tools"],
        "details": report["leaks"] + report["over_blocked"],
    }
