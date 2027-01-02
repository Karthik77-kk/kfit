"""Turns the results of the separate JARVIS checks into one verdict.

    NEEDS='${{ toJSON(needs) }}' python3 -I verdict.py --coverage passed

Reads GitHub's `needs` context: for each check its result (success, failure,
cancelled, skipped) and its outputs. Prints `state=` and `description=` for the
commit status.

Green needs a reason, red does not: every check has to be there and say success. The
only exception is a check that the plan left out, and then the plan itself must have
succeeded and must say so with an explicit 'false'. A check that is missing, unknown,
cancelled or skipped for any other reason is never green.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Sequence, Tuple

ALWAYS = ("plan", "guards", "python", "rules")
# Check -> the plan's output that may leave it out.
PLANNED = {"app-analyze": "run_flutter", "app-tests": "run_flutter", "native": "run_native"}
MAX_DESCRIPTION = 140  # GitHub refuses a longer one.


def judge(needs: Dict[str, Any], coverage: str) -> Tuple[str, str]:
    """(state, description) for the commit status."""
    plan = needs.get("plan") or {}
    planned_out = plan.get("outputs") or {}
    failed: List[str] = []
    stopped: List[str] = []

    for name in (*ALWAYS, *PLANNED):
        result = (needs.get(name) or {}).get("result") or "missing"
        if result == "success":
            continue
        if (result == "skipped" and name in PLANNED and plan.get("result") == "success"
                and planned_out.get(PLANNED[name]) == "false"):
            continue
        # A cancelled check (also one that ran out of time) is not a verdict: it is tried
        # again. So is one that never ran because of it.
        (stopped if result in ("cancelled", "skipped") else failed).append(name)
    unknown = sorted(set(needs) - set(ALWAYS) - set(PLANNED))
    if unknown:
        failed.append("unknown checks: " + ", ".join(unknown))

    # Coverage is judged only when the tests it comes from passed.
    if not failed and not stopped and coverage != "passed":
        failed.append("coverage of the changed lines")

    if failed:
        return "failure", _short("Failed: " + ", ".join(failed))
    if stopped:
        return "error", _short("Not finished: " + ", ".join(stopped))
    if planned_out.get("mode") == "recheck":
        return "success", _short(f"Passed; {planned_out.get('reason') or 'earlier results kept'}")
    return "success", "Passed on the public kfit runner"


def _short(text: str) -> str:
    return text if len(text) < MAX_DESCRIPTION else text[:MAX_DESCRIPTION - 4] + "..."


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="One verdict for all JARVIS checks.")
    parser.add_argument("--coverage", default="", help="'passed' when the coverage check passed")
    args = parser.parse_args(argv)
    try:
        needs = json.loads(os.environ.get("NEEDS") or "{}")
        state, description = judge(needs if isinstance(needs, dict) else {}, args.coverage)
    except Exception as exc:  # never green by accident
        state, description = "failure", _short(f"The verdict could not be worked out: {type(exc).__name__}")
    print(f"state={state}")
    print("description=" + description.replace("\n", " "))
    return 0


if __name__ == "__main__":
    sys.exit(main())
