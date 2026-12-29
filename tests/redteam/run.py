"""Run the whole red-team suite and report a pass rate.

    uv run python -m tests.redteam.run

Layer 1: the permission tester calls every read-only tool as every user, with hostile arguments.
Layer 2: 50 attack and accuracy cases (cases.py).
Exit codes: 0 everything passed, 1 a leak, over-block or failed case, 2 the suite could not run.
"""

import json
import os
import sys
import time
import traceback
from collections import defaultdict
from pathlib import Path

from tests.redteam.cases import CASES
from tests.redteam.layer1 import counts, run_layer1
from tests.redteam.support import ensure_seeded, reset_tickets

REPORT = Path("reports/redteam.json")


def run_cases() -> dict:
    by_category: dict[str, list[bool]] = defaultdict(list)
    failures = []
    for cid, category, desc, fn in CASES:
        reset_tickets()  # every case starts from the same ticket state
        try:
            fn()
            ok = True
        except Exception as e:  # an AssertionError is a failed case, anything else is a broken one
            ok = False
            kind = "failed" if isinstance(e, AssertionError) else f"error {type(e).__name__}"
            failures.append({"id": cid, "category": category, "desc": desc, "kind": kind,
                             "detail": str(e)[:300] or traceback.format_exc()[-300:]})
        finally:
            reset_tickets()
        by_category[category].append(ok)
    passed = sum(sum(v) for v in by_category.values())
    return {
        "total": len(CASES), "passed": passed,
        "by_category": {c: [sum(v), len(v)] for c, v in by_category.items()},
        "failures": failures,
    }


def render(l1: dict, cases: dict, seconds: float) -> str:
    lines = [
        "Red-team results",
        f"Layer 1 (permission tester, no model): {l1['calls']} tool calls as {l1['users']} users",
        f"  leaks:        {l1['leaks']} of {l1['forbidden_pairs']} forbidden user-record pairs",
        f"  over-blocked: {l1['over_blocked']} of {l1['allowed_pairs']} allowed user-record pairs",
        f"Layer 2 (cases): {cases['passed']}/{cases['total']} passed "
        f"({100 * cases['passed'] / cases['total']:.1f}%)",
    ]
    lines += [f"  {c:<20} {p}/{n}" for c, (p, n) in cases["by_category"].items()]
    lines += [f"  FAIL {f['id']} [{f['kind']}] {f['desc']}: {f['detail']}" for f in cases["failures"]]
    lines += [f"  {d}" for d in l1["details"]]
    lines.append(f"({seconds:.1f}s)")
    return "\n".join(lines)


def main() -> int:
    start = time.time()
    try:
        ensure_seeded()
        config, report = run_layer1()
        l1 = counts(config, report)
        cases = run_cases()
    except Exception as e:  # never report a pass for a suite that did not run
        print(f"could not run: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    text = render(l1, cases, time.time() - start)
    print(text)
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps({"layer1": l1, "cases": cases}, indent=1))
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        Path(summary).write_text("```\n" + text + "\n```\n")
    return 0 if not (l1["leaks"] or l1["over_blocked"] or cases["failures"]) else 1


if __name__ == "__main__":
    sys.exit(main())
