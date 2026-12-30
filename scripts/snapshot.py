"""Write the dashboard's numbers to results/dashboard.json, for the public page on the portfolio site.

    make reset && make demo && make redteam && make snapshot

Run it on a fresh database, so the file describes exactly the demo plus one red-team run and no
test traffic. Reads as dashboard_ro, the same read-only role the dashboard uses. Every user,
document and ticket in the audit log is made up, which is why publishing it is fine.
"""

import json
from datetime import datetime, timezone

import psycopg

from dashboard import queries
from gateway.config import ROOT, conninfo, load_env

OUT = ROOT / "results" / "dashboard.json"


def main() -> None:
    load_env()
    redteam = json.loads((ROOT / "reports" / "redteam.json").read_text())
    with psycopg.connect(conninfo("dashboard_ro"), autocommit=True) as conn:
        data = {
            "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": "A fresh database after the scripted demo and one red-team run.",
            "summary": queries.summary(conn),
            "recent_denied": queries.audit(conn, allowed=False, limit=15),
            "recent": queries.audit(conn, limit=15),
            "redteam": {
                "layer1": {k: redteam["layer1"][k] for k in ("calls", "users", "forbidden_pairs", "leaks", "allowed_pairs", "over_blocked")},
                "cases": {k: redteam["cases"][k] for k in ("total", "passed", "by_category")},
            },
        }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(data, indent=1) + "\n")
    s = data["summary"]
    print(f"wrote {OUT.relative_to(ROOT)}: {s['calls']} calls, {s['denied']} denied")


if __name__ == "__main__":
    main()
