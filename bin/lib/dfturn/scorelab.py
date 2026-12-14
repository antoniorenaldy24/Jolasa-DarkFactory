"""V1.3.6 B3 T12: whitelist validator for /out/score.json, summary line, and receipt helper.

Matches score_output_oracle.py (doc 22 §3.2 K12.4-K12.5). Python 3.10.12 compatible.
"""
from __future__ import annotations

import json
import math
import os

from dfref.atomic import read_json
from dfturn import releasegate

MAX_BYTES = 4096
ALLOWED = {
    "value": "num",
    "baseline_value": "num",
    "p50_ms": "num",
    "p99_ms": "num",
    "max_ms": "num",
    "violations": "count",
    "seeds": "count",
}
REQUIRED = ("value",)
BOUND = 1e12


def _sig6(x: float) -> float:
    return float(f"{x:.6g}")


def validate(raw: bytes) -> tuple[bool, dict | str]:
    """Validate raw bytes of /out/score.json -> (ok, normalized dict | reason str)."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return False, "empty"
    if len(raw) > MAX_BYTES:
        return False, "too large"
    try:
        doc = json.loads(
            raw.decode("utf-8"),
            parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)),
        )
    except (UnicodeDecodeError, ValueError):
        return False, "not strict JSON"
    if not isinstance(doc, dict):
        return False, "not an object"
    extra = sorted(set(doc) - set(ALLOWED))
    if extra:
        return False, f"unknown keys {len(extra)}"
    for k in REQUIRED:
        if k not in doc:
            return False, f"missing {k}"
    out: dict[str, float | int] = {}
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


def summary_line(status: str, norm: dict | None = None) -> str:
    if status != "PASS" or not norm or "value" not in norm:
        return f"SCORE_LAB: {status}"
    v = norm["value"]
    b = norm.get("baseline_value")
    d = "n/a" if b is None else f"{_sig6(v - b):g}"
    b_str = "n/a" if b is None else f"{b:g}"
    return f"SCORE_LAB: PASS value={v:g} baseline={b_str} delta={d}"


def load_master_receipt(state: str, stage: int) -> dict | None:
    path = os.path.join(state, "receipts", f"{stage}-score-lab.json")
    if not os.path.isfile(path):
        return None
    doc = read_json(path, None)
    return doc if isinstance(doc, dict) else None


def is_receipt_fresh(rec: dict | None, current_tree: str | None) -> bool:
    if not isinstance(rec, dict):
        return False
    rt = rec.get("stage_tree")
    if not isinstance(rt, str) or not rt or not current_tree:
        return False
    return rt == current_tree


def handoff_line(repo: str, state: str, stage: int) -> str | None:
    """K12.5: `Score lab: <summary_line without prefix>` if fresh master receipt exists, else None."""
    rec = load_master_receipt(state, stage)
    cur_tree = releasegate.stage_tree_sha(repo, stage)
    if not is_receipt_fresh(rec, cur_tree):
        return None
    status = str(rec.get("status") or "ERROR")
    norm = rec.get("normalized") if isinstance(rec.get("normalized"), dict) else None
    sl = summary_line(status, norm)
    prefix = "SCORE_LAB: "
    rest = sl[len(prefix):] if sl.startswith(prefix) else sl
    return f"Score lab: {rest}"
