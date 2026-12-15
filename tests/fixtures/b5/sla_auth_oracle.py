#!/usr/bin/env python3
"""29-b5 oracle K20b.1: run-1 classification of verification/lib/sla_probe.run_probe (doc 29).

Binding precedence after run 1 (stdlib only, Python 3.10+):
  1. TIMEOUT        r1 timed out on the wall clock (unchanged from d5ba33e).
  2. advisory       rej = invalid_404_405 + auth_401_403; if total_responses > 0 and
                    rej / total_responses >= 0.5:
                      INVALID_PATHS  when invalid_404_405 >= auth_401_403
                      AUTH_REQUIRED  otherwise
                    (backward compatible: invalid >= 50% always gives INVALID_PATHS).
  3. LATENCY        otherwise the unchanged pct/run_stats/violates/decide rule decides.
Only these counters change; pct, run_stats, violates and decide stay byte-identical (V5-01).
An advisory result carries auth_401_403 and total_responses and never runs a second run.

Usage: sla_auth_oracle.py --selftest
"""
from __future__ import annotations

import json
import sys


def classify(total: int, invalid: int, auth: int, timed_out: bool = False) -> str:
    if timed_out:
        return "TIMEOUT"
    if total > 0 and (invalid + auth) / total >= 0.5:
        return "INVALID_PATHS" if invalid >= auth else "AUTH_REQUIRED"
    return "LATENCY"


def status_of_code(code) -> str:
    """How one HTTP response is counted (5xx and transport errors stay errors, as at d5ba33e)."""
    if code is None:
        return "error"
    if code in (404, 405):
        return "invalid"
    if code in (401, 403):
        return "auth"
    return "error" if code >= 500 else "ok"


# (id, total, invalid_404_405, auth_401_403, timed_out, expected)
VECTORS = [
    ("A01", 20, 0, 20, False, "AUTH_REQUIRED"),
    ("A02", 20, 0, 10, False, "AUTH_REQUIRED"),
    ("A03", 20, 0, 9, False, "LATENCY"),
    ("A04", 20, 20, 0, False, "INVALID_PATHS"),
    ("A05", 20, 10, 0, False, "INVALID_PATHS"),
    ("A06", 20, 10, 10, False, "INVALID_PATHS"),
    ("A07", 20, 8, 8, False, "INVALID_PATHS"),
    ("A08", 20, 6, 8, False, "AUTH_REQUIRED"),
    ("A09", 20, 4, 5, False, "LATENCY"),
    ("A10", 20, 0, 6, False, "LATENCY"),
    ("A11", 0, 0, 0, False, "LATENCY"),
    ("A12", 20, 0, 20, True, "TIMEOUT"),
    ("A13", 50, 25, 0, False, "INVALID_PATHS"),
    ("A14", 50, 0, 25, False, "AUTH_REQUIRED"),
    ("A15", 50, 0, 24, False, "LATENCY"),
    ("A16", 50, 12, 13, False, "AUTH_REQUIRED"),
    ("A17", 50, 13, 12, False, "INVALID_PATHS"),
    ("A18", 1, 0, 1, False, "AUTH_REQUIRED"),
    ("A19", 1, 1, 0, False, "INVALID_PATHS"),
    ("A20", 3, 0, 1, False, "LATENCY"),
    ("A21", 4, 1, 1, False, "INVALID_PATHS"),
    ("A22", 200, 0, 100, False, "AUTH_REQUIRED"),
]

CODE_VECTORS = [(200, "ok"), (201, "ok"), (204, "ok"), (302, "ok"), (400, "ok"), (401, "auth"), (403, "auth"),
                (404, "invalid"), (405, "invalid"), (409, "ok"), (422, "ok"), (429, "ok"), (500, "error"),
                (503, "error"), (None, "error")]


def selftest() -> int:
    bad = 0
    for vid, total, inv, auth, to, exp in VECTORS:
        got = classify(total, inv, auth, to)
        if got != exp:
            print(f"FAIL {vid}: {got} != {exp}")
            bad += 1
    for code, exp in CODE_VECTORS:
        if status_of_code(code) != exp:
            print(f"FAIL code {code}")
            bad += 1
    # backward compatibility with d5ba33e: invalid >= 50% never yields AUTH_REQUIRED
    for total in range(1, 41):
        for inv in range(0, total + 1):
            for auth in range(0, total - inv + 1):
                got = classify(total, inv, auth)
                if inv / total >= 0.5 and got != "INVALID_PATHS":
                    print(f"FAIL compat {total} {inv} {auth}")
                    bad += 1
                if (inv + auth) / total < 0.5 and got != "LATENCY":
                    print(f"FAIL latency {total} {inv} {auth}")
                    bad += 1
    n = len(VECTORS) + len(CODE_VECTORS)
    print(f"sla_auth_oracle: {n} vectors + exhaustive compat grid (total 1..40), {bad} failures")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    if sys.argv[1:] == ["--emit"]:
        print(json.dumps([dict(zip(("id", "total", "invalid", "auth", "timed_out", "expected"), v)) for v in VECTORS], indent=1))
        sys.exit(0)
    print(__doc__)
    sys.exit(2)
