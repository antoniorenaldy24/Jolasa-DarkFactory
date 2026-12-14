#!/usr/bin/env python3
"""T10 oracle (doc 22 §3.1): fail-closed release gate + routing for every craft-context close path.

`gate()` is the binding decision function. `route()` maps it onto each path that can end a stage
after CRAFT_REVIEW. Running this file regenerates nothing: it checks release_gate_table.json
against the functions and prints the row count (exit 0) or the first mismatch (exit 1).

Implementations must match gate() on EVERY row of release_gate_table.json (T10-01) and route()
on every row of its "routes" table (T10-02..T10-13 exercise the paths end to end).
"""
import itertools
import json
import os
import sys

STATUSES = [None, "PASS", "CLAIMED_WITH_FAILURES", "FAIL", "OVERSHOOT", "ERROR", "UNAVAILABLE", "FORGED"]
PATHS = ["SEAT_APPROVE", "SEAT_APPROVE_NO_PROGRESS", "LEAD_APPLY_APPROVED", "LEAD_POLISH_CAP",
         "POLISH_ACCEPTED", "POLISH_ABORT", "PROTOCOL_RECOVERY"]


def gate(official, status, fresh, polish_used):
    """-> (verdict, block_reason, code). official=False means no official kickoff package was found
    for the stage by the shared discovery (bin/release-check `_discover_pkg_and_track` semantics)."""
    if not official:
        return "ALLOW", None, "NOT_OFFICIAL"
    if status is None:
        return "DENY", "PROTOCOL", "ABSENT"
    if not fresh:
        return "DENY", "PROTOCOL", "STALE"
    if status == "PASS":
        return "ALLOW", None, "PASS"
    if status == "CLAIMED_WITH_FAILURES":
        if polish_used:
            return "ALLOW", None, "CLAIMED_AFTER_POLISH"
        return "DENY", "PROTOCOL", "CLAIMED_WITH_FAILURES"
    if status in ("FAIL", "OVERSHOOT"):
        return "DENY", "PROTOCOL", status
    if status in ("ERROR", "UNAVAILABLE"):
        return "DENY", "INFRA", status
    return "DENY", "PROTOCOL", "UNKNOWN_STATUS"


def route(path, official, status, fresh, polish_used, craft_enabled=True):
    """Outcome of one close path: COMMIT | REFUSE | STAGE_DONE | STAGE_BLOCKED:<reason> | RECHECK."""
    if not craft_enabled:
        return "STAGE_DONE"  # unchanged V1.3.6 B2 behaviour: no craft seat, no release gate
    v, why, _code = gate(official, status, fresh, polish_used)
    if path == "SEAT_APPROVE":
        return "COMMIT" if v == "ALLOW" else "REFUSE"
    if path == "SEAT_APPROVE_NO_PROGRESS":
        return "COMMIT"  # the breaker never deadlocks; the lead side decides DONE vs BLOCKED
    if path == "POLISH_ACCEPTED":
        return "RECHECK" if official else "STAGE_DONE"
    if path in ("LEAD_APPLY_APPROVED", "LEAD_POLISH_CAP", "POLISH_ABORT", "PROTOCOL_RECOVERY"):
        return "STAGE_DONE" if v == "ALLOW" else f"STAGE_BLOCKED:{why}"
    raise ValueError(path)


def build_tables():
    rows, routes = [], []
    for official, status, fresh, pu in itertools.product((False, True), STATUSES, (True, False), (False, True)):
        if status is None and not fresh:
            continue  # freshness is undefined without a receipt
        v, why, code = gate(official, status, fresh, pu)
        rows.append({"official": official, "status": status, "fresh": fresh, "polish_used": pu,
                     "verdict": v, "block_reason": why, "code": code})
        for p in PATHS:
            if p == "LEAD_POLISH_CAP" and not pu:
                continue  # the cap path exists only once WO-POLISH was used
            routes.append({"path": p, "official": official, "status": status, "fresh": fresh,
                           "polish_used": pu, "outcome": route(p, official, status, fresh, pu)})
    routes.append({"path": "LEAD_APPLY_APPROVED", "official": True, "status": "FAIL", "fresh": True,
                   "polish_used": False, "craft_enabled": False, "outcome": "STAGE_DONE"})
    return {"schema": "df.b3.release_gate/1", "rows": rows, "routes": routes}


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "release_gate_table.json")
    want = build_tables()
    if "--write" in sys.argv:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(want, f, indent=1)
            f.write("\n")
    with open(path, encoding="utf-8") as f:
        have = json.load(f)
    if have != want:
        print("release_gate_table.json does not match the oracle")
        return 1
    print(f"release_gate oracle: {len(have['rows'])} gate rows, {len(have['routes'])} route rows -> OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
