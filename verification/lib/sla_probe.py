#!/usr/bin/env python3
"""Generic direct-to-candidate SLA probe (V1.3.6 B2 T7 / A2-7.5).

Runs inside the gate's runner container against http://cand:8080 directly (no proxy).
Implements the exact nearest-rank percentile and two-run decision rule from sla_oracle.py.
Python 3.10.12 compatible, stdlib only.
"""
import http.client
import json
import math
import sys
import threading
import time
from urllib.parse import urlparse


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


def classify_run1(total_responses, invalid_404_405, auth_401_403, timed_out=False):
    if timed_out:
        return "TIMEOUT"
    if total_responses > 0 and (invalid_404_405 + auth_401_403) / total_responses >= 0.5:
        return "INVALID_PATHS" if invalid_404_405 >= auth_401_403 else "AUTH_REQUIRED"
    return "LATENCY"


def _one_get(host, port, path, timeout):
    t0 = time.monotonic()
    try:
        con = http.client.HTTPConnection(host, port, timeout=timeout)
        con.request("GET", path, headers={"Connection": "close"})
        resp = con.getresponse()
        resp.read()
        code = int(resp.status)
        con.close()
        dt = time.monotonic() - t0
        return dt, code, code >= 500
    except Exception:
        return time.monotonic() - t0, None, True


def execute_run(base_url, limit_s, concurrency, total, paths, deadline_mono=None):
    u = urlparse(base_url)
    host = u.hostname or "cand"
    port = u.port or 80
    req_timeout = min(3.0 * float(limit_s), 30.0)
    conc = max(1, int(concurrency))
    tot = max(1, int(total))
    jobs = [paths[i % len(paths)] for i in range(tot)]
    barrier = threading.Barrier(conc)

    lat = []
    errs = [0]
    invalid_404_405 = [0]
    auth_401_403 = [0]
    total_responses = [0]
    timed_out_wall = [False]
    per_path_lat = {p: [] for p in paths}
    per_path_err = {p: 0 for p in paths}
    lock = threading.Lock()

    def worker(k):
        try:
            barrier.wait(timeout=15.0)
        except threading.BrokenBarrierError:
            return
        for i in range(k, tot, conc):
            if deadline_mono is not None and time.monotonic() >= deadline_mono:
                with lock:
                    timed_out_wall[0] = True
                break
            path = jobs[i]
            rem = req_timeout
            if deadline_mono is not None:
                rem = max(0.05, min(req_timeout, deadline_mono - time.monotonic()))
            dt, code, is_err = _one_get(host, port, path, rem)
            with lock:
                total_responses[0] += 1
                if code in (404, 405):
                    invalid_404_405[0] += 1
                elif code in (401, 403):
                    auth_401_403[0] += 1
                if is_err:
                    errs[0] += 1
                    per_path_err[path] += 1
                else:
                    lat.append(dt)
                    per_path_lat[path].append(dt)

    threads = [threading.Thread(target=worker, args=(k,)) for k in range(conc)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    by_path = {}
    for p in paths:
        st = run_stats({"latencies_s": per_path_lat[p], "errors": per_path_err[p]}, limit_s)
        by_path[p] = {
            "n": st["n"],
            "p50": round(st["p50"], 4),
            "p99": round(st["p99"], 4),
            "max": round(st["max"], 4),
            "over_limit": st["over_limit"],
            "errors": st["errors"],
        }
    return {
        "latencies_s": lat,
        "errors": errs[0],
        "invalid_404_405": invalid_404_405[0],
        "auth_401_403": auth_401_403[0],
        "total_responses": total_responses[0],
        "timed_out_wall": timed_out_wall[0],
        "by_path": by_path,
    }


def run_probe(base_url, limit_s, concurrency, paths, wall_cap_s=90.0):
    conc = max(1, int(concurrency))
    total = max(50, 4 * conc) if conc > 1 else 20
    deadline = time.monotonic() + float(wall_cap_s)

    r1 = execute_run(base_url, limit_s, conc, total, paths, deadline_mono=deadline)
    cls = classify_run1(
        r1["total_responses"],
        r1["invalid_404_405"],
        r1["auth_401_403"],
        timed_out=(r1["timed_out_wall"] or time.monotonic() >= deadline),
    )
    if cls in ("TIMEOUT", "INVALID_PATHS", "AUTH_REQUIRED"):
        s1 = run_stats(r1, limit_s)
        s1["by_path"] = r1["by_path"]
        return {
            "status": cls,
            "flaky_first": False,
            "limit_s": limit_s,
            "concurrency": conc,
            "total": total,
            "paths": list(paths),
            "invalid_404_405": r1["invalid_404_405"],
            "auth_401_403": r1["auth_401_403"],
            "total_responses": r1["total_responses"],
            "runs": [s1],
        }

    d1 = decide([r1], limit_s)
    if d1["status"] == "PASS":
        d1["runs"][0]["by_path"] = r1["by_path"]
        return {
            "status": "PASS",
            "flaky_first": False,
            "limit_s": limit_s,
            "concurrency": conc,
            "total": total,
            "paths": list(paths),
            "runs": d1["runs"],
        }

    r2 = execute_run(base_url, limit_s, conc, total, paths, deadline_mono=deadline)
    if r2["timed_out_wall"] or time.monotonic() >= deadline:
        s1 = run_stats(r1, limit_s)
        s1["by_path"] = r1["by_path"]
        s2 = run_stats(r2, limit_s)
        s2["by_path"] = r2["by_path"]
        return {
            "status": "TIMEOUT",
            "flaky_first": False,
            "limit_s": limit_s,
            "concurrency": conc,
            "total": total,
            "paths": list(paths),
            "runs": [s1, s2],
        }

    d2 = decide([r1, r2], limit_s)
    d2["runs"][0]["by_path"] = r1["by_path"]
    d2["runs"][1]["by_path"] = r2["by_path"]
    return {
        "status": d2["status"],
        "flaky_first": d2["flaky_first"],
        "limit_s": limit_s,
        "concurrency": conc,
        "total": total,
        "paths": list(paths),
        "runs": d2["runs"],
    }


def main(argv):
    if len(argv) < 5:
        print("usage: sla_probe.py <base_url> <limit_s> <concurrency> <out_json> <path> [<path>...]", file=sys.stderr)
        return 2
    base_url = argv[0]
    limit_s = float(argv[1])
    conc = int(argv[2])
    out_json = argv[3]
    paths = argv[4:]
    res = run_probe(base_url, limit_s, conc, paths)
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
