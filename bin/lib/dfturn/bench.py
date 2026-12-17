"""Bench output validation, host seed generation, diagnostics sanitization, and receipt helpers (K18a.8-K18a.11)."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import stat
from typing import Callable

from dfturn import materials, releasegate, safeio

MAX_BYTES = 16384
BOUND = 1e12
COUNT_MAX = 10 ** 9
TOP = {
    "value": "num",
    "baseline_value": "num",
    "broken": "count",
    "late": "count",
    "seeds": "count",
    "per_seed": "list",
    "slowest_ms": "num",
    "profiles": "count",
}
ITEM = {
    "seed": "count",
    "value": "num",
    "baseline_value": "num",
    "broken": "count",
    "late": "count",
    "slowest_ms": "num",
}
DIAG_BYTES = 4096
DIAG_LINES = 40
DIAG_CHARS = 200
CTRL_RX = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
SEED_MIN = 100_000_000
SEED_MAX = 999_999_999
SEEDS_LEN = (3, 16)
TREE_HEX_RX = re.compile(r"^[0-9a-f]{40}$")


def _sig6(x: float) -> float:
    return float(f"{x:.6g}")


def _no_dupes(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def _reject_const(c):
    raise ValueError(c)


def _num(v) -> bool:
    return (
        not isinstance(v, bool)
        and isinstance(v, (int, float))
        and math.isfinite(v)
        and abs(v) <= BOUND
    )


def _count(v) -> bool:
    return not isinstance(v, bool) and isinstance(v, int) and 0 <= v <= COUNT_MAX


def _check_obj(obj, spec: dict[str, str], required: list[str]) -> str | None:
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


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-6 * max(1.0, abs(a))


def validate(raw: bytes | bytearray, seeds: list[int], baseline: bool) -> tuple[bool, dict | str]:
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return False, "empty"
    if len(raw) > MAX_BYTES:
        return False, "too large"
    try:
        doc = json.loads(
            bytes(raw).decode("utf-8"),
            object_pairs_hook=_no_dupes,
            parse_constant=_reject_const,
        )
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
    norm: dict = {}
    for k, v in doc.items():
        if k == "per_seed":
            norm[k] = [
                {ik: (_sig6(float(iv)) if ITEM[ik] == "num" else iv) for ik, iv in it.items()}
                for it in items
            ]
        elif TOP[k] == "num":
            norm[k] = _sig6(float(v))
        else:
            norm[k] = v
    return True, norm


def status_for(ok: bool, norm: dict | None) -> str:
    if not ok or not isinstance(norm, dict):
        return "INVALID_OUTPUT"
    return "PASS" if norm["broken"] == 0 and norm["late"] == 0 else "FAIL"


def summary_line(status: str, norm: dict | None = None) -> str:
    if status not in ("PASS", "FAIL") or not norm:
        return f"BENCH: {status}"
    v = norm["value"]
    b = norm.get("baseline_value")
    b_s = "n/a" if b is None else f"{b:g}"
    d_s = "n/a" if b is None else f"{_sig6(v - b):g}"
    return (
        f"BENCH: {status} value={v:g} baseline={b_s} delta={d_s} "
        f"broken={norm['broken']} late={norm['late']} seeds={norm['seeds']}"
    )


def sanitize_diagnostics(raw: bytes | bytearray, redact: Callable[[str], str] = lambda s: s) -> str:
    text = bytes(raw[:DIAG_BYTES]).decode("utf-8", errors="replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = CTRL_RX.sub("", text)
    text = redact(text)
    lines = [ln.rstrip() for ln in text.split("\n")][:DIAG_LINES]
    lines = [ln if len(ln) <= DIAG_CHARS else ln[: DIAG_CHARS - 3] + "..." for ln in lines]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _seed_rxs(seeds: list[int]) -> list[re.Pattern]:
    return [re.compile(r"(?<![0-9])" + str(int(s)) + r"(?![0-9])") for s in seeds]


def seed_literal_paths(texts: dict[str, str], seeds: list[int]) -> list[str]:
    rxs = _seed_rxs(seeds)
    return sorted(p for p, t in texts.items() if any(rx.search(t or "") for rx in rxs))


def mask_seeds(text: str, seeds: list[int]) -> str:
    for rx in _seed_rxs(seeds):
        text = rx.sub("[seed]", text)
    return text


def seeds_path(state_dir: str, stage: int) -> str:
    return os.path.join(state_dir, "bench", f"stage-{stage}.seeds.json")


def has_bench_symlink(stage_dir: str) -> bool:
    """Return True if stage-N or stage-N/bench is a symlink, or any entry below stage-N/bench
    is not a regular file or directory (lstat only, never following symlinks)."""
    try:
        st_stage = os.lstat(stage_dir)
    except OSError:
        return False
    if stat.S_ISLNK(st_stage.st_mode):
        return True
    if not stat.S_ISDIR(st_stage.st_mode):
        return False
    bench_dir = os.path.join(stage_dir, "bench")
    try:
        st_bench = os.lstat(bench_dir)
    except OSError:
        return False
    if stat.S_ISLNK(st_bench.st_mode):
        return True
    if not stat.S_ISDIR(st_bench.st_mode):
        return False
    stack = [bench_dir]
    while stack:
        cur = stack.pop()
        try:
            names = os.listdir(cur)
        except OSError:
            return True
        for name in names:
            p = os.path.join(cur, name)
            try:
                st = os.lstat(p)
            except OSError:
                return True
            mode = st.st_mode
            if stat.S_ISDIR(mode):
                stack.append(p)
            elif stat.S_ISREG(mode):
                continue
            else:
                return True
    return False


def read_seeds(state_dir: str, stage: int) -> tuple[list[int], str] | None:
    raw = safeio.read_regular(seeds_path(state_dir, stage), limit=65536)
    if raw is None or len(raw) > 65536:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != "df.bench.seeds/1":
        return None
    if isinstance(doc.get("stage"), bool) or doc.get("stage") != stage:
        return None
    seeds = doc.get("seeds")
    if not isinstance(seeds, list) or not SEEDS_LEN[0] <= len(seeds) <= SEEDS_LEN[1]:
        return None
    if not all(isinstance(x, int) and not isinstance(x, bool) and SEED_MIN <= x <= SEED_MAX for x in seeds):
        return None
    if len(set(seeds)) != len(seeds):
        return None
    return seeds, hashlib.sha256(raw).hexdigest()


def ensure_seeds(state_dir: str, stage: int, count: int) -> tuple[list[int], str]:
    """Create $DF_STATE/bench/stage-<N>.seeds.json once with O_EXCL (mode 0600), or reuse existing."""
    p = seeds_path(state_dir, stage)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    chosen: list[int] = []
    seen: set[int] = set()
    span = SEED_MAX - SEED_MIN + 1
    while len(chosen) < count:
        cand = SEED_MIN + secrets.randbelow(span)
        if cand not in seen:
            seen.add(cand)
            chosen.append(cand)
    doc = {"schema": "df.bench.seeds/1", "stage": stage, "seeds": chosen}
    payload = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, payload)
        finally:
            os.close(fd)
        return chosen, hashlib.sha256(payload).hexdigest()
    except FileExistsError:
        existing = read_seeds(state_dir, stage)
        if existing is None:
            raise RuntimeError(f"invalid existing seed file {p}")
        return existing


def tree_receipt_path(state_dir: str, stage: int, stage_tree: str | None) -> str | None:
    if not isinstance(stage_tree, str) or not TREE_HEX_RX.fullmatch(stage_tree):
        return None
    return os.path.join(state_dir, "receipts", "bench", f"{stage}-{stage_tree}.json")


def load_tree_receipt(state_dir: str, stage: int, stage_tree: str | None) -> dict | None:
    p = tree_receipt_path(state_dir, stage, stage_tree)
    if p is None:
        return None
    raw = safeio.read_regular(p, limit=256 * 1024)
    if raw is None:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != "df.bench/1":
        return None
    if isinstance(doc.get("stage"), bool) or doc.get("stage") != stage:
        return None
    if doc.get("stage_tree") != stage_tree:
        return None
    return doc


def load_master_receipt(state_dir: str, stage: int) -> dict | None:
    raw = safeio.read_regular(os.path.join(state_dir, "receipts", f"{stage}-bench.json"), limit=256 * 1024)
    if raw is None:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("schema") == "df.bench/1" else None


def load_receipt_for_tree(state_dir: str, stage: int, stage_tree: str | None) -> dict | None:
    """V1.3.7 P4 (K-P4-5c): read per-tree receipt first; fallback to master only if per-tree is absent."""
    rec = load_tree_receipt(state_dir, stage, stage_tree)
    if rec is not None:
        return rec
    return load_master_receipt(state_dir, stage)


def canon_baseline_env(baseline_env: list | tuple | None) -> list[list[str]]:
    return [[str(k), str(v)] for k, v in (baseline_env or [])]


def baseline_cache_key(
    *,
    stage: int,
    baseline_env: list[list[str]],
    bench_tree: str | None,
    materials_sha256: str | None,
    seeds_sha256: str | None,
    runner_image_id: str | None,
) -> str:
    payload = json.dumps(
        {
            "schema": "df.bench.baseline/1",
            "stage": int(stage),
            "baseline_env": baseline_env,
            "bench_tree": bench_tree,
            "materials_sha256": materials_sha256,
            "seeds_sha256": seeds_sha256,
            "runner_image_id": runner_image_id,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def baseline_cache_path(state_dir: str, stage: int, bkey: str) -> str:
    return os.path.join(state_dir, "receipts", "bench", f"baseline-s{stage}-{bkey[:16]}.json")


def load_baseline_cache(state_dir: str, stage: int, bkey: str) -> dict | None:
    raw = safeio.read_regular(baseline_cache_path(state_dir, stage, bkey), limit=65536)
    if raw is None:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != "df.bench.baseline/1":
        return None
    if isinstance(doc.get("stage"), bool) or doc.get("stage") != stage:
        return None
    if doc.get("key") != bkey or not _num(doc.get("baseline_value")):
        return None
    return doc


def cache_match(
    rec: dict | None,
    *,
    stage: int,
    stage_tree: str | None,
    bench_tree: str | None,
    materials_sha256: str | None,
    seeds_sha256: str | None,
    baseline_env: list[list[str]],
    runner_image_id: str | None,
    allow_legacy: bool = False,
) -> tuple[str, dict] | None:
    """V1.3.7 P4 (K-P4-5a): strict content-addressed cache lookup over all deterministic bench inputs."""
    if not isinstance(rec, dict) or rec.get("schema") != "df.bench/1":
        return None
    if isinstance(rec.get("stage"), bool) or rec.get("stage") != stage:
        return None
    if not stage_tree or rec.get("stage_tree") != stage_tree:
        return None
    if not bench_tree or rec.get("bench_tree") != bench_tree:
        return None
    if rec.get("materials_sha256") != materials_sha256:
        return None
    if not seeds_sha256 or rec.get("seeds_sha256") != seeds_sha256:
        return None
    status = str(rec.get("status") or "")
    if status not in ("PASS", "FAIL"):
        return None
    if not (_num(rec.get("value")) and _count(rec.get("broken")) and _count(rec.get("late")) and _count(rec.get("seeds")) and rec["seeds"] >= 1):
        return None
    if "baseline_env" in rec:
        if rec.get("baseline_env") != baseline_env:
            return None
    elif allow_legacy:
        if bool(rec.get("baseline_value") is not None) != bool(baseline_env):
            return None
    else:
        return None
    if "runner_image_id" in rec:
        if not runner_image_id or rec.get("runner_image_id") != runner_image_id:
            return None
    elif not allow_legacy:
        return None
    if baseline_env and not _num(rec.get("baseline_value")):
        return None
    norm = {
        "value": _sig6(float(rec["value"])),
        "broken": int(rec["broken"]),
        "late": int(rec["late"]),
        "seeds": int(rec["seeds"]),
    }
    if rec.get("baseline_value") is not None and _num(rec.get("baseline_value")):
        norm["baseline_value"] = _sig6(float(rec["baseline_value"]))
    return status, norm


def current_materials_sha(state_dir: str, stage: int) -> str | None:
    st_m = materials.stage_meta(materials.read_meta(state_dir), stage)
    if not st_m:
        return None
    val = st_m.get("sha256")
    return val if isinstance(val, str) and val else None


def current_seeds_sha(state_dir: str, stage: int) -> str | None:
    res = read_seeds(state_dir, stage)
    return res[1] if res is not None else None


def is_receipt_fresh(
    rec: dict | None,
    *,
    stage_tree: str | None,
    materials_sha256: str | None,
    seeds_sha256: str | None,
) -> bool:
    if not isinstance(rec, dict):
        return False
    rt = rec.get("stage_tree")
    if not isinstance(rt, str) or not rt or not stage_tree or rt != stage_tree:
        return False
    if rec.get("materials_sha256") != materials_sha256:
        return False
    rs = rec.get("seeds_sha256")
    if not isinstance(rs, str) or not rs or not seeds_sha256 or rs != seeds_sha256:
        return False
    return True


def handoff_line(repo: str, state_dir: str, stage: int) -> str | None:
    """K18a.11 + P4 K-P4-5c: `Bench: <summary>` if fresh per-tree/master receipt exists, else None."""
    cur_tree = releasegate.stage_tree_sha(repo, stage)
    rec = load_receipt_for_tree(state_dir, stage, cur_tree)
    cur_mat = current_materials_sha(state_dir, stage)
    cur_seeds = current_seeds_sha(state_dir, stage)
    if not is_receipt_fresh(rec, stage_tree=cur_tree, materials_sha256=cur_mat, seeds_sha256=cur_seeds):
        return None
    status = str(rec.get("status") or "ERROR")
    norm = None
    if status in ("PASS", "FAIL") and rec.get("value") is not None:
        norm = {
            "value": rec["value"],
            "broken": rec.get("broken", 0),
            "late": rec.get("late", 0),
            "seeds": rec.get("seeds", 0),
        }
        if rec.get("baseline_value") is not None:
            norm["baseline_value"] = rec["baseline_value"]
    sl = summary_line(status, norm)
    prefix = "BENCH: "
    rest = sl[len(prefix):] if sl.startswith(prefix) else sl
    return f"Bench: {rest}"
