#!/usr/bin/env python3
"""29-b5 oracle K19.1-K19.6: B4 hardening (doc 29, commit T19). Stdlib only, Python 3.10+.

seeds_ok(doc, stage)   K19.3 read_seeds acceptance (schema, stage, 3..16 distinct ints in range)
bench_refusal(entries) K19.1 symlink / special-file refusal over stage-N, stage-N/bench and below
receipt_state(rec)     K19.5 PASS receipts whose value is not a finite number within BOUND -> INVALID_OUTPUT
score_bench_line(n)    K19.4 [EXACT] BUILD TASK line (<= 720 chars for 1 <= n <= 99; Addendum 34-A)
BENCH_JOB_TIMEOUT_S    K19.2 bin/run ALLOW timeout for bin/bench (>= worst case of bin/bench itself)

Usage: bench_hardening_oracle.py --selftest
"""
from __future__ import annotations

import json
import math
import sys

SEED_MIN = 100_000_000
SEED_MAX = 999_999_999
COUNT_MAX = 10 ** 9
BOUND = 1e12
SEEDS_LEN = (3, 16)            # = dfref/cfg.py CONFIG_RULES["bench_seeds"] bounds
REFUSAL_REASON = "bench symlink refused"
SEED_ERROR_REASON = "invalid seed file"

# Worst-case wall time of bin/bench at d5ba33e, from its own subprocess timeouts (seconds):
WORST_CASE_PARTS = {
    "runner image inspect": 15, "dockerfile allowlist": 30, "build-cached": 600, "network create": 30,
    "user inspect": 15, "candidate run -d": 30, "baseline run -d": 30, "probe x2": 150,
    "kill grace": 5, "sweep ps": 20, "sweep rm x3": 90, "network rm": 30, "git/tar/scan margin": 155,
}
BENCH_TIMEOUT_MAX = 3600       # = CONFIG_RULES["bench_timeout_s"] upper bound
BENCH_JOB_TIMEOUT_S = 4800


def seeds_ok(doc, stage: int) -> bool:
    if not isinstance(doc, dict) or doc.get("schema") != "df.bench.seeds/1":
        return False
    if isinstance(doc.get("stage"), bool) or doc.get("stage") != stage:
        return False
    seeds = doc.get("seeds")
    if not isinstance(seeds, list) or not SEEDS_LEN[0] <= len(seeds) <= SEEDS_LEN[1]:
        return False
    if not all(isinstance(x, int) and not isinstance(x, bool) and SEED_MIN <= x <= SEED_MAX for x in seeds):
        return False
    return len(set(seeds)) == len(seeds)


def bench_refusal(entries: list[tuple[str, str]]) -> bool:
    """entries: (relpath under the stage root, kind) with kind in reg|dir|symlink|fifo|socket|dev,
    as os.lstat sees it. Refuse when stage-N or stage-N/bench is a symlink, or any entry below
    stage-N/bench is not a regular file or a directory."""
    for rel, kind in entries:
        parts = rel.split("/")
        if rel in ("stage", "stage/bench") and kind == "symlink":
            return True
        if len(parts) >= 3 and parts[0] == "stage" and parts[1] == "bench" and kind not in ("reg", "dir"):
            return True
    return False


def receipt_state(rec: dict) -> tuple[str | None, float | None]:
    st = str(rec.get("status") or "")
    v = rec.get("value")
    ok = (st == "PASS" and isinstance(v, (int, float)) and not isinstance(v, bool)
          and math.isfinite(v) and abs(v) <= BOUND)
    if st == "PASS" and not ok:
        return "INVALID_OUTPUT", None
    return st, (float(v) if ok else None)


def score_bench_line(n: int) -> str:
    return (
        f"Score bench: write stage-{n}/bench/run.py (env TARGET_BASE_URL, BASELINE_BASE_URL if set, MATERIALS_DIR, "
        f"SEEDS = comma-separated, OUT) writing strict JSON OUT/score.json: per_seed = [{{seed, value, broken, late}}] "
        f"in SEEDS order, value = per_seed mean, broken/late = integer sums, seeds = len(SEEDS); with a baseline add "
        f"baseline_value (mean) on top and per entry; run `bin/run bench -- bin/bench {n}`. "
        f"Higher value is better: when lower is better (a loss, cost or latency objective), write its negation. "
        f"bin/bench sets STAGE to this stage; load this stage's reference files from MATERIALS_DIR, and if "
        f"stage-{n}/bench/run.py came from an earlier stage, update it for this stage before the last functional WO."
    )


SEED_VECTORS = [
    ("S01", {"schema": "df.bench.seeds/1", "stage": 1, "seeds": [100000000, 555555555, 999999999]}, 1, True),
    ("S02", {"schema": "df.bench.seeds/1", "stage": 1, "seeds": []}, 1, False),
    ("S03", {"schema": "df.bench.seeds/1", "stage": 1, "seeds": [100000000, 200000000]}, 1, False),
    ("S04", {"schema": "df.bench.seeds/1", "stage": 1, "seeds": [99999999, 200000000, 300000000]}, 1, False),
    ("S05", {"schema": "df.bench.seeds/1", "stage": 1, "seeds": [1000000000, 200000000, 300000000]}, 1, False),
    ("S06", {"schema": "df.bench.seeds/1", "stage": 1, "seeds": [200000000, 200000000, 300000000]}, 1, False),
    ("S07", {"schema": "df.bench.seeds/1", "stage": 2, "seeds": [100000001, 200000000, 300000000]}, 1, False),
    ("S08", {"schema": "df.bench.seeds/1", "stage": True, "seeds": [100000001, 200000000, 300000000]}, 1, False),
    ("S09", {"schema": "df.bench.seeds/2", "stage": 1, "seeds": [100000001, 200000000, 300000000]}, 1, False),
    ("S10", {"schema": "df.bench.seeds/1", "stage": 1, "seeds": [True, 200000000, 300000000]}, 1, False),
    ("S11", {"schema": "df.bench.seeds/1", "stage": 1, "seeds": [100000001.0, 200000000, 300000000]}, 1, False),
    ("S12", {"schema": "df.bench.seeds/1", "stage": 1, "seeds": list(range(100000000, 100000016))}, 1, True),
    ("S13", {"schema": "df.bench.seeds/1", "stage": 1, "seeds": list(range(100000000, 100000017))}, 1, False),
    ("S14", {"schema": "df.bench.seeds/1", "stage": 1}, 1, False),
    ("S15", ["df.bench.seeds/1"], 1, False),
    ("S16", {"schema": "df.bench.seeds/1", "stage": 3, "seeds": [123456789, 234567891, 345678912, 456789123, 567891234]}, 3, True),
    ("S17", {"schema": "df.bench.seeds/1", "stage": 1, "seeds": "100000000,200000000,300000000"}, 1, False),
]
REFUSAL_VECTORS = [
    ("R01", [("stage", "dir"), ("stage/bench", "dir"), ("stage/bench/run.py", "reg")], False),
    ("R02", [("stage", "dir"), ("stage/bench", "symlink")], True),
    ("R03", [("stage", "symlink")], True),
    ("R04", [("stage", "dir"), ("stage/bench", "dir"), ("stage/bench/run.py", "symlink")], True),
    ("R05", [("stage", "dir"), ("stage/bench", "dir"), ("stage/bench/lib", "dir"), ("stage/bench/lib/h.py", "symlink")], True),
    ("R06", [("stage", "dir"), ("stage/bench", "dir"), ("stage/bench/data", "symlink")], True),
    ("R07", [("stage", "dir"), ("stage/bench", "dir"), ("stage/bench/p", "fifo")], True),
    ("R08", [("stage", "dir"), ("stage/app.py", "symlink"), ("stage/bench", "dir"), ("stage/bench/run.py", "reg")], False),
    ("R09", [("stage", "dir")], False),
    ("R10", [("stage", "dir"), ("stage/bench", "dir")], False),
    ("R11", [("stage", "dir"), ("stage/bench", "dir"), ("stage/bench/s", "socket")], True),
]
RECEIPT_VECTORS = [
    ("V01", {"status": "PASS", "value": 3.5}, ("PASS", 3.5)),
    ("V02", {"status": "PASS", "value": 7}, ("PASS", 7.0)),
    ("V03", {"status": "PASS", "value": None}, ("INVALID_OUTPUT", None)),
    ("V04", {"status": "PASS", "value": True}, ("INVALID_OUTPUT", None)),
    ("V05", {"status": "PASS", "value": float("nan")}, ("INVALID_OUTPUT", None)),
    ("V06", {"status": "PASS", "value": float("inf")}, ("INVALID_OUTPUT", None)),
    ("V07", {"status": "PASS", "value": "9"}, ("INVALID_OUTPUT", None)),
    ("V08", {"status": "PASS", "value": 1e13}, ("INVALID_OUTPUT", None)),
    ("V09", {"status": "PASS"}, ("INVALID_OUTPUT", None)),
    ("V10", {"status": "FAIL", "value": 2.0}, ("FAIL", None)),
    ("V11", {"status": "INVALID_OUTPUT", "value": None}, ("INVALID_OUTPUT", None)),
    ("V12", {"status": "PASS", "value": -1e12}, ("PASS", -1e12)),
    ("V13", {}, ("", None)),
]


def selftest() -> int:
    bad = 0
    for vid, doc, stage, exp in SEED_VECTORS:
        if seeds_ok(doc, stage) != exp:
            print(f"FAIL {vid}")
            bad += 1
    for vid, ents, exp in REFUSAL_VECTORS:
        if bench_refusal(ents) != exp:
            print(f"FAIL {vid}")
            bad += 1
    for vid, rec, exp in RECEIPT_VECTORS:
        if receipt_state(rec) != exp:
            print(f"FAIL {vid}: {receipt_state(rec)}")
            bad += 1
    for n in range(1, 100):
        t = score_bench_line(n)
        if len(t) > 720 or "\n" in t:  # Addendum 34-A
            print(f"FAIL line len {n}: {len(t)}")
            bad += 1
        for tok in ("TARGET_BASE_URL", "BASELINE_BASE_URL", "MATERIALS_DIR", "SEEDS", "OUT", "score.json",
                    f"bin/run bench -- bin/bench {n}", "per_seed", "seed, value, broken, late", "baseline_value",
                    "mean", "integer sums", "len(SEEDS)", "in SEEDS order",
                    "Higher value is better", "STAGE", f"stage-{n}/bench/run.py came from an earlier stage"):
            if tok not in t:
                print(f"FAIL token {tok!r} stage {n}")
                bad += 1
    worst = BENCH_TIMEOUT_MAX + sum(WORST_CASE_PARTS.values())
    if not worst <= BENCH_JOB_TIMEOUT_S:
        print(f"FAIL budget {worst} > {BENCH_JOB_TIMEOUT_S}")
        bad += 1
    if not (SEED_MAX <= COUNT_MAX and SEED_MIN >= 10 ** 8 and SEED_MAX < 10 ** 9):
        print("FAIL seed range")
        bad += 1
    n = len(SEED_VECTORS) + len(REFUSAL_VECTORS) + len(RECEIPT_VECTORS) + 99 + 2
    print(f"bench_hardening_oracle: {n} checks (worst case {worst}s <= {BENCH_JOB_TIMEOUT_S}s), {bad} failures")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    if sys.argv[1:2] == ["--line"] and len(sys.argv) == 3:
        print(score_bench_line(int(sys.argv[2])))
        sys.exit(0)
    print(__doc__)
    sys.exit(2)
