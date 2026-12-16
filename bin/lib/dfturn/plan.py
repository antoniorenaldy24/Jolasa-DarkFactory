import hashlib
import json
import os
import re
from dfturn import secretscan
from dfturn.protocol import WO_FORBIDDEN_PREFIXES

# V1.3.4 T10: REMOVED marks a prior-stage REQ that this stage's dispatch drops.
REQ_ROW_RX = re.compile(
    r"^(REQ-[A-Za-z0-9.\-]+)\s*\|\s*(NEW|CHANGED|REMOVED|BASELINE)\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*\"(.*)\"\s*$"
)
CARRY_FORWARD_HEADER = "# BASELINE rows carried forward by bin/turn: prior-stage REQs this dispatch does not mention"
WO_ROW_RX = re.compile(
    r"^(WO-\d+(?:\.r\d+[a-c])?)\s*\|\s*([^|]+?)\s*\|\s*(.+?)\s*\|\s*(.+?)\s*$"
)
ASSUMP_RX = re.compile(r"^(ASSUMPTION-[A-Za-z0-9.\-]+)\s*:\s*(.+)$")
REQ_ID_RX = re.compile(r"^REQ-[A-Za-z0-9.\-]+$")


_REQ_LIMIT_NUM_RX = re.compile(r"^\d+(?:\.\d+)?$")
_CONC_LIMIT_NUM_RX = re.compile(r"^\d+$")
_SCORE_OBJ_CTRL_RX = re.compile(r"[\x00-\x1f\x7f]")
_BASELINE_ENV_NAME_RX = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_BASELINE_ENV_VALUE_RX = re.compile(r"^[A-Za-z0-9._:/-]{1,64}$")
_BASELINE_ENV_RESERVED_NAMES = {"PORT", "PATH", "HOME", "HOSTNAME", "PWD", "USER", "LANG", "TZ", "SHELL", "TERM"}
_BASELINE_ENV_RESERVED_PREFIXES = ("DF_", "PYTHON", "LD_", "DOCKER", "OPENCODE", "BAND", "OPENROUTER")


def _baseline_env_name_ok(name: str) -> bool:
    return (
        bool(_BASELINE_ENV_NAME_RX.match(name))
        and not secretscan.SECRET_ENV_NAME.search(name)
        and name not in _BASELINE_ENV_RESERVED_NAMES
        and not name.startswith(_BASELINE_ENV_RESERVED_PREFIXES)
    )


_SLA_HEADER_SYNTAX = {
    "REQUEST_LIMIT": "REQUEST_LIMIT: <float in (0, 600] or none>",
    "CONCURRENCY_LIMIT": "CONCURRENCY_LIMIT: <int in [1, 256] or none>",
    "SLA_PROBE_PATHS": "SLA_PROBE_PATHS: </path1, /path2, ...> (1-8 GET paths starting with '/', no spaces/'..', not HEALTH)",
    "UI_PATHS": "UI_PATHS: </path1, ...> (1-4 paths starting with '/', no spaces/'..')",
}


def _parse_path_list(raw_val: str, header: str, *, max_items: int, lineno: int, errs: list[str]) -> list[str]:
    parts = [p.strip() for p in raw_val.split(",")]
    if not raw_val.strip() or any(not p for p in parts):
        errs.append(f"ledger:{lineno}: invalid {header} — expected {_SLA_HEADER_SYNTAX[header]}")
        return []
    if len(parts) > max_items:
        errs.append(f"ledger:{lineno}: {header} has {len(parts)} paths (max {max_items}) — expected {_SLA_HEADER_SYNTAX[header]}")
        return []
    seen: set[str] = set()
    out: list[str] = []
    for p in parts:
        if not p.startswith("/") or any(ch.isspace() for ch in p) or ".." in p:
            errs.append(f"ledger:{lineno}: invalid path {p!r} in {header} — expected {_SLA_HEADER_SYNTAX[header]}")
            continue
        if p in seen:
            errs.append(f"ledger:{lineno}: duplicate path {p!r} in {header}")
            continue
        seen.add(p)
        out.append(p)
    return out


def parse_ledger(text: str) -> tuple[dict | None, list[str]]:
    errs: list[str] = []
    interface = None
    health = None
    req_limit_seen = False
    request_limit: float | None = None
    conc_limit_seen = False
    concurrency_limit: int | None = None
    sla_paths_seen = False
    sla_probe_paths: list[str] = []
    ui_paths_seen = False
    ui_paths: list[str] = []
    score_obj_seen = False
    score_objective: str | None = None
    baseline_env_seen = False
    baseline_env: list[list[str]] = []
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
            if interface is not None:
                errs.append(f"ledger:{lineno}: duplicate INTERFACE header")
            elif val not in ("http", "cli", "unspecified"):
                errs.append(f"ledger:{lineno}: INTERFACE must be http|cli|unspecified")
            else:
                interface = val
            continue
        if line.startswith("HEALTH:"):
            val = line.split(":", 1)[1].strip()
            if health is not None:
                errs.append(f"ledger:{lineno}: duplicate HEALTH header")
            elif not val:
                errs.append(f"ledger:{lineno}: HEALTH cannot be empty")
            else:
                health = val
            continue
        if line.startswith("REQUEST_LIMIT:"):
            val = line.split(":", 1)[1].strip()
            if req_limit_seen:
                errs.append(f"ledger:{lineno}: duplicate REQUEST_LIMIT header — expected {_SLA_HEADER_SYNTAX['REQUEST_LIMIT']}")
            else:
                req_limit_seen = True
                if val == "none":
                    request_limit = None
                elif _REQ_LIMIT_NUM_RX.fullmatch(val):
                    fval = float(val)
                    if 0.0 < fval <= 600.0:
                        request_limit = fval
                    else:
                        errs.append(f"ledger:{lineno}: REQUEST_LIMIT out of range (0, 600]: {val!r} — expected {_SLA_HEADER_SYNTAX['REQUEST_LIMIT']}")
                else:
                    errs.append(f"ledger:{lineno}: invalid REQUEST_LIMIT {val!r} — expected {_SLA_HEADER_SYNTAX['REQUEST_LIMIT']}")
            continue
        if line.startswith("CONCURRENCY_LIMIT:"):
            val = line.split(":", 1)[1].strip()
            if conc_limit_seen:
                errs.append(f"ledger:{lineno}: duplicate CONCURRENCY_LIMIT header — expected {_SLA_HEADER_SYNTAX['CONCURRENCY_LIMIT']}")
            else:
                conc_limit_seen = True
                if val == "none":
                    concurrency_limit = None
                elif _CONC_LIMIT_NUM_RX.fullmatch(val):
                    ival = int(val)
                    if 1 <= ival <= 256:
                        concurrency_limit = ival
                    else:
                        errs.append(f"ledger:{lineno}: CONCURRENCY_LIMIT out of range [1, 256]: {val!r} — expected {_SLA_HEADER_SYNTAX['CONCURRENCY_LIMIT']}")
                else:
                    errs.append(f"ledger:{lineno}: invalid CONCURRENCY_LIMIT {val!r} — expected {_SLA_HEADER_SYNTAX['CONCURRENCY_LIMIT']}")
            continue
        if line.startswith("SLA_PROBE_PATHS:"):
            val = line.split(":", 1)[1].strip()
            if sla_paths_seen:
                errs.append(f"ledger:{lineno}: duplicate SLA_PROBE_PATHS header — expected {_SLA_HEADER_SYNTAX['SLA_PROBE_PATHS']}")
            else:
                sla_paths_seen = True
                if val == "none":
                    sla_probe_paths = []
                else:
                    sla_probe_paths = _parse_path_list(val, "SLA_PROBE_PATHS", max_items=8, lineno=lineno, errs=errs)
            continue
        if line.startswith("UI_PATHS:"):
            val = line.split(":", 1)[1].strip()
            if ui_paths_seen:
                errs.append(f"ledger:{lineno}: duplicate UI_PATHS header — expected {_SLA_HEADER_SYNTAX['UI_PATHS']}")
            else:
                ui_paths_seen = True
                if val == "none":
                    ui_paths = []
                else:
                    ui_paths = _parse_path_list(val, "UI_PATHS", max_items=4, lineno=lineno, errs=errs)
            continue
        if line.startswith("SCORE_OBJECTIVE:"):
            val = line.split(":", 1)[1].strip()
            if score_obj_seen:
                errs.append(f"ledger:{lineno}: duplicate SCORE_OBJECTIVE header")
            elif not (1 <= len(val) <= 200) or _SCORE_OBJ_CTRL_RX.search(val):
                errs.append(f"ledger:{lineno}: invalid SCORE_OBJECTIVE (must be 1..200 chars, no control chars)")
            else:
                score_objective = val
            score_obj_seen = True
            continue
        if line.startswith("BASELINE_ENV:"):
            val = line.split(":", 1)[1].strip()
            pairs = val.split()
            names: set[str] = set()
            ok = (not baseline_env_seen) and (1 <= len(pairs) <= 4)
            parsed_env: list[list[str]] = []
            for pair in (pairs if ok else []):
                if pair.count("=") < 1:
                    ok = False
                    break
                ek, ev = pair.split("=", 1)
                if not _baseline_env_name_ok(ek) or not _BASELINE_ENV_VALUE_RX.match(ev) or ek in names:
                    ok = False
                    break
                names.add(ek)
                parsed_env.append([ek, ev])
            if ok:
                baseline_env = parsed_env
            else:
                errs.append(
                    f"ledger:{lineno}: invalid BASELINE_ENV header "
                    "(expected 1-4 space-separated NAME=VALUE pairs that switch the candidate image to the starting policy, "
                    "for example BASELINE_ENV: POLICY_MODE=baseline; omit the line when the service has no such switch)"
                )
            baseline_env_seen = True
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
    if not req_limit_seen:
        errs.append(f"ledger: missing required header — {_SLA_HEADER_SYNTAX['REQUEST_LIMIT']}")
    if not conc_limit_seen:
        errs.append(f"ledger: missing required header — {_SLA_HEADER_SYNTAX['CONCURRENCY_LIMIT']}")
    if interface == "http" and request_limit is not None and not sla_probe_paths:
        errs.append(f"ledger: SLA_PROBE_PATHS is required when INTERFACE: http and REQUEST_LIMIT is numeric — {_SLA_HEADER_SYNTAX['SLA_PROBE_PATHS']}")
    if health and health.startswith("/") and health in sla_probe_paths:
        errs.append(f"ledger: SLA_PROBE_PATHS must not include HEALTH path {health!r} — {_SLA_HEADER_SYNTAX['SLA_PROBE_PATHS']}")
    if not ui_paths_seen:
        ui_paths = ["/"] if interface == "http" else []
    if not reqs:
        errs.append("ledger: no REQ rows found")

    if errs:
        return None, errs
    return {
        "interface": interface,
        "health": health,
        "request_limit": request_limit,
        "concurrency_limit": concurrency_limit,
        "sla_probe_paths": sla_probe_paths,
        "ui_paths": ui_paths,
        "score_objective": score_objective,
        "baseline_env": baseline_env,
        "constraints": constraints,
        "organizer_checks": organizer_checks,
        "assumptions": assumptions,
        "reqs": reqs,
        "req_order": req_order,
    }, []


def resolve_sla(plan_state: dict | None, ledger_text: str | None = None) -> dict:
    """Resolve SLA & UI_PATHS strictly from lead-owned state.json or ledger.md (A2-7.1/7.2).

    NEVER reads RUN.md or stage-N/ candidate artifacts.
    Legacy states lacking request_limit return none with source='legacy'.
    """
    st = plan_state if isinstance(plan_state, dict) else {}
    iface = str(st.get("interface") or "").strip().lower()
    if "request_limit" in st:
        rl = st.get("request_limit")
        cl = st.get("concurrency_limit")
        sp = list(st.get("sla_probe_paths") or [])
        up = st.get("ui_paths")
        if up is None:
            up = ["/"] if iface == "http" else []
        else:
            up = list(up)
        return {
            "request_limit": float(rl) if isinstance(rl, (int, float)) and not isinstance(rl, bool) and rl > 0 else None,
            "concurrency_limit": int(cl) if isinstance(cl, int) and not isinstance(cl, bool) and cl >= 1 else None,
            "sla_probe_paths": sp,
            "ui_paths": up,
            "source": "state",
        }
    if ledger_text:
        parsed, _ = parse_ledger(ledger_text)
        if parsed is not None:
            return {
                "request_limit": parsed["request_limit"],
                "concurrency_limit": parsed["concurrency_limit"],
                "sla_probe_paths": list(parsed["sla_probe_paths"]),
                "ui_paths": list(parsed["ui_paths"]),
                "source": "ledger",
            }
        # Soft extraction if ledger has SLA headers but partial rows
        found_rl = False
        rl_val = None
        cl_val = None
        sp_val: list[str] = []
        up_val: list[str] | None = None
        for raw in ledger_text.replace("\r\n", "\n").splitlines():
            ln = raw.strip()
            if ln.startswith("INTERFACE:") and not iface:
                iface = ln.split(":", 1)[1].strip().lower()
            elif ln.startswith("REQUEST_LIMIT:"):
                found_rl = True
                v = ln.split(":", 1)[1].strip()
                if _REQ_LIMIT_NUM_RX.fullmatch(v) and 0.0 < float(v) <= 600.0:
                    rl_val = float(v)
            elif ln.startswith("CONCURRENCY_LIMIT:"):
                v = ln.split(":", 1)[1].strip()
                if _CONC_LIMIT_NUM_RX.fullmatch(v) and 1 <= int(v) <= 256:
                    cl_val = int(v)
            elif ln.startswith("SLA_PROBE_PATHS:"):
                v = ln.split(":", 1)[1].strip()
                if v and v != "none":
                    sp_val = [p.strip() for p in v.split(",") if p.strip().startswith("/")]
            elif ln.startswith("UI_PATHS:"):
                v = ln.split(":", 1)[1].strip()
                up_val = [] if v == "none" else [p.strip() for p in v.split(",") if p.strip().startswith("/")]
        if found_rl:
            return {
                "request_limit": rl_val,
                "concurrency_limit": cl_val,
                "sla_probe_paths": sp_val,
                "ui_paths": up_val if up_val is not None else (["/"] if iface == "http" else []),
                "source": "ledger",
            }
    return {
        "request_limit": None,
        "concurrency_limit": None,
        "sla_probe_paths": [],
        "ui_paths": ["/"] if iface == "http" else [],
        "source": "legacy",
    }


def request_timeout_for(state_or_sla: dict | None, pair: str = "pb") -> float:
    """Shared request timeout resolver for gate pb, preflight, and mutants (A2-7.3)."""
    if str(pair or "").lower() not in ("pb", "preflight"):
        return 10.0
    rl = (state_or_sla or {}).get("request_limit")
    if isinstance(rl, (int, float)) and not isinstance(rl, bool) and rl > 0:
        return float(rl)
    return 10.0


def parse_wo(text: str, max_reqs: int = 6) -> tuple[list[dict] | None, list[str]]:
    errs: list[str] = []
    rows: list[dict] = []
    seen: set[str] = set()

    for lineno, raw in enumerate((text or "").replace("\r\n", "\n").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        lead_tok = line.split("|", 1)[0].strip()
        if any(lead_tok.startswith(p) for p in WO_FORBIDDEN_PREFIXES):
            errs.append(f"wo:{lineno}: forbidden WO id {lead_tok}")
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
        if len(req_ids) > max_reqs:
            errs.append(f"wo:{lineno}: {wo_id} has {len(req_ids)} REQs (max {max_reqs})")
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
            elif reqs[rid]["status"] in ("BASELINE", "REMOVED"):
                errs.append(f"{w['id']} assigns {reqs[rid]['status']} {rid} (only NEW/CHANGED belong in WOs)")
            assigned.setdefault(rid, []).append(w["id"])

    for rid in sorted(active_reqs):
        holders = assigned.get(rid, [])
        if len(holders) == 0:
            errs.append(f"active {rid} is not assigned to any WO")
        elif len(holders) > 1:
            errs.append(f"active {rid} assigned to multiple WOs: {', '.join(holders)}")
    return errs


def live_prior_reqs(prior_ledgers: list[dict | None]) -> tuple[dict[str, dict], set[str]]:
    """V1.3.4 T10: the REQs still in force after the given stage ledgers (stage order), each with
    its latest row, and every id ever used. A REMOVED row ends a REQ; a REQ that a (pre-V1.3.4)
    ledger omits stays in force with its last row."""
    live: dict[str, dict] = {}
    seen: set[str] = set()
    for led in prior_ledgers:
        if not led:
            continue
        for rid in led["req_order"]:
            info = led["reqs"][rid]
            seen.add(rid)
            if info["status"] == "REMOVED":
                live.pop(rid, None)
            else:
                live[rid] = info
    return live, seen


def _req_num(rid: str) -> tuple[str, int, int] | None:
    m = re.fullmatch(r"(REQ-)(\d+)", rid)
    return (m.group(1), int(m.group(2)), len(m.group(2))) if m else None


def compress_req_ids(ids) -> str:
    """REQ-01, REQ-02, REQ-03, REQ-07 -> 'REQ-01..REQ-03, REQ-07' (numeric ids only are ranged)."""
    nums = sorted((p for p in (_req_num(r) for r in ids) if p), key=lambda p: p[1])
    others = sorted(r for r in ids if not _req_num(r))
    parts, run = [], []
    for p in nums + [None]:
        if p and run and p[1] == run[-1][1] + 1:
            run.append(p)
            continue
        if run:
            fmt = lambda q: f"{q[0]}{q[1]:0{q[2]}d}"  # noqa: E731
            parts.append(fmt(run[0]) if len(run) == 1 else f"{fmt(run[0])}..{fmt(run[-1])}")
        run = [p] if p else []
    return ", ".join(parts + others)


def next_free_req_id(seen: set[str]) -> str:
    nums = [p for p in (_req_num(r) for r in seen) if p]
    if not nums:
        return "REQ-01"
    width = max(p[2] for p in nums)
    return f"REQ-{max(p[1] for p in nums) + 1:0{width}d}"


def validate_req_lineage(ledger: dict, live: dict[str, dict], seen: set[str]) -> list[str]:
    """CHANGED, REMOVED and BASELINE reuse the id of a prior-stage REQ still in force; NEW takes an
    id no earlier stage used (V1.3.4 T10). The V1.3.3 stage-4 deadlock came from new CHANGED ids."""
    errs: list[str] = []
    hint = f"prior REQs in force: {compress_req_ids(live) or 'none'}; next free id {next_free_req_id(seen)}"
    def _ws(s: str) -> str:
        return " ".join((s or "").split())

    for rid in ledger["req_order"]:
        info = ledger["reqs"][rid]
        status = info["status"]
        if status in ("CHANGED", "REMOVED", "BASELINE") and rid not in live:
            if rid in seen:
                errs.append(f"{status} {rid}: that REQ was REMOVED in an earlier stage; a returning behavior is NEW under a fresh id ({hint})")
            else:
                errs.append(f"{status} {rid} is not a prior-stage REQ id; CHANGED, REMOVED and BASELINE reuse the original id ({hint})")
        elif status == "BASELINE" and rid in live:
            prior = live[rid]
            drifted = [f for f in ("observable", "check") if _ws(info[f]) != _ws(prior[f])]
            if drifted:
                exp = "; ".join(f"expected {f}={_ws(prior[f])[:120]!r}" for f in drifted)
                errs.append(
                    f"BASELINE {rid} drifted on {' and '.join(drifted)} vs prior stage ({exp}); "
                    f"keep prior observable/check verbatim (or omit the row so bin/turn carries it forward) "
                    f"or mark {rid} CHANGED if the dispatch changed it"
                )
        elif status == "NEW" and rid in seen:
            errs.append(f"NEW {rid} reuses a prior-stage id; mark it CHANGED, BASELINE or REMOVED, or give the new behavior a fresh id ({hint})")
    return errs


def carry_forward_rows(ledger: dict, live: dict[str, dict]) -> list[str]:
    """BASELINE rows, verbatim from their latest prior row, for every REQ in force that the ledger
    does not mention (V1.3.4 T10: the lead writes only what the dispatch touches)."""
    return [f"{rid} | BASELINE | {info['observable']} | {info['check']} | \"{info['quote']}\""
            for rid, info in live.items() if rid not in ledger["reqs"]]


def ledger_interface(text: str | None) -> tuple[str | None, str | None, list[str]]:
    """INTERFACE, HEALTH and ORGANIZER_CHECK lines of a ledger, read the way parse_ledger reads
    them, without requiring the rest of the ledger to be valid. None for a missing header."""
    iface = health = None
    checks: list[str] = []
    for raw in (text or "").replace("\r\n", "\n").splitlines():
        line = raw.strip()
        if line.startswith("INTERFACE:"):
            iface = line.split(":", 1)[1].strip() or None
        elif line.startswith("HEALTH:"):
            health = line.split(":", 1)[1].strip() or None
        elif line.startswith("ORGANIZER_CHECK:"):
            val = line.split(":", 1)[1].strip()
            if val:
                checks.append(val)
    return iface, health, checks


def parse_legacy_gate_env(raw: str | None) -> tuple[str, str, list[str]]:
    """plan/stage-N/gate.env as V1.3.3 and earlier wrote it (KEY=value lines)."""
    iface, health = "unspecified", "unspecified"
    org_checks: list[tuple[int, str]] = []
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        ku, val = k.strip().upper(), v.strip()
        if ku == "INTERFACE":
            iface = val
        elif ku == "HEALTH":
            health = val
        else:
            m = re.match(r"^ORGANIZER_CHECK_(\d+)$", ku)
            if m and val:
                org_checks.append((int(m.group(1)), val))
    org_checks.sort(key=lambda x: x[0])
    return iface, health, [cmd for _, cmd in org_checks]


def resolve_interface(
    ledger_text: str | None,
    legacy_gate_env: str | None = None,
    run_md: str | None = None,
) -> tuple[str, str, list[str]]:
    """V1.3.4 T4: the one resolver of a stage's INTERFACE, HEALTH and ORGANIZER_CHECKs, shared by
    the gate and bin/preflight. bin/turn no longer writes gate.env: a `.env` file is config to the
    organizers' credential scan, so an organizer check such as `TOKEN=$(curl ...)` copied into it
    would be flagged. Order: the ledger; a legacy gate.env (stages opened by V1.3.3) only when the
    ledger is absent; the first 4 lines of RUN.md for a value still unspecified. An HTTP health
    check written as `GET /x` or `HEAD /x` becomes `/x`."""
    if ledger_text is not None:
        iface, health, checks = ledger_interface(ledger_text)
        iface, health = iface or "unspecified", health or "unspecified"
    else:
        iface, health, checks = parse_legacy_gate_env(legacy_gate_env)
    if (iface == "unspecified" or health == "unspecified") and run_md:
        for line in [l.strip() for l in run_md.splitlines() if l.strip()][:4]:
            if ":" in line:
                k, v = line.split(":", 1)
                ku = k.strip().upper()
                if ku == "INTERFACE" and iface == "unspecified":
                    iface = v.strip()
                elif ku == "HEALTH" and health == "unspecified":
                    health = v.strip()
    if iface == "http":
        m_http = re.match(r"^(?:GET|HEAD)\s+(/\S*)$", health, re.IGNORECASE)
        if m_http:
            health = m_http.group(1)
    return iface, health, checks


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


VERDICT_SAFE_METRIC_KEYS = frozenset({
    "tests_total",
    "tests_failed",
    "failing_reqs",
    "requests_seen",
    "mutants",
    "mutation",
    "mutant_details",
    "organizer_checks_ok",
    "ui_audit",
    "durations_s",
})


def _verdict_safe_metrics(metrics):
    """Strict whitelist of black-box metrics for review/VERDICT.md frontmatter (core-builder reads
    VERDICT.md on REPAIR; test-path/nodeid diagnostics stay strictly inside receipts/*.json)."""
    if not isinstance(metrics, dict):
        return metrics
    return {k: v for k, v in metrics.items() if k in VERDICT_SAFE_METRIC_KEYS}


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
        f"metrics: {yaml_val(_verdict_safe_metrics(receipt.get('metrics', {})))}",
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
    spec_queue = state.get("spec_queue") or []
    if isinstance(spec_queue, list) and spec_queue:
        nxt = spec_queue[0]
        if isinstance(nxt, dict) and nxt.get("stage") and nxt.get("path"):
            lines.append(f"- Queued next: stage-{nxt['stage']} {os.path.basename(str(nxt['path']))}")
    lines.extend([
        "",
        "## Work Orders",
    ])
    for wid in state.get("wo_order", []):
        info = state.get("wo", {}).get(wid, {})
        mut_note = " | mutation: weak" if info.get("mutation") == "weak" else ""
        lines.append(
            f"- {wid}: {info.get('status')} | REQs: {', '.join(info.get('reqs', []))} | commit: {info.get('accepted_sha') or 'none'}{mut_note}"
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
            td_suf = rc.get("_td_suffix") or ""
            lines.append(
                f"- {rc.get('work_order')} a{rc.get('attempt')}{td_suf}: {rc.get('verdict')} -> {rc.get('route')} ({rc.get('reason')}) "
                f"tests={m.get('tests_total', 0) - m.get('tests_failed', 0)}/{m.get('tests_total', 0)} mutants=[{mut_s}] sha={rc.get('commit_sha')}"
            )
    if craft_summary:
        lines.extend(["", "## Craft Review", craft_summary.strip()])
    sla_advisories = []
    for rc in receipts or []:
        sla_m = (rc.get("metrics") or {}).get("sla") if isinstance(rc, dict) else None
        if isinstance(sla_m, dict) and sla_m.get("status") == "INVALID_PATHS":
            sla_advisories.append(
                f"{rc.get('work_order')}-a{rc.get('attempt')}: INVALID_PATHS ({', '.join(sla_m.get('paths') or [])})"
            )
    if sla_advisories:
        lines.append("")
        lines.append("## SLA Advisories")
        for adv in sla_advisories:
            lines.append(f"- {adv}")
    return "\n".join(lines) + "\n"


def render_final_report(stage_rows: list[dict], stop_reason: str) -> str:
    """V1.3.6 B2 T6 (A2-6.7): render plan/final-report.md for a queued multi-spec run."""
    lines = [
        "# Final Run Report",
        "",
        f"- Stop Reason: {stop_reason}",
        f"- Stages Recorded: {len(stage_rows)}",
        "",
        "## Stages",
    ]
    if not stage_rows:
        lines.append("- none")
    else:
        for row in stage_rows:
            st_n = row.get("stage")
            status = row.get("status", "UNKNOWN")
            claimed = row.get("claimed_stage")
            claimed_s = str(claimed) if claimed is not None else "n/a"
            wo_acc = row.get("wo_accepted", 0)
            wo_tot = row.get("wo_total", 0)
            iv = row.get("interventions", 0)
            icap = row.get("icap", 0)
            wall_s = row.get("wall_s")
            wall_txt = f"{wall_s:.1f}s" if isinstance(wall_s, (int, float)) else "n/a"
            rej = row.get("reject_count", 0)
            td = row.get("test_defect_count", 0)
            rep = row.get("report_path") or f"plan/stage-{st_n}/report.md"
            lines.append(
                f"- Stage {st_n}: status={status} | claimed_stage={claimed_s} | "
                f"WOs={wo_acc}/{wo_tot} | interventions={iv}/{icap} | "
                f"wall={wall_txt} | REJECT={rej} | TEST_DEFECT={td} | report={rep}"
            )
    return "\n".join(lines) + "\n"


def scope_hash(scope: list[str]) -> str:
    return hashlib.sha256(",".join(sorted(scope)).encode("utf-8")).hexdigest()[:16]

def spec_allow_hosts(repo: str, stage: int) -> set[str]:
    """Collect hostnames explicitly named in plan/stage-1..{stage}/dispatch.md (HEAD + worktree)."""
    from dfref import gitops, guards  # local import keeps plan.py lightweight

    hosts: set[str] = set()
    for s in range(1, max(1, int(stage)) + 1):
        rel = f"plan/stage-{s}/dispatch.md"
        text = ""
        if gitops.has_head(repo):
            r = gitops.git(repo, "show", f"HEAD:{rel}", check=False)
            if r.returncode == 0 and r.stdout:
                text = r.stdout
        if not text:
            full = os.path.join(repo, rel)
            if os.path.isfile(full):
                try:
                    text = open(full, encoding="utf-8", errors="replace").read()
                except OSError:
                    text = ""
        if text:
            hosts.update(m.group(1).lower() for m in guards.URL_RX.finditer(text))
    return hosts
