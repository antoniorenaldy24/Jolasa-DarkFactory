"""V1.3.4 Batch 2 (A9): Deterministic WO-scoped handoff builder for BAND messages.

Reads exclusively from a committed git tree (`git show <sha>:<path>`) so live
`_commit_event` and REPLAY `_event_to_message` produce byte-identical handoff
sections. Guarantees:
  1. Zero credential-shaped literals (`secretscan.redact(..., config=True)`).
  2. Zero raw `@` characters inside the handoff body (`@` -> fullwidth `\uff20`).
  3. Zero header-key collisions (`parse_header` always parses exactly one block).
  4. Hard cap at 24,000 chars with explicit truncation marker.
  5. Never emits `VIA: AUTO`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from typing import Any

from dfref.paths import state_dir
from dfturn import bench, plan, protocol, scorelab, secretscan

MAX_PART_CHARS = 20000
MAX_PARTS = 12
HEADER_RESERVE = 200
WINDOW = MAX_PART_CHARS - HEADER_RESERVE
MAX_HANDOFF_CHARS = MAX_PARTS * WINDOW
SPEC_EMBED_MAX = 60000
MATERIALS_LIST_CAP = 30
SPEC_ELIGIBLE_ACTIONS = ("WRITE_TESTS", "BUILD", "REPAIR", "CRAFT_REVIEW")
SPEC_TAIL_LINE = "End of stage spec."
_UI_STATE_SLUG_RX = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
TRUNC_NOTICE = "\n...[handoff truncated at {n} chars; full artifacts in repo]"
HEADER_RX = re.compile(
    r"^\[HANDOFF_PART (\d{1,2})/(\d{1,2}) KEY=(\S{1,120}) COMMIT=([0-9a-f]{7}) SHA=([0-9a-f]{16}) LEN=(\d{1,6})\]$"
)
# Addendum 22-A (NB-2): BAND prepends a leading @mention block on line 1 before delivered room content.
_LEADING_MENTIONS_RX = re.compile(r"^(?:@\S+\s+)*")


class PartError(ValueError):
    """Raised when multi-part handoff reassembly fails integrity checks."""


def _cap_to(full: str, limit: int) -> str:
    if len(full) <= limit:
        return full
    notice = TRUNC_NOTICE.format(n=limit)
    cut = full[: limit - len(notice)]
    if "\n" in cut:
        cut = cut.rsplit("\n", 1)[0]
    return cut + notice


def _boundary(full: str, a: int, b: int) -> int:
    j = full.rfind("\n", a + 1, b + 1)
    first = j
    while j > a:
        if not full[j - 1].isspace():
            return j
        j = full.rfind("\n", a + 1, j)
    return first


def _chunks(text: str) -> list[str]:
    payloads: list[str] = []
    a = 0
    while a < len(text):
        b = min(a + WINDOW, len(text))
        if b < len(text):
            cut = _boundary(text, a, b)
            if cut > a:
                b = cut
        payloads.append(text[a:b])
        a = b
    return payloads


def plan_parts(full: str) -> tuple[str, list[str]]:
    """Return (text actually sent, payloads) capped to at most MAX_PARTS parts (P8)."""
    text = _cap_to(full, MAX_PARTS * WINDOW)
    payloads = _chunks(text)
    while len(payloads) > MAX_PARTS:
        text = _cap_to(full, sum(len(p) for p in payloads[:MAX_PARTS]) - 1)
        payloads = _chunks(text)
    return text, payloads


def split_handoff_parts(full: str, *, turn_key: str, commit_sha: str) -> list[str]:
    if len(full) <= MAX_PART_CHARS:
        return [full]
    text, payloads = plan_parts(full)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    m = len(payloads)
    return [
        f"[HANDOFF_PART {i}/{m} KEY={turn_key} COMMIT={commit_sha[:7]} SHA={digest} LEN={len(p)}]\n{p}"
        for i, p in enumerate(payloads, 1)
    ]


def parse_part(text: str) -> dict[str, Any] | None:
    if not isinstance(text, str):
        return None
    head, sep, payload = text.partition("\n")
    head_clean = _LEADING_MENTIONS_RX.sub("", head, count=1)
    mt = HEADER_RX.match(head_clean)
    if not mt or not sep:
        return None
    i_s, m_s, key, commit, digest, ln_s = mt.groups()
    i, m, ln = int(i_s), int(m_s), int(ln_s)
    if not (1 <= i <= m <= MAX_PARTS) or m < 2:
        return None
    return {"i": i, "m": m, "key": key, "commit": commit, "sha": digest, "len": ln, "payload": payload}


def reassemble(parts: list[str]) -> str:
    if not parts:
        raise PartError("empty parts")
    got: dict[int, str] = {}
    ident = None
    for t in parts:
        p = parse_part(t)
        if p is None:
            raise PartError("not a handoff part")
        k = (p["key"], p["commit"], p["sha"], p["m"])
        if ident is None:
            ident = k
        elif k != ident:
            raise PartError("mixed handoff identities")
        if len(p["payload"]) != p["len"]:
            raise PartError(f"part {p['i']} length {len(p['payload'])} != LEN {p['len']}")
        if p["i"] in got and got[p["i"]] != p["payload"]:
            raise PartError(f"conflicting duplicate of part {p['i']}")
        got[p["i"]] = p["payload"]
    m = ident[3]
    missing = [i for i in range(1, m + 1) if i not in got]
    if missing:
        raise PartError(f"missing parts {missing}")
    full = "".join(got[i] for i in range(1, m + 1))
    if hashlib.sha256(full.encode("utf-8")).hexdigest()[:16] != ident[2]:
        raise PartError("sha mismatch")
    return full
_HEADER_KEY_SET = set(protocol.HEADER_KEYS) | {"VIA"}

HANDOFF_ACTIONS = {
    "WRITE_TESTS",
    "BUILD",
    "REPAIR",
    "VERIFY",
    "ESCALATE",
    "CRAFT_REVIEW",
    "CRAFT_POLISH",
    "CRAFT_APPROVED",
    "STAGE_DONE",
}


def _git_show_file(repo: str, sha: str, rel: str) -> str | None:
    if not repo or not sha:
        return None
    p = subprocess.run(
        ["git", "show", f"{sha}:{rel}"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if p.returncode != 0:
        return None
    return p.stdout


def _git_changed_files(repo: str, sha: str, cap: int = 30) -> list[str]:
    if not repo or not sha:
        return []
    p = subprocess.run(
        ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", sha],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if p.returncode != 0:
        return []
    files = [
        line.strip()
        for line in p.stdout.splitlines()
        if line.strip() and "/vendor/" not in f"/{line.strip()}"
    ]
    return files[:cap]


def _git_tree_files(repo: str, sha: str, prefix: str, cap: int = 40) -> list[str]:
    if not repo or not sha:
        return []
    p = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", sha, prefix],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if p.returncode != 0:
        return []
    files = [
        line.strip()
        for line in p.stdout.splitlines()
        if line.strip() and "/vendor/" not in f"/{line.strip()}"
    ]
    return files[:cap]


def _git_materials_names(repo: str, sha: str, stage: int) -> list[str]:
    if not repo or not sha:
        return []
    prefix = f"plan/stage-{stage}/materials/"
    p = subprocess.run(
        ["git", "ls-tree", "--name-only", sha, prefix],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if p.returncode != 0:
        return []
    names: list[str] = []
    for line in p.stdout.splitlines():
        s = line.strip()
        if s.startswith(prefix):
            nm = s[len(prefix):]
            if nm and "/" not in nm:
                names.append(nm)
    return names


def spec_head_line(stage: int, n_lines: int) -> str:
    return (
        f"Stage spec - display copy of plan/stage-{stage}/dispatch.md ({n_lines} lines): a full-width "
        "＠ stands for the at-sign and [REDACTED-*] hides credential-shaped literals; the repo file is byte-exact."
    )


def spec_pointer_line(stage: int, n_lines: int, n_chars: int) -> str:
    return (
        f"Stage spec: plan/stage-{stage}/dispatch.md ({n_lines} lines, {n_chars} chars) is too large to inline; "
        "read it whole with the read tool before acting."
    )


def materials_line(stage: int, names: list[str]) -> str | None:
    if not names:
        return None
    shown = names[:MATERIALS_LIST_CAP]
    more = f", ... (+{len(names) - len(shown)} more)" if len(names) > len(shown) else ""
    return f"Stage materials (read-only, plan/stage-{stage}/materials/): " + ", ".join(shown) + more


def spec_eligible(action: str, wo: str, in_wo_map: bool, craft_state: str | None) -> bool:
    if action in ("WRITE_TESTS", "REPAIR"):
        return True
    if action == "BUILD":
        return in_wo_map and wo != "WO-POLISH" and not wo.startswith("WO-SCORE-")
    if action == "CRAFT_REVIEW":
        return craft_state != "RECHECK"
    return False


def spec_mode(
    action: str,
    wo: str,
    in_wo_map: bool,
    craft_state: str | None,
    spec_chars: int,
    used_chars: int,
    n_lines: int = 1,
    stage: int = 1,
) -> str:
    if spec_chars <= 0 or not spec_eligible(action, wo, in_wo_map, craft_state):
        return "none"
    block = len(spec_head_line(stage, n_lines)) + spec_chars + len(SPEC_TAIL_LINE) + 3
    if spec_chars <= SPEC_EMBED_MAX and used_chars + block <= MAX_HANDOFF_CHARS:
        return "whole"
    return "pointer"


def _ui_states_handoff_line(repo: str, sha: str, stage: int, ui_audit: dict[str, Any] | None) -> str | None:
    """K20b.7 / R-7: list committed ui-state slots (slot filenames, sanitized slug, viewport widths only)."""
    doc = _load_json(repo, sha, f"review/stage-{stage}/ui-states.json")
    raw_states = doc.get("states") if isinstance(doc, dict) and doc.get("schema") == "df.ui_states/1" else None
    if not isinstance(raw_states, list) and isinstance(ui_audit, dict):
        raw_states = ui_audit.get("states")
    if not isinstance(raw_states, list) or not raw_states:
        return None
    committed = set(_git_tree_files(repo, sha, f"review/stage-{stage}/", cap=120))
    parts: list[tuple[int, str]] = []
    seen_slots: set[int] = set()
    for e in raw_states[:24]:
        if not isinstance(e, dict):
            continue
        slot = e.get("slot")
        name = e.get("name")
        if isinstance(slot, bool) or not isinstance(slot, int) or not 1 <= slot <= 6 or slot in seen_slots:
            continue
        if not isinstance(name, str) or not _UI_STATE_SLUG_RX.fullmatch(name):
            continue
        d_file = f"ui-state-{slot}.jpg"
        m_file = f"ui-state-{slot}-mobile.jpg"
        if f"review/stage-{stage}/{d_file}" not in committed:
            continue
        seen_slots.add(slot)
        desc = f"slot {slot} ({name}): {d_file} (1280px)"
        if f"review/stage-{stage}/{m_file}" in committed:
            desc += f", {m_file} (375px)"
        parts.append((slot, desc))
    if not parts:
        return None
    parts.sort(key=lambda it: it[0])
    return f"UI states (review/stage-{stage}/ui-states.json): " + "; ".join(d for _, d in parts)


def _strip_frontmatter(md_text: str) -> str:
    text = (md_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if text.startswith("---\n"):
        if "\n---\n" in text:
            return text.split("\n---\n", 1)[1].strip()
        if text.endswith("\n---"):
            return ""
    return text


def _load_json(repo: str, sha: str, rel: str) -> dict[str, Any]:
    raw = _git_show_file(repo, sha, rel)
    if not raw:
        return {}
    try:
        doc = json.loads(raw)
        return doc if isinstance(doc, dict) else {}
    except ValueError:
        return {}


def _parse_ledger_soft(raw: str | None) -> dict[str, Any]:
    """Parse ledger cleanly, falling back to raw line extraction if partial."""
    if not raw:
        return {
            "interface": None,
            "health": None,
            "constraints": [],
            "assumptions": {},
            "reqs": {},
            "req_order": [],
        }
    parsed, _ = plan.parse_ledger(raw)
    if parsed is not None:
        return parsed
    out: dict[str, Any] = {
        "interface": None,
        "health": None,
        "constraints": [],
        "assumptions": {},
        "reqs": {},
        "req_order": [],
    }
    for line in raw.replace("\r\n", "\n").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("INTERFACE:"):
            out["interface"] = s.split(":", 1)[1].strip()
        elif s.startswith("HEALTH:"):
            out["health"] = s.split(":", 1)[1].strip()
        elif s.startswith("REQUEST_LIMIT:"):
            out["request_limit"] = s.split(":", 1)[1].strip()
        elif s.startswith("CONCURRENCY_LIMIT:"):
            out["concurrency_limit"] = s.split(":", 1)[1].strip()
        elif s.startswith("SLA_PROBE_PATHS:"):
            out["sla_probe_paths"] = [p.strip() for p in s.split(":", 1)[1].split(",") if p.strip()]
        elif s.startswith("UI_PATHS:"):
            out["ui_paths"] = [p.strip() for p in s.split(":", 1)[1].split(",") if p.strip()]
        elif s.startswith("CONSTRAINT:"):
            out["constraints"].append(s.split(":", 1)[1].strip())
        elif s.startswith("ASSUMPTION-"):
            m = plan.ASSUMP_RX.match(s)
            if m:
                out["assumptions"][m.group(1)] = m.group(2).strip()
        elif s.startswith("REQ-"):
            m = plan.REQ_ROW_RX.match(s)
            if m:
                rid, status, obs, chk, quote = m.groups()
                out["reqs"][rid] = {
                    "id": rid,
                    "status": status,
                    "observable": obs.strip(),
                    "check": chk.strip(),
                    "quote": quote,
                    "raw": s,
                }
                out["req_order"].append(rid)
    return out


def _wo_row_map(wo_raw: str | None) -> dict[str, str]:
    rows: dict[str, str] = {}
    if not wo_raw:
        return rows
    for line in wo_raw.replace("\r\n", "\n").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = plan.WO_ROW_RX.match(s)
        if m:
            rows[m.group(1)] = s
    return rows


def _wo_target_and_keep_reqs(
    ledger: dict[str, Any],
    st: dict[str, Any],
    wo: str,
) -> tuple[list[str], list[str]]:
    wo_meta = (st.get("wo") or {}).get(wo) or {}
    targets = list(wo_meta.get("reqs") or [])
    if not targets and wo == "WO-POLISH":
        targets = [
            rid for rid in ledger["req_order"]
            if ledger["reqs"][rid]["status"] != "REMOVED"
        ]
    target_set = set(targets)
    keep = [
        rid for rid in ledger["req_order"]
        if rid not in target_set and ledger["reqs"][rid]["status"] != "REMOVED"
    ]
    return targets, keep


def _append_contract_header(lines: list[str], ledger: dict[str, Any]) -> None:
    if ledger.get("interface") or ledger.get("health"):
        lines.append(
            f"Contract: interface={ledger.get('interface') or 'unspecified'}, "
            f"health={ledger.get('health') or 'unspecified'}"
        )
    for c in ledger.get("constraints") or []:
        lines.append(f"- Constraint: {c}")
    for k, v in (ledger.get("assumptions") or {}).items():
        lines.append(f"- {k}: {v}")


def _append_req_rows(lines: list[str], title: str, ledger: dict[str, Any], req_ids: list[str]) -> None:
    rows = [ledger["reqs"][rid]["raw"] for rid in req_ids if rid in ledger["reqs"]]
    if not rows:
        return
    lines.append(title)
    for row in rows:
        lines.append(f"  {row}")


def format_test_defect_handoff(
    defects: list[dict] | None,
    product_failures: list[dict] | None = None,
) -> list[str]:
    """Render verifier-facing TEST_DEFECT details (every defect with file:line + message,
    plus any product failures listed clearly as a note)."""
    lines: list[str] = []
    if defects:
        lines.append(f"Test defects to fix ({len(defects)}):")
        for d in defects:
            frames = d.get("test_frames") or []
            loc = str(frames[-1]) if frames else str(d.get("nodeid") or "unknown")
            msg = " ".join(str(d.get("message") or "").splitlines()).strip()
            lines.append(f"  - {loc} ({d.get('nodeid', '?')}): {msg}")
    if product_failures:
        lines.append(
            f"Product failures (note only — not test defects; re-evaluated after test fix, {len(product_failures)}):"
        )
        for pf in product_failures:
            exc_cls = str(pf.get("exc_class") or pf.get("exc_type") or pf.get("exception") or "").strip()
            if not exc_cls:
                raw_m = str(pf.get("message") or "").strip()
                m_cls = re.match(r"^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Failure))\b", raw_m)
                exc_cls = m_cls.group(1) if m_cls else "Failure"
            nodeid = str(pf.get("nodeid") or "unknown")
            lines.append(f"  - {exc_cls} on {nodeid}")
    return lines


def _latest_wo_receipt(repo: str, sha: str, stage: int, wo: str) -> dict[str, Any]:
    if not wo:
        return {}
    prefix = f"review/stage-{stage}/receipts/"
    files = _git_tree_files(repo, sha, prefix, cap=80)
    cand = [f for f in sorted(files) if os.path.basename(f).startswith(f"{wo}-a") and f.endswith(".json")]
    if not cand:
        return {}
    return _load_json(repo, sha, cand[-1])


def _release_check_summary(repo: str, sha: str, stage: int) -> list[str]:
    rc = _load_json(repo, sha, f"review/stage-{stage}/release-check.json")
    if not rc:
        return []
    out = [
        f"Release check: status={rc.get('status', 'UNKNOWN')}, "
        f"claimed_stage={rc.get('claimed_stage')}, overshoot={rc.get('overshoot')}"
    ]
    if rc.get("reason"):
        out.append(f"  reason: {rc['reason']}")
    stages = rc.get("stages")
    if isinstance(stages, dict) and stages:
        parts = [f"stage-{k}={v}" for k, v in sorted(stages.items(), key=lambda kv: str(kv[0]))]
        out.append("  suites: " + ", ".join(parts))
    return out


def sanitize_handoff(text: str) -> str:
    """Apply all A9 safety invariants to a raw handoff block."""
    if not text:
        return ""
    # 1. Redact credentials FIRST while literal '@' is still intact for url-credentials.
    clean = secretscan.redact(text.replace("\r\n", "\n").replace("\r", "\n"), config=True)
    # 2. Neutralize every '@' so BAND / matches_slot never sees spurious mentions.
    clean = clean.replace("@", "\uff20")
    # 3. Escape any line whose prefix before ':' could be read by protocol.parse_header().
    safe_lines: list[str] = []
    for line in clean.splitlines():
        if ":" in line:
            k = line.split(":", 1)[0].strip().lstrip("@\uff20").upper()
            if k in _HEADER_KEY_SET:
                line = f"| {line}"
        safe_lines.append(line)
    clean = "\n".join(safe_lines).strip()
    # 4. Belt-and-suspenders second scan after transformations.
    if secretscan.scan(clean, config=True):
        clean = secretscan.redact(clean, config=True).replace("@", "\uff20")
    # 5. Enforce multi-part plan_parts() cap cleanly (K11a.1).
    clean, _ = plan_parts(clean)
    return clean


def build_handoff(
    repo: str,
    sha: str,
    stage: int,
    wo: str,
    action: str,
    reason: str = "NONE",
) -> str:
    """Build deterministic `== HANDOFF ... ==` block from commit `sha`'s git tree."""
    act = (action or "").upper()
    if act not in HANDOFF_ACTIONS or not repo or not sha:
        return ""

    ledger_raw = _git_show_file(repo, sha, f"plan/stage-{stage}/ledger.md")
    wo_raw = _git_show_file(repo, sha, f"plan/stage-{stage}/wo.md")
    st = _load_json(repo, sha, f"plan/stage-{stage}/state.json")
    ledger = _parse_ledger_soft(ledger_raw)
    wo_map = _wo_row_map(wo_raw)

    lines: list[str] = [f"== HANDOFF {act} S{stage}/{wo} =="]

    if act == "WRITE_TESTS":
        lines.append(f"Preflight (required before commit): `bin/run tp -- bin/test-preflight {stage}`")
        _append_contract_header(lines, ledger)
        if (reason or "").upper() == "TEST_DEFECT":
            retest_targets = list(dict.fromkeys(list(st.get("retest_reqs") or [])))
        else:
            retest_targets = list(dict.fromkeys(
                list(st.get("retest_reqs") or [])
                + list(st.get("clarified_reqs") or [])
                + list(st.get("changed_reqs") or [])
            ))
        if wo.startswith("TESTS.r") and retest_targets:
            _append_req_rows(lines, "Retest target REQs:", ledger, retest_targets)
        else:
            active_non_base = [
                rid for rid in ledger["req_order"]
                if ledger["reqs"][rid]["status"] in ("NEW", "CHANGED", "REMOVED")
            ]
            baseline = [
                rid for rid in ledger["req_order"]
                if ledger["reqs"][rid]["status"] == "BASELINE"
            ]
            _append_req_rows(lines, "Stage REQs (NEW/CHANGED/REMOVED):", ledger, active_non_base)
            if baseline:
                lines.append("Carried-forward BASELINE REQs: " + ", ".join(baseline))
        if (reason or "").upper() == "TEST_DEFECT":
            pv = st.get("test_defect_pending_verify") if isinstance(st.get("test_defect_pending_verify"), dict) else {}
            rc = _latest_wo_receipt(repo, sha, stage, str(pv.get("wo") or ""))
            m = rc.get("metrics") or {}
            lines.extend(format_test_defect_handoff(m.get("test_defects") or [], m.get("product_failures") or []))
        if wo_map:
            lines.append("Work-order decomposition:")
            for wid, row in wo_map.items():
                lines.append(f"  {row}")

    elif act == "BUILD":
        _append_contract_header(lines, ledger)
        if wo in wo_map:
            lines.append(f"Work order: {wo_map[wo]}")
        elif wo == "WO-POLISH":
            lines.append("Work order: WO-POLISH (bounded craft polish cycle)")
            sc_pol = st.get("score") if isinstance(st, dict) else None
            bv_pol = sc_pol.get("best_value") if isinstance(sc_pol, dict) else None
            if isinstance(bv_pol, (int, float)) and not isinstance(bv_pol, bool):
                lines.append(
                    f"Scored stage (best={float(bv_pol):g}): after final edits, run "
                    f"bin/run bench -- bin/bench {stage} and commit VERIFY only when the bench receipt is fresh for the working tree."
                )
        elif wo.startswith("WO-SCORE-"):
            lines.append(f"Work order: {wo} (bounded score optimization iteration)")
        targets, keep = _wo_target_and_keep_reqs(ledger, st, wo)
        _append_req_rows(lines, "Target REQs:", ledger, targets)
        if keep:
            lines.append("Must-keep REQs: " + ", ".join(keep))
        if wo == "WO-POLISH":
            craft_md = _git_show_file(repo, sha, f"review/stage-{stage}/craft-review.md")
            if craft_md and craft_md.strip():
                lines.append("Craft review items:")
                lines.append(craft_md.strip())

    elif act == "REPAIR":
        _append_contract_header(lines, ledger)
        if wo in wo_map:
            lines.append(f"Work order: {wo_map[wo]}")
        targets, keep = _wo_target_and_keep_reqs(ledger, st, wo)
        _append_req_rows(lines, "Target REQs:", ledger, targets)
        if keep:
            lines.append("Must-keep REQs: " + ", ".join(keep))
        verdict_body = _strip_frontmatter(_git_show_file(repo, sha, "review/VERDICT.md") or "")
        if verdict_body:
            lines.append("Gate verdict defects:")
            lines.append(verdict_body)
        rc_rep = _latest_wo_receipt(repo, sha, stage, wo)
        sla_m = (rc_rep.get("metrics") or {}).get("sla") if isinstance(rc_rep, dict) else None
        if isinstance(sla_m, dict) and sla_m.get("status") in ("FAIL", "TIMEOUT"):
            lines.append(
                f"SLA probe {sla_m.get('status')} (limit={sla_m.get('limit_s')}s, concurrency={sla_m.get('concurrency')}):"
            )
            for idx, rdoc in enumerate(sla_m.get("runs") or [], 1):
                bp = rdoc.get("by_path") or {}
                if bp:
                    for pth, pst in sorted(bp.items()):
                        lines.append(
                            f"  run{idx} {pth}: p50={pst.get('p50')}s p99={pst.get('p99')}s "
                            f"max={pst.get('max')}s over={pst.get('over_limit')} err={pst.get('errors')}"
                        )
                else:
                    lines.append(
                        f"  run{idx}: p50={rdoc.get('p50')}s p99={rdoc.get('p99')}s "
                        f"max={rdoc.get('max')}s over={rdoc.get('over_limit')} err={rdoc.get('errors')}"
                    )

    elif act == "VERIFY":
        _append_contract_header(lines, ledger)
        if wo in wo_map:
            lines.append(f"Work order: {wo_map[wo]}")
        targets, keep = _wo_target_and_keep_reqs(ledger, st, wo)
        _append_req_rows(lines, "Target REQs:", ledger, targets)
        if keep:
            lines.append("Must-keep REQs: " + ", ".join(keep))
        changed = _git_changed_files(repo, sha, cap=30)
        if changed:
            lines.append("Committed files: " + ", ".join(changed))

    elif act == "ESCALATE":
        lines.append(f"Escalation reason: {reason or 'NONE'}")
        if wo in wo_map:
            lines.append(f"Work order: {wo_map[wo]}")
        targets, _ = _wo_target_and_keep_reqs(ledger, st, wo)
        _append_req_rows(lines, "Target REQs:", ledger, targets)
        rev_st = _load_json(repo, sha, f"review/stage-{stage}/state.json")
        if rev_st:
            verdicts = (rev_st.get("verdicts") or [])[-4:]
            lines.append(
                f"Review state: repairs={rev_st.get('repairs_sent', 0)}/{rev_st.get('cap', 6)}, "
                f"recent_verdicts={', '.join(verdicts) or 'none'}"
            )
        if (reason or "").upper() == "TEST_DEFECT":
            rc = _latest_wo_receipt(repo, sha, stage, wo)
            m = rc.get("metrics") or {}
            lines.extend(format_test_defect_handoff(m.get("test_defects") or [], m.get("product_failures") or []))
        verdict_body = _strip_frontmatter(_git_show_file(repo, sha, "review/VERDICT.md") or "")
        if verdict_body:
            lines.append("Latest verdict body:")
            lines.append(verdict_body)

    elif act == "CRAFT_REVIEW":
        _append_contract_header(lines, ledger)
        active = [
            rid for rid in ledger["req_order"]
            if ledger["reqs"][rid]["status"] != "REMOVED"
        ]
        _append_req_rows(lines, "Active stage REQs:", ledger, active)
        stage_files = _git_tree_files(repo, sha, f"stage-{stage}/", cap=40)
        if stage_files:
            lines.append(f"Stage-{stage} files ({len(stage_files)} shown): " + ", ".join(stage_files))
        ui_audit = _load_json(repo, sha, f"review/stage-{stage}/ui-audit.json")
        if ui_audit:
            ui_src = ui_audit.get("summary") if isinstance(ui_audit.get("summary"), dict) else ui_audit
            lines.append(
                "UI audit summary: "
                + json.dumps(
                    {k: ui_src[k] for k in ("status", "is_html", "http_status", "has_csp", "has_nosniff", "has_viewport", "interactive_controls", "unlabeled_inputs", "mobile_overflow_px", "console_errors", "page_errors", "external_requests", "external_hosts", "previews") if k in ui_src},
                    sort_keys=True,
                )
            )
        ui_st_line = _ui_states_handoff_line(repo, sha, stage, ui_audit)
        if ui_st_line:
            lines.append(ui_st_line)
        sl_line = scorelab.handoff_line(repo, state_dir(), stage)
        if sl_line:
            lines.append(sl_line)
        b_line = bench.handoff_line(repo, state_dir(), stage)
        if b_line:
            lines.append(b_line)

    elif act in ("CRAFT_POLISH", "CRAFT_APPROVED"):
        craft_md = _git_show_file(repo, sha, f"review/stage-{stage}/craft-review.md")
        if craft_md and craft_md.strip():
            lines.append("Craft review report:")
            lines.append(craft_md.strip())
        lines.extend(_release_check_summary(repo, sha, stage))

    elif act == "STAGE_DONE":
        _append_contract_header(lines, ledger)
        active = [
            rid for rid in ledger["req_order"]
            if ledger["reqs"][rid]["status"] != "REMOVED"
        ]
        lines.append(f"Active REQs ({len(active)}): " + (", ".join(active) if active else "none"))
        wo_order = list(st.get("wo_order") or [])
        if wo_order:
            lines.append("Work orders: " + ", ".join(wo_order))
        lines.extend(_release_check_summary(repo, sha, stage))
        sl_line = scorelab.handoff_line(repo, state_dir(), stage)
        if sl_line:
            lines.append(sl_line)
        b_line = bench.handoff_line(repo, state_dir(), stage)
        if b_line:
            lines.append(b_line)
        from dfturn import testlint as _tl
        prior_py: dict[str, str] = {}
        for ps in range(1, stage + 1):
            for rel_p in _git_tree_files(repo, sha, f"verification/stage-{ps}/", cap=200):
                if rel_p.endswith(".py"):
                    src_p = _git_show_file(repo, sha, rel_p)
                    if src_p is not None:
                        prior_py[rel_p] = src_p
        fragile_reqs = _tl.fragile_record_reqs(prior_py)
        if fragile_reqs:
            lines.append(
                f"Prior-stage whole-object assert REQs ({len(fragile_reqs)}): {', '.join(fragile_reqs)} — "
                "if the next stage adds new fields to those structures, mark each affected REQ as CHANGED so its prior test is rewritten."
            )
        report_md = _git_show_file(repo, sha, f"plan/stage-{stage}/report.md")
        if report_md and report_md.strip():
            lines.append("Stage report:")
            lines.append(report_md.strip())

    # V1.3.7 B5 T20a (K20a.1-K20a.2): committed materials filenames + full-or-pointer stage spec block
    if act in SPEC_ELIGIBLE_ACTIONS:
        mat_line = materials_line(stage, _git_materials_names(repo, sha, stage))
        if mat_line:
            lines.append(mat_line)
    craft_state = st.get("craft_review") if isinstance(st, dict) else None
    in_wo_map = wo in wo_map
    if spec_eligible(act, wo, in_wo_map, craft_state):
        spec_raw = _git_show_file(repo, sha, f"plan/stage-{stage}/dispatch.md")
        spec_norm = (spec_raw or "").replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
        if spec_norm.strip():
            n_lines = spec_norm.count("\n") + 1
            spec_chars = len(spec_norm)
            used_chars = len("\n".join(lines))
            m = spec_mode(act, wo, in_wo_map, craft_state, spec_chars, used_chars, n_lines=n_lines, stage=stage)
            if m == "whole":
                lines.append(spec_head_line(stage, n_lines))
                lines.append(spec_norm)
                lines.append(SPEC_TAIL_LINE)
            elif m == "pointer":
                lines.append(spec_pointer_line(stage, n_lines, spec_chars))

    # If nothing substantive beyond the banner was found (e.g. minimal unit-test repo), still return clean banner
    return sanitize_handoff("\n".join(lines))


def attach_handoff(base_message: str, handoff_block: str) -> str:
    """Attach sanitized handoff block to a protocol message while preserving exact 1-block header validity."""
    if not handoff_block:
        return base_message
    base_hdr = protocol.parse_header(base_message)
    combined = f"{base_message}\n\n{handoff_block}"
    new_hdr = protocol.parse_header(combined)
    if base_hdr is not None and new_hdr != base_hdr:
        # Fail-safe: never break protocol header parsing.
        return base_message
    return combined
