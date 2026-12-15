#!/usr/bin/env python3
"""Doc 27 K18a.8-K18a.10 oracle: what bin/bench accepts from /out and what it may show.

validate(raw, seeds, baseline) -> (True, normalized) | (False, reason)
    raw       bytes of /out/score.json (read with O_NOFOLLOW; a non-regular file never gets here)
    seeds     the host-chosen seed list passed to the runner as SEEDS (K >= 3 distinct ints)
    baseline  True when the ledger declares BASELINE_ENV (a baseline service was started)
  Rules:
    * 1..16384 bytes, UTF-8, strict JSON (no NaN/Infinity, no duplicate keys), an object;
    * top-level keys within TOP; required: value, broken, late, seeds, per_seed;
      baseline_value required iff baseline (optional otherwise);
    * num = int|float (not bool), finite, |x| <= 1e12, normalized to 6 significant digits;
      count = int (not bool), 0..1e9;
    * seeds == len(seeds); per_seed is a list of exactly len(seeds) objects, keys within ITEM,
      required seed, value, broken, late (+ baseline_value iff baseline); per_seed[i].seed == seeds[i];
    * consistency: broken == sum(broken_i), late == sum(late_i),
      |value - mean(value_i)| <= 1e-6 * max(1, |value|) (same rule for baseline_value when present).
  Reasons are fixed strings; unknown key NAMES are never echoed (only their count).
  The repo's `bench.validate(raw, seeds, baseline)` must return the same (ok, normalized|reason).

status_for(ok, norm) -> "PASS" | "FAIL" | "INVALID_OUTPUT"
summary_line(status, norm) -> str            e.g. "BENCH: PASS value=12.5 baseline=10 delta=2.5 broken=0 late=0 seeds=3"
sanitize_diagnostics(raw, redact) -> str     first 4096 bytes, UTF-8 (replace), CR/CRLF -> LF,
    other control chars except TAB/LF removed, `redact` applied to the whole text, then at most
    40 lines, each cut to 200 chars (197 + "..."), trailing whitespace stripped, empty tail dropped.
seed_literal_paths(texts, seeds) -> sorted paths whose text contains a seed as a standalone decimal.
mask_seeds(text, seeds) -> text with every standalone decimal occurrence of a seed replaced by "[seed]".
    bin/bench prints diagnostics with redact = lambda s: mask_seeds(secretscan.redact(s, config=True), seeds).

usage: python3 -B -I bench_output_oracle.py --selftest
"""
from __future__ import annotations

import json
import math
import re
import sys

MAX_BYTES = 16384
BOUND = 1e12
COUNT_MAX = 10 ** 9
TOP = {"value": "num", "baseline_value": "num", "broken": "count", "late": "count",
       "seeds": "count", "per_seed": "list", "slowest_ms": "num", "profiles": "count"}
ITEM = {"seed": "count", "value": "num", "baseline_value": "num", "broken": "count",
        "late": "count", "slowest_ms": "num"}
DIAG_BYTES = 4096
DIAG_LINES = 40
DIAG_CHARS = 200
CTRL_RX = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _sig6(x):
    return float(f"{x:.6g}")


def _no_dupes(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def _reject_const(c):
    raise ValueError(c)


def _num(v):
    return (not isinstance(v, bool) and isinstance(v, (int, float))
            and math.isfinite(v) and abs(v) <= BOUND)


def _count(v):
    return not isinstance(v, bool) and isinstance(v, int) and 0 <= v <= COUNT_MAX


def _check_obj(obj, spec, required):
    if not isinstance(obj, dict):
        return "not an object"
    extra = set(obj) - set(spec)
    if extra:
        return f"unknown keys {len(extra)}"
    for k in required:
        if k not in obj:
            return f"missing {k}"
    for k, v in obj.items():
        kind = spec[k]
        if kind == "num" and not _num(v):
            return f"{k} not a number"
        if kind == "count" and not _count(v):
            return f"{k} not a count"
        if kind == "list" and not isinstance(v, list):
            return f"{k} not a list"
    return None


def _close(a, b):
    return abs(a - b) <= 1e-6 * max(1.0, abs(a))


def validate(raw, seeds, baseline):
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return False, "empty"
    if len(raw) > MAX_BYTES:
        return False, "too large"
    try:
        doc = json.loads(bytes(raw).decode("utf-8"), object_pairs_hook=_no_dupes, parse_constant=_reject_const)
    except (UnicodeDecodeError, ValueError):
        return False, "not strict JSON"
    req = ["value", "broken", "late", "seeds", "per_seed"] + (["baseline_value"] if baseline else [])
    err = _check_obj(doc, TOP, req)
    if err:
        return False, err
    if doc["seeds"] != len(seeds):
        return False, "seeds mismatch"
    items = doc["per_seed"]
    if len(items) != len(seeds):
        return False, "per_seed length mismatch"
    ireq = ["seed", "value", "broken", "late"] + (["baseline_value"] if baseline else [])
    for i, it in enumerate(items):
        err = _check_obj(it, ITEM, ireq)
        if err:
            return False, "per_seed " + err
        if it["seed"] != seeds[i]:
            return False, "per_seed seed order mismatch"
    if doc["broken"] != sum(it["broken"] for it in items):
        return False, "broken sum mismatch"
    if doc["late"] != sum(it["late"] for it in items):
        return False, "late sum mismatch"
    if not _close(doc["value"], sum(it["value"] for it in items) / len(items)):
        return False, "value is not the per-seed mean"
    if "baseline_value" in doc:
        if not all("baseline_value" in it for it in items):
            return False, "per_seed baseline_value missing"
        if not _close(doc["baseline_value"], sum(it["baseline_value"] for it in items) / len(items)):
            return False, "baseline_value is not the per-seed mean"
    norm = {}
    for k, v in doc.items():
        if k == "per_seed":
            norm[k] = [{ik: (_sig6(float(iv)) if ITEM[ik] == "num" else iv) for ik, iv in it.items()} for it in items]
        elif TOP[k] == "num":
            norm[k] = _sig6(float(v))
        else:
            norm[k] = v
    return True, norm


def status_for(ok, norm):
    if not ok:
        return "INVALID_OUTPUT"
    return "PASS" if norm["broken"] == 0 and norm["late"] == 0 else "FAIL"


def summary_line(status, norm=None):
    if status not in ("PASS", "FAIL") or not norm:
        return f"BENCH: {status}"
    v = norm["value"]
    b = norm.get("baseline_value")
    b_s = "n/a" if b is None else f"{b:g}"
    d_s = "n/a" if b is None else f"{_sig6(v - b):g}"
    return (f"BENCH: {status} value={v:g} baseline={b_s} delta={d_s} "
            f"broken={norm['broken']} late={norm['late']} seeds={norm['seeds']}")


def sanitize_diagnostics(raw, redact=lambda s: s):
    text = bytes(raw[:DIAG_BYTES]).decode("utf-8", errors="replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = CTRL_RX.sub("", text)
    text = redact(text)
    lines = [l.rstrip() for l in text.split("\n")][:DIAG_LINES]
    lines = [l if len(l) <= DIAG_CHARS else l[: DIAG_CHARS - 3] + "..." for l in lines]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _seed_rxs(seeds):
    return [re.compile(r"(?<![0-9])" + str(int(s)) + r"(?![0-9])") for s in seeds]


def seed_literal_paths(texts, seeds):
    rxs = _seed_rxs(seeds)
    return sorted(p for p, t in texts.items() if any(rx.search(t or "") for rx in rxs))


def mask_seeds(text, seeds):
    for rx in _seed_rxs(seeds):
        text = rx.sub("[seed]", text)
    return text


# ---------------------------------------------------------------- vectors
SEEDS = [314159265, 271828182, 161803398]


def _doc(baseline=True, **over):
    items = [{"seed": s, "value": v, "broken": 0, "late": 0} for s, v in zip(SEEDS, (10.0, 12.0, 14.0))]
    if baseline:
        for it, b in zip(items, (8.0, 9.0, 10.0)):
            it["baseline_value"] = b
    d = {"value": 12.0, "broken": 0, "late": 0, "seeds": 3, "per_seed": items}
    if baseline:
        d["baseline_value"] = 9.0
    d.update(over)
    return json.dumps(d).encode()


def _items(**patch):
    items = json.loads(_doc())["per_seed"]
    for i, kv in patch.items():
        items[int(i[1:])].update(kv)
    return items


VALIDATE_VECTORS = [
    # (id, raw, seeds, baseline, expected_ok, reason_or_None)
    ("V01", _doc(), SEEDS, True, True, None),
    ("V02", _doc(baseline=False), SEEDS, False, True, None),
    ("V03", _doc(), SEEDS, False, True, None),
    ("V04", _doc(baseline=False), SEEDS, True, False, "missing baseline_value"),
    ("V05", b"", SEEDS, True, False, "empty"),
    ("V06", b" " * (MAX_BYTES + 1), SEEDS, True, False, "too large"),
    ("V07", b'{"value": NaN}', SEEDS, True, False, "not strict JSON"),
    ("V08", b'{"value": Infinity}', SEEDS, True, False, "not strict JSON"),
    ("V09", b'{"value": 1, "value": 2}', SEEDS, True, False, "not strict JSON"),
    ("V10", b"\xff\xfe", SEEDS, True, False, "not strict JSON"),
    ("V11", b"[1]", SEEDS, True, False, "not an object"),
    ("V12", _doc(note="hello"), SEEDS, True, False, "unknown keys 1"),
    ("V13", _doc(value="12"), SEEDS, True, False, "value not a number"),
    ("V14", _doc(value=True), SEEDS, True, False, "value not a number"),
    ("V15", _doc(broken=-1), SEEDS, True, False, "broken not a count"),
    ("V16", _doc(late=0.0), SEEDS, True, False, "late not a count"),
    ("V17", _doc(value=1e13), SEEDS, True, False, "value not a number"),
    ("V18", _doc(seeds=2), SEEDS, True, False, "seeds mismatch"),
    ("V19", _doc(per_seed=_items()[:2]), SEEDS, True, False, "per_seed length mismatch"),
    ("V20", _doc(per_seed=list(reversed(_items()))), SEEDS, True, False, "per_seed seed order mismatch"),
    ("V21", _doc(per_seed=_items(i0={"extra": 1})), SEEDS, True, False, "per_seed unknown keys 1"),
    ("V22", _doc(broken=1), SEEDS, True, False, "broken sum mismatch"),
    ("V23", _doc(late=2), SEEDS, True, False, "late sum mismatch"),
    ("V24", _doc(value=13.0), SEEDS, True, False, "value is not the per-seed mean"),
    ("V25", _doc(baseline_value=1.0), SEEDS, True, False, "baseline_value is not the per-seed mean"),
    ("V26", _doc(broken=1, late=1, per_seed=_items(i1={"broken": 1}, i2={"late": 1})), SEEDS, True, True, None),
    ("V27", _doc(per_seed="x"), SEEDS, True, False, "per_seed not a list"),
    ("V28", _doc(per_seed=_items(i0={"seed": "314159265"})), SEEDS, True, False, "per_seed seed not a count"),
    ("V29", _doc(slowest_ms=812.5, profiles=3), SEEDS, True, True, None),
    ("V30", _doc(value=12.0000001), SEEDS, True, True, None),
    ("V31", _doc(baseline=False, baseline_value=9.0), SEEDS, False, False, "per_seed baseline_value missing"),
    ("V32", b'{"value": 1, "broken": 0}', SEEDS, True, False, "missing late"),
]

_CANARY = "sk-" + "Q7" * 12
DIAG_VECTORS = [
    # (id, raw, expected text with identity redact)
    ("G01", b"line one\r\nline two\rline three\n\n\n", "line one\nline two\nline three"),
    ("G02", b"a\x1b[31mred\x00b\tc", "a[31mredb\tc"),
    ("G03", b"x" * 300, "x" * 197 + "..."),
    ("G04", b"\n".join(b"l%d" % i for i in range(60)), "\n".join(f"l{i}" for i in range(40))),
    ("G05", b"y" * 5000, "\n".join(["y" * 197 + "..."])),
    ("G06", b"caf\xc3\xa9 \xff end", "café � end"),
]


def _selftest():
    bad = []
    for vid, raw, seeds, baseline, ok, reason in VALIDATE_VECTORS:
        got_ok, got = validate(raw, seeds, baseline)
        if got_ok is not ok or (not ok and got != reason):
            bad.append(vid)
    ok, n = validate(_doc(), SEEDS, True)
    if status_for(ok, n) != "PASS" or summary_line("PASS", n) != "BENCH: PASS value=12 baseline=9 delta=3 broken=0 late=0 seeds=3":
        bad.append("S01")
    ok, n = validate(VALIDATE_VECTORS[25][1], SEEDS, True)
    if status_for(ok, n) != "FAIL" or not summary_line("FAIL", n).startswith("BENCH: FAIL value=12 baseline=9 delta=3 broken=1 late=1"):
        bad.append("S02")
    ok, n = validate(_doc(baseline=False), SEEDS, False)
    if summary_line("PASS", n) != "BENCH: PASS value=12 baseline=n/a delta=n/a broken=0 late=0 seeds=3":
        bad.append("S03")
    if summary_line("TIMEOUT") != "BENCH: TIMEOUT" or status_for(False, None) != "INVALID_OUTPUT":
        bad.append("S04")
    for vid, raw, exp in DIAG_VECTORS:
        if sanitize_diagnostics(raw) != exp:
            bad.append(vid)
    red = sanitize_diagnostics(("k " + _CANARY + " tail").encode(), redact=lambda s: s.replace(_CANARY, "[R]"))
    if _CANARY in red or red != "k [R] tail":
        bad.append("G07")
    hits = seed_literal_paths({"a.py": "SEED = 314159265\n", "b.py": "x = 3141592650\n", "c.py": "n=161803398;"}, SEEDS)
    if hits != ["a.py", "c.py"]:
        bad.append("L01")
    m = sanitize_diagnostics(b"seeds 314159265,271828182 x3141592650 161803398\n",
                             redact=lambda t: mask_seeds(t, SEEDS))
    if m != "seeds [seed],[seed] x3141592650 [seed]":
        bad.append("L02")
    n = len(VALIDATE_VECTORS) + 4 + len(DIAG_VECTORS) + 3
    print(f"bench_output_oracle: {n} checks, {len(bad)} mismatches {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(_selftest())
    print(__doc__)
    sys.exit(2)
