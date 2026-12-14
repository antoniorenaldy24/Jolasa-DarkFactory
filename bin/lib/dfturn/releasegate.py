"""V1.3.6 B3 T10: single fail-closed release-check gate and routing oracle.

Single source of truth for:
  - official kickoff package discovery (imported by bin/release-check and engine.py)
  - stage tree freshness (`git rev-parse HEAD:stage-N`)
  - fail-closed `gate()` and close-path `route()` matching release_gate_oracle.py

Python 3.10.12 compatible.
"""
from __future__ import annotations

import importlib.util as _ilu
import json
import os
import subprocess
import sys

from dfref.atomic import read_json

try:
    from dfref import seatctx
except ImportError:
    if "dfref.seatctx" in sys.modules:
        seatctx = sys.modules["dfref.seatctx"]
    else:
        _sc_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "dfref",
            "seatctx.py",
        )
        _sc_spec = _ilu.spec_from_file_location("dfref.seatctx", _sc_path)
        seatctx = _ilu.module_from_spec(_sc_spec)
        sys.modules["dfref.seatctx"] = seatctx
        _sc_spec.loader.exec_module(seatctx)


def read_stage_state(repo: str, stage: int) -> dict:
    """Read plan/stage-N/state.json from HEAD with worktree fallback."""
    rel = f"plan/stage-{stage}/state.json"
    p = subprocess.run(
        ["git", "-C", repo, "show", f"HEAD:{rel}"],
        capture_output=True,
        text=True,
    )
    if p.returncode == 0 and p.stdout.strip():
        try:
            doc = json.loads(p.stdout)
            if isinstance(doc, dict):
                return doc
        except ValueError:
            pass
    wt = os.path.join(repo, rel)
    if os.path.isfile(wt):
        doc = read_json(wt, {}) or {}
        if isinstance(doc, dict):
            return doc
    return {}


def stage_tree_sha(repo: str, stage: int) -> str | None:
    """Return git tree SHA of HEAD:stage-<stage>, or None if absent."""
    p = subprocess.run(
        ["git", "-C", repo, "rev-parse", "--verify", "-q", f"HEAD:stage-{stage}"],
        capture_output=True,
        text=True,
    )
    if p.returncode != 0:
        return None
    sha = p.stdout.strip()
    return sha or None


def discover_official(
    stage: int,
    *,
    repo: str | None = None,
    state: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Return (pkg_root, track, unavailable_reason) with exact bin/release-check semantics."""
    eff_repo = repo or seatctx.trusted_env("DF_REPO", os.getcwd()) or os.getcwd()
    eff_state = state or seatctx.trusted_env("DF_STATE", "/var/factory") or "/var/factory"

    env_pkg = (seatctx.trusted_env("DF_HARNESS_PKG", "") or "").strip()
    env_track = (seatctx.trusted_env("DF_HARNESS_TRACK", "") or "").strip()
    if env_pkg and env_track:
        real_pkg = os.path.realpath(env_pkg)
        if os.path.isfile(os.path.join(real_pkg, "harness", "cli.py")):
            return real_pkg, env_track, None
        return None, None, f"DF_HARNESS_PKG has no harness/cli.py: {env_pkg}"

    spec_path = None
    for k in range(stage, 0, -1):
        meta = read_json(os.path.join(eff_state, "inbox", f"dispatch-stage-{k}.meta.json"), {}) or {}
        cand = meta.get("path") if isinstance(meta, dict) else None
        if not cand:
            st = read_stage_state(eff_repo, k)
            src = st.get("dispatch_source") if isinstance(st, dict) else None
            cand = src.get("path") if isinstance(src, dict) else None
        if cand and isinstance(cand, str):
            spec_path = cand
            break
    if not spec_path or not isinstance(spec_path, str):
        return None, None, "no official kickoff dispatch_source in stage state"

    real_spec = os.path.realpath(spec_path)
    cur = os.path.dirname(real_spec)
    while cur and cur != os.path.dirname(cur):
        if os.path.isfile(os.path.join(cur, "harness", "cli.py")):
            rel = os.path.relpath(real_spec, cur).replace("\\", "/")
            parts = rel.split("/")
            # TLV / SF layout: challenges/<track>/spec/stage-N.md
            if len(parts) >= 3 and parts[0] == "challenges":
                track = parts[1]
                if os.path.isdir(os.path.join(cur, "challenges", track, "test")):
                    return cur, track, None
            # WeAreDevs layout: <track>/spec/stage-N.md
            if len(parts) >= 2:
                track = parts[0]
                if os.path.isdir(os.path.join(cur, track, "test")):
                    return cur, track, None
            return None, None, f"kickoff package found at {cur} but track test dir missing for {rel}"
        cur = os.path.dirname(cur)
    return None, None, "dispatch_source is not inside an official kickoff package"


def gate(
    official: bool,
    status: str | None,
    fresh: bool,
    polish_used: bool,
) -> tuple[str, str | None, str]:
    """Fail-closed release gate: -> (verdict, block_reason, code)."""
    if not official:
        return "ALLOW", None, "NOT_OFFICIAL"
    if status is None:
        return "DENY", "PROTOCOL", "ABSENT"
    if not fresh:
        return "DENY", "PROTOCOL", "STALE"
    if status == "PASS":
        return "ALLOW", None, "PASS"
    if status == "CLAIMED_WITH_FAILURES":
        if polish_used:
            return "ALLOW", None, "CLAIMED_AFTER_POLISH"
        return "DENY", "PROTOCOL", "CLAIMED_WITH_FAILURES"
    if status in ("FAIL", "OVERSHOOT"):
        return "DENY", "PROTOCOL", status
    if status in ("ERROR", "UNAVAILABLE"):
        return "DENY", "INFRA", status
    return "DENY", "PROTOCOL", "UNKNOWN_STATUS"


def route(
    path: str,
    official: bool,
    status: str | None,
    fresh: bool,
    polish_used: bool,
    craft_enabled: bool = True,
) -> str:
    """Outcome of one close path: COMMIT | REFUSE | STAGE_DONE | STAGE_BLOCKED:<reason> | RECHECK."""
    if not craft_enabled:
        return "STAGE_DONE"
    v, why, _code = gate(official, status, fresh, polish_used)
    if path == "SEAT_APPROVE":
        return "COMMIT" if v == "ALLOW" else "REFUSE"
    if path == "SEAT_APPROVE_NO_PROGRESS":
        return "COMMIT"
    if path == "POLISH_ACCEPTED":
        return "RECHECK" if official else "STAGE_DONE"
    if path in ("LEAD_APPLY_APPROVED", "LEAD_POLISH_CAP", "POLISH_ABORT", "PROTOCOL_RECOVERY"):
        return "STAGE_DONE" if v == "ALLOW" else f"STAGE_BLOCKED:{why}"
    raise ValueError(path)


def load_master_receipt(state: str, stage: int) -> dict | None:
    """Load $DF_STATE/receipts/<stage>-release-check.json if present and valid dict."""
    path = os.path.join(state, "receipts", f"{stage}-release-check.json")
    if not os.path.isfile(path):
        return None
    doc = read_json(path, None)
    return doc if isinstance(doc, dict) else None


def is_receipt_fresh(rec: dict | None, current_tree: str | None) -> bool:
    """K10.2: fresh iff rec['stage_tree'] equals HEAD:stage-N tree SHA. Missing stage_tree -> stale."""
    if not isinstance(rec, dict):
        return False
    rec_tree = rec.get("stage_tree")
    if not isinstance(rec_tree, str) or not rec_tree or not current_tree:
        return False
    return rec_tree == current_tree


def format_evidence_line(status: str | None, code: str, claimed_stage: object) -> str:
    st_label = status if isinstance(status, str) and status else "ABSENT"
    cs_label = "none" if claimed_stage is None else str(claimed_stage)
    return f"release-check status={st_label} code={code} claimed_stage={cs_label}"


def evaluate_stage(
    repo: str,
    state: str,
    stage: int,
    *,
    polish_used: bool,
    craft_enabled: bool = True,
) -> dict:
    """Evaluate official status, master receipt freshness, and gate verdict for stage N."""
    pkg, track, disc_reason = discover_official(stage, repo=repo, state=state)
    official = bool(pkg and track)
    rec = load_master_receipt(state, stage)
    raw_status = rec.get("status") if isinstance(rec, dict) else None
    status = raw_status if isinstance(raw_status, str) and raw_status else None
    cur_tree = stage_tree_sha(repo, stage)
    fresh = is_receipt_fresh(rec, cur_tree) if status is not None else False
    verdict, block_reason, code = gate(official, status, fresh, polish_used)
    claimed_stage = rec.get("claimed_stage") if isinstance(rec, dict) else None
    overshoot = rec.get("overshoot") if isinstance(rec, dict) else None
    ov_label = "n/a" if overshoot is None else ("true" if overshoot else "false")
    st_label = status if status is not None else "ABSENT"
    return {
        "official": official,
        "pkg": pkg,
        "track": track,
        "discovery_reason": disc_reason,
        "receipt": rec,
        "status": status,
        "status_label": st_label,
        "fresh": fresh,
        "stage_tree": cur_tree,
        "polish_used": polish_used,
        "craft_enabled": craft_enabled,
        "verdict": verdict,
        "block_reason": block_reason,
        "code": code,
        "claimed_stage": claimed_stage,
        "overshoot": overshoot,
        "overshoot_label": ov_label,
        "evidence_line": format_evidence_line(status, code, claimed_stage),
    }
