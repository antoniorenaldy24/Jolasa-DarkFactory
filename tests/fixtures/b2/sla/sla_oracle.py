"""Reference decision for doc 19 A2-T7-5 (generic SLA probe). Stdlib only.

A run is {"latencies_s": [float, ...], "errors": int}. errors = 5xx answers, connection errors and
client timeouts (client timeout = 3 x limit, so a slow answer is still measured when possible).
percentile: nearest-rank, p(q) = sorted[ceil(q * n) - 1].
A run VIOLATES when over_limit >= 1 or p99 > 0.5 * limit or errors >= 1 (over_limit counts
latencies strictly greater than limit). Two runs at most: run 1 clean -> PASS; run 1 violates and
run 2 clean -> PASS (flaky_first=True, recorded); both violate -> FAIL."""
import math


def pct(values, q):
    v = sorted(values)
    if not v:
        return 0.0
    return v[max(0, math.ceil(q * len(v)) - 1)]


def run_stats(run, limit):
    lat = list(run.get("latencies_s") or [])
    return {
        "n": len(lat),
        "p50": pct(lat, 0.50),
        "p99": pct(lat, 0.99),
        "max": max(lat) if lat else 0.0,
        "over_limit": sum(1 for x in lat if x > limit),
        "errors": int(run.get("errors") or 0),
    }


def violates(stats, limit):
    return stats["over_limit"] >= 1 or stats["p99"] > 0.5 * limit or stats["errors"] >= 1


def decide(runs, limit):
    if not runs:
        raise ValueError("at least one run")
    s1 = run_stats(runs[0], limit)
    if not violates(s1, limit):
        return {"status": "PASS", "flaky_first": False, "runs": [s1]}
    if len(runs) < 2:
        return {"status": "NEED_RUN_2", "flaky_first": False, "runs": [s1]}
    s2 = run_stats(runs[1], limit)
    if not violates(s2, limit):
        return {"status": "PASS", "flaky_first": True, "runs": [s1, s2]}
    return {"status": "FAIL", "flaky_first": False, "runs": [s1, s2]}


CASES = [
    # id, limit, runs, expected status
    ("S01", 1.0, [{"latencies_s": [0.05] * 50, "errors": 0}], "PASS"),
    ("S02", 1.0, [{"latencies_s": [0.05] * 49 + [1.01], "errors": 0}, {"latencies_s": [0.05] * 50, "errors": 0}], "PASS"),
    ("S03", 1.0, [{"latencies_s": [0.05] * 49 + [1.01], "errors": 0}, {"latencies_s": [0.05] * 49 + [1.2], "errors": 0}], "FAIL"),
    ("S04", 1.0, [{"latencies_s": [0.05] * 199 + [1.0], "errors": 0}], "PASS"),  # == limit is not over; n=200 so p99 != max
    ("S04b", 1.0, [{"latencies_s": [0.05] * 49 + [1.0], "errors": 0}], "FAIL_RUN1_ONLY"),  # n=50: nearest-rank p99 == max (1.0 > 0.5)
    ("S05", 1.0, [{"latencies_s": [0.6] * 50, "errors": 0}, {"latencies_s": [0.6] * 50, "errors": 0}], "FAIL"),
    ("S06", 1.0, [{"latencies_s": [0.5] * 50, "errors": 0}], "PASS"),
    ("S07", 1.0, [{"latencies_s": [0.05] * 50, "errors": 1}, {"latencies_s": [0.05] * 50, "errors": 2}], "FAIL"),
    ("S08", 1.0, [{"latencies_s": [0.05] * 98 + [0.9, 0.9], "errors": 0}], "FAIL_RUN1_ONLY"),
    ("S09", 2.0, [{"latencies_s": [0.1] * 19 + [1.5], "errors": 0}, {"latencies_s": [0.1] * 19 + [1.5], "errors": 0}], "FAIL"),
    ("S10", 2.0, [{"latencies_s": [0.1] * 200 + [0.99, 0.99], "errors": 0}], "PASS"),
]


def _check():
    bad = 0
    for cid, limit, runs, want in CASES:
        got = decide(runs, limit)["status"]
        if want == "FAIL_RUN1_ONLY":
            want = "NEED_RUN_2"
        if got != want:
            bad += 1
            print("MISMATCH", cid, got, want)
    print(f"{len(CASES) - bad}/{len(CASES)} agree")
    return bad


if __name__ == "__main__":
    raise SystemExit(1 if _check() else 0)
