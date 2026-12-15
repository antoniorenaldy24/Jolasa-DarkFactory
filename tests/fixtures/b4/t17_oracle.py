#!/usr/bin/env python3
"""Doc 27 K17 oracle: config-driven caps, bin/run truncation and the gate build plan.

cfg_int(cfg, key) -> int       config value or default, per CONFIG_RULES (bool is never an int)
truncate(text, cap) -> str     bin/run output cut; text is ALREADY redacted (redaction stays first)
    len(text) <= cap -> text; else head = cap*9//39, tail = cap*29//39 and
    text[:head] + f"\\n…[{len(text) - head - tail} chars cut]…\\n" + text[-tail:]
    (cap 3900 reproduces the pre-B4 cut exactly: 900 + 2900, "len-3800 chars cut")
build_plan(wo, wo_status, tree) -> {"mode": "build"|"build-cached", "tag": str}
    no-cache "build" with tag df-cand:<tree[:16]> when the WO is the last open one (every other
    WO ACCEPTED or SUPERSEDED), or the WO id starts with WO-POLISH or WO-SCORE;
    otherwise "build-cached" with tag df-cand-c:<tree[:16]>. A df-cand-c image never satisfies
    a no-cache plan (separate tag namespace).

usage: python3 -B -I t17_oracle.py --selftest | --emit-cases > t17_cases.json
"""
from __future__ import annotations

import json
import sys

CONFIG_RULES = {
    # key: (default, min, max)
    "max_reqs_per_wo": (6, 1, 12),
    "run_max_output_chars": (3900, 3900, 16000),
    "bench_timeout_s": (1800, 60, 3600),
    "bench_seeds": (3, 3, 16),
    "score_opt_cap": (3, 0, 5),
}


def cfg_int(cfg, key):
    default, lo, hi = CONFIG_RULES[key]
    v = (cfg or {}).get(key, default) if isinstance(cfg, dict) else default
    if isinstance(v, bool) or not isinstance(v, int) or not (lo <= v <= hi):
        return default
    return v


def truncate(text, cap):
    if len(text) <= cap:
        return text
    head, tail = cap * 9 // 39, cap * 29 // 39
    return text[:head] + f"\n…[{len(text) - head - tail} chars cut]…\n" + text[-tail:]


def build_plan(wo, wo_status, tree):
    last = all(w == wo or s in ("ACCEPTED", "SUPERSEDED") for w, s in wo_status.items())
    if last or wo.startswith("WO-POLISH") or wo.startswith("WO-SCORE"):
        return {"mode": "build", "tag": f"df-cand:{tree[:16]}"}
    return {"mode": "build-cached", "tag": f"df-cand-c:{tree[:16]}"}


def text_of(n):
    return "".join(chr(97 + i % 26) for i in range(n))


def cases():
    cfg_vectors = []
    for key in CONFIG_RULES:
        d, lo, hi = CONFIG_RULES[key]
        for val in ("absent", lo, hi, lo - 1, hi + 1, True, str(hi), float(lo)):
            cfg = {} if val == "absent" else {key: val}
            cfg_vectors.append({"key": key, "config": cfg, "expect": cfg_int(cfg, key)})
    trunc = []
    for cap_cfg in ("absent", 8000, 16000, 100000, "8000"):
        cap = cfg_int({} if cap_cfg == "absent" else {"run_max_output_chars": cap_cfg}, "run_max_output_chars")
        for n in (0, 3899, 3900, 3901, 7999, 8000, 8001, 20000):
            out = truncate(text_of(n), cap)
            trunc.append({"config": cap_cfg, "n": n, "cap": cap, "out_len": len(out), "cut": out != text_of(n)})
    T = "0123456789abcdef" * 3
    plans = []
    for wo, st in (
        ("WO-01", {"WO-01": "IN_PROGRESS", "WO-02": "PENDING"}),
        ("WO-02", {"WO-01": "ACCEPTED", "WO-02": "IN_PROGRESS", "WO-03": "PENDING"}),
        ("WO-03", {"WO-01": "ACCEPTED", "WO-02": "ACCEPTED", "WO-03": "IN_PROGRESS"}),
        ("WO-03", {"WO-01": "ACCEPTED", "WO-02": "SUPERSEDED", "WO-03": "IN_PROGRESS"}),
        ("WO-01", {"WO-01": "IN_PROGRESS"}),
        ("WO-POLISH", {"WO-01": "ACCEPTED", "WO-POLISH": "IN_PROGRESS"}),
        ("WO-SCORE-1", {"WO-01": "ACCEPTED", "WO-SCORE-1": "IN_PROGRESS"}),
        ("WO-SCORE-2", {"WO-01": "ACCEPTED", "WO-SCORE-1": "ACCEPTED", "WO-SCORE-2": "IN_PROGRESS"}),
        ("WO-02", {"WO-01": "IN_PROGRESS", "WO-02": "IN_PROGRESS"}),
    ):
        plans.append({"wo": wo, "wo_status": st, "tree": T, "expect": build_plan(wo, st, T)})
    return {"schema": "df.b4.t17_cases/1", "config": cfg_vectors, "truncate": trunc, "build_plan": plans}


def _selftest():
    bad = []
    base = text_of(5000)
    if truncate(base, 3900) != base[:900] + "\n…[1200 chars cut]…\n" + base[-2900:]:
        bad.append("T3900")
    c = cases()
    for t in c["truncate"]:
        if t["cut"] != (t["n"] > t["cap"]):
            bad.append(f"cut {t}")
    if cfg_int({"max_reqs_per_wo": True}, "max_reqs_per_wo") != 6 or cfg_int({"max_reqs_per_wo": 12}, "max_reqs_per_wo") != 12:
        bad.append("CFG")
    if build_plan("WO-02", {"WO-01": "ACCEPTED", "WO-02": "X", "WO-03": "PENDING"}, "a" * 40)["mode"] != "build-cached":
        bad.append("BP")
    n = 1 + len(c["truncate"]) + 2
    print(f"t17_oracle: {n} checks ({len(c['config'])} config, {len(c['truncate'])} truncate, {len(c['build_plan'])} build-plan cases emitted), {len(bad)} mismatches {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(_selftest())
    if sys.argv[1:] == ["--emit-cases"]:
        print(json.dumps(cases(), indent=1, sort_keys=True))
        sys.exit(0)
    print(__doc__)
    sys.exit(2)
