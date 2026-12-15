"""Pure host decision table for the WO-SCORE optimization loop (K18b.3)."""
from __future__ import annotations


def decide(row: dict) -> dict:
    """Deterministic host decision after each WO-SCORE-k iteration (936-row oracle parity)."""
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
    return {
        "outcome": outcome,
        "new_best": new_best,
        "rollback": rollback,
        "next": "CRAFT" if stop else "SCORE",
    }
