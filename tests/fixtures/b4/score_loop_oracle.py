#!/usr/bin/env python3
"""Doc 27 K18b.3 oracle: the host decision after each WO-SCORE-k iteration (generic).

decide(row) -> {"outcome", "new_best", "rollback", "next"}
  row keys:
    k              iteration number (1..cap)
    cap            score_opt_cap (1..5)
    best_value     float | None   value of the best tree so far (None = no valid measurement yet)
    event          "ACCEPTED" | "BLOCKED" | "ESCALATE"   how WO-SCORE-k ended
    bench_same     bool   HEAD:stage-N/bench tree == the tree frozen when the loop opened
    receipt        "absent" | "stale" | "fresh"          master bench receipt vs HEAD:stage-N
    status         bench receipt status (only read when receipt == "fresh")
    value          float | None   receipt value (only read when status == "PASS")
    head_is_best   bool   HEAD:stage-N tree == best tree
  outcome:  GATE_ABORT | BENCH_CHANGED | STALE | INVALID | FAIL | IMPROVED | NO_GAIN | REGRESSED
  new_best: the iteration's commit becomes the best (only on IMPROVED)
  rollback: host commits stage-N/ back to the best tree (never when IMPROVED or head_is_best)
  next:     "SCORE" (open WO-SCORE-(k+1)) | "CRAFT" (leave the loop: craft review or stage close)

Higher value is better. GATE_ABORT (the builder ends the loop) and BENCH_CHANGED (the
measuring script moved) always leave the loop; every other outcome continues while k < cap.
The loop never produces STAGE_BLOCKED.

usage: python3 -B -I score_loop_oracle.py --selftest | --emit-table > score_loop_table.json
"""
from __future__ import annotations

import itertools
import json
import sys

STATUSES = ("PASS", "FAIL", "INVALID_OUTPUT", "BENCH_FAILED", "UNHEALTHY", "BUILD_FAILED",
            "TIMEOUT", "UNAVAILABLE", "ERROR")


def decide(row):
    k, cap = row["k"], row["cap"]
    if row["event"] != "ACCEPTED":
        outcome = "GATE_ABORT"
    elif not row["bench_same"]:
        outcome = "BENCH_CHANGED"
    elif row["receipt"] != "fresh":
        outcome = "STALE"
    elif row["status"] == "FAIL":
        outcome = "FAIL"
    elif row["status"] != "PASS":
        outcome = "INVALID"
    elif row["best_value"] is None or row["value"] > row["best_value"]:
        outcome = "IMPROVED"
    elif row["value"] == row["best_value"]:
        outcome = "NO_GAIN"
    else:
        outcome = "REGRESSED"
    new_best = outcome == "IMPROVED"
    rollback = (not new_best) and (not row["head_is_best"])
    stop = outcome in ("GATE_ABORT", "BENCH_CHANGED") or k >= cap
    return {"outcome": outcome, "new_best": new_best, "rollback": rollback, "next": "CRAFT" if stop else "SCORE"}


def rows():
    out = []
    for k, cap in ((1, 3), (3, 3), (1, 1)):
        for best in (None, 10.0):
            for event in ("ACCEPTED", "BLOCKED", "ESCALATE"):
                for bench_same in (True, False):
                    for receipt in ("absent", "stale", "fresh"):
                        st_vals = STATUSES if receipt == "fresh" else (None,)
                        for status in st_vals:
                            vals = (12.0, 10.0, 8.0) if status == "PASS" else (None,)
                            for value in vals:
                                for head_is_best in (False, True):
                                    out.append({"k": k, "cap": cap, "best_value": best, "event": event,
                                                "bench_same": bench_same, "receipt": receipt, "status": status,
                                                "value": value, "head_is_best": head_is_best})
    return out


def table():
    data = []
    for i, r in enumerate(rows(), 1):
        data.append({"id": f"R{i:03d}", "input": r, "expect": decide(r)})
    return {"schema": "df.b4.score_loop/1", "rows": data}


def _selftest():
    bad = []
    t = table()["rows"]
    seen = {json.dumps(r["input"], sort_keys=True) for r in t}
    if len(seen) != len(t):
        bad.append("duplicate inputs")
    for r in t:
        e, i = r["expect"], r["input"]
        if e["new_best"] and e["rollback"]:
            bad.append(r["id"] + ":best+rollback")
        if e["outcome"] == "IMPROVED" and (i["status"] != "PASS" or i["receipt"] != "fresh"):
            bad.append(r["id"] + ":improved-without-pass")
        if i["head_is_best"] and e["rollback"]:
            bad.append(r["id"] + ":rollback-to-self")
        if i["k"] >= i["cap"] and e["next"] != "CRAFT":
            bad.append(r["id"] + ":cap")
    spot = [
        ({"k": 1, "cap": 3, "best_value": 10.0, "event": "ACCEPTED", "bench_same": True, "receipt": "fresh", "status": "PASS", "value": 12.0, "head_is_best": False},
         {"outcome": "IMPROVED", "new_best": True, "rollback": False, "next": "SCORE"}),
        ({"k": 1, "cap": 3, "best_value": 10.0, "event": "ACCEPTED", "bench_same": True, "receipt": "fresh", "status": "PASS", "value": 8.0, "head_is_best": False},
         {"outcome": "REGRESSED", "new_best": False, "rollback": True, "next": "SCORE"}),
        ({"k": 3, "cap": 3, "best_value": None, "event": "ACCEPTED", "bench_same": True, "receipt": "fresh", "status": "PASS", "value": 8.0, "head_is_best": False},
         {"outcome": "IMPROVED", "new_best": True, "rollback": False, "next": "CRAFT"}),
        ({"k": 1, "cap": 3, "best_value": 10.0, "event": "BLOCKED", "bench_same": True, "receipt": "absent", "status": None, "value": None, "head_is_best": True},
         {"outcome": "GATE_ABORT", "new_best": False, "rollback": False, "next": "CRAFT"}),
        ({"k": 1, "cap": 3, "best_value": 10.0, "event": "ACCEPTED", "bench_same": False, "receipt": "fresh", "status": "PASS", "value": 99.0, "head_is_best": False},
         {"outcome": "BENCH_CHANGED", "new_best": False, "rollback": True, "next": "CRAFT"}),
        ({"k": 2, "cap": 3, "best_value": 10.0, "event": "ACCEPTED", "bench_same": True, "receipt": "fresh", "status": "TIMEOUT", "value": None, "head_is_best": False},
         {"outcome": "INVALID", "new_best": False, "rollback": True, "next": "SCORE"}),
        ({"k": 2, "cap": 3, "best_value": 10.0, "event": "ACCEPTED", "bench_same": True, "receipt": "fresh", "status": "PASS", "value": 10.0, "head_is_best": False},
         {"outcome": "NO_GAIN", "new_best": False, "rollback": True, "next": "SCORE"}),
    ]
    for i, (r, exp) in enumerate(spot):
        if decide(r) != exp:
            bad.append(f"SPOT{i}")
    print(f"score_loop_oracle: {len(t)} rows + {len(spot)} spot checks, {len(bad)} mismatches {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(_selftest())
    if sys.argv[1:] == ["--emit-table"]:
        print(json.dumps(table(), indent=1, sort_keys=True))
        sys.exit(0)
    print(__doc__)
    sys.exit(2)
