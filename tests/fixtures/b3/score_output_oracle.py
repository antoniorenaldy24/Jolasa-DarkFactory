#!/usr/bin/env python3
"""T12 oracle (doc 22 §3.2): whitelist validator for the evaluator's output file + receipt line.

The evaluator runs in a container and may write ONE file, /out/score.json. Its stdout and stderr
are discarded unread (never printed, logged, stored or hashed into the receipt). bin/score-lab
accepts the file only if validate() accepts it; otherwise status INVALID_OUTPUT and no number
from the file is used. This closes the exfiltration channel of a free-form "metrics" dict
(strings, nested objects) through which evaluator source could reach a seat.

T12-08 must reproduce every verdict in VECTORS with the implementation's validator.
"""
import json
import math
import sys

MAX_BYTES = 4096
ALLOWED = {"value": "num", "baseline_value": "num", "p50_ms": "num", "p99_ms": "num",
           "max_ms": "num", "violations": "count", "seeds": "count"}
REQUIRED = ("value",)
BOUND = 1e12


def _sig6(x):
    return float(f"{x:.6g}")


def validate(raw):
    """raw: bytes of /out/score.json -> (ok, normalized dict | reason str)."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return False, "empty"
    if len(raw) > MAX_BYTES:
        return False, "too large"
    try:
        doc = json.loads(raw.decode("utf-8"), parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    except (UnicodeDecodeError, ValueError):
        return False, "not strict JSON"
    if not isinstance(doc, dict):
        return False, "not an object"
    extra = sorted(set(doc) - set(ALLOWED))
    if extra:
        return False, f"unknown keys {len(extra)}"          # never echo the key names
    for k in REQUIRED:
        if k not in doc:
            return False, f"missing {k}"
    out = {}
    for k, v in doc.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return False, f"{k} not a number"
        if not math.isfinite(v) or abs(v) > BOUND:
            return False, f"{k} out of range"
        if ALLOWED[k] == "count":
            if not isinstance(v, int) or v < 0:
                return False, f"{k} not a count"
            out[k] = v
        else:
            out[k] = _sig6(float(v))
    return True, out


def summary_line(status, norm=None):
    if status != "PASS" or not norm:
        return f"SCORE_LAB: {status}"
    v = norm["value"]
    b = norm.get("baseline_value")
    d = "n/a" if b is None else f"{_sig6(v - b):g}"
    return f"SCORE_LAB: PASS value={v:g} baseline={'n/a' if b is None else f'{b:g}'} delta={d}"


VECTORS = [
    (b'{"value": 12.5}', True),
    (b'{"value": 12.5, "baseline_value": 10, "p99_ms": 41.25, "violations": 0, "seeds": 3}', True),
    (b'{"value": 1234567.891, "baseline_value": 1000000}', True),
    (b'{"baseline_value": 3}', False),
    (b'{"value": "12"}', False),
    (b'{"value": true}', False),
    (b'{"value": 1, "metrics": {"src": "def evaluate(): ..."}}', False),
    (b'{"value": 1, "note": "x"}', False),
    (b'{"value": NaN}', False),
    (b'{"value": Infinity}', False),
    (b'{"value": 1e13}', False),
    (b'{"value": 1, "seeds": -1}', False),
    (b'{"value": 1, "violations": 2.5}', False),
    (b'[1, 2]', False),
    (b'', False),
    (b'{"value": 1}' + b' ' * 5000, False),
    (b'\xff\xfe', False),
]


def selftest():
    for raw, want in VECTORS:
        ok, _ = validate(raw)
        assert ok is want, (raw[:60], ok)
    ok, norm = validate(b'{"value": 12.5, "baseline_value": 10}')
    assert summary_line("PASS", norm) == "SCORE_LAB: PASS value=12.5 baseline=10 delta=2.5"
    assert summary_line("UNAVAILABLE") == "SCORE_LAB: UNAVAILABLE"
    print(f"score_output oracle: {len(VECTORS)} vectors OK")
    return 0


if __name__ == "__main__":
    sys.exit(selftest())
