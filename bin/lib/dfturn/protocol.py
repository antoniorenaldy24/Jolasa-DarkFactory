import hashlib
import os
import re
import importlib.util as _ilu
import sys as _sys
from dfref.atomic import read_json
from dfref.paths import SEATS, INFRA_PREFIXES
try:
    from dfref import seatctx
except ImportError:
    if "dfref.seatctx" in _sys.modules:
        seatctx = _sys.modules["dfref.seatctx"]
    else:
        _sc_path = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dfref", "seatctx.py"))
        _sc_spec = _ilu.spec_from_file_location("dfref.seatctx", _sc_path)
        seatctx = _ilu.module_from_spec(_sc_spec)
        _sys.modules["dfref.seatctx"] = seatctx
        _sc_spec.loader.exec_module(seatctx)

ROUTE = {
    "WRITE_TESTS": "@gate-verifier",
    "VERIFY": "@gate-verifier",
    "BUILD": "@core-builder",
    "REPAIR": "@core-builder",
    "CRAFT_REVIEW": "@craft-reviewer",
    "CRAFT_APPROVED": "@lead-architect",
    "CRAFT_POLISH": "@lead-architect",
    "TESTS_READY": "@lead-architect",
    "ACCEPTED": "@lead-architect",
    "ESCALATE": "@lead-architect",
    "BLOCKED": "@lead-architect",
    "STAGE_DONE": None,
    "STAGE_BLOCKED": None,
    "FINAL_REPORT": None,
}

VALID_ACTIONS = set(ROUTE.keys())
TERMINAL_ACTIONS = {"STAGE_DONE", "STAGE_BLOCKED", "FINAL_REPORT"}
VALID_REASONS = {
    "NONE", "ATTEMPTS", "SIGNATURE", "TREE", "REPAIR_CAP", "INFRA",
    "WEAK_TESTS", "TEST_DEFECT", "NO_PROGRESS", "REFLECTIONS", "AMBIGUOUS", "DISPUTE", "PROTOCOL",
}
HEADER_KEYS = (
    "STAGE", "WORK_ORDER_ID", "ATTEMPT", "COMMIT_SHA",
    "ARTIFACTS", "ACTION_REQUIRED", "REASON",
)
EVENT_SUBJECT_RX = re.compile(
    r"^(S(\d+)/([A-Za-z0-9.\-]+)/A([1-3])/([A-Z_]+)) -> ([A-Z_]+) in:(D[0-9a-f]{8}|B|[RNFT][0-9a-f]{7}|P|E)$"
)
WO_FORBIDDEN_PREFIXES = ("DONE", "BLOCKED", "PROTO", "PLAN", "WO-SCORE")


def seat_handle(seat: str) -> str:
    return f"@{seat}"


def is_seat_sender(sender: str) -> bool:
    norm = (sender or "").strip().lstrip("@").lower()
    if norm in SEATS:
        return True
    if "/" in norm and norm.rsplit("/", 1)[-1] in SEATS:
        return True
    for s in SEATS:
        env_h = (seatctx.trusted_env(f"DF_HANDLE_{s.upper().replace('-', '_')}", "") or "").strip().lstrip("@").lower()
        if env_h and norm == env_h:
            return True
    return False


def route_for(action: str, dispatch_author: str | None = None) -> str:
    if action in TERMINAL_ACTIONS:
        if not dispatch_author:
            return "@lead-architect"
        return dispatch_author if dispatch_author.startswith("@") else f"@{dispatch_author}"
    return ROUTE[action]


def route_seat_name(handle: str) -> str | None:
    norm = (handle or "").strip().lstrip("@").lower()
    if norm in SEATS:
        return norm
    if "/" in norm and norm.rsplit("/", 1)[-1] in SEATS:
        return norm.rsplit("/", 1)[-1]
    return None


def make_key(stage: int, wo: str, attempt: int, action: str) -> str:
    return f"S{stage}/{wo}/A{attempt}/{action}"


def tag_from_via(via: str | None) -> str:
    if not via:
        return "B"
    parts = via.strip().split()
    if len(parts) != 2:
        return "B"
    kind, sha7 = parts[0].upper(), parts[1].lower()
    prefix = {"REPLAY": "R", "NUDGE": "N", "FORWARD": "F", "NOTE": "T"}.get(kind)
    if prefix and re.fullmatch(r"[0-9a-f]{7}", sha7):
        return f"{prefix}{sha7}"
    return "B"


def parse_header(body: str) -> dict | None:
    lines = (body or "").replace("\r\n", "\n").splitlines()
    blocks: list[dict[str, str]] = []
    cur: dict[str, str] | None = None

    for raw in lines:
        line = raw.strip()
        if line.startswith("```"):
            continue
        if not line:
            if cur is not None and any(k in cur for k in HEADER_KEYS):
                blocks.append(cur)
                cur = None
            continue
        if ":" in line:
            k_raw, v_raw = line.split(":", 1)
            k = k_raw.strip().lstrip("@").upper()
            v = v_raw.strip()
            if k in HEADER_KEYS or k == "VIA":
                if cur is None:
                    cur = {}
                elif k in cur:
                    blocks.append(cur)
                    cur = {}
                cur[k] = v
                continue
        if cur is not None and len(cur) >= len(HEADER_KEYS):
            blocks.append(cur)
            cur = None

    if cur is not None and any(k in cur for k in HEADER_KEYS):
        blocks.append(cur)

    complete = [b for b in blocks if all(k in b for k in HEADER_KEYS)]
    if len(complete) != 1 or len(blocks) > 1:
        return None

    h = complete[0]
    if not re.fullmatch(r"\d+", h["STAGE"]) or int(h["STAGE"]) < 1:
        return None
    m_att = re.fullmatch(r"([1-3])/3", h["ATTEMPT"])
    if not m_att:
        return None
    if not re.fullmatch(r"[0-9a-f]{40}", h["COMMIT_SHA"].lower()):
        return None
    action = h["ACTION_REQUIRED"].upper()
    reason = h["REASON"].upper()
    if action not in VALID_ACTIONS or reason not in VALID_REASONS:
        return None
    wo = h["WORK_ORDER_ID"].strip()
    if not re.fullmatch(r"[A-Za-z0-9.\-]+", wo):
        return None
    via = h.get("VIA")
    if via is not None:
        vp = via.strip().split()
        if len(vp) != 2 or vp[0].upper() not in ("REPLAY", "NUDGE", "FORWARD", "NOTE") or not re.fullmatch(r"[0-9a-f]{7}", vp[1].lower()):
            return None
        via = f"{vp[0].upper()} {vp[1].lower()}"

    stage = int(h["STAGE"])
    attempt = int(m_att.group(1))
    return {
        "stage": stage,
        "wo": wo,
        "attempt": attempt,
        "commit_sha": h["COMMIT_SHA"].lower(),
        "artifacts": h["ARTIFACTS"].strip() or "none",
        "action": action,
        "reason": reason,
        "via": via,
        "key": make_key(stage, wo, attempt, action),
        "tag": tag_from_via(via),
    }


def sanitize_summary(lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        clean = re.sub(r"@([A-Za-z0-9_.\-/]+)", r"\1", line.strip())
        if clean:
            out.append(clean)
        if len(out) == 12:
            break
    return out


def format_message(
    to: str,
    stage: int,
    wo: str,
    attempt: int,
    commit_sha: str,
    artifacts: str,
    action: str,
    reason: str,
    summary_lines: list[str],
    via: str | None = None,
) -> str:
    target = to if to.startswith("@") else f"@{to}"
    rows = [
        target,
        f"STAGE: {stage}",
        f"WORK_ORDER_ID: {wo}",
        f"ATTEMPT: {attempt}/3",
        f"COMMIT_SHA: {commit_sha}",
        f"ARTIFACTS: {artifacts or 'none'}",
        f"ACTION_REQUIRED: {action}",
        f"REASON: {reason}",
    ]
    if via:
        rows.append(f"VIA: {via}")
    rows.extend(sanitize_summary(summary_lines))
    return "\n".join(rows)


def format_commit_subject(in_key: str, out_action: str, in_tag: str) -> str:
    return f"{in_key} -> {out_action} in:{in_tag}"


def format_commit_body(
    to: str,
    stage: int,
    wo: str,
    attempt: int,
    artifacts: str,
    action: str,
    reason: str,
    summary_lines: list[str],
    note: str | None = None,
    candidate_sha: str | None = None,
) -> str:
    target = to if to.startswith("@") else f"@{to}"
    clean_summary = sanitize_summary(summary_lines)
    rows = [
        f"STAGE: {stage}",
        f"WORK_ORDER_ID: {wo}",
        f"ATTEMPT: {attempt}/3",
        f"ARTIFACTS: {artifacts or 'none'}",
        f"ACTION_REQUIRED: {action}",
        f"REASON: {reason}",
        f"TO: {target}",
        f"SUMMARY: {' | '.join(clean_summary) if clean_summary else 'ok'}",
    ]
    if candidate_sha:
        rows.append(f"CANDIDATE_SHA: {candidate_sha.strip().lower()}")
    if note:
        rows.append(f"NOTE: {note.strip()}")
    return "\n".join(rows)


def parse_commit_event(sha: str, author: str, subject: str, body: str) -> dict | None:
    m = EVENT_SUBJECT_RX.match(subject.strip())
    if not m:
        return None
    fields: dict[str, str] = {}
    for line in (body or "").replace("\r\n", "\n").splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            fields[k.strip().upper()] = v.strip()
    out_stage = int(fields["STAGE"]) if fields.get("STAGE", "").isdigit() else int(m.group(2))
    out_wo = fields.get("WORK_ORDER_ID", m.group(3))
    m_att = re.fullmatch(r"([1-3])/3", fields.get("ATTEMPT", ""))
    out_attempt = int(m_att.group(1)) if m_att else int(m.group(4))
    out_action = fields.get("ACTION_REQUIRED", m.group(6))
    out_reason = fields.get("REASON", "NONE")
    out_artifacts = fields.get("ARTIFACTS", "none")
    out_to = fields.get("TO", "")
    summary = fields.get("SUMMARY", "")
    note = fields.get("NOTE", "")
    cand_sha = fields.get("CANDIDATE_SHA", "").strip().lower()
    out_commit_sha = cand_sha if re.fullmatch(r"[0-9a-f]{40}", cand_sha) else sha
    return {
        "sha": sha,
        "out_commit_sha": out_commit_sha,
        "author": author,
        "subject": subject.strip(),
        "in_key": m.group(1),
        "in_stage": int(m.group(2)),
        "in_wo": m.group(3),
        "in_attempt": int(m.group(4)),
        "in_action": m.group(5),
        "in_tag": m.group(7),
        "out_stage": out_stage,
        "out_wo": out_wo,
        "out_attempt": out_attempt,
        "out_action": out_action,
        "out_reason": out_reason,
        "out_artifacts": out_artifacts,
        "out_to": out_to,
        "out_key": make_key(out_stage, out_wo, out_attempt, out_action),
        "summary": summary,
        "note": note,
    }


def hash_file_map(file_map: dict[str, bytes | str]) -> str:
    h = hashlib.sha256()
    for rel in sorted(file_map):
        raw = file_map[rel]
        data = raw.encode("utf-8") if isinstance(raw, str) else raw
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(hashlib.sha256(data).digest())
        h.update(b"\n")
    return h.hexdigest()


def load_handle_map() -> dict[str, str]:
    path = seatctx.trusted_env("DF_HANDLES_FILE", "/opt/darkfactory/handles.json") or "/opt/darkfactory/handles.json"
    raw = read_json(path, {}) or {}
    mapping: dict[str, str] = {str(k).lstrip("@").lower(): str(v).lstrip("@") for k, v in raw.items()}
    for seat in SEATS:
        env_key = f"DF_HANDLE_{seat.upper().replace('-', '_')}"
        val = (seatctx.trusted_env(env_key, "") or "").strip().lstrip("@")
        if val:
            mapping[seat] = val
    return mapping


def resolve_band_handle(to_target: str, handle_map: dict[str, str] | None = None) -> str:
    hmap = load_handle_map() if handle_map is None else handle_map
    clean = (to_target or "").strip().lstrip("@")
    low = clean.lower()
    if low in hmap:
        return hmap[low]
    return clean


def _target_matches(token: str, candidates: set[str]) -> bool:
    t = (token or "").strip().lstrip("@").lower()
    if not t:
        return False
    return any(t == c or t.endswith("/" + c) or c.endswith("/" + t) for c in candidates if c)


def matches_slot(
    slot: dict | None,
    sent_body: str,
    sent_mentions: list[str] | None,
    handle_map: dict[str, str] | None = None,
) -> bool:
    if not slot or slot.get("mode") != "SEND" or not slot.get("message"):
        return False
    want_hdr = parse_header(slot["message"])
    got_hdr = parse_header(sent_body)
    if not got_hdr and sent_body:
        # V1.3.4 A9: bin/run truncates >3900-char stdout as `head[:900] + "\n…[N chars cut]…\n" + tail[-2900:]`.
        # If the tail cut starts mid-line at an escaped header key, validate the intact pre-marker head block.
        m_cut = re.search(r"\n…\[\d+ chars cut\]…\n", sent_body)
        if m_cut:
            got_hdr = parse_header(sent_body[:m_cut.start()])
    if not want_hdr or not got_hdr:
        return False
    if got_hdr["commit_sha"] != want_hdr["commit_sha"] or got_hdr["action"] != want_hdr["action"]:
        return False
    want_raw = (slot.get("to") or "").strip().lstrip("@").lower()
    if not want_raw:
        return True
    hmap = load_handle_map() if handle_map is None else handle_map
    want_resolved = resolve_band_handle(want_raw, hmap).lower()
    candidates = {c for c in (want_raw, want_resolved) if c}
    norm_mentions = [m.strip().lstrip("@").lower() for m in (sent_mentions or []) if isinstance(m, str) and m.strip()]
    if any(_target_matches(m, candidates) for m in norm_mentions):
        return True
    first_tokens = re.findall(r"@([A-Za-z0-9_.\-/]+)", sent_body or "")
    return any(_target_matches(t, candidates) for t in first_tokens)


def verify_infra_manifest(repo: str, manifest_path: str = "/opt/darkfactory/manifest.sha256") -> list[str]:
    if not os.path.isfile(manifest_path):
        return []
    errs: list[str] = []
    with open(manifest_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(None, 1)
            if len(parts) != 2:
                continue
            expected, rel = parts[0], parts[1].lstrip("*").strip()
            if not rel.startswith(INFRA_PREFIXES):
                continue
            full = os.path.join(repo, rel)
            if not os.path.isfile(full):
                errs.append(f"missing manifest file: {rel}")
                continue
            actual = hashlib.sha256(open(full, "rb").read()).hexdigest()
            if actual != expected:
                errs.append(f"manifest mismatch: {rel}")
    return errs
