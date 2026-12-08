import hashlib
import json
import os
import re
from dfturn.protocol import WO_FORBIDDEN_PREFIXES

REQ_ROW_RX = re.compile(
    r"^(REQ-[A-Za-z0-9.\-]+)\s*\|\s*(NEW|CHANGED|BASELINE)\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*\"(.*)\"\s*$"
)
WO_ROW_RX = re.compile(
    r"^(WO-\d+(?:\.r\d+[a-c])?)\s*\|\s*([^|]+?)\s*\|\s*(.+?)\s*\|\s*(.+?)\s*$"
)
ASSUMP_RX = re.compile(r"^(ASSUMPTION-[A-Za-z0-9.\-]+)\s*:\s*(.+)$")
REQ_ID_RX = re.compile(r"^REQ-[A-Za-z0-9.\-]+$")


def parse_ledger(text: str) -> tuple[dict | None, list[str]]:
    errs: list[str] = []
    interface = None
    health = None
    constraints: list[str] = []
    organizer_checks: list[str] = []
    assumptions: dict[str, str] = {}
    reqs: dict[str, dict] = {}
    req_order: list[str] = []

    for lineno, raw in enumerate((text or "").replace("\r\n", "\n").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("INTERFACE:"):
            val = line.split(":", 1)[1].strip()
            if val not in ("http", "cli", "unspecified"):
                errs.append(f"ledger:{lineno}: INTERFACE must be http|cli|unspecified")
            else:
                interface = val
            continue
        if line.startswith("HEALTH:"):
            val = line.split(":", 1)[1].strip()
            if not val:
                errs.append(f"ledger:{lineno}: HEALTH cannot be empty")
            else:
                health = val
            continue
        if line.startswith("CONSTRAINT:"):
            constraints.append(line.split(":", 1)[1].strip())
            continue
        if line.startswith("ORGANIZER_CHECK:"):
            val = line.split(":", 1)[1].strip()
            if val:
                organizer_checks.append(val)
            continue
        m_a = ASSUMP_RX.match(line)
        if m_a:
            assumptions[m_a.group(1)] = m_a.group(2).strip()
            continue
        m_r = REQ_ROW_RX.match(line)
        if m_r:
            rid, status, obs, chk, quote = m_r.groups()
            if rid in reqs:
                errs.append(f"ledger:{lineno}: duplicate {rid}")
            else:
                reqs[rid] = {
                    "id": rid,
                    "status": status,
                    "observable": obs.strip(),
                    "check": chk.strip(),
                    "quote": quote,
                    "raw": line,
                }
                req_order.append(rid)
            continue
        errs.append(f"ledger:{lineno}: unrecognized ledger line: {line[:80]}")

    if interface is None:
        errs.append("ledger: missing INTERFACE header")
    if health is None:
        errs.append("ledger: missing HEALTH header")
    elif interface == "http" and health not in ("tcp", "unspecified") and not re.fullmatch(r"/\S*", health):
        errs.append(
            f"ledger: HEALTH for INTERFACE=http must be a URL path starting with '/' (e.g. '/health'), "
            f"'tcp', or 'unspecified', got {health!r}"
        )
    if not reqs:
        errs.append("ledger: no REQ rows found")

    if errs:
        return None, errs
    return {
        "interface": interface,
        "health": health,
        "constraints": constraints,
        "organizer_checks": organizer_checks,
        "assumptions": assumptions,
        "reqs": reqs,
        "req_order": req_order,
    }, []


def parse_wo(text: str) -> tuple[list[dict] | None, list[str]]:
    errs: list[str] = []
    rows: list[dict] = []
    seen: set[str] = set()

    for lineno, raw in enumerate((text or "").replace("\r\n", "\n").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = WO_ROW_RX.match(line)
        if not m:
            errs.append(f"wo:{lineno}: unrecognized WO line: {line[:80]}")
            continue
        wo_id, reqs_raw, goal, done_when = m.groups()
        if any(wo_id.startswith(p) for p in WO_FORBIDDEN_PREFIXES):
            errs.append(f"wo:{lineno}: forbidden WO id {wo_id}")
            continue
        if wo_id in seen:
            errs.append(f"wo:{lineno}: duplicate WO id {wo_id}")
            continue
        req_ids = [r.strip() for r in reqs_raw.split(",") if r.strip()]
        if not req_ids:
            errs.append(f"wo:{lineno}: {wo_id} has no REQs")
            continue
        if len(req_ids) > 3:
            errs.append(f"wo:{lineno}: {wo_id} has {len(req_ids)} REQs (max 3)")
            continue
        bad_reqs = [r for r in req_ids if not REQ_ID_RX.match(r)]
        if bad_reqs:
            errs.append(f"wo:{lineno}: invalid REQ ids {bad_reqs}")
            continue
        seen.add(wo_id)
        rows.append({
            "id": wo_id,
            "reqs": req_ids,
            "goal": goal.strip(),
            "done_when": done_when.strip(),
            "raw": line,
        })

    if not rows:
        errs.append("wo: no WO rows found")
    if errs:
        return None, errs
    return rows, []


def validate_dispatch_plan(
    ledger: dict,
    wos: list[dict],
    prior_req_ids: set[str],
    dispatch_body: str | None = None,
) -> list[str]:
    errs: list[str] = []
    if dispatch_body is not None:
        norm_disp = re.sub(r"\s+", " ", dispatch_body).strip()
        for cmd in ledger.get("organizer_checks") or []:
            norm_cmd = re.sub(r"\s+", " ", cmd).strip()
            if not norm_cmd or norm_cmd not in norm_disp:
                errs.append(
                    f"ORGANIZER_CHECK {cmd!r} is not present verbatim in dispatch — "
                    "omit ORGANIZER_CHECK unless the dispatch explicitly provides that command"
                )
    reqs = ledger["reqs"]
    for rid, info in reqs.items():
        if info["status"] == "BASELINE" and rid not in prior_req_ids:
            errs.append(f"BASELINE {rid} does not exist in any earlier stage ledger")

    active_reqs = {rid for rid, info in reqs.items() if info["status"] in ("NEW", "CHANGED")}
    assigned: dict[str, list[str]] = {}
    for w in wos:
        for rid in w["reqs"]:
            if rid not in reqs:
                errs.append(f"{w['id']} references unknown {rid}")
            elif reqs[rid]["status"] == "BASELINE":
                errs.append(f"{w['id']} assigns BASELINE {rid} (only NEW/CHANGED belong in WOs)")
            assigned.setdefault(rid, []).append(w["id"])

    for rid in sorted(active_reqs):
        holders = assigned.get(rid, [])
        if len(holders) == 0:
            errs.append(f"active {rid} is not assigned to any WO")
        elif len(holders) > 1:
            errs.append(f"active {rid} assigned to multiple WOs: {', '.join(holders)}")
    return errs


def render_gate_env(ledger: dict) -> str:
    lines = [
        f"INTERFACE={ledger['interface']}",
        f"HEALTH={ledger['health']}",
    ]
    for idx, cmd in enumerate(ledger["organizer_checks"], 1):
        lines.append(f"ORGANIZER_CHECK_{idx}={cmd}")
    return "\n".join(lines) + "\n"


def diff_ledger_reqs(old_ledger: dict, new_ledger: dict) -> list[str]:
    changed: list[str] = []
    old_reqs = old_ledger["reqs"]
    new_reqs = new_ledger["reqs"]
    for rid in new_ledger["req_order"]:
        if rid not in old_reqs or old_reqs[rid]["raw"] != new_reqs[rid]["raw"]:
            changed.append(rid)
    return changed


def next_revision_index(existing_ids: list[str], base: str) -> int:
    pat = re.compile(rf"^{re.escape(base)}\.r(\d+)[a-c]?$")
    mx = 0
    for wid in existing_ids:
        m = pat.match(wid)
        if m:
            mx = max(mx, int(m.group(1)))
    return mx + 1


def next_tests_revision(current: str, prior_events: list[dict]) -> int:
    pat = re.compile(r"^TESTS\.r(\d+)$")
    mx = 0
    m = pat.match(current or "")
    if m:
        mx = max(mx, int(m.group(1)))
    for ev in prior_events:
        for field in (ev.get("in_wo", ""), ev.get("out_wo", "")):
            m2 = pat.match(field)
            if m2:
                mx = max(mx, int(m2.group(1)))
    return mx + 1


def base_wo_id(wo_id: str) -> str:
    return re.sub(r"\.r\d+[a-c]$", "", wo_id)


def render_verdict_frontmatter(receipt: dict, receipt_copy_rel: str) -> str:
    def yaml_val(v) -> str:
        if v is None:
            return "null"
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (int, float)):
            return str(v)
        if isinstance(v, (dict, list)):
            return json.dumps(v, sort_keys=True)
        return str(v)

    lines = [
        "---",
        f"stage: {yaml_val(receipt.get('stage'))}",
        f"work_order: {yaml_val(receipt.get('work_order'))}",
        f"attempt: {yaml_val(receipt.get('attempt'))}",
        f"commit_sha: {yaml_val(receipt.get('commit_sha'))}",
        f"verdict: {yaml_val(receipt.get('verdict'))}",
        f"route: {yaml_val(receipt.get('route'))}",
        f"reason: {yaml_val(receipt.get('reason'))}",
        f"tests_sha256: {yaml_val(receipt.get('tests_sha256'))}",
        f"exit_codes: {yaml_val(receipt.get('exit_codes', {}))}",
        f"metrics: {yaml_val(receipt.get('metrics', {}))}",
        f"receipt: {receipt_copy_rel}",
        "---",
    ]
    return "\n".join(lines) + "\n"


def extract_defects_section(verdict_text: str) -> str:
    text = (verdict_text or "").replace("\r\n", "\n")
    idx = text.find("## DEFECTS")
    if idx == -1:
        return ""
    body = text[idx + len("## DEFECTS"):].strip()
    return body


def validate_defects(verdict: str, defects_body: str) -> list[str]:
    if verdict != "REJECT":
        return []
    errs: list[str] = []
    if not defects_body.strip():
        return ["DEFECTS section is required and cannot be empty for REJECT"]
    if len(defects_body) > 6000:
        errs.append(f"DEFECTS exceeds 6000 chars ({len(defects_body)})")
    if re.search(r"\bverification/", defects_body):
        errs.append("DEFECTS must stay black-box (no verification/ paths)")
    items = [l for l in defects_body.splitlines() if re.match(r"^\s*(?:[-*]|\d+[.)])\s+\S", l)]
    if len(items) > 5:
        errs.append(f"DEFECTS has {len(items)} items (max 5)")
    return errs


def render_stage_report(state: dict, receipts: list[dict], *, craft_summary: str | None = None, ui_preview_rel: str | None = None) -> str:
    n = state["stage"]
    status = state["status"]
    lines = [
        f"# Stage {n} Report",
        "",
        f"- Status: {status}",
        f"- Interface: {state.get('interface', 'unspecified')}",
        f"- Health: {state.get('health', 'unspecified')}",
        f"- Interventions: {state.get('interventions', 0)}/{state.get('icap', 0)}",
        f"- Craft Review: {state.get('craft_review', 'SKIPPED')}",
        f"- Last Accepted Commit: {state.get('last_accepted_sha') or 'none'}",
    ]
    if ui_preview_rel:
        lines.append(f"- UI Preview: {ui_preview_rel}")
    lines.extend([
        "",
        "## Work Orders",
    ])
    for wid in state.get("wo_order", []):
        info = state.get("wo", {}).get(wid, {})
        lines.append(
            f"- {wid}: {info.get('status')} | REQs: {', '.join(info.get('reqs', []))} | commit: {info.get('accepted_sha') or 'none'}"
        )
    lines.append("")
    lines.append("## Receipts")
    if not receipts:
        lines.append("- none")
    else:
        for rc in receipts:
            m = rc.get("metrics") or {}
            mut = m.get("mutants") or {}
            mut_s = "/".join(f"{k}:{v}" for k, v in sorted(mut.items())) if mut else "n/a"
            lines.append(
                f"- {rc.get('work_order')} a{rc.get('attempt')}: {rc.get('verdict')} -> {rc.get('route')} ({rc.get('reason')}) "
                f"tests={m.get('tests_total', 0) - m.get('tests_failed', 0)}/{m.get('tests_total', 0)} mutants=[{mut_s}] sha={rc.get('commit_sha')}"
            )
    if craft_summary:
        lines.extend(["", "## Craft Review", craft_summary.strip()])
    return "\n".join(lines) + "\n"


def scope_hash(scope: list[str]) -> str:
    return hashlib.sha256(",".join(sorted(scope)).encode("utf-8")).hexdigest()[:16]
