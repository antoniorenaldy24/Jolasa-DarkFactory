import ast
import builtins
from contextlib import contextmanager
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import time

import importlib.util as _ilu
import sys as _sys
from dfref import gitops, guards, inbox, outbox, procs
from dfref.atomic import read_json, write_json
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
try:
    from dfref import cfg as dfcfg
except ImportError:
    if "dfref.cfg" in _sys.modules:
        dfcfg = _sys.modules["dfref.cfg"]
    else:
        _cg_path = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dfref", "cfg.py"))
        _cg_spec = _ilu.spec_from_file_location("dfref.cfg", _cg_path)
        dfcfg = _ilu.module_from_spec(_cg_spec)
        _sys.modules["dfref.cfg"] = dfcfg
        _cg_spec.loader.exec_module(dfcfg)
from dfref.paths import SEATS, state_dir
from dfturn import bench, handoff, materials, releasegate, scoreloop, secretscan, specfile
from dfturn.plan import (
    CARRY_FORWARD_HEADER,
    base_wo_id,
    carry_forward_rows,
    compress_req_ids,
    diff_ledger_reqs,
    live_prior_reqs,
    next_free_req_id,
    validate_req_lineage,
    extract_defects_section,
    next_revision_index,
    next_tests_revision,
    parse_ledger,
    parse_wo,
    render_final_report,
    render_stage_report,
    render_verdict_frontmatter,
    validate_defects,
    validate_dispatch_plan,
)
from dfturn.protocol import (
    TERMINAL_ACTIONS,
    format_commit_body,
    format_commit_subject,
    format_message,
    hash_file_map,
    is_seat_sender,
    make_key,
    parse_commit_event,
    parse_header,
    route_for,
    route_seat_name,
    verify_infra_manifest,
)

STATE_RX = re.compile(r"^plan/stage-(\d+)/state\.json$")
BLOCKED_REASONS = {"REFLECTIONS", "NO_PROGRESS", "AMBIGUOUS", "DISPUTE"}
ICAP_MIN = 12
ICAP_PER_WO = 2
REPAIR_CAP_MIN = 12
REPAIR_CAP_PER_WO = 3


class RefusedError(Exception):
    pass


def _repo() -> str:
    return seatctx.trusted_env("DF_REPO", os.getcwd()) or os.getcwd()


def _seat() -> str:
    try:
        seatctx.check_seat_identity()
    except (seatctx.SeatIdentityMismatch, seatctx.SeatCtxTamper) as exc:
        raise RefusedError(str(exc)) from exc
    s = (seatctx.trusted_env("DF_SEAT", "") or "").strip()
    if s not in SEATS:
        raise RefusedError(f"invalid DF_SEAT={s!r}")
    return s


def _turn_path(seat: str) -> str:
    return os.path.join(state_dir(), "turn", f"{seat}.json")


def _nudged_path() -> str:
    return os.path.join(state_dir(), "nudged.json")


HOST_CONFIG_PATH = "/opt/darkfactory/config.json"
PREFLIGHT_BUDGET_FLOOR_S = 45.0
_CONFIG_OVERRIDE_PATH: str | None = None
_NEW_TURN_ACTIVE: bool = False


@contextmanager
def _use_new_turn(new_turn: bool):
    global _NEW_TURN_ACTIVE
    prev = _NEW_TURN_ACTIVE
    _NEW_TURN_ACTIVE = bool(new_turn)
    try:
        yield
    finally:
        _NEW_TURN_ACTIVE = prev


@contextmanager
def _use_config_path(config_path: str | None):
    global _CONFIG_OVERRIDE_PATH
    prev = _CONFIG_OVERRIDE_PATH
    if config_path is not None:
        _CONFIG_OVERRIDE_PATH = config_path
    try:
        yield
    finally:
        _CONFIG_OVERRIDE_PATH = prev


def _config_path(config_path: str | None = None) -> str:
    # V1.3.6 B2 T8 (A2-8.2 / A2-8.9): inside seat-launch, ALWAYS use launcher's trusted DF_CONFIG.
    # Outside seat-launch: respect patched HOST_CONFIG_PATH (in-process pytest) or pytest tmp DF_CONFIG.
    if config_path is not None:
        return config_path
    if _CONFIG_OVERRIDE_PATH is not None:
        return _CONFIG_OVERRIDE_PATH
    ctx = seatctx.seat_context()
    if ctx is not None:
        return ctx.trusted.get("DF_CONFIG") or HOST_CONFIG_PATH
    if os.environ.get("DF_SEAT"):
        if os.path.normpath(HOST_CONFIG_PATH) != "/opt/darkfactory/config.json":
            return HOST_CONFIG_PATH
        if os.environ.get("PYTEST_CURRENT_TEST") and os.environ.get("DF_CONFIG"):
            return os.environ["DF_CONFIG"]
        return HOST_CONFIG_PATH
    return os.environ.get("DF_CONFIG", HOST_CONFIG_PATH)


def _config(config_path: str | None = None) -> dict:
    return read_json(_config_path(config_path), {}) or {}


def _materialize_evaluator(stage: int, text: str) -> str:
    inbox_dir = os.path.join(state_dir(), "inbox")
    os.makedirs(inbox_dir, exist_ok=True)
    dst = os.path.join(inbox_dir, f"evaluator-stage-{stage}")
    tmp = f"{dst}.{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        f.write(text.encode("utf-8"))
    os.chmod(tmp, 0o444)
    os.replace(tmp, dst)
    return dst


def _resolve_queued_evaluator_path(last_n: int, head_q: dict | None) -> str | None:
    for k in range(last_n, 0, -1):
        meta = read_json(os.path.join(state_dir(), "inbox", f"dispatch-stage-{k}.meta.json"), {}) or {}
        if isinstance(meta, dict) and isinstance(meta.get("evaluator_path"), str) and meta["evaluator_path"]:
            return meta["evaluator_path"]
    ev_q = (head_q or {}).get("evaluator") if isinstance(head_q, dict) else None
    if isinstance(ev_q, dict) and isinstance(ev_q.get("path"), str) and ev_q["path"]:
        return ev_q["path"]
    return None


def _check_queued_evaluator(last_n: int, st: dict, head_q: dict, roots: list[str]) -> tuple[str | None, dict | None]:
    """Re-load queued evaluator and verify sha256 matches original queue metadata.
    Returns (eval_text, eval_info) or (None, None) if no evaluator; raises SpecFileError('evaluator changed since queue')."""
    ev_meta = head_q.get("evaluator") if isinstance(head_q, dict) else None
    if not isinstance(ev_meta, dict):
        ev_meta = st.get("evaluator") if isinstance(st, dict) else None
    if not isinstance(ev_meta, dict) or not ev_meta.get("sha256"):
        return None, None
    ev_path = _resolve_queued_evaluator_path(last_n, head_q)
    if not ev_path:
        raise specfile.SpecFileError("evaluator changed since queue")
    try:
        ev_text, ev_info = specfile.load(ev_path, roots)
    except specfile.SpecFileError:
        raise specfile.SpecFileError("evaluator changed since queue") from None
    if ev_info.get("sha256") != ev_meta.get("sha256"):
        raise specfile.SpecFileError("evaluator changed since queue")
    return ev_text, ev_info


def _kickoff_roots() -> list[str]:
    """Directories a SPEC_FILE dispatch may name (V1.3.4 T8): DF_KICKOFF_ROOTS (os.pathsep
    separated) when set, else config.json `kickoff_roots`."""
    env_v = seatctx.trusted_env("DF_KICKOFF_ROOTS")
    if env_v is not None:
        return [r for r in env_v.split(os.pathsep) if r.strip()]
    roots = _config().get("kickoff_roots") or []
    return [r for r in roots if isinstance(r, str)] if isinstance(roots, list) else []


def _craft_review_enabled() -> bool:
    env_v = (seatctx.trusted_env("DF_CRAFT_REVIEW", "") or "").strip().lower()
    if env_v in ("1", "true", "yes", "on"):
        return True
    if env_v in ("0", "false", "no", "off"):
        return False
    return bool(_config().get("craft_review_enabled", False))


def _format_receipt_evidence(rc: dict | None) -> list[str]:
    if not rc:
        return []
    m = rc.get("metrics") or {}
    total = int(m.get("tests_total") or 0)
    failed = int(m.get("tests_failed") or 0)
    passed = max(0, total - failed)
    mut = m.get("mutants") or {}
    mut_s = ", ".join(f"{k}={v}" for k, v in sorted(mut.items())) if mut else "n/a"
    durs = m.get("durations_s") or {}
    build_s = durs.get("docker_build")
    boot_s = durs.get("airgap_boot")
    suite_s = durs.get("isolated_suite")
    timing_parts = []
    if build_s is not None:
        timing_parts.append(f"build={build_s:.1f}s")
    if boot_s is not None:
        timing_parts.append(f"airgap={boot_s:.1f}s")
    if suite_s is not None:
        timing_parts.append(f"suite={suite_s:.1f}s")
    timing_s = " ".join(timing_parts) or "n/a"
    mut_flag = str(m.get("mutation") or "ok")
    mut_tag = " | mutation: weak" if mut_flag == "weak" else ""
    lines = [
        f"Gate metrics: {passed}/{total} tests passed | reqs_seen={m.get('requests_seen', 0)} | mutants: {mut_s}{mut_tag} | {timing_s}",
    ]
    ui = m.get("ui_audit")
    if isinstance(ui, dict) and ui.get("is_html"):
        lines.append(
            f"UI audit: controls={ui.get('interactive_controls', 0)} mobile_overflow={ui.get('mobile_overflow_px', 0)}px "
            f"console_err={ui.get('console_errors', 0)} ext_req={ui.get('external_requests', 0)} "
            f"csp={'ok' if ui.get('has_csp') else 'missing'} nosniff={'ok' if ui.get('has_nosniff') else 'missing'}"
        )
    return lines


def _extract_markdown_highlights(text: str, max_items: int = 4, max_len: int = 160) -> list[str]:
    out: list[str] = []
    for raw in (text or "").replace("\r\n", "\n").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("---"):
            continue
        if re.match(r"^(?:VERDICT:|[-*]|\d+[.)])\s*", line):
            out.append(line[:max_len])
        if len(out) >= max_items:
            break
    return out


def _worktree_stage_summary(repo: str, stage: int) -> str:
    prefix = f"stage-{stage}/"
    r = gitops.git(repo, "status", "--porcelain", "-uall", "--", prefix, check=False)
    changed = [l[3:].strip().strip('"') for l in r.stdout.splitlines() if l.strip()]
    if not changed:
        return f"stage-{stage}/ unchanged"
    short = [p[len(prefix):] if p.startswith(prefix) else p for p in changed if "/vendor/" not in f"/{p}"]
    if not short:
        return f"stage-{stage}/ ({len(changed)} vendored files)"
    preview = ", ".join(short[:6])
    more = f" (+{len(short) - 6} more)" if len(short) > 6 else ""
    return f"Files changed ({len(short)}): {preview}{more}"


def _manifest_path() -> str:
    return seatctx.trusted_env("DF_MANIFEST", "/opt/darkfactory/manifest.sha256") or "/opt/darkfactory/manifest.sha256"


def _head_stages(repo: str) -> dict[int, dict]:
    if not gitops.has_head(repo):
        return {}
    out: dict[int, dict] = {}
    ls = gitops.git(repo, "ls-tree", "-r", "--name-only", "HEAD", "plan/", check=False).stdout.split()
    for p in ls:
        m = STATE_RX.match(p)
        if m:
            raw = gitops.git(repo, "show", f"HEAD:{p}").stdout
            out[int(m.group(1))] = json.loads(raw)
    return out


def _read_head_file(repo: str, rel: str) -> str | None:
    if not gitops.has_head(repo):
        return None
    r = gitops.git(repo, "show", f"HEAD:{rel}", check=False)
    return r.stdout if r.returncode == 0 else None


def _head_file_exists(repo: str, rel: str) -> bool:
    if not gitops.has_head(repo):
        return False
    return gitops.git(repo, "cat-file", "-e", f"HEAD:{rel}", check=False).returncode == 0


def _read_head_tree_files(repo: str, prefix: str) -> dict[str, bytes]:
    if not gitops.has_head(repo):
        return {}
    r = gitops.git(repo, "ls-tree", "-r", "--name-only", "HEAD", prefix, check=False)
    if r.returncode != 0:
        return {}
    out: dict[str, bytes] = {}
    for rel in r.stdout.splitlines():
        rel = rel.strip()
        if not rel:
            continue
        p = subprocess.run(["git", "-C", repo, "show", f"HEAD:{rel}"], capture_output=True, check=True)
        out[rel] = p.stdout
    return out


def _read_worktree_files(repo: str, prefix: str) -> dict[str, bytes]:
    root = os.path.join(repo, prefix.rstrip("/"))
    if not os.path.isdir(root):
        return {}
    out: dict[str, bytes] = {}
    for cur, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for fn in sorted(files):
            if fn.endswith(".pyc"):
                continue
            full = os.path.join(cur, fn)
            rel = os.path.relpath(full, repo).replace(os.sep, "/")
            out[rel] = open(full, "rb").read()
    return out


def _is_ancestor(repo: str, sha: str) -> bool:
    if not gitops.has_head(repo):
        return False
    return gitops.git(repo, "merge-base", "--is-ancestor", sha, "HEAD", check=False).returncode == 0


def _head_events(repo: str) -> list[dict]:
    if not gitops.has_head(repo):
        return []
    sep_rec = "\x1e"
    sep_fld = "\x1f"
    fmt = f"%H{sep_fld}%an{sep_fld}%s{sep_fld}%b{sep_rec}"
    raw = gitops.git(repo, "log", f"--format={fmt}", "HEAD", check=False).stdout
    events: list[dict] = []
    for rec in raw.split(sep_rec):
        rec = rec.strip("\n")
        if not rec:
            continue
        parts = rec.split(sep_fld, 3)
        if len(parts) != 4:
            continue
        ev = parse_commit_event(parts[0], parts[1], parts[2], parts[3])
        if ev:
            events.append(ev)
    return events


def _answered_map(events: list[dict]) -> dict[str, dict]:
    ans: dict[str, dict] = {}
    reopened: set[str] = set()
    for ev in events:
        in_k = ev["in_key"]
        if in_k not in ans and in_k not in reopened:
            ans[in_k] = ev
        out_k = ev["out_key"]
        if out_k not in ans:
            reopened.add(out_k)
    return ans


def _max_attempt_for_wo(events: list[dict], stage: int, wo: str) -> int:
    mx = 1
    for ev in events:
        if ev["in_stage"] == stage and ev["in_wo"] == wo:
            mx = max(mx, ev["in_attempt"])
        if ev["out_stage"] == stage and ev["out_wo"] == wo:
            mx = max(mx, ev["out_attempt"])
    return mx


def _event_to_message(
    ev: dict,
    to: str | None = None,
    via: str | None = None,
    repo: str | None = None,
) -> tuple[str, str]:
    target = to or ev["out_to"] or route_for(ev["out_action"])
    summary = [s.strip() for s in (ev["summary"] or "").split("|") if s.strip()]
    if ev.get("note"):
        summary.append(ev["note"])
    msg = format_message(
        to=target,
        stage=ev["out_stage"],
        wo=ev["out_wo"],
        attempt=ev["out_attempt"],
        commit_sha=ev.get("out_commit_sha") or ev["sha"],
        artifacts=ev["out_artifacts"],
        action=ev["out_action"],
        reason=ev["out_reason"],
        summary_lines=summary or [f"{ev['out_action']} committed"],
        via=via,
    )
    if repo and ev.get("sha"):
        ho = handoff.build_handoff(
            repo,
            ev["sha"],
            ev["out_stage"],
            ev["out_wo"],
            ev["out_action"],
            ev["out_reason"],
        )
        msg = handoff.attach_handoff(msg, ho)
    return target, msg


def _format_no_reply(why: str) -> str:
    return f"OUTCOME: NO_REPLY\nWHY: {why}"


def _format_send(to: str, msg: str) -> str:
    target = to if to.startswith("@") else f"@{to}"
    return f"OUTCOME: SEND\nTO: {target}\nMESSAGE:\n{msg}"


def _format_work(case: str, stage: int, wo: str, attempt: int, task: str, next_cmd: str) -> str:
    max_task = 3500 if case == "DISPATCH" else (7200 if case == "WRITE_TESTS" else 6000)
    max_text = 3780 if case == "DISPATCH" else (7600 if case == "WRITE_TESTS" else 6400)
    trunc_note = (
        f"\n...[truncated; read full specification in plan/stage-{stage}/dispatch.md]"
        if case == "DISPATCH"
        else (
            f"\n...[truncated; full REQ list is in the handoff message and plan/stage-{stage}/ledger.md]"
            if case in ("BUILD", "REPAIR")
            else "\n...[truncated; inspect file path]"
        )
    )
    if len(task) > max_task:
        task = task[: max(200, max_task - len(trunc_note))] + trunc_note
    text = (
        f"OUTCOME: WORK\n"
        f"CASE: {case}\n"
        f"STAGE: {stage}   WO: {wo}   ATTEMPT: {attempt}/3\n"
        f"TASK:\n{task}\n"
        f"NEXT: {next_cmd}"
    )
    if len(text) > max_text:
        over = len(text) - (max_text - len(trunc_note) - 4)
        task = task[: max(200, len(task) - over)] + trunc_note
        text = (
            f"OUTCOME: WORK\n"
            f"CASE: {case}\n"
            f"STAGE: {stage}   WO: {wo}   ATTEMPT: {attempt}/3\n"
            f"TASK:\n{task}\n"
            f"NEXT: {next_cmd}"
        )
    return text


def _write_repo_file(repo: str, rel: str, content: str | bytes) -> None:
    """Bytes are restored or copied verbatim (already scanned). Text that bin/turn writes is made
    safe for the organizers' credential scan first (V1.3.4 T3), so its own commits never trip
    the pre-commit content gate."""
    full = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    if isinstance(content, bytes):
        with open(full, "wb") as f:
            f.write(content)
    else:
        with open(full, "w", encoding="utf-8", newline="\n") as f:
            f.write(secretscan.safe_repo_text(rel, content))


def _dispatch_text(raw: str, exact: bool = False) -> str:
    """The dispatch as committed to plan/stage-N/dispatch.md, shown to the lead and validated
    against, built from the inbox copy (which holds the message, or the spec file, unchanged):
    credential-shaped literals redacted (V1.3.4 T3); a pasted dispatch gets one trailing
    newline, a SPEC_FILE (`exact`) keeps its bytes so the sha256 matches the source (T8)."""
    raw = raw or ""
    if not exact and not raw.endswith("\n"):
        raw += "\n"
    return secretscan.redact(raw, config=False)


def _log_spec_file(line: str) -> None:
    """Operator-visible trace of SPEC_FILE handling ($DF_STATE/logs/spec-file.log); no content."""
    try:
        d = os.path.join(state_dir(), "logs")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "spec-file.log"), "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {line}\n")
    except OSError:
        pass


def _stash_and_reset_file(repo: str, rel: str) -> None:
    full = os.path.join(repo, rel)
    if os.path.isfile(full):
        dst_dir = os.path.join(state_dir(), "stash")
        os.makedirs(dst_dir, exist_ok=True)
        dst = os.path.join(dst_dir, f"{int(time.time() * 1000)}-{os.getpid()}-{rel.replace('/', '_')}")
        shutil.copy2(full, dst)
    head_bytes = None
    if gitops.has_head(repo):
        r = subprocess.run(["git", "-C", repo, "show", f"HEAD:{rel}"], capture_output=True)
        if r.returncode == 0:
            head_bytes = r.stdout
    if head_bytes is not None:
        _write_repo_file(repo, rel, head_bytes)
    elif os.path.isfile(full):
        os.unlink(full)


def _reset_seat_work(repo: str, seat: str, stage: int) -> None:
    if seat == "lead-architect":
        _stash_and_reset_file(repo, f"plan/stage-{stage}/ledger.md")
        _stash_and_reset_file(repo, f"plan/stage-{stage}/wo.md")
    elif seat == "gate-verifier":
        if gitops.has_head(repo) and gitops.git(repo, "rev-parse", "--verify", "-q", f"HEAD:verification/stage-{stage}", check=False).returncode == 0:
            gitops.restore_dir(repo, f"verification/stage-{stage}", "HEAD")
        else:
            gitops.restore_dir(repo, f"verification/stage-{stage}", None)
    elif seat == "craft-reviewer":
        _stash_and_reset_file(repo, f"review/stage-{stage}/craft-review.md")
        _stash_and_reset_file(repo, f"review/stage-{stage}/release-check.json")


def _find_last_verify_builder_commit(events: list[dict], st: dict, stage: int, wo: str) -> str | None:
    chain = [wo]
    cur = wo
    seen = {wo}
    while True:
        parent = (st.get("wo", {}).get(cur) or {}).get("parent")
        if not parent or parent in seen:
            break
        chain.append(parent)
        seen.add(parent)
        cur = parent
    for wid in chain:
        for ev in events:
            if ev["author"] == "core-builder" and ev["out_stage"] == stage and ev["out_wo"] == wid and ev["out_action"] == "VERIFY":
                return ev["sha"]
    return None


# V1.3.4 T12 + V1.3.6 B2 T7 (A2-7.7): viewport JPEGs for up to 4 UI_PATHS (indices 0, 1..3).
UI_PREVIEW_FILES = ("ui-preview.jpg", "ui-preview-mobile.jpg", "ui-preview.png")
UI_PREVIEW_NAME_RX = re.compile(r"^ui-preview(?:-[1-3])?(?:-mobile)?\.(?:jpg|jpeg|png)$")
UI_STATE_NAME_RX = re.compile(r"^ui-state-[1-6](?:-mobile)?\.jpg$")


def _preview_sort_key(rel: str) -> tuple[int, int, int, str]:
    name = rel.rsplit("/", 1)[-1]
    m_st = re.match(r"^ui-state-([1-6])(-mobile)?\.jpg$", name)
    if m_st:
        return (1, int(m_st.group(1)), 1 if m_st.group(2) else 0, name)
    m = re.match(r"^ui-preview(?:-([1-3]))?(-mobile)?\.", name)
    idx = int(m.group(1)) if (m and m.group(1)) else 0
    mob = 1 if (m and m.group(2)) else 0
    return (0, idx, mob, name)


def _stage_previews(repo: str, n: int) -> list[str]:
    """Screenshot files of stage n (UI_PREVIEW_NAME_RX or UI_STATE_NAME_RX) committed or in working tree."""
    prefix = f"review/stage-{n}/"
    found: set[str] = set()
    for rel in _read_head_tree_files(repo, prefix):
        name = rel[len(prefix):]
        if "/" not in name and (UI_PREVIEW_NAME_RX.fullmatch(name) or UI_STATE_NAME_RX.fullmatch(name)):
            found.add(rel)
    wt_dir = os.path.join(repo, "review", f"stage-{n}")
    if os.path.isdir(wt_dir) and not os.path.islink(wt_dir):
        for name in os.listdir(wt_dir):
            full_p = os.path.join(wt_dir, name)
            if (UI_PREVIEW_NAME_RX.fullmatch(name) or UI_STATE_NAME_RX.fullmatch(name)) and not os.path.islink(full_p) and os.path.isfile(full_p):
                found.add(f"{prefix}{name}")
    return sorted(found, key=_preview_sort_key)


def _latest_lineage_receipts(repo: str, n: int, wo: str) -> list[dict]:
    """All committed gate receipts of `wo`'s lineage (the WO and its .r children), oldest first."""
    base = base_wo_id(wo)
    return [rc for rc in _stage_receipts_from_head(repo, n) if base_wo_id(str(rc.get("work_order", ""))) == base]


def _latest_lineage_receipt(repo: str, n: int, wo: str) -> dict | None:
    """V1.3.4 T11: the newest committed gate receipt of `wo`'s lineage (the WO and its .r children)."""
    mine = _latest_lineage_receipts(repo, n, wo)
    return mine[-1] if mine else None


def _test_stage(node_id: str) -> int | None:
    m = re.match(r"^(?:.*/)?stage-(\d+)/", node_id)
    return int(m.group(1)) if m else None


def _failing_tests_map(
    rc: dict | list[dict] | None,
    ledger: dict | None,
    stage: int,
    limit: int = 1200,
    *,
    lineage_receipts: list[dict] | None = None,
) -> str:
    """V1.3.4 T11 + V1.3.6 T2: the ESCALATE task's failing-tests map: per failing REQ its status in
    this stage's ledger, the failing tests (with their stage) and the plan fix that usually fits.
    When the newest lineage receipt has no map (e.g., TREE / diff_audit failure), falls back to the
    newest earlier lineage receipt that has a non-empty failing_tests_by_req map."""
    if isinstance(rc, list):
        lineage_receipts = rc
        rc = rc[-1] if rc else None
    if lineage_receipts:
        cur_map = ((rc or {}).get("metrics") or {}).get("failing_tests_by_req")
        if not cur_map:
            for cand in reversed(lineage_receipts):
                if ((cand or {}).get("metrics") or {}).get("failing_tests_by_req"):
                    rc = cand
                    break
    metrics = (rc or {}).get("metrics") or {}
    by_req = metrics.get("failing_tests_by_req")
    if not rc or by_req is None:
        return "Failing tests by REQ: no gate receipt with a failing-tests map for this WO\n"
    if not by_req:
        return (f"Failing tests by REQ ({rc.get('work_order')}-a{rc.get('attempt')}, {rc.get('verdict')}): none "
                f"(failed step: {', '.join(k for k, v in (rc.get('exit_codes') or {}).items() if v) or 'none'})\n")
    reqs = (ledger or {}).get("reqs") or {}
    lines = [f"Failing tests by REQ ({rc.get('work_order')}-a{rc.get('attempt')}, {rc.get('verdict')}):"]
    for rid, tests in by_req.items():
        status = (reqs.get(rid) or {}).get("status", "not in ledger")
        stages = sorted({s for s in (_test_stage(t) for t in tests) if s})
        shown = ", ".join(t.rsplit("/", 1)[-1] for t in tests[:2]) or "no collected test"
        if stages and max(stages) < stage and status == "BASELINE":
            fix = (f"an earlier stage's test pins {rid}: if this dispatch changed that behavior Clarify it as CHANGED "
                   "(REMOVED if dropped); otherwise the code regressed: Re-slice")
        elif not tests:
            fix = "no collected test: Retest so tests get written"
        else:
            fix = "Re-slice or Clarify the row; Retest only if these tests contradict the ledger"
        lines.append(f"  {rid} ({status}; tests from stage {','.join(map(str, stages)) or '?'}): {shown} -> {fix}")
    text = "\n".join(lines) + "\n"
    return text if len(text) <= limit else text[: limit - 20].rsplit("\n", 1)[0] + "\n  ...\n"


def _prior_live_reqs(repo: str, n: int) -> tuple[dict[str, dict], set[str]]:
    """V1.3.4 T10: REQs in force before stage n (latest row each) and every id stages 1..n-1 used."""
    ledgers = []
    for k in range(1, n):
        raw = _read_head_file(repo, f"plan/stage-{k}/ledger.md")
        ledgers.append(parse_ledger(raw)[0] if raw else None)
    return live_prior_reqs(ledgers)


def _prior_stage_req_ids(repo: str, n: int) -> set[str]:
    ids: set[str] = set()
    for k in range(1, n):
        raw = _read_head_file(repo, f"plan/stage-{k}/ledger.md")
        if not raw:
            continue
        parsed, _ = parse_ledger(raw)
        if parsed:
            ids.update(parsed["reqs"].keys())
    return ids


def _receipt_sort_key(rel: str) -> tuple:
    base = os.path.basename(rel)
    m = re.match(r"^(.+)-a(\d+)(?:-td(\d+))?\.json$", base)
    if m:
        td_i = int(m.group(3)) if m.group(3) else 0
        return (m.group(1), int(m.group(2)), 0 if m.group(3) else 1, td_i, base)
    return (base, 0, 2, 0, base)


def _stage_receipts_from_head(repo: str, n: int) -> list[dict]:
    files = _read_head_tree_files(repo, f"review/stage-{n}/receipts/")
    out: list[dict] = []
    for rel in sorted(files, key=_receipt_sort_key):
        if rel.endswith(".json"):
            try:
                doc = json.loads(files[rel].decode("utf-8"))
            except ValueError:
                continue
            m_td = re.search(r"-td(\d+)\.json$", rel)
            if m_td and isinstance(doc, dict):
                doc["_td_suffix"] = f"-td{m_td.group(1)}"
            out.append(doc)
    return out


def _commit_event(
    repo: str,
    seat: str,
    in_key: str,
    in_tag: str,
    out_stage: int,
    out_wo: str,
    out_attempt: int,
    out_action: str,
    out_reason: str,
    to: str,
    paths: list[str],
    summary_lines: list[str],
    empty: bool = False,
    note: str | None = None,
    extra_env: dict[str, str] | None = None,
    message_commit_sha: str | None = None,
) -> tuple[str, str, str]:
    # V1.3.4 T3: the room log is scanned like any repo file, so nothing credential-shaped goes
    # into an event (commit body and BAND message alike), whatever a seat put in a note.
    artifacts = secretscan.redact("none" if (empty or not paths) else ", ".join(paths), config=False)
    summary_lines = [secretscan.redact(str(line), config=False) for line in summary_lines]
    note = secretscan.redact(note, config=False) if note else note
    subject = format_commit_subject(in_key, out_action, in_tag)
    body = format_commit_body(
        to=to,
        stage=out_stage,
        wo=out_wo,
        attempt=out_attempt,
        artifacts=artifacts,
        action=out_action,
        reason=out_reason,
        summary_lines=summary_lines,
        note=note,
        candidate_sha=message_commit_sha,
    )
    if seat in SEATS:
        procs.kill_seat_job(seat)
    sha = gitops.commit(
        repo=repo,
        author=seat,
        subject=subject,
        paths=() if empty else paths,
        body=body,
        empty=empty,
        turn=True,
        extra_env=extra_env,
    )
    msg = format_message(
        to=to,
        stage=out_stage,
        wo=out_wo,
        attempt=out_attempt,
        commit_sha=message_commit_sha or sha,
        artifacts=artifacts,
        action=out_action,
        reason=out_reason,
        summary_lines=summary_lines + ([note] if note else []),
    )
    ho = handoff.build_handoff(repo, sha, out_stage, out_wo, out_action, out_reason)
    msg = handoff.attach_handoff(msg, ho)
    outbox.set_slot(seat, in_key, "SEND", to=to, message=msg, commit=sha)
    return sha, to, msg


def _record_turn(seat: str, data: dict) -> None:
    # V1.3.7 P4/P4.1 (K-P4-7a): preturn (new_turn=True) always records a fresh began timestamp
    # (including reinject/recovery with the same message_id); same-turn bin/turn begin re-calls
    # keep the OpenCode turn start timestamp stable.
    if data.get("mode") == "WORK":
        prev = read_json(_turn_path(seat), {}) or {}
        if (
            not _NEW_TURN_ACTIVE
            and prev.get("mode") == "WORK"
            and not prev.get("deferred")
            and prev.get("key") == data.get("key")
            and prev.get("message_id") == data.get("message_id")
            and isinstance(prev.get("began"), (int, float))
            and not isinstance(prev.get("began"), bool)
        ):
            data = dict(data)
            data["began"] = prev["began"]
        else:
            data = dict(data)
            data.pop("deferred", None)
    write_json(_turn_path(seat), data)


def _queue_notice_line(st: dict, *, blocked: bool = False) -> str | None:
    """V1.3.6 B2 T6 (A2-6.5): visible queue line in STAGE_DONE/STAGE_BLOCKED."""
    q = st.get("spec_queue") or []
    if isinstance(q, list) and q and isinstance(q[0], dict):
        nxt = q[0]
        base = os.path.basename(str(nxt.get("path") or ""))
        nbytes = int(nxt.get("bytes") or 0)
        nstage = int(nxt.get("stage") or (int(st.get("stage", 0)) + 1))
        return f"Queue: next stage-{nstage} from SPEC_FILE {base} ({nbytes} B) — opening now"
    if st.get("queue_run"):
        why = "stage blocked" if blocked else "completed"
        return f"Queue: stopped ({why})"
    return None


def _auto_block_stage(
    repo: str,
    st: dict,
    in_key: str,
    in_tag: str,
    reason: str,
    summary: list[str],
    extra_env: dict[str, str] | None = None,
) -> tuple[str, str, str]:
    n = st["stage"]
    st = dict(st)
    st.pop("test_defect_pending_verify", None)
    st["status"] = "BLOCKED"
    st["current"] = "BLOCKED"
    st["stage_ended_at"] = round(time.time(), 3)
    state_rel = f"plan/stage-{n}/state.json"
    report_rel = f"plan/stage-{n}/report.md"
    receipts = _stage_receipts_from_head(repo, n)
    _write_repo_file(repo, state_rel, json.dumps(st, indent=2) + "\n")
    _write_repo_file(repo, report_rel, render_stage_report(st, receipts))
    to = route_for("STAGE_BLOCKED", st.get("dispatch_author"))
    sum_lines = list(summary)
    qline = _queue_notice_line(st, blocked=True)
    if qline:
        sum_lines.append(qline)
    return _commit_event(
        repo=repo,
        seat="lead-architect",
        in_key=in_key,
        in_tag=in_tag,
        out_stage=n,
        out_wo="BLOCKED",
        out_attempt=1,
        out_action="STAGE_BLOCKED",
        out_reason=reason,
        to=to,
        paths=[state_rel, report_rel],
        summary_lines=sum_lines,
        extra_env=extra_env,
    )


def _auto_protocol_reissue(
    repo: str,
    st: dict,
    events: list[dict],
    in_key: str,
    in_tag: str,
    summary_prefix: str,
    extra_env: dict[str, str] | None = None,
) -> tuple[str, str, str]:
    n = st["stage"]
    st = json.loads(json.dumps(st))
    cur = st["current"]
    if cur == "CRAFT":
        pu = _polish_used(st)
        st["craft_review"] = "SKIPPED"
        return _gated_close_stage(
            repo,
            st,
            in_key,
            in_tag,
            "PROTOCOL_RECOVERY",
            polish_used=pu,
            extra_summary=[f"{summary_prefix}: auto-closed after CRAFT protocol recovery"],
            extra_env=extra_env,
        )
    if cur.startswith("WO-POLISH") or st.get("craft_review") == "POLISH_IN_PROGRESS":
        return _abort_polish_and_close_stage(
            repo, st, in_key, in_tag, summary_prefix, extra_env=extra_env
        )
    if cur.startswith("WO-SCORE-") and isinstance(st.get("score"), dict) and st["score"].get("phase") == "RUNNING":
        st["wo"][cur]["status"] = "SUPERSEDED"
        return _finish_score_iteration(
            repo, st, in_key, in_tag, event="ESCALATE", builder_sha=None, rc=None, extra_env=extra_env
        )
    if st.get("interventions", 0) >= st.get("icap", 5):
        return _auto_block_stage(
            repo,
            st,
            in_key,
            in_tag,
            "INFRA",
            [f"Intervention cap {st['icap']} exhausted during {summary_prefix}"],
            extra_env=extra_env,
        )
    st["interventions"] = st.get("interventions", 0) + 1
    state_rel = f"plan/stage-{n}/state.json"
    if cur.startswith("TESTS"):
        t_rev = next_tests_revision(cur, events)
        new_wo = f"TESTS.r{t_rev}"
        st["current"] = new_wo
        _write_repo_file(repo, state_rel, json.dumps(st, indent=2) + "\n")
        return _commit_event(
            repo=repo,
            seat="lead-architect",
            in_key=in_key,
            in_tag=in_tag,
            out_stage=n,
            out_wo=new_wo,
            out_attempt=1,
            out_action="WRITE_TESTS",
            out_reason="NONE",
            to=route_for("WRITE_TESTS"),
            paths=[state_rel],
            summary_lines=[f"{summary_prefix}: re-issued {new_wo}"],
            extra_env=extra_env,
        )
    base = base_wo_id(cur)
    rev = next_revision_index(list(st["wo"].keys()), base)
    child_id = f"{base}.r{rev}a"
    old_wo = st["wo"][cur]
    old_wo["status"] = "SUPERSEDED"
    st["wo"][child_id] = {
        "reqs": list(old_wo["reqs"]),
        "status": "IN_PROGRESS",
        "restore": "keep",
        "accepted_sha": None,
        "parent": cur,
    }
    idx = st["wo_order"].index(cur)
    st["wo_order"].insert(idx + 1, child_id)
    st["current"] = child_id
    _write_repo_file(repo, state_rel, json.dumps(st, indent=2) + "\n")
    return _commit_event(
        repo=repo,
        seat="lead-architect",
        in_key=in_key,
        in_tag=in_tag,
        out_stage=n,
        out_wo=child_id,
        out_attempt=1,
        out_action="BUILD",
        out_reason="NONE",
        to=route_for("BUILD"),
        paths=[state_rel],
        summary_lines=[f"{summary_prefix}: superseded {cur} -> {child_id} (restore=keep)"],
        extra_env=extra_env,
    )


def _auto_retest_weak(
    repo: str,
    st: dict,
    events: list[dict],
    in_key: str,
    in_tag: str,
) -> tuple[str, str, str]:
    n = st["stage"]
    st = json.loads(json.dumps(st))
    cur = st["current"]
    if st.get("interventions", 0) >= st.get("icap", 5):
        return _auto_block_stage(
            repo,
            st,
            in_key,
            in_tag,
            "WEAK_TESTS",
            [f"Intervention cap {st['icap']} exhausted on WEAK_TESTS"],
        )
    st["interventions"] = st.get("interventions", 0) + 1
    t_rev = next_tests_revision(cur, events)
    new_tests = f"TESTS.r{t_rev}"
    if cur in st.get("wo", {}):
        base = base_wo_id(cur)
        rev = next_revision_index(list(st["wo"].keys()), base)
        child_id = f"{base}.r{rev}a"
        old_wo = st["wo"][cur]
        old_wo["status"] = "SUPERSEDED"
        st["wo"][child_id] = {
            "reqs": list(old_wo["reqs"]),
            "status": "PENDING",
            "restore": "keep",
            "accepted_sha": None,
            "parent": cur,
        }
        idx = st["wo_order"].index(cur)
        st["wo_order"].insert(idx + 1, child_id)
        st["retest_reqs"] = list(old_wo["reqs"])
    st["clarified_reqs"] = []
    st["current"] = new_tests
    state_rel = f"plan/stage-{n}/state.json"
    _write_repo_file(repo, state_rel, json.dumps(st, indent=2) + "\n")
    return _commit_event(
        repo=repo,
        seat="lead-architect",
        in_key=in_key,
        in_tag=in_tag,
        out_stage=n,
        out_wo=new_tests,
        out_attempt=1,
        out_action="WRITE_TESTS",
        out_reason="WEAK_TESTS",
        to=route_for("WRITE_TESTS"),
        paths=[state_rel],
        summary_lines=[f"AUTO retest for WEAK_TESTS on {cur}: {', '.join(st.get('retest_reqs', []))}"],
    )


TEST_DEFECT_RETEST_CAP = 2


def _auto_retest_test_defect(
    repo: str,
    st: dict,
    events: list[dict],
    hdr: dict,
) -> tuple[str, str, str] | None:
    """V1.3.6 T2: Route TEST_DEFECT directly back to @gate-verifier as WRITE_TESTS TESTS.r<i>
    without burning interventions, creating a child WO, or superseding the active WO.
    Bounded at TEST_DEFECT_RETEST_CAP (2) per WO; 3rd returns None so lead LLM handles it."""
    n = st["stage"]
    cur = str(st.get("current") or "")
    if cur not in (st.get("wo") or {}):
        return None
    td_counts = st.get("test_defect_retests") or {}
    used = int(td_counts.get(cur, 0))
    if used >= TEST_DEFECT_RETEST_CAP:
        return None

    st_new = json.loads(json.dumps(st))
    attempt = int(hdr.get("attempt", 1))
    rc_raw = _read_head_file(repo, f"review/stage-{n}/receipts/{cur}-a{attempt}.json")
    rc = None
    if rc_raw:
        try:
            rc = json.loads(rc_raw)
        except ValueError:
            rc = None
    if rc is None:
        rc = _latest_lineage_receipt(repo, n, cur)

    ledger_raw = _read_head_file(repo, f"plan/stage-{n}/ledger.md") or ""
    parsed_ledger, _ = parse_ledger(ledger_raw)
    removed_set = {
        rid for rid, info in ((parsed_ledger or {}).get("reqs") or {}).items()
        if info.get("status") == "REMOVED"
    }
    m = (rc or {}).get("metrics") or {}
    defect_reqs = [
        r for r in list(m.get("test_defect_reqs") or m.get("failing_reqs") or [])
        if r not in removed_set
    ]
    if not defect_reqs:
        defect_reqs = [r for r in list(st_new["wo"][cur].get("reqs") or []) if r not in removed_set]

    cand_sha = str((rc or {}).get("commit_sha") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40}", cand_sha):
        cand_sha = _find_last_verify_builder_commit(events, st_new, n, cur) or str(hdr.get("commit_sha") or "")

    t_rev = next_tests_revision(cur, events)
    new_tests = f"TESTS.r{t_rev}"
    st_new.setdefault("test_defect_retests", {})[cur] = used + 1
    st_new["test_defect_pending_verify"] = {
        "wo": cur,
        "attempt": attempt,
        "commit_sha": cand_sha,
        "tests_wo": new_tests,
    }
    st_new["retest_reqs"] = list(dict.fromkeys(defect_reqs))
    st_new["clarified_reqs"] = []
    st_new["current"] = new_tests
    # WO remains IN_PROGRESS, no child .r{n}a, no SUPERSEDED, interventions unchanged.
    state_rel = f"plan/stage-{n}/state.json"
    _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
    return _commit_event(
        repo=repo,
        seat="lead-architect",
        in_key=hdr["key"],
        in_tag=hdr["tag"],
        out_stage=n,
        out_wo=new_tests,
        out_attempt=1,
        out_action="WRITE_TESTS",
        out_reason="TEST_DEFECT",
        to=route_for("WRITE_TESTS"),
        paths=[state_rel],
        summary_lines=[
            f"AUTO retest #{used + 1}/{TEST_DEFECT_RETEST_CAP} for TEST_DEFECT on {cur} a{attempt}: "
            f"{', '.join(st_new['retest_reqs'])}"
        ],
    )


def _verify_accepted_receipt(repo: str, st: dict, events: list[dict], hdr: dict) -> tuple[bool, str, str | None, dict | None]:
    n = st["stage"]
    wo = hdr["wo"]
    k = hdr["attempt"]
    rc_rel = f"review/stage-{n}/receipts/{wo}-a{k}.json"
    rc_raw = _read_head_file(repo, rc_rel)
    if not rc_raw:
        return False, f"missing committed receipt {rc_rel}", None, None
    try:
        rc = json.loads(rc_raw)
    except ValueError:
        return False, f"invalid JSON in {rc_rel}", None, None

    if rc.get("verdict") != "ACCEPT":
        return False, f"receipt verdict is {rc.get('verdict')!r}, expected ACCEPT", None, None
    exit_codes = rc.get("exit_codes") or {}
    if not exit_codes or any(v != 0 for v in exit_codes.values()):
        return False, f"non-zero exit_codes in receipt: {exit_codes}", None, None

    cand_sha = rc.get("commit_sha")
    builder_sha = None
    for ev in events:
        if ev["author"] == "core-builder" and ev["out_stage"] == n and ev["out_wo"] == wo and ev["out_attempt"] == k and ev["out_action"] == "VERIFY":
            builder_sha = ev["sha"]
            break
    if not builder_sha or cand_sha != builder_sha:
        return False, f"receipt commit_sha {cand_sha} != builder VERIFY commit {builder_sha}", None, None

    tree_r = gitops.git(repo, "rev-parse", "--verify", "-q", f"{cand_sha}:stage-{n}", check=False)
    if tree_r.returncode != 0 or tree_r.stdout.strip() != rc.get("tree_sha"):
        return False, f"receipt tree_sha mismatch for {cand_sha}:stage-{n}", None, None

    rev_raw = _read_head_file(repo, f"review/stage-{n}/state.json")
    if rev_raw:
        rev_st = json.loads(rev_raw)
        if rev_st.get("tests_sha256") and rc.get("tests_sha256") != rev_st.get("tests_sha256"):
            return False, "receipt tests_sha256 differs from review state", None, None

    gate_path = os.path.join(repo, "verification", "gate.sh")
    if os.path.isfile(gate_path) and rc.get("gate_sha256"):
        actual_gate_sha = hashlib.sha256(open(gate_path, "rb").read()).hexdigest()
        if rc.get("gate_sha256") != actual_gate_sha:
            return False, "receipt gate_sha256 differs from verification/gate.sh", None, None

    manifest_errs = verify_infra_manifest(repo, _manifest_path())
    if manifest_errs:
        return False, "; ".join(manifest_errs), None, None

    return True, "ok", builder_sha, rc


def _close_stage_done(
    repo: str,
    st_new: dict,
    in_key: str,
    in_tag: str,
    extra_summary: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
) -> tuple[str, str, str]:
    n = st_new["stage"]
    builder_sha = st_new.get("last_accepted_sha") or ""
    st_new["status"] = "DONE"
    st_new["current"] = "DONE"
    st_new["stage_ended_at"] = round(time.time(), 3)
    frozen_old = _read_head_file(repo, "plan/frozen") or ""
    if frozen_old and not frozen_old.endswith("\n"):
        frozen_old += "\n"
    entry = f"stage-{n}/\n"
    frozen_new = frozen_old if entry in frozen_old.splitlines(True) else (frozen_old + entry)
    state_rel = f"plan/stage-{n}/state.json"
    report_rel = f"plan/stage-{n}/report.md"
    receipts = _stage_receipts_from_head(repo, n)
    craft_md = _read_head_file(repo, f"review/stage-{n}/craft-review.md")
    previews = _stage_previews(repo, n)
    ui_preview_rel = ", ".join(previews) if previews else None
    _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
    _write_repo_file(
        repo,
        report_rel,
        render_stage_report(st_new, receipts, craft_summary=craft_md, ui_preview_rel=ui_preview_rel),
    )
    _write_repo_file(repo, "plan/frozen", frozen_new)
    to = route_for("STAGE_DONE", st_new.get("dispatch_author"))
    summary = [
        f"Stage {n} complete; frozen stage-{n}/; last accepted {builder_sha[:7]}; craft_review={st_new.get('craft_review', 'SKIPPED')}",
        f"Interventions: {st_new.get('interventions', 0)}/{st_new.get('icap', 5)} | WOs accepted: {sum(1 for w in st_new['wo'].values() if w.get('status') == 'ACCEPTED')}/{len(st_new['wo_order'])}",
    ]
    if receipts:
        summary.extend(_format_receipt_evidence(receipts[-1]))
    if ui_preview_rel:
        summary.append(f"UI preview: {ui_preview_rel}")
    if extra_summary:
        summary.extend(extra_summary)
    qline = _queue_notice_line(st_new, blocked=False)
    if qline:
        summary.append(qline)
    return _commit_event(
        repo=repo,
        seat="lead-architect",
        in_key=in_key,
        in_tag=in_tag,
        out_stage=n,
        out_wo="DONE",
        out_attempt=1,
        out_action="STAGE_DONE",
        out_reason="NONE",
        to=to,
        paths=[state_rel, report_rel, "plan/frozen"],
        summary_lines=summary,
        extra_env=extra_env,
    )


def _polish_used(st: dict) -> bool:
    return (
        "WO-POLISH" in (st.get("wo") or {})
        or st.get("craft_review") in ("POLISH_IN_PROGRESS", "RECHECK")
    )


def _gated_close_stage(
    repo: str,
    st_new: dict,
    in_key: str,
    in_tag: str,
    path: str,
    *,
    polish_used: bool | None = None,
    extra_summary: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
) -> tuple[str, str, str]:
    """V1.3.6 B3 T10 (K10.4-K10.5): single lead-side release-gate check across all close paths."""
    n = st_new["stage"]
    craft_en = _craft_review_enabled()
    pu = _polish_used(st_new) if polish_used is None else bool(polish_used)
    ev = releasegate.evaluate_stage(repo, state_dir(), n, polish_used=pu, craft_enabled=craft_en)
    outcome = releasegate.route(path, ev["official"], ev["status"], ev["fresh"], pu, craft_enabled=craft_en)
    ev_line = ev["evidence_line"]

    if outcome == "RECHECK":
        st_new["current"] = "CRAFT"
        st_new["craft_review"] = "RECHECK"
        state_rel = f"plan/stage-{n}/state.json"
        _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
        return _commit_event(
            repo=repo,
            seat="lead-architect",
            in_key=in_key,
            in_tag=in_tag,
            out_stage=n,
            out_wo="CRAFT",
            out_attempt=1,
            out_action="CRAFT_REVIEW",
            out_reason="NONE",
            to=route_for("CRAFT_REVIEW"),
            paths=[state_rel],
            summary_lines=[
                "Polish accepted; RECHECK: re-run release-check (polish cap used)",
                *(extra_summary or []),
            ],
            extra_env=extra_env,
        )

    if outcome.startswith("STAGE_BLOCKED:"):
        why = outcome.split(":", 1)[1]
        sum_lines = [ev_line, *(extra_summary or [])]
        return _auto_block_stage(
            repo,
            st_new,
            in_key,
            in_tag,
            why,
            sum_lines,
            extra_env=extra_env,
        )

    if path == "POLISH_ACCEPTED":
        st_new["craft_review"] = "APPROVED"
    sum_lines = list(extra_summary or [])
    if ev["code"] == "CLAIMED_AFTER_POLISH":
        sum_lines.append(ev_line)
    return _close_stage_done(
        repo,
        st_new,
        in_key,
        in_tag,
        extra_summary=sum_lines,
        extra_env=extra_env,
    )


def _abort_polish_and_close_stage(
    repo: str,
    st: dict,
    in_key: str,
    in_tag: str,
    why: str,
    extra_env: dict[str, str] | None = None,
) -> tuple[str, str, str]:
    n = st["stage"]
    st_new = json.loads(json.dumps(st))
    accepted_sha = st_new.get("last_accepted_sha")
    if accepted_sha:
        gitops.restore_dir(repo, f"stage-{n}", accepted_sha)
        head_tree = gitops.git(repo, "rev-parse", "--verify", "-q", f"HEAD:stage-{n}", check=False).stdout.strip()
        acc_tree = gitops.git(repo, "rev-parse", "--verify", "-q", f"{accepted_sha}:stage-{n}", check=False).stdout.strip()
        if acc_tree and head_tree != acc_tree:
            rb_subj = f"S{n}/WO-POLISH.rb/A1/ROLLBACK -> ROLLBACK in:B"
            rb_body = format_commit_body(
                to="@lead-architect",
                stage=n,
                wo="WO-POLISH.rb",
                attempt=1,
                artifacts=f"stage-{n}",
                action="ROLLBACK",
                reason="NONE",
                summary_lines=[f"Restored stage-{n}/ to last accepted {accepted_sha[:7]} after polish abort"],
            )
            gitops.commit(
                repo=repo,
                author="core-builder",
                subject=rb_subj,
                paths=(f"stage-{n}",),
                body=rb_body,
                turn=True,
                extra_env=extra_env,
            )
    for wid, winfo in (st_new.get("wo") or {}).items():
        if wid.startswith("WO-POLISH") and winfo.get("status") != "ACCEPTED":
            winfo["status"] = "SUPERSEDED"
    st_new["craft_review"] = "SKIPPED"
    return _gated_close_stage(
        repo,
        st_new,
        in_key,
        in_tag,
        "POLISH_ABORT",
        polish_used=True,
        extra_summary=[f"Craft polish skipped after {why}; restored stage-{n}/ to verified {str(accepted_sha or '')[:7]}"],
        extra_env=extra_env,
    )


def _git_tree_sha(repo: str, ref: str, rel: str) -> str | None:
    r = gitops.git(repo, "rev-parse", "--verify", "-q", f"{ref}:{rel}", check=False)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def _commit_has_file(repo: str, ref: str, rel: str) -> bool:
    r = gitops.git(repo, "cat-file", "-t", f"{ref}:{rel}", check=False)
    return r.returncode == 0 and r.stdout.strip() == "blob"


def _bench_receipt_state(stage: int, target_tree: str | None) -> tuple[str, str | None, float | None]:
    rec = bench.load_receipt_for_tree(state_dir(), stage, target_tree)
    if rec is None:
        return "absent", None, None
    cur_mat = bench.current_materials_sha(state_dir(), stage)
    cur_seeds = bench.current_seeds_sha(state_dir(), stage)
    if not bench.is_receipt_fresh(rec, stage_tree=target_tree, materials_sha256=cur_mat, seeds_sha256=cur_seeds):
        return "stale", None, None
    st_val = str(rec.get("status") or "")
    raw_v = rec.get("value")
    ok_v = (
        st_val == "PASS"
        and isinstance(raw_v, (int, float))
        and not isinstance(raw_v, bool)
        and math.isfinite(raw_v)
        and abs(raw_v) <= bench.BOUND
    )
    if st_val == "PASS" and not ok_v:
        return "fresh", "INVALID_OUTPUT", None
    return "fresh", st_val, (float(raw_v) if ok_v else None)


def _is_corrective_polish(repo: str, stage: int) -> bool:
    """V1.3.7 P4 (K-P4-3c): True when pre-polish release-check was non-PASS or OVERSHOOT."""
    rec = None
    raw_head = _read_head_file(repo, f"review/stage-{stage}/release-check.json")
    if raw_head:
        try:
            doc = json.loads(raw_head)
            if isinstance(doc, dict):
                rec = doc
        except ValueError:
            rec = None
    if rec is None:
        rec = releasegate.load_master_receipt(state_dir(), stage)
    if not isinstance(rec, dict) or rec.get("official") is False:
        return False
    status = str(rec.get("status") or "").upper()
    if bool(rec.get("overshoot")):
        return True
    return bool(status) and status not in ("PASS", "UNAVAILABLE")


def _enter_craft_or_close(
    repo: str,
    st_new: dict,
    in_key: str,
    in_tag: str,
    *,
    rc: dict | None = None,
    extra_env: dict[str, str] | None = None,
) -> tuple[str, str, str]:
    n = st_new["stage"]
    state_rel = f"plan/stage-{n}/state.json"
    if _craft_review_enabled() and st_new.get("craft_review", "PENDING") == "PENDING":
        st_new["craft_review"] = "IN_REVIEW"
        st_new["current"] = "CRAFT"
        _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
        bsha = str(st_new.get("last_accepted_sha") or "")
        return _commit_event(
            repo=repo,
            seat="lead-architect",
            in_key=in_key,
            in_tag=in_tag,
            out_stage=n,
            out_wo="CRAFT",
            out_attempt=1,
            out_action="CRAFT_REVIEW",
            out_reason="NONE",
            to=route_for("CRAFT_REVIEW"),
            paths=[state_rel],
            summary_lines=[
                f"All functional WOs accepted ({bsha[:7]}); requesting independent craft & UX review",
                *(_format_receipt_evidence(rc) if rc else []),
                f"Inspect stage-{n}/, plan/stage-{n}/ledger.md, and review/stage-{n}/ui-audit.json",
            ],
            extra_env=extra_env,
        )
    if st_new.get("craft_review", "PENDING") == "PENDING":
        st_new["craft_review"] = "SKIPPED"
    return _close_stage_done(repo, st_new, in_key, in_tag, extra_env=extra_env)


def _finish_score_iteration(
    repo: str,
    st_new: dict,
    in_key: str,
    in_tag: str,
    *,
    event: str,
    builder_sha: str | None,
    rc: dict | None,
    extra_env: dict[str, str] | None = None,
) -> tuple[str, str, str]:
    n = st_new["stage"]
    score = st_new["score"]
    k = int(score["k"])
    cap = int(score["cap"])
    best_sha = score["best_sha"]
    best_tree = score["best_tree"]
    frozen_bench_tree = score["bench_tree"]

    head_stage_tree = _git_tree_sha(repo, "HEAD", f"stage-{n}")
    head_bench_tree = _git_tree_sha(repo, "HEAD", f"stage-{n}/bench")
    bench_same = (head_bench_tree == frozen_bench_tree)
    head_is_best = (head_stage_tree == best_tree)
    receipt_state, rec_status, rec_val = _bench_receipt_state(n, head_stage_tree)

    row = {
        "k": k,
        "cap": cap,
        "best_value": score.get("best_value"),
        "event": event,
        "bench_same": bench_same,
        "receipt": receipt_state,
        "status": rec_status,
        "value": rec_val,
        "head_is_best": head_is_best,
    }
    dec = scoreloop.decide(row)
    outcome = dec["outcome"]

    if dec["new_best"] and builder_sha:
        score["best_sha"] = builder_sha
        score["best_tree"] = head_stage_tree
        score["best_value"] = rec_val
        st_new["last_accepted_sha"] = builder_sha
    else:
        st_new["last_accepted_sha"] = score["best_sha"]

    if dec["rollback"]:
        gitops.restore_dir(repo, f"stage-{n}", score["best_sha"])
        rb_subj = f"S{n}/WO-SCORE-{k}.rb/A1/ROLLBACK -> ROLLBACK in:B"
        rb_body = format_commit_body(
            to="@lead-architect",
            stage=n,
            wo=f"WO-SCORE-{k}.rb",
            attempt=1,
            artifacts=f"stage-{n}",
            action="ROLLBACK",
            reason="NONE",
            summary_lines=[f"Restored stage-{n}/ to best {str(score['best_sha'])[:7]} after WO-SCORE-{k} {outcome}"],
        )
        gitops.commit(
            repo=repo,
            author="core-builder",
            subject=rb_subj,
            paths=(f"stage-{n}",),
            body=rb_body,
            turn=True,
            extra_env=extra_env,
        )
    elif not dec["new_best"]:
        # Ensure clean working tree matching best_sha even when HEAD already equals best_tree.
        gitops.restore_dir(repo, f"stage-{n}", score["best_sha"])

    score.setdefault("history", []).append({
        "k": k,
        "outcome": outcome,
        "value": rec_val if event == "ACCEPTED" else None,
    })

    if dec["next"] == "SCORE":
        next_k = k + 1
        next_wo = f"WO-SCORE-{next_k}"
        cur_wo = f"WO-SCORE-{k}"
        reqs = list((st_new.get("wo", {}).get(cur_wo) or {}).get("reqs") or [])
        score["k"] = next_k
        st_new["wo"][next_wo] = {
            "reqs": reqs,
            "status": "IN_PROGRESS",
            "restore": "keep",
            "accepted_sha": None,
            "parent": None,
        }
        st_new["wo_order"].append(next_wo)
        st_new["current"] = next_wo
        state_rel = f"plan/stage-{n}/state.json"
        _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
        return _commit_event(
            repo=repo,
            seat="lead-architect",
            in_key=in_key,
            in_tag=in_tag,
            out_stage=n,
            out_wo=next_wo,
            out_attempt=1,
            out_action="BUILD",
            out_reason="NONE",
            to=route_for("BUILD"),
            paths=[state_rel],
            summary_lines=[
                f"WO-SCORE-{k} {outcome} (best={score.get('best_value')}); opening {next_wo} of {cap}",
            ],
            extra_env=extra_env,
        )

    score["phase"] = "DONE"
    st_new["last_accepted_sha"] = score["best_sha"]
    return _enter_craft_or_close(repo, st_new, in_key, in_tag, rc=rc, extra_env=extra_env)


def _handle_auto_lead(repo: str, st: dict, events: list[dict], hdr: dict) -> tuple[str, str, str] | None:
    n = st["stage"]
    action = hdr["action"]
    reason = hdr["reason"]
    in_key = hdr["key"]
    in_tag = hdr["tag"]

    if action == "TESTS_READY":
        st_new = json.loads(json.dumps(st))
        pv = st_new.get("test_defect_pending_verify")
        if isinstance(pv, dict):
            target_wo = str(pv.get("wo") or "")
            if (
                target_wo in st_new.get("wo", {})
                and pv.get("commit_sha")
                and st_new["wo"][target_wo].get("status") == "IN_PROGRESS"
            ):
                target_attempt = int(pv.get("attempt", 1))
                cand_sha = str(pv["commit_sha"])
                st_new.pop("test_defect_pending_verify", None)
                st_new["retest_reqs"] = []
                st_new["current"] = target_wo
                st_new["wo"][target_wo]["status"] = "IN_PROGRESS"
                # V1.3.6 B1.1 FIX-5(a): move per-KEY mutant state aside and reset verifier reinject counter
                verify_key = make_key(n, target_wo, target_attempt, "VERIFY")
                td_i = max(1, int((st_new.get("test_defect_retests") or {}).get(target_wo, 1)))
                mut_dir = os.path.join(state_dir(), "mutants")
                mut_stem = verify_key.replace("/", "_")
                mut_src = os.path.join(mut_dir, f"{mut_stem}.json")
                if os.path.isfile(mut_src):
                    mut_dst = os.path.join(mut_dir, f"{mut_stem}.td{td_i}.json")
                    while os.path.exists(mut_dst):
                        td_i += 1
                        mut_dst = os.path.join(mut_dir, f"{mut_stem}.td{td_i}.json")
                    os.replace(mut_src, mut_dst)
                if hasattr(outbox, "reset"):
                    outbox.reset("gate-verifier", "reinjects", verify_key)
                else:
                    _cpath = os.path.join(state_dir(), "counters", "gate-verifier.json")
                    _cdoc = read_json(_cpath, {}) or {}
                    _cdoc.setdefault("reinjects", {})[verify_key] = 0
                    write_json(_cpath, _cdoc)
                state_rel = f"plan/stage-{n}/state.json"
                _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
                return _commit_event(
                    repo=repo,
                    seat="lead-architect",
                    in_key=in_key,
                    in_tag=in_tag,
                    out_stage=n,
                    out_wo=target_wo,
                    out_attempt=target_attempt,
                    out_action="VERIFY",
                    out_reason="NONE",
                    to=route_for("VERIFY"),
                    paths=[state_rel],
                    summary_lines=[
                        f"Tests fixed ({hdr['wo']}); re-verifying {target_wo} attempt {target_attempt}/3 on candidate {cand_sha[:7]}",
                    ],
                    message_commit_sha=cand_sha,
                )
            # V1.3.6 B1.1 FIX-6: drop stale pending verify when target WO is no longer IN_PROGRESS
            st_new.pop("test_defect_pending_verify", None)
        elif pv is not None:
            st_new.pop("test_defect_pending_verify", None)
        next_wo = next((w for w in st_new["wo_order"] if st_new["wo"][w]["status"] == "PENDING"), None)
        if not next_wo:
            return _auto_block_stage(repo, st_new, in_key, in_tag, "INFRA", ["TESTS_READY but no PENDING WO found"])
        st_new["current"] = next_wo
        st_new["wo"][next_wo]["status"] = "IN_PROGRESS"
        state_rel = f"plan/stage-{n}/state.json"
        _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
        return _commit_event(
            repo=repo,
            seat="lead-architect",
            in_key=in_key,
            in_tag=in_tag,
            out_stage=n,
            out_wo=next_wo,
            out_attempt=1,
            out_action="BUILD",
            out_reason="NONE",
            to=route_for("BUILD"),
            paths=[state_rel],
            summary_lines=[
                f"Tests ready; dispatching {next_wo} ({', '.join(st_new['wo'][next_wo]['reqs'])})",
                f"Stage {n} queue: {' -> '.join(st_new['wo_order'])}",
            ],
        )

    if action == "ACCEPTED":
        ok, why, builder_sha, rc = _verify_accepted_receipt(repo, st, events, hdr)
        if not ok:
            return _auto_block_stage(repo, st, in_key, in_tag, "INFRA", [f"ACCEPTED receipt check failed: {why}"])
        st_new = json.loads(json.dumps(st))
        cur = st_new["current"]
        st_new["wo"][cur]["status"] = "ACCEPTED"
        st_new["wo"][cur]["accepted_sha"] = builder_sha
        st_new["wo"][cur]["mutation"] = str((rc.get("metrics") or {}).get("mutation") or "ok")
        st_new["last_accepted_sha"] = builder_sha
        next_wo = next((w for w in st_new["wo_order"] if st_new["wo"][w]["status"] == "PENDING"), None)
        state_rel = f"plan/stage-{n}/state.json"
        if next_wo:
            st_new["current"] = next_wo
            st_new["wo"][next_wo]["status"] = "IN_PROGRESS"
            _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
            return _commit_event(
                repo=repo,
                seat="lead-architect",
                in_key=in_key,
                in_tag=in_tag,
                out_stage=n,
                out_wo=next_wo,
                out_attempt=1,
                out_action="BUILD",
                out_reason="NONE",
                to=route_for("BUILD"),
                paths=[state_rel],
                summary_lines=[
                    f"{cur} accepted ({builder_sha[:7]}); dispatching {next_wo} ({', '.join(st_new['wo'][next_wo]['reqs'])})",
                    *_format_receipt_evidence(rc),
                ],
            )
        if any(info["status"] not in ("ACCEPTED", "SUPERSEDED") for info in st_new["wo"].values()):
            return _auto_block_stage(repo, st_new, in_key, in_tag, "INFRA", ["Stage close invariant failed: unfinished WO"])
        ledger_raw = _read_head_file(repo, f"plan/stage-{n}/ledger.md") or ""
        parsed_ledger, _ = parse_ledger(ledger_raw)
        if parsed_ledger:
            full_scope = {rid for rid, info in parsed_ledger["reqs"].items() if info["status"] != "REMOVED"}
            rc_scope = set(rc.get("scope") or [])
            if not full_scope.issubset(rc_scope):
                missing = sorted(full_scope - rc_scope)
                return _auto_block_stage(repo, st_new, in_key, in_tag, "INFRA", [f"Final receipt missing REQs: {', '.join(missing)}"])
            if parsed_ledger["organizer_checks"]:
                org_ok = (rc.get("metrics") or {}).get("organizer_checks_ok", True)
                if not org_ok:
                    return _auto_block_stage(repo, st_new, in_key, in_tag, "INFRA", ["Final receipt failed ORGANIZER_CHECK"])

        if cur.startswith("WO-SCORE-") and isinstance(st_new.get("score"), dict) and st_new["score"].get("phase") == "RUNNING":
            return _finish_score_iteration(
                repo, st_new, in_key, in_tag, event="ACCEPTED", builder_sha=builder_sha, rc=rc
            )

        if (
            not st_new.get("score")
            and st_new.get("craft_review", "PENDING") == "PENDING"
            and parsed_ledger
            and parsed_ledger.get("score_objective")
            and _commit_has_file(repo, builder_sha, f"stage-{n}/bench/run.py")
        ):
            init_sha = st_new.get("stage_init_sha")
            init_bench_tree = _git_tree_sha(repo, init_sha, f"stage-{n}/bench") if (n >= 2 and init_sha) else None
            cur_bench_tree = _git_tree_sha(repo, builder_sha, f"stage-{n}/bench")
            score_cap = dfcfg.cfg_int(_config(), "score_opt_cap")
            if score_cap >= 1 and not (n >= 2 and init_bench_tree and cur_bench_tree == init_bench_tree):
                best_tree = _git_tree_sha(repo, builder_sha, f"stage-{n}")
                bench_tree = cur_bench_tree
                r_st, r_status, r_val = _bench_receipt_state(n, best_tree)
                init_best_val = r_val if (r_st == "fresh" and r_status == "PASS") else None
                score_reqs = [
                    rid for rid in parsed_ledger["req_order"]
                    if parsed_ledger["reqs"][rid]["status"] != "REMOVED"
                ]
                st_new["wo"]["WO-SCORE-1"] = {
                    "reqs": score_reqs,
                    "status": "IN_PROGRESS",
                    "restore": "keep",
                    "accepted_sha": None,
                    "parent": None,
                }
                st_new["wo_order"].append("WO-SCORE-1")
                st_new["current"] = "WO-SCORE-1"
                st_new["score"] = {
                    "phase": "RUNNING",
                    "k": 1,
                    "cap": score_cap,
                    "best_sha": builder_sha,
                    "best_tree": best_tree,
                    "best_value": init_best_val,
                    "bench_tree": bench_tree,
                    "history": [],
                }
                _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
                return _commit_event(
                    repo=repo,
                    seat="lead-architect",
                    in_key=in_key,
                    in_tag=in_tag,
                    out_stage=n,
                    out_wo="WO-SCORE-1",
                    out_attempt=1,
                    out_action="BUILD",
                    out_reason="NONE",
                    to=route_for("BUILD"),
                    paths=[state_rel],
                    summary_lines=[
                        f"All functional WOs accepted ({builder_sha[:7]}); opening WO-SCORE-1 of {score_cap} (best={init_best_val})",
                    ],
                )

        if st_new.get("craft_review") == "POLISH_IN_PROGRESS":
            score_doc = st_new.get("score")
            if isinstance(score_doc, dict) and score_doc.get("best_value") is not None:
                pol_tree = _git_tree_sha(repo, builder_sha, f"stage-{n}")
                p_st, p_status, p_val = _bench_receipt_state(n, pol_tree)
                corrective = _is_corrective_polish(repo, n)
                fresh_pass = (p_st == "fresh" and p_status == "PASS" and p_val is not None)
                ok_score = fresh_pass if corrective else (fresh_pass and p_val >= float(score_doc["best_value"]))
                if not ok_score:
                    st_abort = json.loads(json.dumps(st))
                    st_abort["last_accepted_sha"] = score_doc["best_sha"]
                    return _abort_polish_and_close_stage(
                        repo, st_abort, in_key, in_tag, "polish bench regression or stale receipt"
                    )
                score_doc["best_sha"] = builder_sha
                score_doc["best_tree"] = pol_tree
                score_doc["best_value"] = p_val
            if _craft_review_enabled():
                return _gated_close_stage(
                    repo,
                    st_new,
                    in_key,
                    in_tag,
                    "POLISH_ACCEPTED",
                    polish_used=True,
                    extra_summary=_format_receipt_evidence(rc),
                )
            st_new["craft_review"] = "APPROVED"
            return _close_stage_done(repo, st_new, in_key, in_tag)

        return _enter_craft_or_close(repo, st_new, in_key, in_tag, rc=rc)

    if action == "CRAFT_APPROVED":
        st_new = json.loads(json.dumps(st))
        pu = _polish_used(st)
        st_new["craft_review"] = "SKIPPED" if reason == "NO_PROGRESS" else "APPROVED"
        craft_md = _read_head_file(repo, f"review/stage-{n}/craft-review.md") or ""
        highlights = _extract_markdown_highlights(craft_md, max_items=2)
        return _gated_close_stage(
            repo,
            st_new,
            in_key,
            in_tag,
            "LEAD_APPLY_APPROVED",
            polish_used=pu,
            extra_summary=highlights,
        )

    if action == "CRAFT_POLISH":
        st_new = json.loads(json.dumps(st))
        if "WO-POLISH" in st_new.get("wo", {}) or st_new.get("craft_review") != "IN_REVIEW":
            st_new["craft_review"] = "APPROVED"
            return _gated_close_stage(
                repo,
                st_new,
                in_key,
                in_tag,
                "LEAD_POLISH_CAP",
                polish_used=True,
                extra_summary=["Polish cap (1 cycle) already used; closing stage"],
            )
        ledger_raw = _read_head_file(repo, f"plan/stage-{n}/ledger.md") or ""
        parsed_ledger, _ = parse_ledger(ledger_raw)
        polish_reqs = []
        if parsed_ledger:
            polish_reqs = [
                rid for rid in parsed_ledger["req_order"]
                if parsed_ledger["reqs"][rid]["status"] in ("NEW", "CHANGED")
            ] or list(parsed_ledger["req_order"])
        if not polish_reqs:
            polish_reqs = list(st_new.get("baseline_reqs") or [])
        st_new["wo"]["WO-POLISH"] = {
            "reqs": polish_reqs,
            "status": "IN_PROGRESS",
            "restore": "keep",
            "accepted_sha": None,
            "parent": None,
        }
        st_new["wo_order"].append("WO-POLISH")
        st_new["current"] = "WO-POLISH"
        st_new["craft_review"] = "POLISH_IN_PROGRESS"
        state_rel = f"plan/stage-{n}/state.json"
        _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
        craft_md = _read_head_file(repo, f"review/stage-{n}/craft-review.md") or ""
        highlights = _extract_markdown_highlights(craft_md, max_items=4)
        return _commit_event(
            repo=repo,
            seat="lead-architect",
            in_key=in_key,
            in_tag=in_tag,
            out_stage=n,
            out_wo="WO-POLISH",
            out_attempt=1,
            out_action="BUILD",
            out_reason="NONE",
            to=route_for("BUILD"),
            paths=[state_rel],
            summary_lines=[
                f"Craft review requested bounded 1-cycle polish (WO-POLISH); see review/stage-{n}/craft-review.md",
                *highlights,
            ],
        )

    if action in ("ESCALATE", "BLOCKED"):
        cur_wo = str(st.get("current") or "")
        if cur_wo.startswith("WO-POLISH") or st.get("craft_review") == "POLISH_IN_PROGRESS":
            return _abort_polish_and_close_stage(repo, st, in_key, in_tag, f"{action} ({reason})")
        if cur_wo.startswith("WO-SCORE-") and isinstance(st.get("score"), dict) and st["score"].get("phase") == "RUNNING":
            st_new = json.loads(json.dumps(st))
            st_new["wo"][cur_wo]["status"] = "SUPERSEDED"
            return _finish_score_iteration(
                repo, st_new, in_key, in_tag, event=action, builder_sha=None, rc=None
            )
        if action == "ESCALATE" and reason == "TEST_DEFECT":
            return _auto_retest_test_defect(repo, st, events, hdr)
        if reason == "INFRA" or st.get("interventions", 0) >= st.get("icap", 5):
            why = "INFRA failure" if reason == "INFRA" else f"intervention cap {st.get('icap')} reached"
            return _auto_block_stage(repo, st, in_key, in_tag, reason if reason != "NONE" else "INFRA", [f"Stage {n} blocked: {why}"])
        if reason == "WEAK_TESTS":
            return _auto_retest_weak(repo, st, events, in_key, in_tag)
        if st["current"].startswith("TESTS"):
            return _auto_protocol_reissue(repo, st, events, in_key, in_tag, f"AUTO {action} ({reason}) while {st['current']}")
        if reason == "PROTOCOL":
            return _auto_protocol_reissue(repo, st, events, in_key, in_tag, "AUTO PROTOCOL re-issue")

    return None


DISPATCH_INLINE_MAX = 2200
SHELL_BUDGET_RULE = (
    "Shell rule: NEVER place pipes/chains (|, &&, ;, ||) outside quotes — always use "
    "`bin/run <id> -- <cmd>` or `bin/run <id> -c '<pipeline>'`. Keep reasoning concise and write modular files one tool call at a time."
)
# V1.3.4 T13: the exact runner fixtures (verification/lib/df_req.py) and image, so tests are not
# written against guessed signatures. df-runner:v1 ships pytest 9.0.2, requests 2.32.3, playwright 1.50.0.
FIXTURE_CONTRACT = (
    "Runner fixtures (the only ones; there is no conftest.py):\n"
    "  base_url -> str such as 'http://sut:8080' (no trailing slash)\n"
    "  http -> requests.Session; a call without timeout= waits REQUEST_LIMIT seconds when the ledger declares one, else a 10 s timeout: "
    "http.get(base_url + path), http.post(base_url + path, json={...}). "
    "Pass timeout=<seconds> explicitly on every call to an endpoint for which the spec states a longer limit.\n"
    "  page -> Playwright sync Page (1280x720, fresh context per test, base URL set; page.goto(base_url + path) or a relative path); "
    "the test FAILS on any console error (a 4xx resource-load message excepted), page error or request to another host\n"
    "  run_cli(args: list[str], stdin: str | None = None, timeout: int = 20) -> (exit_code: int, stdout: str, stderr: str)\n"
    "  df_restart(timeout: float = 75.0) -> None: abruptly SIGKILLs and restarts the service container on the same disk, then waits for health (use whenever a REQ requires crash/restart durability)\n"
    "  request_limit -> float | None (declared REQUEST_LIMIT seconds from DF_SLA_LIMIT, or None)\n"
    "  previous_base_url -> str (stage N-1 service URL from DF_PREVIOUS_BASE_URL; stage >= 2, auto-marked @pytest.mark.upgrade)\n"
    "  concurrent(n, fn, total=None) -> dict with nearest-rank stats (n, p50, p99, max, over_limit, errors) and .assert_sla(), "
    "which fails when a call exceeds the limit, p99 exceeds half the limit or any call errors, on two runs\n"
    "  capture_ui_state(page, name) -> int | None (captures desktop+mobile JPEG into a fixed slot 1..6 for review when UI states exist)\n"
    "Runner image: pytest 9.0.2, requests 2.32.3, playwright 1.50.0 (no httpx); import every module you use."
)
# V1.3.4 T3: the organizers scan the repo and the room log for credential shapes.
CREDENTIAL_RULE = (
    "Credential rule: never write a credential-shaped literal (a Bearer value, an sk- key, a cloud or git token, "
    "user:password in a URL) in any file or command, and never assign a value to a *KEY/*TOKEN/*SECRET/*PASSWORD "
    "name in a config file (Dockerfile, .env, .json, .yml); build test values at run time and read real ones from "
    "the environment. bin/turn commit refuses files the organizers' scan would flag."
)


SPEC_READ_LINES = 140             # mandate: reads <=150 lines; leaves room for the read tool's line numbers
_HEADING_RX = re.compile(r"^(#{1,3})\s+(\S.*)$")


def _spec_read_plan(text: str, max_lines: int = SPEC_READ_LINES) -> list[tuple[int, int, list[str]]]:
    """V1.3.4 T9: consecutive line ranges (1-indexed, inclusive) that cover the whole spec, each at
    most `max_lines` long and starting at a section heading where possible, with the `#`/`##`
    titles each range holds. Headings inside fenced code blocks are not headings."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    total = len(lines)
    if total == 0:
        return []
    starts, titles, fenced = [1], {}, False
    for i, line in enumerate(lines, 1):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        m = None if fenced else _HEADING_RX.match(line)
        if m:
            if i != 1:
                starts.append(i)
            if len(m.group(1)) <= 2:
                titles[i] = m.group(2).strip().strip("`")
    sections = [(s, (starts[k + 1] - 1) if k + 1 < len(starts) else total) for k, s in enumerate(starts)]
    pieces = []                       # sections longer than max_lines are cut into slices
    for s, e in sections:
        while e - s + 1 > max_lines:
            pieces.append((s, s + max_lines - 1))
            s += max_lines
        pieces.append((s, e))
    plan, cur_s, cur_e = [], None, None
    for s, e in pieces:
        if cur_s is not None and e - cur_s + 1 <= max_lines:
            cur_e = e
            continue
        if cur_s is not None:
            plan.append((cur_s, cur_e))
        cur_s, cur_e = s, e
    plan.append((cur_s, cur_e))
    return [(s, e, [t for ln, t in sorted(titles.items()) if s <= ln <= e]) for s, e in plan]


def _render_read_plan(plan: list[tuple[int, int, list[str]]], budget: int) -> str:
    """The read plan as TASK lines; titles are shortened, then dropped, to fit `budget` chars."""
    for width in (48, 28, 0):
        rows = []
        for s, e, ts in plan:
            names = "; ".join(t if len(t) <= width else t[: width - 1] + "…" for t in ts) if width else ""
            rows.append(f"  offset={s} limit={e - s + 1} (lines {s}-{e})" + (f": {names}" if names else ""))
        text = "\n".join(rows)
        if len(text) <= budget:
            return text
    text = "  " + ", ".join(f"{s}-{e}" for s, e, _ in plan)
    if len(text) <= budget or not plan:
        return text
    total = plan[-1][1]
    reads = -(-total // SPEC_READ_LINES)
    return (f"  {reads} reads of {SPEC_READ_LINES} lines: offset=1, {1 + SPEC_READ_LINES}, {1 + 2 * SPEC_READ_LINES}, ... "
            f"up to line {total}")


def _prior_stage_test_files(repo: str, stage: int) -> list[str]:
    out: list[str] = []
    for s in range(1, stage):
        files = _read_head_tree_files(repo, f"verification/stage-{s}/")
        out.extend(sorted(p for p in files if p.endswith(".py")))
    return out


def _build_task_block(repo: str, case: str, stage: int, st: dict | None, wo: str, attempt: int, extra: dict) -> tuple[str, str]:
    if case == "DISPATCH":
        # V1.3.4 T9: a spec is either inlined whole or not at all. A truncated inline copy reads
        # as complete to the model; above DISPATCH_INLINE_MAX the TASK gives a read plan instead.
        full = extra.get("dispatch_body") or ""
        if not full.strip() and extra.get("dispatch_path") and os.path.isfile(extra["dispatch_path"]):
            full = open(extra["dispatch_path"], encoding="utf-8", errors="replace").read()
        full = full.replace("\r\n", "\n").rstrip("\n")     # line numbers must match the file
        raw_body = full.strip()
        disp_rel = f"plan/stage-{stage}/dispatch.md"
        inline = len(raw_body) <= DISPATCH_INLINE_MAX
        n_lines = len(full.split("\n")) if raw_body else 0
        prev_ledger = f"plan/stage-{stage - 1}/ledger.md" if stage > 1 and _read_head_file(repo, f"plan/stage-{stage - 1}/ledger.md") else "none"
        src = extra.get("dispatch_source") or None
        src_line = (f"Dispatch source: SPEC_FILE {os.path.basename(src['path'])} ({src['bytes']} B, sha256 {src['sha256'][:12]}), "
                    f"materialized by bin/turn as {disp_rel}\n") if src else ""
        fragile_line = ""
        prior_line = ""
        if stage > 1:                                    # V1.3.4 T10: id lineage across stages
            from dfturn import testlint as _tl
            prior_py: dict[str, str] = {}
            for ps in range(1, stage):
                for rel_p, blob in _read_head_tree_files(repo, f"verification/stage-{ps}/").items():
                    if rel_p.endswith(".py"):
                        prior_py[rel_p] = blob.decode("utf-8", errors="replace")
            fragile_reqs = _tl.fragile_record_reqs(prior_py)
            if fragile_reqs:
                fragile_line = (
                    f"Prior-stage whole-object assert REQs ({len(fragile_reqs)}): {', '.join(fragile_reqs)} — "
                    "if this stage adds new fields to those structures, mark each affected REQ as CHANGED so its prior test is rewritten.\n"
                )
            live, seen = _prior_live_reqs(repo, stage)
            ids = compress_req_ids(live)
            if len(ids) > 600:
                ids = ids[:600].rsplit(", ", 1)[0] + ", ..."
            prior_line = (f"Prior REQs in force ({len(live)}): {ids or 'none'}. CHANGED and REMOVED reuse these ids; NEW takes a "
                          f"fresh id (next free: {next_free_req_id(seen)}); prior REQs you omit are carried forward as BASELINE "
                          "by bin/turn.\n")
        rules = (
            f"Previous ledger: {prev_ledger}\n"
            f"Write plan/stage-{stage}/ledger.md and plan/stage-{stage}/wo.md.\n"
            f"{SHELL_BUDGET_RULE}\n"
            "Ledger grammar:\n"
            "  INTERFACE: http|cli|unspecified\n"
            "  HEALTH: <path>|tcp|<cli args>|unspecified\n"
            "  CONSTRAINT: <stack/runtime/port/Dockerfile constraint from dispatch> (one line per constraint)\n"
            "  ORGANIZER_CHECK: <command> (OMIT unless verbatim in Dispatch)\n"
            "  ASSUMPTION-<xx>: <pin ambiguous API error keys, filter/pagination params, persistence, or missing UI data-testid>\n"
            "  REQ-<xx> | NEW|CHANGED|REMOVED|BASELINE | <observable> | <black-box check> | \"<quote>\"\n"
            f"{prior_line}"
            "Coverage: every normative statement of the spec (must/never, tables, error codes, limits, field names, exact example outputs, "
            "UI data-testid) lands in a REQ row, CONSTRAINT or ASSUMPTION, quoted verbatim. One REQ per rule or endpoint behavior "
            "with its checks, not one per value. There is no upper bound on REQ or WO count.\n"
            "UI contract: copy EVERY explicit route, param, & `data-testid` from Dispatch verbatim into REQ-<xx>; add ASSUMPTION-UI-<xx> ONLY for unspecified interactive UI controls/stats. Do NOT invent next-stage features (no overshoot).\n"
            f"WO grammar (<={dfcfg.cfg_int(_config(), 'max_reqs_per_wo')} REQs and <=6 files per WO, dependency-ordered; aim for 4-8 cohesive WOs on large specs; every NEW/CHANGED REQ in exactly one WO):\n"
            "  WO-<xx> | REQ-<xx>[, REQ-<yy>] | <goal> | <done-when>\n"
            "WO-01 rule: put the state-setup hooks and the create calls that later checks use for setup in WO-01, so every WO's tests can run against the WO-01 build."
        )
        task = (f"{src_line}{fragile_line}Specification: {disp_rel} ({n_lines} lines), inlined in full below.\n"
                f"{rules}\nDispatch:\n{raw_body}")
        if not inline or len(task) > 3400:              # _format_work cuts DISPATCH tasks at 3500
            head = (f"{src_line}{fragile_line}Specification: {disp_rel} ({n_lines} lines). "
                    "It is NOT inlined: read all of it with the read tool, one range at a time, and append the rows "
                    "each range yields to ledger.md before reading the next (nothing is lost if the session rotates).\n"
                    "Read plan:\n")
            budget = 3400 - len(head) - len(rules) - 2
            task = head + _render_read_plan(_spec_read_plan(full), budget) + "\n" + rules
        return task, "bin/run commit -- bin/turn commit"

    ledger_raw = _read_head_file(repo, f"plan/stage-{stage}/ledger.md") or ""
    parsed_ledger, _ = parse_ledger(ledger_raw)
    reqs_map = parsed_ledger["reqs"] if parsed_ledger else {}

    if case == "WRITE_TESTS":
        listed = list(dict.fromkeys((st.get("clarified_reqs") or []) + (st.get("retest_reqs") or []))) if wo.startswith("TESTS.r") else []
        listed = [r for r in listed if (reqs_map.get(r) or {}).get("status") != "REMOVED"]   # V1.3.4 T10: nothing to test
        if not listed:
            listed = [rid for rid in (parsed_ledger["req_order"] if parsed_ledger else []) if reqs_map[rid]["status"] in ("NEW", "CHANGED")]
        rows = [reqs_map[r]["raw"] for r in listed if r in reqs_map]
        exempt_ids = sorted(
            set(st.get("changed_reqs") or [])
            | set(st.get("clarified_reqs") or [])
            | set(st.get("retest_reqs") or [])
        )
        prior_tests = _prior_stage_test_files(repo, stage) if stage > 1 else []
        prior_line = f"Prior stage test files ({len(prior_tests)}): {', '.join(prior_tests[:12])}\n" if prior_tests else ""
        assump_map = (parsed_ledger or {}).get("assumptions") or {}
        assump_block = (
            "Pinned assumptions & UI contracts:\n" + "\n".join(f"  {k}: {v}" for k, v in assump_map.items()) + "\n"
            if assump_map
            else ""
        )
        verdict_hint = ""
        if wo.startswith("TESTS.r"):
            hint_parts: list[str] = [
                "Retest context: read review/VERDICT.md in full before editing tests."
            ]
            pv = st.get("test_defect_pending_verify") if isinstance(st.get("test_defect_pending_verify"), dict) else None
            if pv and pv.get("wo"):
                pv_wo = str(pv["wo"])
                pv_att = int(pv.get("attempt", 1))
                rc_raw = _read_head_file(repo, f"review/stage-{stage}/receipts/{pv_wo}-a{pv_att}.json")
                if rc_raw:
                    try:
                        rc_doc = json.loads(rc_raw)
                        rc_m = rc_doc.get("metrics") or {}
                        td_lines = handoff.format_test_defect_handoff(
                            rc_m.get("test_defects") or [],
                            rc_m.get("product_failures") or [],
                        )
                        if td_lines:
                            hint_parts.append("\n".join(td_lines))
                    except ValueError:
                        pass
            v_raw = (_read_head_file(repo, "review/VERDICT.md") or "").strip()
            if v_raw:
                hint_parts.append(
                    "Latest review/VERDICT.md excerpt (fix failing/flaky test assertions for Exempt REQs; "
                    "do NOT leave broken exact-count shared-container assertions intact):\n"
                    f"{v_raw}"
                )
            joined_hint = "\n".join(hint_parts)
            if len(joined_hint) > 900:
                joined_hint = joined_hint[:897] + "..."
            verdict_hint = joined_hint + "\n"
        task = (
            f"Test dir: verification/stage-{stage}/ (files test_*.py, each test needs @pytest.mark.req('REQ-xx'); group tests into 1 file per WO rather than 1 file per REQ to conserve steps, while keeping 1 REQ per test fn so future CHANGED REQs supersede cleanly)\n"
            f"Test preflight (REQUIRED before commit): after writing tests, run `bin/run tp -- bin/test-preflight {stage}` (attachable job; if RUNNING, re-run the same command) and fix any REFUSE before `bin/run commit -- bin/turn commit`.\n"
            "WO-boundary rule: tests marked with an early WO's REQs MUST NOT call endpoints or behaviors implemented only by later WOs; keep early-WO tests self-contained so incremental WO verification works cleanly.\n"
            "Incremental write rule: write ONE WO test file per step immediately (start by writing test_wo01.py right after reading ledger.md/wo.md — NEVER plan all test files in reasoning before calling write, or you will hit output truncation).\n"
            f"{prior_line}"
            f"Exempt REQs (rewrite allowed): {', '.join(exempt_ids) or 'none'}\n"
            f"{verdict_hint}"
            "Forward-compatible assertion rule: assert the exact value of every field a REQ names (body['x']['y'] == v, or {k: body[k] for k in want} == want). "
            "Never assert the whole key set of a JSON object or whole-object equality: a later stage may add fields to the same records, and the BASELINE test would then fail against a correct build.\n"
            "Assertion placement rule: bin/turn counts only asserts written in the test function body (assert, expect(...).to_*, pytest.raises, .assert_sla()); "
            "a test whose only check is a call to a helper that asserts counts as having no assert.\n"
            f"{FIXTURE_CONTRACT}\n"
            f"{SHELL_BUDGET_RULE}\n"
            "No-host-server rule: NEVER start mock servers or run pytest on the WSL host in WRITE_TESTS — author tests from plan/stage-"
            f"{stage}/{{ledger.md,dispatch.md}} and commit via `bin/run commit -- bin/turn commit`; gate.sh executes them in Docker during VERIFY.\n"
            "Shared container note: ALL pytest tests (including prior stage BASELINE tests) share ONE live container with persistent state. "
            "NEVER assert exact global collection counts (e.g., len(tasks) == 0, len(tasks) == 2, len(done_tasks) == N). "
            "Always assert membership/exclusion of the specific unique IDs/titles created inside that test "
            "(e.g., assert all(t['done'] is True for t in tasks) and {id1, id2}.issubset(ids) and id3 not in ids).\n"
            "UI selector & Playwright rule: target `[data-testid=\"...\"]` pinned in ledger.md (`REQ-<xx>` and `ASSUMPTION-UI-<xx>`) at container level "
            "(do not assume label and number share a single leaf <span>); on UI assertion failure include visible `[data-testid]` values + `page.locator('body').inner_text()[:400]`. "
            "page.wait_for_load_state(...) returns None (never wrap in assert). Wait with page.wait_for_selector(...) or by "
            "polling a locator's text_content(); never page.wait_for_function (the mandated CSP has no 'unsafe-eval', so it "
            "always throws; bin/turn commit refuses it).\n"
            "Quality coverage note: include boundary/malformed inputs (whitespace-only strings, top-level JSON null, booleans true/false where integers are expected, integer overflow, unknown keys, malformed JSON), "
            "XSS escaping checks when HTML renders user strings, concurrent writes if specified, abrupt crash/restart checks via `df_restart()` when persistence across restarts is specified, and Playwright UI flows asserting exact `count() == 1` for singleton controls when UI routes exist.\n"
            f"{CREDENTIAL_RULE}\n"
            f"{assump_block}"
            f"Target REQs ({len(rows)}):\n" + "\n".join(rows)
        )
        return task, "bin/run commit -- bin/turn commit"

    if case in ("BUILD", "REPAIR"):
        wo_info = (st or {}).get("wo", {}).get(wo, {})
        target_ids = wo_info.get("reqs", [])
        target_set = set(target_ids)
        keep_ids = [
            r for r in dict.fromkeys(
                (st.get("baseline_reqs") or [])
                + [r for wid, winfo in st.get("wo", {}).items() if winfo.get("status") == "ACCEPTED" for r in winfo.get("reqs", [])]
            )
            if r not in target_set
        ]
        target_rows = [reqs_map[r]["raw"] for r in target_ids if r in reqs_map]
        base_img_file = "/opt/darkfactory/base-images.txt"
        base_imgs = open(base_img_file, encoding="utf-8").read().strip() if os.path.isfile(base_img_file) else "see /opt/darkfactory/base-images.txt"
        constraints = (parsed_ledger or {}).get("constraints") or []
        constraints_text = (
            "\n".join(f"  - {c}" for c in constraints)
            if constraints
            else f"  (none in ledger; check plan/stage-{stage}/dispatch.md for stack/runtime constraints)"
        )
        assump_map = (parsed_ledger or {}).get("assumptions") or {}
        assump_lines = (
            ["Pinned assumptions (implement every ASSUMPTION-UI data-testid & contract verbatim):", *(f"  {k}: {v}" for k, v in assump_map.items())]
            if assump_map
            else []
        )
        mode_lines: list[str] = []
        if wo == "WO-POLISH":
            sc_pol = (st or {}).get("score") or {}
            bv_pol = sc_pol.get("best_value") if isinstance(sc_pol, dict) else None
            if isinstance(bv_pol, (int, float)) and not isinstance(bv_pol, bool):
                mode_lines.append(
                    f"Scored stage (best={float(bv_pol):g}): after final edits, run "
                    f"bin/run bench -- bin/bench {stage} and commit VERIFY only when the bench receipt is fresh for the working tree."
                )
            craft_md = (_read_head_file(repo, f"review/stage-{stage}/craft-review.md") or "").strip()
            mode_lines.append(
                f"POLISH MODE (bounded 1-cycle quality pass): apply the concrete UX/security/modularity improvements in "
                f"review/stage-{stage}/craft-review.md while keeping ALL stage & BASELINE REQs 100% green:\n"
                f"{craft_md[:1400]}"
            )
        if case == "REPAIR":
            prev_verdict = f"review/stage-{stage}/{wo}-a{attempt - 1}.md"
            mode_lines.append(f"Latest verdict: review/VERDICT.md (archive: {prev_verdict})")
        if wo.startswith("WO-SCORE-"):
            sc = (st or {}).get("score") or {}
            tail = wo.split("-")[-1]
            sk = sc.get("k") or (int(tail) if tail.isdigit() else 1)
            scap = sc.get("cap") or dfcfg.cfg_int(_config(), "score_opt_cap")
            bv_sc = sc.get("best_value") if isinstance(sc, dict) else None
            best_note = (
                f" Current best={float(bv_sc):g} (recorded for HEAD; edit before running bench)."
                if isinstance(bv_sc, (int, float)) and not isinstance(bv_sc, bool)
                else ""
            )
            mode_lines.append(
                f"SCORE MODE (WO-SCORE-{sk} of {scap}): improve the bench value for SCORE_OBJECTIVE without breaking any target REQ; "
                f"run bin/run bench -- bin/bench {stage} before committing VERIFY; do not edit stage-{stage}/bench/; "
                f"if no further gain is realistic, commit --action BLOCKED --reason NO_PROGRESS. Higher bench value is better.{best_note}"
            )
        lines = [
            f"Work dir: stage-{stage}/",
            f"INTERFACE: {st.get('interface')}   HEALTH: {st.get('health')}",
            *mode_lines,
            f"Constraints:\n{constraints_text}",
            *assump_lines,
            "Dockerfile note: if using a multi-stage Dockerfile with an `AS test` stage, place `AS test` BEFORE the final runtime stage (the final stage must run the service via CMD/ENTRYPOINT).",
            f"{SHELL_BUDGET_RULE} Never start background servers (&) or run pkill -f; verify via `bin/run pre -- bin/preflight`.",
            f"File-reading & already-implemented WO rule: use the native `read` tool (NOT `bin/run -- cat`/`sed`) to inspect repo files so you do not burn the 20-call `bin/run` no-progress counter. "
            f"If your inspection confirms all target REQs are already implemented in stage-{stage}/ (add/refine code or unit tests if any edge case is missing), run `bin/run pre -- bin/preflight` then `bin/run commit -- bin/turn commit --action VERIFY` immediately (committing VERIFY is valid even when stage-{stage}/ is unchanged).",
            (
                "Build-network & static-scan note: outbound network IS enabled during `docker build` (you may run `pip install` / `npm ci` / `go mod download` in Dockerfile; prefer `python:3.12-slim` over `python:3.12-alpine` for packages with native wheels); runtime remains strictly offline (`--internal`/`--network none`). Never embed external CDN/network URLs in served HTML/CSS/JS/code unless explicitly mandated in dispatch.md."
                if ((seatctx.trusted_env("DF_ALLOW_BUILD_NET", "") or "").strip() == "1" or (not (seatctx.trusted_env("DF_ALLOW_BUILD_NET", "") or "").strip() and _config().get("allow_build_net") is True))
                else "Offline & static-scan note: vendor third-party deps via `bin/run vf -- bin/vendor-fetch stage-<n>` before offline `--network none` builds; never embed external CDN/network URLs in HTML/CSS/JS/code (RFC 2606 example domains only if needed; localhost/127.0.0.1/0.0.0.0 allowed)."
            ),
            CREDENTIAL_RULE,
            "Craft & UX standards: (1) If serving HTML UI, implement every `data-testid` from ledger REQ/ASSUMPTION-UI verbatim on a responsive (375px-safe, 0px horizontal overflow), accessible UI with race-safe fetch (AbortController/seq counter) and SSR content intact. "
            "(2) Spec fidelity: status codes, error shapes, validation order, limits and storage/durability behaviour come only from the spec files and ledger REQs; where they are silent choose the simplest behaviour that satisfies the REQ and invent no extra rule. Escape HTML output, set socket timeouts and shut down cleanly on SIGTERM. "
            + ('Readiness: the health endpoint must answer HTTP 200 with a JSON object whose "status" is "ok". ' if _config().get("health_require_status_ok") is True else "")
            + "(3) Modularity & anti-overshoot: keep modules <300 LOC cleanly split, preserve prior-stage schema compatibility, and implement ONLY current-stage ledger requirements.",
            *([
                f"Reference materials: read-only files in plan/stage-{stage}/materials/ (use the read tool; never modify them)."
            ] if isinstance((st or {}).get("materials"), dict) else []),
            *([
                f"Score bench: write stage-{stage}/bench/run.py (env TARGET_BASE_URL, BASELINE_BASE_URL if set, MATERIALS_DIR, "
                f"SEEDS = comma-separated, OUT) writing strict JSON OUT/score.json: per_seed = [{{seed, value, broken, late}}] "
                f"in SEEDS order, value = per_seed mean, broken/late = integer sums, seeds = len(SEEDS); with a baseline add "
                f"baseline_value (mean) on top and per entry; run `bin/run bench -- bin/bench {stage}`. "
                f"Higher value is better: when lower is better (a loss, cost or latency objective), write its negation. "
                f"bin/bench sets STAGE to this stage; load this stage's reference files from MATERIALS_DIR, and if "
                f"stage-{stage}/bench/run.py came from an earlier stage, update it for this stage before the last functional WO."
            ] if (parsed_ledger or {}).get("score_objective") else []),
            f"Keep green REQs: {', '.join(keep_ids) or 'none'}",
            *([f"Removed by this stage's dispatch (no longer required or tested): {compress_req_ids(st.get('removed_reqs'))}"]
              if st.get("removed_reqs") else []),
            f"Allowlisted base images:\n{base_imgs}",
            "Target REQs:\n" + "\n".join(target_rows),
        ]
        return "\n".join(lines), "bin/run commit -- bin/turn commit --action VERIFY"

    if case == "VERIFY":
        wo_info = (st or {}).get("wo", {}).get(wo, {})
        scope = list(dict.fromkeys(
            (st.get("baseline_reqs") or [])
            + [r for wid, winfo in st.get("wo", {}).items() if winfo.get("status") == "ACCEPTED" for r in winfo.get("reqs", [])]
            + wo_info.get("reqs", [])
        ))
        task = (
            f"Candidate SHA: {extra['commit_sha']}\n"
            f"WO: {wo}   Attempt: {attempt}/3\n"
            f"Scope REQs: {', '.join(scope)}\n"
            f"{SHELL_BUDGET_RULE}\n"
            f"Black-box isolation: stage-*/ and /var/factory/ are unreadable by gate-verifier; derive ## DEFECTS strictly from verification/gate.sh output, review/VERDICT.md frontmatter, and plan/stage-{stage}/ledger.md.\n"
            "Run: bin/run gate -- verification/gate.sh run\n"
            "After gate.sh finishes: if ACCEPT, run `bin/run commit -- bin/turn commit` immediately; "
            "if REJECT, fill ONLY the `## DEFECTS` section of `review/VERDICT.md` (do NOT edit verification/ tests), "
            "then run `bin/run commit -- bin/turn commit` (with no --action)."
        )
        return task, "bin/run commit -- bin/turn commit"

    if case == "CRAFT_REVIEW":
        audit_raw = _read_head_file(repo, f"review/stage-{stage}/ui-audit.json")
        if not audit_raw:
            ap = os.path.join(repo, f"review/stage-{stage}/ui-audit.json")
            if os.path.isfile(ap):
                audit_raw = open(ap, encoding="utf-8", errors="replace").read()
        stage_files = sorted(
            p for p in _read_head_tree_files(repo, f"stage-{stage}/").keys()
            if "/vendor/" not in f"/{p}"
        )
        previews = _stage_previews(repo, stage)
        preview_line = (f"UI previews (open them with the read tool to see the page): {', '.join(previews)}"
                        if previews else "UI previews: none (CLI or non-HTML)")
        rel_summary_note = (
            f"If bin/release-check prints FAILURE_SUMMARIES, turn each into a POLISH item anchored to a REQ id or a specification section and a file:line in stage-{stage}/; "
            "never copy test names, test file paths or node ids into craft-review.md (the pre-commit hook refuses them)."
        )
        if (st or {}).get("craft_review") == "RECHECK":
            rel_line = (
                f"RECHECK (polish cap used): run `bin/run rel -- bin/release-check {stage}`; "
                f"approve only on fresh PASS, otherwise commit `--action CRAFT_APPROVED --reason NO_PROGRESS`. "
                f"{rel_summary_note}\n"
            )
        else:
            rel_line = (
                f"Release check: run `bin/run rel -- bin/release-check {stage}` (while it prints RUNNING, wait/re-run the same command; "
                f"if OVERSHOOT: true or FAIL, request CRAFT_POLISH; if UNAVAILABLE without kickoff package, continue code/UX audit). "
                f"{rel_summary_note}\n"
            )
        task = (
            f"Audit stage-{stage}/ (functional gate PASSED; last accepted {st.get('last_accepted_sha', '')[:12]})\n"
            f"{SHELL_BUDGET_RULE}\n"
            f"Ledger: plan/stage-{stage}/ledger.md\n"
            f"Stage source files ({len(stage_files)}): {', '.join(stage_files[:20])}\n"
            f"{preview_line}\n"
            f"UI audit JSON (review/stage-{stage}/ui-audit.json):\n{(audit_raw or 'none (CLI or non-HTML)')[:1200]}\n"
            f"{rel_line}"
            f"Write review/stage-{stage}/craft-review.md (VERDICT: APPROVED or POLISH + 1-5 concrete file:line items).\n"
            f"Negative-space check: compare stage-{stage}/ with the stage spec in the handoff and turn any "
            "normative rule it misses into a POLISH change.\n"
            "Verify 375px mobile overflow=0, data-testid fidelity to ledger.md, fidelity of status codes, error shapes and storage behaviour to the specification files, and <300 LOC modular hygiene. "
            "Approve immediately if strong; request CRAFT_POLISH (max 1 cycle) only for concrete UX/security/modularity wins strictly compatible with ledger.md (never request unrequested future-stage features)."
        )
        return task, "bin/run commit -- bin/turn commit --action CRAFT_APPROVED (or --action CRAFT_POLISH)"

    if case in ("ESCALATE", "BLOCKED"):
        rev_raw = _read_head_file(repo, f"review/stage-{stage}/state.json")
        rev_st = json.loads(rev_raw) if rev_raw else {}
        verdicts = (rev_st.get("verdicts") or [])[-2:]
        sig = (rev_st.get("signatures") or {}).get(wo)
        note = extra.get("note") or "none"
        task = (
            f"Trigger: {case}   Reason: {extra.get('reason')}\n"
            f"{SHELL_BUDGET_RULE}\n"
            f"Budget: interventions {st.get('interventions', 0)}/{st.get('icap', 5)}, "
            f"repairs {rev_st.get('repairs_sent', 0)}/{rev_st.get('cap', 6)}\n"
            f"Last verdicts: {', '.join(verdicts) or 'none'}\n"
            f"Signature: {json.dumps(sig) if sig else 'none'}\n"
            f"{_failing_tests_map(_latest_lineage_receipts(repo, stage, wo), parsed_ledger, stage)}"
            f"Builder/verifier note: {note}\n"
            "Allowed plan fixes (pick exactly ONE):\n"
            f"  1. Re-slice: replace {wo} in plan/stage-{stage}/wo.md with 1-3 rows <base>.r<i>a/b/c\n"
            f"  2. Clarify: edit REQ rows in plan/stage-{stage}/ledger.md only (a BASELINE row set to CHANGED joins the "
            "child WO and gets new tests; set to REMOVED it leaves the scope)\n"
            "  3. Retest: no file edits, run bin/run commit -- bin/turn commit --retest REQ-a,REQ-b "
            "(only REQs whose tests failed above, when those tests are wrong)"
        )
        return task, "bin/run commit -- bin/turn commit"

    raise RefusedError(f"unsupported case {case}")


def _malformed_baton_locate(repo: str, seat: str, msg: dict, stages: dict[int, dict], events: list[dict], answered: dict[str, dict]) -> tuple[str, dict]:
    if not stages:
        pkey = f"S1/PROTO-{inbox.proto_hash(msg)}/A1/PROTOCOL"
        outbox.set_slot(seat, pkey, "NO_REPLY")
        return _format_no_reply("malformed message and no stage exists"), {"key": pkey, "mode": "NO_REPLY"}

    latest_n = max(stages)
    st = stages[latest_n]
    cur = st.get("current")
    baton = None
    for ev in events:
        if ev["out_stage"] == latest_n and ev["out_wo"] == cur:
            is_term_unconf = ev["out_action"] in TERMINAL_ACTIONS and not outbox.is_confirmed("lead-architect", ev["sha"])
            is_unanswered = ev["out_key"] not in answered
            if is_term_unconf or is_unanswered:
                baton = ev
                break

    pkey = f"S{latest_n}/PROTO-{inbox.proto_hash(msg)}/A1/PROTOCOL"
    if not baton:
        outbox.set_slot(seat, pkey, "NO_REPLY")
        return _format_no_reply("malformed message and no active baton"), {"key": pkey, "mode": "NO_REPLY"}

    to = route_for(baton["out_action"], st.get("dispatch_author"))
    if baton["out_action"] in TERMINAL_ACTIONS and seat != "lead-architect":
        to = "@lead-architect"

    if route_seat_name(to) == seat:
        synth_hdr = {
            "stage": baton["out_stage"],
            "wo": baton["out_wo"],
            "attempt": baton["out_attempt"],
            "commit_sha": baton["sha"],
            "artifacts": baton["out_artifacts"],
            "action": baton["out_action"],
            "reason": baton["out_reason"],
            "via": None,
            "key": baton["out_key"],
            "tag": "B",
        }
        return _process_valid_header(repo, seat, msg, synth_hdr, stages, events, answered)

    nudged = read_json(_nudged_path(), {}) or {}
    nudge_key = f"{seat}:{baton['out_key']}"
    if nudge_key not in nudged:
        nudged[nudge_key] = time.time()
        write_json(_nudged_path(), nudged)
        target, text = _event_to_message(baton, to=to, via=f"NUDGE {baton['sha'][:7]}", repo=repo)
        outbox.set_slot(seat, pkey, "SEND", to=target, message=text, commit=None)
        return _format_send(target, text), {"key": pkey, "mode": "SEND", "to": target}

    if st["status"] != "OPEN":
        outbox.set_slot(seat, pkey, "NO_REPLY")
        return _format_no_reply("malformed message after nudge on closed stage"), {"key": pkey, "mode": "NO_REPLY"}

    if pkey in answered:
        ev = answered[pkey]
        if ev["author"] == seat and not outbox.is_confirmed(seat, ev["sha"]):
            target, text = _event_to_message(ev, via=f"REPLAY {ev['sha'][:7]}", repo=repo)
            outbox.set_slot(seat, pkey, "SEND", to=target, message=text, commit=ev["sha"])
            return _format_send(target, text), {"key": pkey, "mode": "SEND", "commit": ev["sha"]}
        outbox.set_slot(seat, pkey, "NO_REPLY")
        return _format_no_reply("PROTOCOL key already answered"), {"key": pkey, "mode": "NO_REPLY"}

    if seat == "lead-architect":
        sha, target, text = _auto_protocol_reissue(repo, st, events, pkey, "P", "PROTOCOL recovery")
        return _format_send(target, text), {"key": pkey, "mode": "SEND", "commit": sha}

    out_action = "BLOCKED" if seat == "core-builder" else "ESCALATE"
    cur_k = _max_attempt_for_wo(events, latest_n, cur)
    sha, target, text = _commit_event(
        repo=repo,
        seat=seat,
        in_key=pkey,
        in_tag="P",
        out_stage=latest_n,
        out_wo=cur,
        out_attempt=cur_k,
        out_action=out_action,
        out_reason="PROTOCOL",
        to="@lead-architect",
        paths=[],
        summary_lines=[f"Malformed baton after nudge; reporting PROTOCOL on {cur}"],
        empty=True,
    )
    return _format_send(target, text), {"key": pkey, "mode": "SEND", "commit": sha}


def _process_valid_header(
    repo: str,
    seat: str,
    msg: dict,
    hdr: dict,
    stages: dict[int, dict],
    events: list[dict],
    answered: dict[str, dict],
) -> tuple[str, dict]:
    prev_turn = read_json(_turn_path(seat), {}) or {}
    key = hdr["key"]
    msg_id = msg.get("message_id", "")

    if key in answered:
        ev = answered[key]
        if ev["author"] == seat and not outbox.is_confirmed(seat, ev["sha"]):
            via = None if (prev_turn.get("message_id") == msg_id and prev_turn.get("commit") == ev["sha"]) else f"REPLAY {ev['sha'][:7]}"
            target, text = _event_to_message(ev, via=via, repo=repo)
            outbox.set_slot(seat, key, "SEND", to=target, message=text, commit=ev["sha"])
            return _format_send(target, text), {"key": key, "mode": "SEND", "commit": ev["sha"], "message_id": msg_id}
        outbox.set_slot(seat, key, "NO_REPLY")
        return _format_no_reply(f"KEY {key} already answered"), {"key": key, "mode": "NO_REPLY", "message_id": msg_id}

    st = stages.get(hdr["stage"])
    if hdr["action"] in TERMINAL_ACTIONS and st and hdr["wo"] == st.get("current"):
        term_ev = next((e for e in events if e["sha"] == hdr["commit_sha"]), None)
        term_sha = term_ev["sha"] if term_ev else hdr["commit_sha"]
        if outbox.is_confirmed("lead-architect", term_sha):
            outbox.set_slot(seat, key, "NO_REPLY")
            return _format_no_reply("terminal message already confirmed"), {"key": key, "mode": "NO_REPLY", "message_id": msg_id}
        if seat == "lead-architect":
            target = route_for(hdr["action"], st.get("dispatch_author"))
            if term_ev:
                target, text = _event_to_message(term_ev, to=target, repo=repo)
            else:
                text = format_message(target, hdr["stage"], hdr["wo"], 1, term_sha, hdr["artifacts"], hdr["action"], hdr["reason"], ["Terminal stage notice"])
            outbox.set_slot(seat, key, "SEND", to=target, message=text, commit=term_sha)
            return _format_send(target, text), {"key": key, "mode": "SEND", "commit": term_sha, "message_id": msg_id}
        text = format_message("@lead-architect", hdr["stage"], hdr["wo"], 1, term_sha, hdr["artifacts"], hdr["action"], hdr["reason"], ["Forwarding terminal notice to lead"], via=f"NOTE {term_sha[:7]}")
        outbox.set_slot(seat, key, "SEND", to="@lead-architect", message=text, commit=None)
        return _format_send("@lead-architect", text), {"key": key, "mode": "SEND", "message_id": msg_id}

    latest_n = max(stages) if stages else 0
    if st is None or st.get("status") != "OPEN" or hdr["stage"] != latest_n:
        outbox.set_slot(seat, key, "NO_REPLY")
        return _format_no_reply(f"stage {hdr['stage']} is not OPEN"), {"key": key, "mode": "NO_REPLY", "message_id": msg_id}

    if hdr["wo"] != st.get("current"):
        outbox.set_slot(seat, key, "NO_REPLY")
        return _format_no_reply(f"stale WO {hdr['wo']} != current {st.get('current')}"), {"key": key, "mode": "NO_REPLY", "message_id": msg_id}

    max_k = _max_attempt_for_wo(events, hdr["stage"], hdr["wo"])
    if hdr["attempt"] < max_k:
        outbox.set_slot(seat, key, "NO_REPLY")
        return _format_no_reply(f"stale attempt A{hdr['attempt']} < current A{max_k}"), {"key": key, "mode": "NO_REPLY", "message_id": msg_id}

    expected_to = route_for(hdr["action"], st.get("dispatch_author"))
    expected_seat = route_seat_name(expected_to)
    if expected_seat != seat:
        fwd_to = "@lead-architect" if (expected_seat is None and seat != "lead-architect") else expected_to
        text = format_message(
            to=fwd_to,
            stage=hdr["stage"],
            wo=hdr["wo"],
            attempt=hdr["attempt"],
            commit_sha=hdr["commit_sha"],
            artifacts=hdr["artifacts"],
            action=hdr["action"],
            reason=hdr["reason"],
            summary_lines=[f"Forwarded misrouted {hdr['action']} baton"],
            via=f"FORWARD {hdr['commit_sha'][:7]}",
        )
        outbox.set_slot(seat, key, "SEND", to=fwd_to, message=text, commit=None)
        return _format_send(fwd_to, text), {"key": key, "mode": "SEND", "message_id": msg_id}

    if seat == "lead-architect":
        auto = _handle_auto_lead(repo, st, events, hdr)
        if auto is not None:
            sha, target, text = auto
            return _format_send(target, text), {"key": key, "mode": "SEND", "commit": sha, "message_id": msg_id}

    is_new_key = prev_turn.get("key") != key
    if hdr["action"] == "BUILD" and hdr["attempt"] == 1 and is_new_key:
        policy = (st.get("wo", {}).get(hdr["wo"]) or {}).get("restore", "last_accepted")
        target_commit = None
        if policy == "keep":
            target_commit = _find_last_verify_builder_commit(events, st, hdr["stage"], hdr["wo"])
        if target_commit is None:
            target_commit = st.get("last_accepted_sha") or st.get("stage_init_sha")
        gitops.restore_dir(repo, f"stage-{hdr['stage']}", target_commit)
    elif is_new_key:
        _reset_seat_work(repo, seat, hdr["stage"])

    in_ev = next((e for e in events if e["sha"] == hdr["commit_sha"]), None)
    case = hdr["action"]
    task, next_cmd = _build_task_block(
        repo,
        case,
        hdr["stage"],
        st,
        hdr["wo"],
        hdr["attempt"],
        {"commit_sha": hdr["commit_sha"], "reason": hdr["reason"], "note": (in_ev or {}).get("note", "")},
    )
    outbox.set_slot(seat, key, "WORK_PENDING")
    turn_ctx = {
        "seat": seat,
        "key": key,
        "mode": "WORK",
        "case": case,
        "stage": hdr["stage"],
        "wo": hdr["wo"],
        "attempt": hdr["attempt"],
        "in_tag": hdr["tag"],
        "in_commit_sha": hdr["commit_sha"],
        "reason": hdr["reason"],
        "message_id": msg_id,
        "began": time.time(),
    }
    return _format_work(case, hdr["stage"], hdr["wo"], hdr["attempt"], task, next_cmd), turn_ctx


def cmd_begin(config_path: str | None = None, *, new_turn: bool = False) -> tuple[str, int]:
    with _use_config_path(config_path), _use_new_turn(new_turn):
        return _cmd_begin_impl()


def _cmd_begin_impl() -> tuple[str, int]:
    repo = _repo()
    seat = _seat()
    msg = inbox.read_inbox(seat)
    sender = msg.get("sender", "")
    msg_id = msg.get("message_id", "")
    body = msg.get("body", "")

    with gitops.repo_lock():
        procs.reset(seat)
        prev_turn = read_json(_turn_path(seat), {}) or {}
        stages = _head_stages(repo)
        events = _head_events(repo)
        answered = _answered_map(events)

        # V1.3.6 B2 T6 (A2-6.4): internal lead queue wake (body subset of posted room text)
        m_qw = re.fullmatch(r"queue-stage-(\d+)", str(msg_id or ""))
        if (
            seat == "lead-architect"
            and is_seat_sender(sender)
            and route_seat_name(sender) == "lead-architect"
            and m_qw
            and body.strip().startswith("Queue: next stage-")
        ):
            next_n = int(m_qw.group(1))
            dkey = make_key(next_n, "PLAN", 1, "DISPATCH")
            if next_n in stages or dkey in answered:
                outbox.set_slot(seat, dkey, "NO_REPLY")
                _record_turn(seat, {"seat": seat, "key": dkey, "mode": "NO_REPLY", "message_id": msg_id, "began": time.time()})
                return _format_no_reply(f"already opened stage {next_n} ({dkey})"), 0
            is_reopen = (
                prev_turn.get("key") == dkey
                and bool(prev_turn.get("queue_opened"))
                and prev_turn.get("mode") == "WORK"
            )
            prev_st = stages.get(next_n - 1)
            q_list = list((prev_st or {}).get("spec_queue") or [])
            if not prev_st or prev_st.get("status") not in ("DONE", "BLOCKED") or not q_list or q_list[0].get("stage") != next_n:
                outbox.set_slot(seat, dkey, "NO_REPLY")
                _record_turn(seat, {"seat": seat, "key": dkey, "mode": "NO_REPLY", "message_id": msg_id, "began": time.time()})
                return _format_no_reply(f"queue not ready for stage {next_n}"), 0
            if prev_st.get("status") == "BLOCKED":
                rc_doc = read_json(os.path.join(state_dir(), "receipts", f"{next_n - 1}-release-check.json"), {}) or {}
                cs = rc_doc.get("claimed_stage")
                if not (isinstance(cs, int) and not isinstance(cs, bool) and cs >= next_n - 1):
                    outbox.set_slot(seat, dkey, "NO_REPLY")
                    _record_turn(seat, {"seat": seat, "key": dkey, "mode": "NO_REPLY", "message_id": msg_id, "began": time.time()})
                    return _format_no_reply(f"stage {next_n - 1} blocked and not claimed"), 0
            head_q = q_list[0]
            roots = _kickoff_roots()
            eval_text = None
            eval_info = None
            mat_blobs = None
            mat_summary = None
            try:
                st_now = specfile.stat_spec(head_q["path"], roots)
                if st_now["bytes"] != head_q.get("bytes") or st_now["mtime_ns"] != head_q.get("mtime_ns"):
                    raise specfile.SpecFileError("spec changed since queue")
                dispatch_raw, spec_info = specfile.load(head_q["path"], roots)
                eval_text, eval_info = _check_queued_evaluator(next_n - 1, prev_st, head_q, roots)
                if head_q.get("has_materials"):
                    mat_meta = materials.read_meta(state_dir())
                    if mat_meta is None:
                        raise materials.MaterialsError("materials_changed")
                    mat_blobs = materials.load_verified_stage(mat_meta, next_n, roots)
                    if mat_blobs is not None:
                        st_m = materials.stage_meta(mat_meta, next_n)
                        mat_summary = {"files": len(mat_blobs), "sha256": st_m["sha256"]}
            except specfile.SpecFileError as exc:
                outbox.set_slot(seat, dkey, "NO_REPLY")
                _record_turn(seat, {"seat": seat, "key": dkey, "mode": "NO_REPLY", "message_id": msg_id, "began": time.time()})
                _log_spec_file(f"REFUSED stage={next_n} message={msg_id} reason={exc}")
                return _format_no_reply(f"SPEC_FILE refused: {exc}"), 0
            except materials.MaterialsError:
                outbox.set_slot(seat, dkey, "NO_REPLY")
                _record_turn(seat, {"seat": seat, "key": dkey, "mode": "NO_REPLY", "message_id": msg_id, "began": time.time()})
                _log_spec_file(f"REFUSED stage={next_n} message={msg_id} reason=materials changed since queue")
                return _format_no_reply("materials changed since queue"), 0
            if eval_text is not None and eval_info is not None:
                _materialize_evaluator(next_n, eval_text)
            dtag = inbox.dispatch_tag(dispatch_raw)
            disp_path = inbox.save_dispatch(next_n, dispatch_raw)
            stage_init_sha = (
                prev_turn.get("stage_init_sha")
                if is_reopen and prev_turn.get("stage_init_sha")
                else (gitops.stage_init(repo, next_n) if next_n > 1 else None)
            )
            if not is_reopen and prev_turn.get("key") != dkey:
                _reset_seat_work(repo, seat, next_n)
            disp_text = _dispatch_text(dispatch_raw, exact=True)
            _write_repo_file(repo, f"plan/stage-{next_n}/dispatch.md", disp_text)
            if mat_blobs is not None:
                materials.materialize_stage(repo, next_n, mat_blobs)
            spec_info["redacted"] = disp_text != dispatch_raw
            _log_spec_file(
                f"MATERIALIZED stage={next_n} path={spec_info['path']} bytes={spec_info['bytes']} "
                f"sha256={spec_info['sha256']} redacted={spec_info['redacted']}"
            )
            task, next_cmd = _build_task_block(
                repo, "DISPATCH", next_n, None, "PLAN", 1,
                {"dispatch_path": disp_path, "dispatch_body": disp_text.rstrip("\n"), "dispatch_source": spec_info},
            )
            outbox.set_slot(seat, dkey, "WORK_PENDING")
            orig_author = str(prev_st.get("dispatch_author") or "@lead-architect")
            _record_turn(seat, {
                "seat": seat,
                "key": dkey,
                "mode": "WORK",
                "case": "DISPATCH",
                "stage": next_n,
                "wo": "PLAN",
                "attempt": 1,
                "in_tag": dtag,
                "dispatch_author": orig_author,
                "dispatch_tag": dtag,
                "dispatch_message_id": msg_id,
                "dispatch_source": spec_info,
                "evaluator": eval_info,
                "materials": mat_summary,
                "spec_queue": q_list[1:],
                "queue_run": True,
                "queue_opened": True,
                "stage_opened_at": (
                    prev_turn.get("stage_opened_at")
                    if is_reopen and prev_turn.get("stage_opened_at") is not None
                    else round(time.time(), 3)
                ),
                "stage_init_sha": stage_init_sha,
                "message_id": msg_id,
                "began": time.time(),
            })
            return _format_work("DISPATCH", next_n, "PLAN", 1, task, next_cmd), 0

        if not is_seat_sender(sender):
            if seat != "lead-architect":
                key = f"S{max(stages) if stages else 1}/PROTO-{inbox.proto_hash(msg)}/A1/PROTOCOL"
                outbox.set_slot(seat, key, "NO_REPLY")
                _record_turn(seat, {"seat": seat, "key": key, "mode": "NO_REPLY", "message_id": msg_id, "began": time.time()})
                return _format_no_reply("only lead-architect accepts human dispatches"), 0

            dtag = inbox.dispatch_tag(body)
            latest_n = max(stages) if stages else 0
            latest_st = stages.get(latest_n)

            matched_stage = None
            for sn, sst in stages.items():
                if msg_id and sst.get("dispatch_message_id") == msg_id:
                    matched_stage = sn
                    break
            if matched_stage is None and latest_st and latest_st.get("status") == "OPEN" and latest_st.get("dispatch_tag") == dtag:
                matched_stage = latest_n

            if matched_stage is not None:
                dkey = make_key(matched_stage, "PLAN", 1, "DISPATCH")
                ev = answered.get(dkey)
                if ev and ev["author"] == seat and not outbox.is_confirmed(seat, ev["sha"]):
                    via = None if (prev_turn.get("message_id") == msg_id and prev_turn.get("commit") == ev["sha"]) else f"REPLAY {ev['sha'][:7]}"
                    target, text = _event_to_message(ev, via=via, repo=repo)
                    outbox.set_slot(seat, dkey, "SEND", to=target, message=text, commit=ev["sha"])
                    _record_turn(seat, {"seat": seat, "key": dkey, "mode": "SEND", "commit": ev["sha"], "message_id": msg_id, "began": time.time()})
                    return _format_send(target, text), 0
                outbox.set_slot(seat, dkey, "NO_REPLY")
                _record_turn(seat, {"seat": seat, "key": dkey, "mode": "NO_REPLY", "message_id": msg_id, "began": time.time()})
                return _format_no_reply(f"dispatch {dkey} already answered"), 0

            # V1.3.6 B2 T6 (A2-6.4): refuse 2nd human dispatch while a spec queue is active.
            if _is_queue_active(stages, events):
                qkey = make_key(latest_n or 1, "PLAN", 1, "DISPATCH")
                outbox.set_slot(seat, qkey, "NO_REPLY")
                _record_turn(seat, {"seat": seat, "key": qkey, "mode": "NO_REPLY", "message_id": msg_id, "began": time.time()})
                return _format_no_reply("queue active"), 0

            if latest_n == 0 or (latest_st and latest_st.get("status") in ("DONE", "BLOCKED")):
                n = latest_n + 1
                dkey = make_key(n, "PLAN", 1, "DISPATCH")
                if dkey in answered:
                    ev = answered[dkey]
                    if ev["author"] == seat and not outbox.is_confirmed(seat, ev["sha"]):
                        target, text = _event_to_message(ev, via=f"REPLAY {ev['sha'][:7]}", repo=repo)
                        outbox.set_slot(seat, dkey, "SEND", to=target, message=text, commit=ev["sha"])
                        _record_turn(seat, {"seat": seat, "key": dkey, "mode": "SEND", "commit": ev["sha"], "message_id": msg_id, "began": time.time()})
                        return _format_send(target, text), 0
                    outbox.set_slot(seat, dkey, "NO_REPLY")
                    _record_turn(seat, {"seat": seat, "key": dkey, "mode": "NO_REPLY", "message_id": msg_id, "began": time.time()})
                    return _format_no_reply(f"dispatch {dkey} already answered"), 0

                # V1.3.4 T8 + V1.3.6 B2 T6 + B3 T12: `SPEC_FILE:` (1..8) + optional `EVALUATOR:` (0..1),
                # validated completely before any side effect.
                spec_info = None
                eval_text = None
                eval_info = None
                mat_meta = None
                mat_blobs = None
                mat_summary = None
                spec_queue: list[dict] = []
                try:
                    directives = specfile.parse_dispatch(body)
                    spec_paths = directives["spec_paths"]
                    eval_path = directives["evaluator_path"]
                    mat_dir = directives["materials_dir"]
                    mat_manifest = directives["materials_manifest"]
                    if spec_paths:
                        roots = _kickoff_roots()
                        seen_real: set[str] = set()
                        for sp in spec_paths:
                            rp = os.path.realpath(sp)
                            if rp in seen_real:
                                raise specfile.SpecFileError(f"duplicate SPEC_FILE realpath: {sp}")
                            seen_real.add(rp)
                        queued_stats = [specfile.stat_spec(sp, roots) for sp in spec_paths[1:]]
                        dispatch_raw, spec_info = specfile.load(spec_paths[0], roots)
                        if eval_path:
                            eval_text, eval_info = specfile.load(eval_path, roots)
                        if mat_dir:
                            mat_meta = materials.validate_dispatch_materials(mat_dir, mat_manifest, roots)
                            mat_blobs = materials.load_verified_stage(mat_meta, n, roots)
                            if mat_blobs is not None:
                                st_m = materials.stage_meta(mat_meta, n)
                                mat_summary = {"files": len(mat_blobs), "sha256": st_m["sha256"]}
                        pub_ev = (
                            {
                                "file": os.path.basename(eval_info["path"]),
                                "bytes": eval_info["bytes"],
                                "sha256": eval_info["sha256"],
                            }
                            if eval_info is not None
                            else None
                        )
                        spec_queue = [
                            {
                                "stage": n + idx,
                                "path": st_q["path"],
                                "bytes": st_q["bytes"],
                                "mtime_ns": st_q["mtime_ns"],
                                **({"evaluator": dict(pub_ev)} if pub_ev is not None else {}),
                                **({"has_materials": True} if mat_meta is not None else {}),
                            }
                            for idx, st_q in enumerate(queued_stats, start=1)
                        ]
                except specfile.SpecFileError as exc:
                    rkey = f"S{n}/SPECFILE-{dtag[1:]}/A1/PROTOCOL"
                    outbox.set_slot(seat, rkey, "NO_REPLY")
                    _record_turn(seat, {"seat": seat, "key": rkey, "mode": "NO_REPLY", "message_id": msg_id, "began": time.time()})
                    _log_spec_file(f"REFUSED stage={n} message={msg_id} reason={exc}")
                    return _format_no_reply(f"SPEC_FILE refused: {exc}"), 0
                except materials.MaterialsError as exc:
                    rkey = f"S{n}/SPECFILE-{dtag[1:]}/A1/PROTOCOL"
                    outbox.set_slot(seat, rkey, "NO_REPLY")
                    _record_turn(seat, {"seat": seat, "key": rkey, "mode": "NO_REPLY", "message_id": msg_id, "began": time.time()})
                    _log_spec_file(f"REFUSED stage={n} message={msg_id} reason=MATERIALS invalid: {exc.code}")
                    return _format_no_reply(f"MATERIALS invalid: {exc.code}"), 0
                if spec_info is None:
                    dispatch_raw = body
                if eval_text is not None and eval_info is not None:
                    _materialize_evaluator(n, eval_text)
                if mat_meta is not None:
                    materials.write_meta(state_dir(), mat_meta)
                elif n == 1:
                    materials.remove_meta(state_dir())
                else:
                    old_meta = materials.read_meta(state_dir())
                    if isinstance(old_meta, dict) and isinstance(old_meta.get("stages"), dict) and str(n) in old_meta["stages"]:
                        old_meta["stages"].pop(str(n), None)
                        materials.write_meta(state_dir(), old_meta)
                disp_path = inbox.save_dispatch(n, dispatch_raw)
                stage_init_sha = gitops.stage_init(repo, n) if n > 1 else None
                if prev_turn.get("key") != dkey:
                    _reset_seat_work(repo, seat, n)
                disp_text = _dispatch_text(dispatch_raw, exact=spec_info is not None)
                _write_repo_file(repo, f"plan/stage-{n}/dispatch.md", disp_text)
                if mat_blobs is not None:
                    materials.materialize_stage(repo, n, mat_blobs)
                if spec_info is not None:
                    spec_info["redacted"] = disp_text != dispatch_raw
                    _log_spec_file(f"MATERIALIZED stage={n} path={spec_info['path']} bytes={spec_info['bytes']} "
                                   f"sha256={spec_info['sha256']} redacted={spec_info['redacted']}")
                for qent in spec_queue:
                    _log_spec_file(f"QUEUED stage={qent['stage']} path={qent['path']} bytes={qent['bytes']}")
                task, next_cmd = _build_task_block(
                    repo, "DISPATCH", n, None, "PLAN", 1,
                    {"dispatch_path": disp_path, "dispatch_body": disp_text.rstrip("\n"), "dispatch_source": spec_info},
                )
                outbox.set_slot(seat, dkey, "WORK_PENDING")
                author = sender if sender.startswith("@") else f"@{sender}"
                _record_turn(seat, {
                    "seat": seat,
                    "key": dkey,
                    "mode": "WORK",
                    "case": "DISPATCH",
                    "stage": n,
                    "wo": "PLAN",
                    "attempt": 1,
                    "in_tag": dtag,
                    "dispatch_author": author,
                    "dispatch_tag": dtag,
                    "dispatch_message_id": msg_id,
                    "dispatch_source": spec_info,
                    "evaluator": eval_info,
                    "materials": mat_summary,
                    "spec_queue": spec_queue,
                    "queue_run": bool(spec_queue),
                    "stage_opened_at": round(time.time(), 3),
                    "stage_init_sha": stage_init_sha,
                    "message_id": msg_id,
                    "began": time.time(),
                })
                return _format_work("DISPATCH", n, "PLAN", 1, task, next_cmd), 0

            dkey = make_key(latest_n, "PLAN", 1, "DISPATCH")
            outbox.set_slot(seat, dkey, "NO_REPLY")
            _record_turn(seat, {"seat": seat, "key": dkey, "mode": "NO_REPLY", "message_id": msg_id, "began": time.time()})
            return _format_no_reply(f"stage {latest_n} is OPEN; no mid-stage steering"), 0

        hdr = parse_header(body)
        if hdr is None or not _is_ancestor(repo, hdr["commit_sha"]):
            out_text, tctx = _malformed_baton_locate(repo, seat, msg, stages, events, answered)
            tctx.update({"seat": seat, "message_id": msg_id, "began": time.time()})
            _record_turn(seat, tctx)
            return out_text, 0

        out_text, tctx = _process_valid_header(repo, seat, msg, hdr, stages, events, answered)
        tctx.update({"seat": seat, "message_id": msg_id, "began": time.time()})
        _record_turn(seat, tctx)
        return out_text, 0


def _cumulative_last_changed_stage(repo: str, stage: int, cur_ledger: dict | None = None) -> dict[str, int]:
    last_changed: dict[str, int] = {}
    for s in range(2, stage + 1):
        parsed_l = cur_ledger if (s == stage and cur_ledger is not None) else None
        if parsed_l is None:
            raw_l = _read_head_file(repo, f"plan/stage-{s}/ledger.md")
            if raw_l:
                parsed_l, _ = parse_ledger(raw_l)
        if not parsed_l:
            continue
        for rid, rinfo in (parsed_l.get("reqs") or {}).items():
            if rinfo.get("status") in ("CHANGED", "REMOVED"):      # V1.3.4 T10: REMOVED supersedes too
                last_changed[rid] = s
    return last_changed


def _sla_dec_dotted(node) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _sla_fn_qualifies(fn: ast.FunctionDef) -> bool:
    if not fn.name.startswith("test_"):
        return False
    decs = [_sla_dec_dotted(d) for d in fn.decorator_list]
    if "pytest.mark.sla" not in decs:
        return False
    if any(d in ("pytest.mark.skip", "pytest.mark.skipif", "pytest.mark.xfail") for d in decs):
        return False
    for node in ast.walk(fn):
        if isinstance(node, ast.Assert):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "assert_sla":
            return True
    return False


def has_active_sla_test(files: dict[str, str]) -> bool:
    for _rel, src in sorted(files.items()):
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and _sla_fn_qualifies(node):
                return True
            if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                if any(isinstance(m, ast.FunctionDef) and _sla_fn_qualifies(m) for m in node.body):
                    return True
    return False


def sla_union_sources(repo: str, n: int, wt_py: dict[str, str]) -> dict[str, str]:
    """Stage-n worktree tests plus HEAD tests of stages 1..n-1 (the set gate.sh runs cumulatively)."""
    union_py: dict[str, str] = dict(wt_py)
    for s_prev in range(1, n):
        for p_rel, p_bytes in _read_head_tree_files(repo, f"verification/stage-{s_prev}/").items():
            if p_rel.endswith(".py"):
                union_py[p_rel] = p_bytes.decode("utf-8", errors="replace")
    return union_py


def sla_test_rule_applies(interface: str, request_limit, wo: str) -> bool:
    return interface == "http" and request_limit is not None and not wo.startswith("TESTS.r")


def _check_verifier_req_coverage(
    repo: str,
    stage: int,
    listed_reqs: list[str],
    py_sources: dict[str, str],
    parsed_ledger: dict | None = None,
) -> list[str]:
    inv, inv_errs = guards.test_inventory(py_sources)
    if inv_errs:
        return inv_errs
    covered: set[str] = set()
    for reqs, n_asserts, skipped in inv.values():
        if not skipped and n_asserts > 0:
            covered.update(reqs)
    missing = [r for r in listed_reqs if r not in covered]
    if missing:
        return [f"missing collected tests for REQs: {', '.join(missing)}"]
    if stage >= 2 and parsed_ledger:
        last_changed = _cumulative_last_changed_stage(repo, stage, parsed_ledger)
        base_reqs = [
            rid for rid in (parsed_ledger.get("req_order") or [])
            if parsed_ledger["reqs"][rid]["status"] == "BASELINE"
        ]
        if base_reqs:
            cum_covered: set[str] = set()
            for s in range(1, stage + 1):
                if s == stage:
                    s_inv = inv
                else:
                    raw_files = _read_head_tree_files(repo, f"verification/stage-{s}/")
                    s_py = {k: v.decode("utf-8", errors="replace") for k, v in raw_files.items() if k.endswith(".py")}
                    if not s_py:
                        continue
                    s_inv, s_errs = guards.test_inventory(s_py)
                    if s_errs:
                        continue
                for reqs, n_asserts, skipped in s_inv.values():
                    if skipped or n_asserts <= 0:
                        continue
                    if any(r in last_changed and s < last_changed[r] for r in reqs):
                        continue
                    cum_covered.update(reqs)
            missing_base = [r for r in base_reqs if r not in cum_covered]
            if missing_base:
                return [
                    f"missing active collected tests for BASELINE REQs after CHANGED-REQ superseding (add coverage in verification/stage-{stage}/): {', '.join(missing_base)}"
                ]
    return []


PLAYWRIGHT_VOID_METHODS = frozenset({
    "wait_for_load_state",
    "wait_for_url",
    "click",
    "dblclick",
    "fill",
    "press",
    "check",
    "uncheck",
    "hover",
    "focus",
    "set_content",
    "set_viewport_size",
})


def _is_len_subscript(expr: ast.AST) -> bool:
    return (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Name)
        and expr.func.id == "len"
        and len(expr.args) == 1
        and isinstance(expr.args[0], ast.Subscript)
    )


_BUILTIN_NAMES = frozenset(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__", "__loader__",
                                              "__package__", "__builtins__", "__path__"}


def _undefined_names(tree: ast.AST) -> list[tuple[str, int]]:
    """V1.3.4 T13: names a test module loads but never binds anywhere (import, def, class, argument,
    assignment, except/with/for/match target, global) and that are not builtins: a NameError when
    the test runs. Scope-insensitive on purpose (no false positives from scoping rules); a star
    import disables the check; annotations are skipped (they may be postponed)."""
    bound: set[str] = set()
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.name == "*":
                    return []
                bound.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
            for ann in ([node.returns] if not isinstance(node, ast.ClassDef) else []):
                if ann is not None:
                    skip.update(id(n) for n in ast.walk(ann))
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
            if node.annotation is not None:
                skip.update(id(n) for n in ast.walk(node.annotation))
        elif isinstance(node, ast.AnnAssign):
            skip.update(id(n) for n in ast.walk(node.annotation))
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound.update(node.names)
        elif type(node).__name__ in ("MatchAs", "MatchStar") and getattr(node, "name", None):
            bound.add(node.name)
        elif type(node).__name__ == "MatchMapping" and getattr(node, "rest", None):
            bound.add(node.rest)
    loads = sorted(((node.lineno, node.col_offset, node.id) for node in ast.walk(tree)
                    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and id(node) not in skip
                    and node.id not in bound and node.id not in _BUILTIN_NAMES))
    out: list[tuple[str, int]] = []
    seen: set[str] = set()
    for lineno, _col, name in loads:
        if name not in seen:
            seen.add(name)
            out.append((name, lineno))
    return out


_SAFE_ARITY_DECOS = frozenset({"staticmethod", "classmethod", "lru_cache", "cache"})


def _arity_deco_name(d: ast.AST) -> str:
    if isinstance(d, ast.Call):
        d = d.func
    if isinstance(d, ast.Attribute):
        return d.attr
    if isinstance(d, ast.Name):
        return d.id
    return "?"


def _arity_bound_in(fn: ast.AST) -> set[str]:
    """Return local names bound in a FunctionDef / AsyncFunctionDef / Lambda scope."""
    names: set[str] = set()
    a = getattr(fn, "args", None)
    if a is not None:
        for p in a.posonlyargs + a.args + a.kwonlyargs:
            names.add(p.arg)
        if a.vararg:
            names.add(a.vararg.arg)
        if a.kwarg:
            names.add(a.kwarg.arg)
    body = fn.body if isinstance(fn.body, list) else [fn.body]
    stack = list(body)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
            continue  # nested scope: its own bindings do not leak outward
        if isinstance(n, ast.Lambda):
            continue
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            names.add(n.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for al in n.names:
                names.add((al.asname or al.name).split(".")[0])
        elif isinstance(n, ast.ExceptHandler) and n.name:
            names.add(n.name)
        elif isinstance(n, ast.Global):
            names.difference_update(n.names)
        stack.extend(ast.iter_child_nodes(n))
    return names


def check_local_call_arity(src: str, rel: str = "<test>", tree: ast.AST | None = None) -> list[str]:
    """V1.3.6 T3 + B1.1 FIX-2: Scope-aware static call-arity check for top-level helpers.
    Conservatively skips tainted names (reassigned, imported, class, non-safe decorator incl.
    @pytest.fixture, global), names shadowed in any enclosing function/lambda/comprehension
    scope, posonly-as-keyword when callee accepts **kwargs, and calls with *args/**kwargs."""
    if tree is None:
        tree = ast.parse(src, filename=rel)
    defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    tainted: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if any(_arity_deco_name(d) not in _SAFE_ARITY_DECOS for d in node.decorator_list):
                tainted.add(node.name)
            defs[node.name] = node  # last top-level def wins
        elif isinstance(node, ast.ClassDef):
            tainted.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for al in node.names:
                tainted.add((al.asname or al.name).split(".")[0])
        else:
            for n in ast.walk(node):
                if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                    tainted.add(n.id)
    for n in ast.walk(tree):
        if isinstance(n, ast.Global):
            tainted.update(n.names)

    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    scope_cache: dict[ast.AST, set[str]] = {}

    def _shadowed(call_node: ast.AST, name: str) -> bool:
        p = parents.get(call_node)
        while p is not None:
            if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                if p not in scope_cache:
                    scope_cache[p] = _arity_bound_in(p)
                if name in scope_cache[p]:
                    return True
            elif isinstance(p, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                for g in p.generators:
                    for t in ast.walk(g.target):
                        if isinstance(t, ast.Name) and t.id == name:
                            return True
            p = parents.get(p)
        return False

    out: list[str] = []
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)):
            continue
        name = call.func.id
        if name not in defs or name in tainted or _shadowed(call, name):
            continue
        if any(isinstance(arg, ast.Starred) for arg in call.args) or any(kw.arg is None for kw in call.keywords):
            continue
        fn = defs[name]
        a = fn.args
        pos = a.posonlyargs + a.args
        n_def = len(a.defaults)
        required_pos = [p.arg for p in pos[: len(pos) - n_def]]
        kwonly = {k.arg: d for k, d in zip(a.kwonlyargs, a.kw_defaults)}
        given_pos = len(call.args)
        given_kw = [k.arg for k in call.keywords]
        posnames = [p.arg for p in pos]
        posonly_names = [p.arg for p in a.posonlyargs]
        errs: list[str] = []
        if a.vararg is None and given_pos > len(pos):
            errs.append(f"takes {len(pos)} positional but {given_pos} given")
        for k in given_kw:
            if k in posonly_names and a.kwarg is None:
                errs.append(f"positional-only {k} passed as keyword")
            elif k in posonly_names:
                continue
            elif k not in posnames and k not in kwonly and a.kwarg is None:
                errs.append(f"unexpected keyword {k}")
            elif k in posnames[:given_pos]:
                errs.append(f"multiple values for {k}")
        missing = [p for p in required_pos[given_pos:] if p not in given_kw]
        missing += [k for k, d in kwonly.items() if d is None and k not in given_kw]
        if missing:
            errs.append("missing " + ",".join(missing))
        if errs:
            out.append(f"{rel}:{call.lineno}: call to {name}() " + "; ".join(errs))
    return out


def _check_verifier_test_ast(
    wt_py: dict[str, str],
    interface: str = "",
    changed_reqs: set[str] | None = None,
    baseline_reqs: set[str] | None = None,
) -> list[str]:
    errs: list[str] = []
    for rel in sorted(wt_py):
        src = wt_py[rel]
        try:
            tree = ast.parse(src, filename=rel)
        except SyntaxError as exc:
            errs.append(f"{rel}:{exc.lineno or 0}: syntax error: {exc.msg}")
            continue
        for name, lineno in _undefined_names(tree):
            errs.append(f"{rel}:{lineno}: name '{name}' is never defined or imported (NameError when the test runs)")
        errs.extend(check_local_call_arity(src, rel, tree=tree))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "wait_for_function"):
                errs.append(
                    f"{rel}:{node.lineno}: page.wait_for_function always throws under the mandated CSP (no 'unsafe-eval'); "
                    "use page.wait_for_selector(...) or poll a locator's text_content()"
                )
            if isinstance(node, ast.Assert) and isinstance(node.test, ast.Call):
                func = node.test.func
                if isinstance(func, ast.Attribute) and func.attr in PLAYWRIGHT_VOID_METHODS:
                    errs.append(
                        f"{rel}:{node.lineno}: do not wrap {func.attr}() in assert (returns None and always fails)"
                    )
            if (
                interface == "http"
                and isinstance(node, ast.Assert)
                and isinstance(node.test, ast.Compare)
                and len(node.test.ops) == 1
                and isinstance(node.test.ops[0], ast.Eq)
                and len(node.test.comparators) == 1
            ):
                left, right = node.test.left, node.test.comparators[0]
                if (
                    (_is_len_subscript(left) and isinstance(right, ast.Constant) and right.value == 0)
                    or (_is_len_subscript(right) and isinstance(left, ast.Constant) and left.value == 0)
                ):
                    errs.append(
                        f"{rel}:{node.lineno}: do not assert empty global HTTP collection (len(...[...]) == 0) on a shared container; assert membership/exclusion of test-created IDs"
                    )
    if changed_reqs and baseline_reqs:
        inv, _ = guards.test_inventory(wt_py)
        for fn_id, (reqs, _, _) in inv.items():
            rset = set(reqs)
            if (rset & changed_reqs) and (rset & baseline_reqs):
                errs.append(
                    f"{fn_id}: do not combine CHANGED and BASELINE @pytest.mark.req on the same test function; split into separate test functions"
                )
    return errs


def _parse_commit_args(argv: list[str]) -> dict:
    out = {"action": None, "reason": None, "note": None, "retest": None}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--action", "--reason", "--note", "--retest"):
            if i + 1 >= len(argv):
                raise RefusedError(f"{a} requires a value")
            out[a[2:]] = argv[i + 1]
            i += 2
        else:
            raise RefusedError(f"unknown argument {a!r}")
    return out


def cmd_commit(argv: list[str]) -> tuple[str, int]:
    repo = _repo()
    seat = _seat()
    opts = _parse_commit_args(argv)

    with gitops.repo_lock():
        procs.reap(seat)
        turn = read_json(_turn_path(seat))
        if not turn or turn.get("mode") != "WORK":
            raise RefusedError("no active WORK turn — run bin/run begin -- bin/turn begin first")

        key = turn["key"]
        events = _head_events(repo)
        answered = _answered_map(events)
        if key in answered:
            ev = answered[key]
            target, text = _event_to_message(ev, repo=repo)
            outbox.set_slot(seat, key, "SEND", to=target, message=text, commit=ev["sha"])
            return _format_send(target, text), 0

        manifest_errs = verify_infra_manifest(repo, _manifest_path())
        if manifest_errs:
            raise RefusedError("infra manifest mismatch: " + "; ".join(manifest_errs))

        case = turn["case"]
        n = turn["stage"]
        wo = turn["wo"]
        k = turn["attempt"]
        in_tag = turn["in_tag"]
        stages = _head_stages(repo)
        st = stages.get(n)

        if case != "DISPATCH" and (not st or st.get("status") != "OPEN"):
            raise RefusedError(f"stage {n} is not OPEN")

        if seat == "lead-architect" and case == "DISPATCH":
            ledger_rel = f"plan/stage-{n}/ledger.md"
            wo_rel = f"plan/stage-{n}/wo.md"
            ledger_full = os.path.join(repo, ledger_rel)
            wo_full = os.path.join(repo, wo_rel)
            if not os.path.isfile(ledger_full) or not os.path.isfile(wo_full):
                raise RefusedError(f"missing {ledger_rel} or {wo_rel} — write both files before commit")
            ledger_text = open(ledger_full, encoding="utf-8").read()
            ledger, l_errs = parse_ledger(ledger_text)
            if l_errs:
                raise RefusedError("; ".join(l_errs))
            wos, w_errs = parse_wo(
                open(wo_full, encoding="utf-8").read(),
                max_reqs=dfcfg.cfg_int(_config(), "max_reqs_per_wo"),
            )
            if w_errs:
                raise RefusedError("; ".join(w_errs))
            disp_src = os.path.join(state_dir(), "inbox", f"dispatch-stage-{n}.md")
            disp_rel = f"plan/stage-{n}/dispatch.md"
            disp_body = (_dispatch_text(open(disp_src, encoding="utf-8").read(), exact=bool(turn.get("dispatch_source")))
                         if os.path.isfile(disp_src) else "")
            # V1.3.4 T10: ids keep their lineage across stages, and REQs the dispatch does not
            # mention are carried forward as BASELINE rows by bin/turn, not by the model.
            live, seen = _prior_live_reqs(repo, n)
            lin_errs = validate_req_lineage(ledger, live, seen)
            if lin_errs:
                raise RefusedError("; ".join(lin_errs))
            carried = carry_forward_rows(ledger, live)
            if carried:
                ledger_text = ledger_text.rstrip("\n") + "\n" + CARRY_FORWARD_HEADER + "\n" + "\n".join(carried) + "\n"
                ledger, l_errs = parse_ledger(ledger_text)
                if l_errs:
                    raise RefusedError("; ".join(l_errs))
            v_errs = validate_dispatch_plan(ledger, wos, set(live), dispatch_body=disp_body)
            if v_errs:
                raise RefusedError("; ".join(v_errs))
            # V1.3.5: inherit prior stage HEALTH / INTERFACE when stage > 1 leaves them unspecified
            inherited_hdr = False
            if n > 1:
                prev_st_raw = _read_head_file(repo, f"plan/stage-{n - 1}/state.json")
                if prev_st_raw:
                    try:
                        prev_st = json.loads(prev_st_raw)
                    except ValueError:
                        prev_st = {}
                    for field, key_hdr in (("interface", "INTERFACE"), ("health", "HEALTH")):
                        prev_val = (prev_st.get(field) or "").strip()
                        if ledger.get(field) == "unspecified" and prev_val and prev_val != "unspecified":
                            ledger_text = re.sub(
                                rf"(?m)^{key_hdr}:\s*unspecified\s*$",
                                f"{key_hdr}: {prev_val}",
                                ledger_text,
                                count=1,
                            )
                            ledger[field] = prev_val
                            inherited_hdr = True
            if carried or inherited_hdr:
                _write_repo_file(repo, ledger_rel, ledger_text)
            _write_repo_file(repo, disp_rel, disp_body)
            # V1.3.4 T4: no gate.env; the gate and bin/preflight read the ledger (plan.resolve_interface).

            w_count = len(wos)
            wo_dict = {
                w["id"]: {
                    "reqs": w["reqs"],
                    "status": "PENDING",
                    "restore": "last_accepted",
                    "accepted_sha": None,
                    "parent": None,
                }
                for w in wos
            }
            new_state = {
                "schema": "df.plan/1.2",
                "stage": n,
                "status": "OPEN",
                "dispatch_author": turn["dispatch_author"],
                "dispatch_tag": turn["dispatch_tag"],
                "interface": ledger["interface"],
                "health": ledger["health"],
                "request_limit": ledger["request_limit"],
                "concurrency_limit": ledger["concurrency_limit"],
                "sla_probe_paths": ledger["sla_probe_paths"],
                "ui_paths": ledger["ui_paths"],
                "current": "TESTS",
                "n_wo_initial": w_count,
                "icap": max(ICAP_MIN, ICAP_PER_WO * w_count),
                "interventions": 0,
                "baseline_reqs": [rid for rid in ledger["req_order"] if ledger["reqs"][rid]["status"] == "BASELINE"],
                "changed_reqs": [rid for rid in ledger["req_order"] if ledger["reqs"][rid]["status"] == "CHANGED"],
                "removed_reqs": [rid for rid in ledger["req_order"] if ledger["reqs"][rid]["status"] == "REMOVED"],
                "clarified_reqs": [],
                "retest_reqs": [],
                "last_accepted_sha": None,
                "stage_init_sha": turn.get("stage_init_sha"),
                "dispatch_message_id": turn.get("dispatch_message_id", ""),
                "stage_opened_at": turn.get("stage_opened_at") or round(float(turn.get("began") or time.time()), 3),
                "craft_review": "PENDING",
                "wo_order": [w["id"] for w in wos],
                "wo": wo_dict,
            }
            if turn.get("queue_run") or turn.get("spec_queue"):
                new_state["spec_queue"] = list(turn.get("spec_queue") or [])
                new_state["queue_run"] = True
            meta_doc: dict = {}
            if turn.get("dispatch_source"):
                src_raw = dict(turn["dispatch_source"])
                meta_doc.update(src_raw)
                pub_src = {
                    "file": os.path.basename(str(src_raw.get("path") or src_raw.get("file") or "")),
                    "bytes": src_raw.get("bytes"),
                    "sha256": src_raw.get("sha256"),
                    "redacted": bool(src_raw.get("redacted", False)),
                }
                new_state["dispatch_source"] = pub_src  # V1.3.5: omit host absolute path from committed state.json
            if turn.get("evaluator"):
                ev_raw = dict(turn["evaluator"])
                meta_doc["evaluator_path"] = ev_raw.get("path")
                meta_doc["evaluator_bytes"] = ev_raw.get("bytes")
                meta_doc["evaluator_sha256"] = ev_raw.get("sha256")
                new_state["evaluator"] = {
                    "file": os.path.basename(str(ev_raw.get("path") or ev_raw.get("file") or "")),
                    "bytes": ev_raw.get("bytes"),
                    "sha256": ev_raw.get("sha256"),
                }
            mat_paths: list[str] = []
            if isinstance(turn.get("materials"), dict):
                mat_meta = materials.read_meta(state_dir())
                try:
                    if mat_meta is None:
                        raise materials.MaterialsError("materials_changed")
                    mat_blobs = materials.load_verified_stage(mat_meta, n, _kickoff_roots())
                    if mat_blobs is None:
                        raise materials.MaterialsError("materials_changed")
                except materials.MaterialsError:
                    raise RefusedError("materials changed since queue")
                mat_paths = materials.materialize_stage(repo, n, mat_blobs)
                st_m = materials.stage_meta(mat_meta, n)
                new_state["materials"] = {"files": len(mat_blobs), "sha256": st_m["sha256"]}
            if meta_doc:
                write_json(os.path.join(state_dir(), "inbox", f"dispatch-stage-{n}.meta.json"), meta_doc)
            state_rel = f"plan/stage-{n}/state.json"
            _write_repo_file(repo, state_rel, json.dumps(new_state, indent=2) + "\n")
            paths = [ledger_rel, wo_rel, disp_rel, state_rel, *mat_paths]
            wo_plan_lines = [f"  - {w['id']}: {', '.join(w['reqs'])} ({w['goal'][:80]})" for w in wos[:4]]
            if len(wos) > 4:
                wo_plan_lines.append(f"  - (+{len(wos) - 4} more WOs)")
            assump_lines = [f"  - {ak}: {av[:100]}" for ak, av in list((ledger.get("assumptions") or {}).items())[:3]]
            src = turn.get("dispatch_source") or None
            by_status = {s: [r for r in ledger["req_order"] if ledger["reqs"][r]["status"] == s]
                         for s in ("NEW", "CHANGED", "REMOVED", "BASELINE")}
            disp_summary = [
                f"Stage {n} opened ({ledger['interface']}, health={ledger['health']}): {w_count} WOs, {len(ledger['reqs'])} REQs",
                ("REQs: " + ", ".join(f"{len(v)} {s}" for s, v in by_status.items())
                 + (f" ({len(carried)} BASELINE carried forward by bin/turn)" if carried else "")
                 + "".join(f"; {s}: {compress_req_ids(v)}" for s, v in by_status.items() if s in ("CHANGED", "REMOVED") and v)),
                *([f"Spec: SPEC_FILE {os.path.basename(src['path'])} ({src['bytes']} B, sha256 {src['sha256'][:12]}) -> {disp_rel}"]
                  if src else []),
                *wo_plan_lines,
                *assump_lines,
            ]
            _, target, text = _commit_event(
                repo, seat, key, in_tag, n, "TESTS", 1, "WRITE_TESTS", "NONE",
                route_for("WRITE_TESTS"), paths,
                disp_summary,
            )
            return _format_send(target, text), 0

        if seat == "gate-verifier" and case == "WRITE_TESTS":
            if opts["action"] == "ESCALATE" and opts["reason"] == "NO_PROGRESS":
                _, target, text = _commit_event(
                    repo, seat, key, in_tag, n, wo, k, "ESCALATE", "NO_PROGRESS",
                    route_for("ESCALATE"), [], [f"Verifier reported NO_PROGRESS on {wo}"], empty=True,
                )
                return _format_send(target, text), 0
            if opts["action"] is not None:
                raise RefusedError("WRITE_TESTS accepts no --action (or --action ESCALATE --reason NO_PROGRESS)")

            v_prefix = f"verification/stage-{n}/"
            wt_files = _read_worktree_files(repo, v_prefix)
            head_files = _read_head_tree_files(repo, v_prefix)
            wt_py = {p: b.decode("utf-8", errors="replace") for p, b in wt_files.items() if p.endswith(".py")}
            head_py = {p: b.decode("utf-8", errors="replace") for p, b in head_files.items() if p.endswith(".py")}
            if not wt_py:
                raise RefusedError(f"no Python test files found in {v_prefix}")

            ledger_raw = _read_head_file(repo, f"plan/stage-{n}/ledger.md") or ""
            parsed_ledger, _ = parse_ledger(ledger_raw)
            listed = list(dict.fromkeys((st.get("clarified_reqs") or []) + (st.get("retest_reqs") or []))) if wo.startswith("TESTS.r") else []
            listed = [r for r in listed if (parsed_ledger["reqs"].get(r) or {}).get("status") != "REMOVED"]
            if not listed:
                listed = [rid for rid in parsed_ledger["req_order"] if parsed_ledger["reqs"][rid]["status"] in ("NEW", "CHANGED")]
            cur_changed = {rid for rid in parsed_ledger["req_order"] if parsed_ledger["reqs"][rid]["status"] == "CHANGED"}
            cur_baseline = {rid for rid in parsed_ledger["req_order"] if parsed_ledger["reqs"][rid]["status"] == "BASELINE"}
            from dfturn import testlint as _tl
            ast_errs = _check_verifier_test_ast(
                wt_py,
                interface=str(st.get("interface") or ""),
                changed_reqs=cur_changed,
                baseline_reqs=cur_baseline,
            )
            ast_errs.extend(_tl.find_whole_record_equality_errors(wt_py))
            if ast_errs:
                raise RefusedError("; ".join(ast_errs))

            cov_errs = _check_verifier_req_coverage(repo, n, listed, wt_py, parsed_ledger=parsed_ledger)
            if cov_errs:
                raise RefusedError("; ".join(cov_errs))

            req_lim = (parsed_ledger or {}).get("request_limit")
            if sla_test_rule_applies(str(st.get("interface") or ""), req_lim, wo):
                if not has_active_sla_test(sla_union_sources(repo, n, wt_py)):
                    raise RefusedError(
                        "SLA_TEST_MISSING: REQUEST_LIMIT is numeric — add at least one active (unskipped) "
                        "@pytest.mark.sla test with an assert or .assert_sla() call"
                    )

            exempt = set(st.get("changed_reqs") or []) | set(st.get("clarified_reqs") or []) | set(st.get("retest_reqs") or [])
            s_errs = guards.strengthen_only(head_py, wt_py, retest=exempt)
            if s_errs:
                raise RefusedError("strengthen-only failed: " + "; ".join(s_errs))

            tests_sha = hash_file_map(wt_files)
            if (wo.startswith("TESTS.r") and st.get("retest_reqs") and head_files
                    and tests_sha == hash_file_map(head_files)):
                # V1.3.4 T11: a retest exists to rewrite wrong tests; V1.3.3 stage 4 looped through
                # TESTS.r8-r10 with byte-identical tests. (After a Clarify, unchanged tests may be right.)
                raise RefusedError(
                    f"TESTS_UNCHANGED: verification/stage-{n}/ is identical to HEAD; rewrite the tests of "
                    f"{', '.join(listed) or 'the listed REQs'} as the TASK asks, or if they are already right run "
                    "`bin/run commit -- bin/turn commit --action ESCALATE --reason NO_PROGRESS`")
            pf_path = os.path.join(state_dir(), "preflight", f"stage-{n}-tests.json")
            pf = read_json(pf_path)
            if not isinstance(pf, dict) or pf.get("tests_sha") != tests_sha:
                why_pf = "missing" if not isinstance(pf, dict) else "stale (tests changed since preflight)"
                raise RefusedError(
                    f"test-preflight receipt {why_pf} for stage-{n} — run `bin/run tp -- bin/test-preflight {n}` before committing"
                )
            if pf.get("status") == "INFRA":
                raise RefusedError(
                    f"test-preflight INFRA (docker): not a test defect — rerun bin/run tp -- bin/test-preflight {n}"
                )
            if pf.get("status") not in ("OK", "PARTIAL"):
                reasons_s = "; ".join(str(r) for r in (pf.get("reasons") or [])[:4])
                raise RefusedError(
                    f"test-preflight REFUSED stage-{n} ({reasons_s or pf.get('status')}) — fix tests and rerun `bin/run tp -- bin/test-preflight {n}`"
                )
            if pf.get("status") == "PARTIAL":
                exec_total = int(pf.get("executed_a") or 0) + int(pf.get("executed_b") or 0)
                try:
                    pf_budget = float(pf.get("budget_s") or 0.0)
                except (TypeError, ValueError):
                    pf_budget = 0.0
                sel_count = int(pf.get("selected_count") or 0)
                if exec_total == 0 or pf_budget < PREFLIGHT_BUDGET_FLOOR_S or sel_count == 0:
                    raise RefusedError(
                        f"test-preflight PARTIAL receipt invalid for stage-{n} "
                        f"(executed={exec_total}, budget_s={pf_budget}, selected_count={sel_count}) — "
                        f"rerun `bin/run tp -- bin/test-preflight {n}` under normal host budget"
                    )
            if pf.get("docker_skipped") is True and _config().get("allow_skip_preflight") is not True:
                raise RefusedError(
                    f"test-preflight receipt has docker_skipped=true (not permitted by host config allow_skip_preflight) — "
                    f"run `bin/run tp -- bin/test-preflight {n}` without DF_SKIP_DOCKER_PREFLIGHT"
                )
            rev_rel = f"review/stage-{n}/state.json"
            rev_raw = _read_head_file(repo, rev_rel)
            if rev_raw:
                rev_st = json.loads(rev_raw)
                rev_st["tests_version"] = rev_st.get("tests_version", 0) + 1
                rev_st["tests_sha256"] = tests_sha
            else:
                w_init = st.get("n_wo_initial", len(st.get("wo_order", [])))
                rev_st = {
                    "schema": "df.review/1.2",
                    "stage": n,
                    "cap": max(REPAIR_CAP_MIN, REPAIR_CAP_PER_WO * w_init),
                    "repairs_sent": 0,
                    "tests_version": 1,
                    "tests_sha256": tests_sha,
                    "rejected": [],
                    "signatures": {},
                    "verdicts": [],
                }
            _write_repo_file(repo, rev_rel, json.dumps(rev_st, indent=2) + "\n")
            inv_map, _ = guards.test_inventory(wt_py)
            test_files_short = [os.path.basename(p) for p in sorted(wt_py)]
            _, target, text = _commit_event(
                repo, seat, key, in_tag, n, wo, 1, "TESTS_READY", "NONE",
                route_for("TESTS_READY"), [v_prefix, rev_rel],
                [
                    f"Tests ready v{rev_st['tests_version']}: {len(inv_map)} black-box tests across {', '.join(test_files_short[:5])}",
                    f"Covering {len(listed)} REQs ({', '.join(listed[:8])}) | sha={tests_sha[:12]}",
                ],
            )
            return _format_send(target, text), 0

        if seat == "core-builder" and case in ("BUILD", "REPAIR"):
            act = opts["action"]
            if act == "BLOCKED":
                reason = opts["reason"]
                note = (opts["note"] or "").strip()
                if reason not in BLOCKED_REASONS:
                    raise RefusedError(f"--reason must be one of {sorted(BLOCKED_REASONS)}")
                if not note and wo.startswith("WO-SCORE-") and reason == "NO_PROGRESS":
                    note = "no further realistic bench gain"
                if not note or len(note) > 600:
                    raise RefusedError("--note is required and must be <=600 chars")
                _, target, text = _commit_event(
                    repo, seat, key, in_tag, n, wo, k, "BLOCKED", reason,
                    route_for("BLOCKED"), [], [f"Builder BLOCKED ({reason}) on {wo}"], empty=True, note=note,
                )
                return _format_send(target, text), 0
            if act != "VERIFY":
                raise RefusedError("builder commit requires --action VERIFY or --action BLOCKED")

            stage_dir = f"stage-{n}/"
            tree = gitops.tree_of_worktree(repo, f"stage-{n}")
            if not tree:
                raise RefusedError(f"stage-{n}/ is empty — write service code and run bin/preflight first")
            stamp = os.path.join(state_dir(), "preflight", f"{tree}.ok")
            if not os.path.isfile(stamp):
                raise RefusedError(f"missing preflight stamp for tree {tree[:12]} — run bin/run pre -- bin/preflight")
            if wo == "WO-POLISH":
                sc_pol = (st or {}).get("score")
                if isinstance(sc_pol, dict) and sc_pol.get("best_value") is not None:
                    p_st, _, _ = _bench_receipt_state(n, tree)
                    if p_st != "fresh":
                        raise RefusedError(
                            f"missing fresh bench receipt for polish tree {tree[:12]} — "
                            f"run bin/run bench -- bin/bench {n} before committing VERIFY"
                        )
            wt_summary = _worktree_stage_summary(repo, n)
            _, target, text = _commit_event(
                repo, seat, key, in_tag, n, wo, k, "VERIFY", "NONE",
                route_for("VERIFY"), [stage_dir],
                [
                    f"Candidate ready for {wo} attempt {k}/3 (tree={tree[:12]}, preflight=PASS)",
                    wt_summary,
                ],
            )
            return _format_send(target, text), 0

        if seat == "gate-verifier" and case == "VERIFY":
            if opts["action"] == "ESCALATE" and opts["reason"] == "NO_PROGRESS":
                _, target, text = _commit_event(
                    repo, seat, key, in_tag, n, wo, k, "ESCALATE", "NO_PROGRESS",
                    route_for("ESCALATE"), [], [f"Verifier reported NO_PROGRESS on {wo}"], empty=True,
                )
                return _format_send(target, text), 0
            if opts["action"] is not None:
                raise RefusedError("VERIFY commit takes no --action (or --action ESCALATE --reason NO_PROGRESS)")

            master_path = os.path.join(state_dir(), "receipts", f"{n}-{wo}-a{k}.json")
            if not os.path.isfile(master_path):
                raise RefusedError(f"missing master receipt {master_path} — run bin/run gate -- verification/gate.sh run")
            master_bytes = open(master_path, "rb").read()
            rc = json.loads(master_bytes.decode("utf-8"))
            if rc.get("key") != key or rc.get("commit_sha") != turn.get("in_commit_sha"):
                raise RefusedError("master receipt does not match this turn KEY/candidate — rerun gate.sh")
            if rc.get("verdict") == "MUTANT_SURVIVED":
                raise RefusedError("MUTANT_SURVIVED — strengthen tests and rerun bin/run gate -- verification/gate.sh run")

            v_prefix = f"verification/stage-{n}/"
            head_files = _read_head_tree_files(repo, v_prefix)
            wt_files = _read_worktree_files(repo, v_prefix)
            tests_changed = head_files != wt_files
            mut_path = os.path.join(state_dir(), "mutants", key.replace("/", "_") + ".json")
            mut_rec = read_json(mut_path, {"survivals": 0}) or {"survivals": 0}

            if tests_changed:
                if mut_rec.get("survivals", 0) < 1:
                    raise RefusedError("verification tests modified during VERIFY without prior MUTANT_SURVIVED — revert tests")
                head_py = {p: b.decode("utf-8", errors="replace") for p, b in head_files.items() if p.endswith(".py")}
                wt_py = {p: b.decode("utf-8", errors="replace") for p, b in wt_files.items() if p.endswith(".py")}
                s_errs = guards.strengthen_only(head_py, wt_py, retest=set())
                if s_errs:
                    raise RefusedError("strengthen-only failed during VERIFY: " + "; ".join(s_errs))
                # V1.3.4 T13: a NameError or wait_for_function in a strengthened test is a test bug,
                # not a builder defect; refuse it here instead of routing a REPAIR.
                bug_errs = [e for e in _check_verifier_test_ast(wt_py, interface=str(st.get("interface") or ""))
                            if "is never defined or imported" in e or "wait_for_function" in e
                            or "call to " in e or "syntax error:" in e]
                if bug_errs:
                    raise RefusedError("test bug during VERIFY (fix the test, rerun gate.sh): " + "; ".join(bug_errs))
                if hash_file_map(wt_files) != rc.get("tests_sha256"):
                    raise RefusedError("working-tree tests hash differs from gate receipt — rerun gate.sh")
            else:
                if hash_file_map(head_files) != rc.get("tests_sha256"):
                    raise RefusedError("HEAD tests hash differs from gate receipt — rerun gate.sh")

            verdict_full = os.path.join(repo, "review", "VERDICT.md")
            wt_verdict = open(verdict_full, encoding="utf-8").read() if os.path.isfile(verdict_full) else ""
            defects_body = extract_defects_section(wt_verdict)
            d_errs = validate_defects(rc["verdict"], defects_body)
            if d_errs:
                raise RefusedError("; ".join(d_errs))

            receipt_copy_rel = f"review/stage-{n}/receipts/{wo}-a{k}.json"
            archive_rel = f"review/stage-{n}/{wo}-a{k}.md"
            fm = render_verdict_frontmatter(rc, receipt_copy_rel)
            rebuilt_verdict = fm + "\n## DEFECTS\n" + (f"\n{defects_body}\n" if defects_body else "\nnone\n")
            _write_repo_file(repo, "review/VERDICT.md", rebuilt_verdict)
            _write_repo_file(repo, archive_rel, rebuilt_verdict)
            _write_repo_file(repo, receipt_copy_rel, master_bytes)

            # V1.3.6 B1.1 FIX-5(b): preserve TEST_DEFECT receipt & archive under -td{i} so re-VERIFY
            # on the same (wo, attempt) does not erase Teamwork audit evidence from HEAD.
            td_extra_paths: list[str] = []
            td_archive_rel: str | None = None
            if rc.get("reason") == "TEST_DEFECT":
                st_cur = json.loads(_read_head_file(repo, f"plan/stage-{n}/state.json") or "{}")
                td_idx = int((st_cur.get("test_defect_retests") or {}).get(wo, 0)) + 1
                while _read_head_file(repo, f"review/stage-{n}/receipts/{wo}-a{k}-td{td_idx}.json") is not None:
                    td_idx += 1
                td_master_path = os.path.join(state_dir(), "receipts", f"{n}-{wo}-a{k}-td{td_idx}.json")
                os.makedirs(os.path.dirname(td_master_path), exist_ok=True)
                td_tmp = f"{td_master_path}.tmp.{os.getpid()}"
                with open(td_tmp, "wb") as f_td:
                    f_td.write(master_bytes)
                    f_td.flush()
                    os.fsync(f_td.fileno())
                os.replace(td_tmp, td_master_path)
                td_receipt_copy_rel = f"review/stage-{n}/receipts/{wo}-a{k}-td{td_idx}.json"
                td_archive_rel = f"review/stage-{n}/{wo}-a{k}-td{td_idx}.md"
                td_fm = render_verdict_frontmatter(rc, td_receipt_copy_rel)
                td_verdict = td_fm + "\n## DEFECTS\n" + (f"\n{defects_body}\n" if defects_body else "\nnone\n")
                _write_repo_file(repo, td_archive_rel, td_verdict)
                _write_repo_file(repo, td_receipt_copy_rel, master_bytes)
                td_extra_paths = [td_archive_rel, td_receipt_copy_rel]

            rev_rel = f"review/stage-{n}/state.json"
            rev_raw = _read_head_file(repo, rev_rel)
            if not rev_raw:
                raise RefusedError(f"missing {rev_rel} in HEAD")
            rev_st = json.loads(rev_raw)
            if tests_changed:
                rev_st["tests_sha256"] = rc["tests_sha256"]
                rev_st["tests_version"] = rev_st.get("tests_version", 0) + 1
            if rc["verdict"] == "REJECT" and rc.get("reason") != "TEST_DEFECT":
                rev_st.setdefault("rejected", []).append({
                    "tree": rc.get("tree_sha"),
                    "tests": rc.get("tests_sha256"),
                    "scope": rc.get("scope_hash"),
                })
                sig_rec = {
                    "k": k,
                    "sig": rc.get("signature"),
                    "n_failed": (rc.get("metrics") or {}).get("tests_failed", 0),
                }
                rev_st.setdefault("signatures", {})[wo] = sig_rec
                # V1.3.4 T11: the lineage keeps the latest signature for the gate's child-WO lookup
                rev_st["signatures"][f"lineage:{base_wo_id(wo)}"] = dict(sig_rec, wo=wo)
            if rc["route"] == "REPAIR":
                rev_st["repairs_sent"] = rev_st.get("repairs_sent", 0) + 1
            if td_archive_rel and td_archive_rel not in rev_st.setdefault("verdicts", []):
                rev_st["verdicts"].append(td_archive_rel)
            if archive_rel not in rev_st.setdefault("verdicts", []):
                rev_st["verdicts"].append(archive_rel)
            _write_repo_file(repo, rev_rel, json.dumps(rev_st, indent=2) + "\n")

            paths = ["review/VERDICT.md", archive_rel, receipt_copy_rel, *td_extra_paths, rev_rel]
            if rc["verdict"] == "ACCEPT":
                aux_candidates = [
                    f"review/stage-{n}/ui-audit.json",
                    f"review/stage-{n}/ui-states.json",
                    *_stage_previews(repo, n),
                ]
                for aux_rel in aux_candidates:
                    if os.path.isfile(os.path.join(repo, aux_rel)) and aux_rel not in paths:
                        paths.append(aux_rel)
            if tests_changed:
                paths.append(v_prefix)
            out_action = rc["route"]
            out_reason = rc.get("reason", "NONE")
            out_attempt = (k + 1) if out_action == "REPAIR" else k
            ver_summary = [
                f"Gate {rc['verdict']} -> {out_action} ({out_reason}); archive {archive_rel}",
                *_format_receipt_evidence(rc),
            ]
            if rc["verdict"] == "REJECT" and defects_body:
                ver_summary.extend(_extract_markdown_highlights(defects_body, max_items=4, max_len=150))
            _, target, text = _commit_event(
                repo, seat, key, in_tag, n, wo, out_attempt, out_action, out_reason,
                route_for(out_action), paths,
                ver_summary,
            )
            return _format_send(target, text), 0

        if seat == "craft-reviewer" and case == "CRAFT_REVIEW":
            act = opts["action"]
            if act not in ("CRAFT_APPROVED", "CRAFT_POLISH"):
                raise RefusedError("craft-reviewer commit requires --action CRAFT_APPROVED or --action CRAFT_POLISH")
            reason = opts["reason"] or "NONE"
            review_rel = f"review/stage-{n}/craft-review.md"
            review_full = os.path.join(repo, review_rel)
            if not os.path.isfile(review_full):
                if act == "CRAFT_APPROVED" and reason == "NO_PROGRESS":
                    _write_repo_file(repo, review_rel, "VERDICT: APPROVED\n\nSkipped due to NO_PROGRESS.\n")
                else:
                    raise RefusedError(f"missing {review_rel} — write craft review report before commit")
            review_text = open(review_full, encoding="utf-8").read().strip()
            if not review_text:
                raise RefusedError(f"{review_rel} cannot be empty")
            if len(review_text) > 6000:
                raise RefusedError(f"{review_rel} exceeds 6000 chars ({len(review_text)})")
            if re.search(r"\bverification/", review_text):
                raise RefusedError(f"{review_rel} must not reference verification/ paths")
            if act == "CRAFT_POLISH":
                items = [l for l in review_text.splitlines() if re.match(r"^\s*(?:[-*]|\d+[.)])\s+\S", l)]
                if not items:
                    raise RefusedError("CRAFT_POLISH requires 1-5 numbered or bulleted concrete improvements in craft-review.md")
                if len(items) > 5:
                    raise RefusedError(f"CRAFT_POLISH has {len(items)} items (max 5)")
            commit_paths = [review_rel]
            rel_rel = f"review/stage-{n}/release-check.json"
            rel_full = os.path.join(repo, rel_rel)
            rel_master = os.path.join(state_dir(), "receipts", f"{n}-release-check.json")
            if os.path.isfile(rel_full) or os.path.isfile(rel_master):
                if not os.path.isfile(rel_master):
                    raise RefusedError(f"{rel_rel} present without master receipt — run `bin/run rel -- bin/release-check {n}`")
                m_bytes = open(rel_master, "rb").read()
                if os.path.isfile(rel_full):
                    if open(rel_full, "rb").read() != m_bytes:
                        raise RefusedError(f"{rel_rel} was modified after bin/release-check; must be byte-identical to master receipt")
                else:
                    _write_repo_file(repo, rel_rel, m_bytes)
                commit_paths.append(rel_rel)
            if act == "CRAFT_APPROVED":
                gate_path = "SEAT_APPROVE_NO_PROGRESS" if reason == "NO_PROGRESS" else "SEAT_APPROVE"
                pu = _polish_used(st)
                craft_en = _craft_review_enabled()
                ev = releasegate.evaluate_stage(repo, state_dir(), n, polish_used=pu, craft_enabled=craft_en)
                if releasegate.route(gate_path, ev["official"], ev["status"], ev["fresh"], pu, craft_enabled=craft_en) == "REFUSE":
                    hint_parts = [f"status={ev['status_label']} overshoot={ev['overshoot_label']} code={ev['code']}"]
                    if ev["code"] in ("ABSENT", "STALE"):
                        hint_parts.append(f"run `bin/run rel -- bin/release-check {n}`")
                    if not pu:
                        hint_parts.append("or request `--action CRAFT_POLISH`")
                    else:
                        hint_parts.append("or commit `--action CRAFT_APPROVED --reason NO_PROGRESS`")
                    raise RefusedError("release-check gate denied CRAFT_APPROVED: " + "; ".join(hint_parts))
            highlights = _extract_markdown_highlights(review_text, max_items=5, max_len=150)
            _, target, text = _commit_event(
                repo, seat, key, in_tag, n, "CRAFT", 1, act, reason,
                route_for(act), commit_paths,
                [
                    f"Craft review finished -> {act} ({reason}); report {review_rel}",
                    *highlights,
                ],
            )
            return _format_send(target, text), 0

        if seat == "lead-architect" and case in ("ESCALATE", "BLOCKED"):
            ledger_rel = f"plan/stage-{n}/ledger.md"
            wo_rel = f"plan/stage-{n}/wo.md"
            head_ledger_raw = _read_head_file(repo, ledger_rel) or ""
            head_wo_raw = _read_head_file(repo, wo_rel) or ""
            wt_ledger_raw = open(os.path.join(repo, ledger_rel), encoding="utf-8").read() if os.path.isfile(os.path.join(repo, ledger_rel)) else head_ledger_raw
            wt_wo_raw = open(os.path.join(repo, wo_rel), encoding="utf-8").read() if os.path.isfile(os.path.join(repo, wo_rel)) else head_wo_raw

            ledger_changed = wt_ledger_raw != head_ledger_raw
            wo_changed = wt_wo_raw != head_wo_raw
            retest_arg = (opts["retest"] or "").strip()

            fix_count = int(bool(retest_arg)) + int(ledger_changed) + int(wo_changed)
            if fix_count == 0:
                raise RefusedError("unchanged plan — apply one fix: re-slice wo.md, clarify ledger.md, or pass --retest")
            if fix_count > 1:
                raise RefusedError("combine only one fix per escalation (wo.md re-slice OR ledger.md clarify OR --retest)")

            st_new = json.loads(json.dumps(st))
            st_new.pop("test_defect_pending_verify", None)
            cur = st_new["current"]
            base = base_wo_id(cur)
            rev = next_revision_index(list(st_new["wo"].keys()), base)
            t_rev = next_tests_revision(cur, events)
            state_rel = f"plan/stage-{n}/state.json"

            if retest_arg:
                parsed_ledger, _ = parse_ledger(head_ledger_raw)
                retest_ids = [r.strip() for r in re.split(r"[,\s]+", retest_arg) if r.strip()]
                unknown = [r for r in retest_ids if r not in parsed_ledger["reqs"]]
                if not retest_ids or unknown:
                    raise RefusedError(f"invalid --retest REQ IDs: {unknown or 'empty'}")
                removed = [r for r in retest_ids if parsed_ledger["reqs"][r]["status"] == "REMOVED"]
                if removed:
                    raise RefusedError(f"--retest {', '.join(removed)}: REMOVED REQs have no tests to rewrite")
                # V1.3.4 T11: a retest rewrites tests that failed. When the latest gate run of this WO
                # failed in the suite, only REQs whose tests failed there may be retested.
                last_rc = _latest_lineage_receipt(repo, n, cur)
                lm = (last_rc or {}).get("metrics") or {}
                if (last_rc and last_rc.get("verdict") == "REJECT" and (last_rc.get("exit_codes") or {}).get("isolated_suite")
                        and lm.get("failing_reqs")):
                    not_failing = [r for r in retest_ids if r not in lm["failing_reqs"]]
                    if not_failing:
                        raise RefusedError(
                            f"--retest {', '.join(not_failing)}: no test of {'it' if len(not_failing) == 1 else 'them'} failed in "
                            f"{last_rc.get('work_order')}-a{last_rc.get('attempt')} (failing: {', '.join(lm['failing_reqs'])}); "
                            "retest only rewrites tests that are wrong; for code defects Re-slice, for a changed rule Clarify")
                    by_req = lm.get("failing_tests_by_req") or {}
                    earlier_only = [r for r in retest_ids if by_req.get(r)
                                    and all((_test_stage(t) or n) < n for t in by_req[r])]
                    if earlier_only:
                        raise RefusedError(
                            f"--retest {', '.join(earlier_only)}: the failing tests are from an earlier stage, which this stage "
                            "cannot rewrite; if this dispatch changed that behavior Clarify the row as CHANGED (the earlier "
                            "tests are retired and new ones written) or REMOVED")
                child_id = f"{base}.r{rev}a"
                old_wo = st_new["wo"][cur]
                old_wo["status"] = "SUPERSEDED"
                st_new["wo"][child_id] = {
                    "reqs": list(old_wo["reqs"]),
                    "status": "PENDING",
                    "restore": "keep",
                    "accepted_sha": None,
                    "parent": cur,
                }
                idx = st_new["wo_order"].index(cur)
                st_new["wo_order"].insert(idx + 1, child_id)
                st_new["retest_reqs"] = retest_ids
                st_new["clarified_reqs"] = []
                st_new["current"] = f"TESTS.r{t_rev}"
                st_new["interventions"] = st_new.get("interventions", 0) + 1
                _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
                _, target, text = _commit_event(
                    repo, seat, key, in_tag, n, f"TESTS.r{t_rev}", 1, "WRITE_TESTS", "NONE",
                    route_for("WRITE_TESTS"), [state_rel],
                    [f"Retest requested for {', '.join(retest_ids)}; child {child_id} (restore=keep)"],
                )
                return _format_send(target, text), 0

            if ledger_changed:
                old_ledger, _ = parse_ledger(head_ledger_raw)
                new_ledger, l_errs = parse_ledger(wt_ledger_raw)
                if l_errs:
                    raise RefusedError("; ".join(l_errs))
                dropped = sorted(set(old_ledger["reqs"]) - set(new_ledger["reqs"]))
                if dropped:
                    raise RefusedError(f"clarify keeps every ledger row; mark a dropped prior REQ REMOVED instead of deleting {', '.join(dropped)}")
                changed = diff_ledger_reqs(old_ledger, new_ledger)
                if not changed:
                    raise RefusedError("ledger.md changed without modifying any REQ row")
                live, seen = _prior_live_reqs(repo, n)
                lin_errs = validate_req_lineage(new_ledger, live, seen)
                if lin_errs:
                    raise RefusedError("; ".join(lin_errs))
                removed_now = []
                for rid in changed:
                    old_status = (old_ledger["reqs"].get(rid) or {}).get("status")
                    new_status = new_ledger["reqs"][rid]["status"]
                    if old_status == "BASELINE" and new_status == "BASELINE":
                        raise RefusedError(f"clarified BASELINE row {rid} must change status to CHANGED or REMOVED")
                    if new_status == "REMOVED":
                        if old_status != "BASELINE":
                            raise RefusedError(f"{rid} is held by a WO ({old_status}); only a BASELINE row can become REMOVED in a clarify")
                        removed_now.append(rid)
                    elif old_status == "REMOVED":
                        raise RefusedError(f"{rid} was REMOVED at dispatch; a returning behavior is NEW under a fresh id")
                st_new["interface"] = new_ledger["interface"]
                st_new["health"] = new_ledger["health"]
                st_new["request_limit"] = new_ledger["request_limit"]
                st_new["concurrency_limit"] = new_ledger["concurrency_limit"]
                st_new["sla_probe_paths"] = new_ledger["sla_probe_paths"]
                st_new["ui_paths"] = new_ledger["ui_paths"]
                if removed_now:
                    # V1.3.4 T10: the dispatch dropped behavior a carried-forward BASELINE row still pinned.
                    # It leaves the regression scope; its earlier-stage tests are deselected by the gate.
                    st_new["baseline_reqs"] = [r for r in st_new.get("baseline_reqs") or [] if r not in removed_now]
                    st_new["removed_reqs"] = list(dict.fromkeys(list(st_new.get("removed_reqs") or []) + removed_now))
                child_id = f"{base}.r{rev}a"
                old_wo = st_new["wo"][cur]
                old_wo["status"] = "SUPERSEDED"
                # V1.3.4 T11: a prior REQ this clarify turns CHANGED is not held by any WO yet; it joins
                # the child so the builder is told to implement it (baseline_reqs is not pruned).
                held = {r for w in st_new["wo"].values() if w.get("status") != "SUPERSEDED" for r in w.get("reqs", [])}
                attached = [rid for rid in changed
                            if new_ledger["reqs"][rid]["status"] == "CHANGED" and rid not in held and rid not in old_wo["reqs"]]
                st_new["wo"][child_id] = {
                    "reqs": list(old_wo["reqs"]) + attached,
                    "status": "PENDING",
                    "restore": "keep",
                    "accepted_sha": None,
                    "parent": cur,
                }
                idx = st_new["wo_order"].index(cur)
                st_new["wo_order"].insert(idx + 1, child_id)
                removed_set = set(st_new.get("removed_reqs") or [])
                st_new["changed_reqs"] = list(dict.fromkeys(
                    [rid for rid in new_ledger["req_order"] if new_ledger["reqs"][rid]["status"] == "CHANGED"]
                    + [rid for rid in changed if new_ledger["reqs"][rid]["status"] != "REMOVED" and rid not in removed_set]
                ))
                st_new["clarified_reqs"] = list(changed)
                st_new["retest_reqs"] = []
                st_new["interventions"] = st_new.get("interventions", 0) + 1
                if set(changed) <= set(removed_now):
                    # nothing to (re)write in tests: the child goes straight back to the builder
                    st_new["clarified_reqs"] = []
                    st_new["wo"][child_id]["status"] = "IN_PROGRESS"
                    st_new["current"] = child_id
                    _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
                    _, target, text = _commit_event(
                        repo, seat, key, in_tag, n, child_id, 1, "BUILD", "NONE",
                        route_for("BUILD"), [ledger_rel, state_rel],
                        [f"REMOVED {compress_req_ids(removed_now)} (dropped by this stage's dispatch); earlier-stage tests "
                         f"for it leave the gate scope; child {child_id} -> BUILD"],
                    )
                    return _format_send(target, text), 0
                st_new["current"] = f"TESTS.r{t_rev}"
                _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
                _, target, text = _commit_event(
                    repo, seat, key, in_tag, n, f"TESTS.r{t_rev}", 1, "WRITE_TESTS", "NONE",
                    route_for("WRITE_TESTS"), [ledger_rel, state_rel],
                    [f"Clarified {', '.join(changed)}; auto child {child_id} -> TESTS.r{t_rev}"
                     + (f"; {', '.join(attached)} joins {child_id}" if attached else "")],
                )
                return _format_send(target, text), 0

            _max_reqs = dfcfg.cfg_int(_config(), "max_reqs_per_wo")
            old_wos, _ = parse_wo(head_wo_raw, max_reqs=_max_reqs)
            new_wos, w_errs = parse_wo(wt_wo_raw, max_reqs=_max_reqs)
            if w_errs:
                raise RefusedError("; ".join(w_errs))
            old_ids = [w["id"] for w in old_wos]
            new_ids = [w["id"] for w in new_wos]
            if cur in new_ids:
                raise RefusedError(f"re-slice must replace {cur} with 1-3 child rows {base}.r{rev}a/b/c")
            added = [w for w in new_wos if w["id"] not in old_ids]
            removed = [w for w in old_wos if w["id"] not in new_ids]
            if len(removed) != 1 or removed[0]["id"] != cur:
                raise RefusedError(f"re-slice may only remove {cur}")
            if not (1 <= len(added) <= 3):
                raise RefusedError("re-slice must add between 1 and 3 child WO rows")
            child_rx = re.compile(rf"^{re.escape(base)}\.r(\d+)([a-c])$")
            revs_used = set()
            for w in added:
                m = child_rx.match(w["id"])
                if not m or int(m.group(1)) < rev:
                    raise RefusedError(f"invalid child WO id {w['id']}; expected {base}.r{rev}[a-c]")
                revs_used.add(int(m.group(1)))
            if len(revs_used) != 1:
                raise RefusedError("all re-sliced children must share one revision number")
            old_reqs = set(st_new["wo"][cur]["reqs"])
            child_union = {r for w in added for r in w["reqs"]}
            if not old_reqs.issubset(child_union):
                raise RefusedError(f"re-sliced children miss REQs: {sorted(old_reqs - child_union)}")

            st_new["wo"][cur]["status"] = "SUPERSEDED"
            idx = st_new["wo_order"].index(cur)
            for offset, w in enumerate(added, 1):
                st_new["wo"][w["id"]] = {
                    "reqs": w["reqs"],
                    "status": "IN_PROGRESS" if offset == 1 else "PENDING",
                    "restore": "last_accepted",
                    "accepted_sha": None,
                    "parent": cur,
                }
                st_new["wo_order"].insert(idx + offset, w["id"])
            st_new["current"] = added[0]["id"]
            st_new["interventions"] = st_new.get("interventions", 0) + 1
            _write_repo_file(repo, state_rel, json.dumps(st_new, indent=2) + "\n")
            _, target, text = _commit_event(
                repo, seat, key, in_tag, n, added[0]["id"], 1, "BUILD", "NONE",
                route_for("BUILD"), [wo_rel, state_rel],
                [f"Re-sliced {cur} into {', '.join(w['id'] for w in added)}; starting {added[0]['id']}"],
            )
            return _format_send(target, text), 0

        raise RefusedError(f"unsupported transition for {seat} in case {case}")


def cmd_ctx() -> tuple[str, int]:
    """Read-only seat/host context inspection (V1.3.6 B2 T8 / A2-8.2)."""
    try:
        seatctx.check_seat_identity()
    except (seatctx.SeatIdentityMismatch, seatctx.SeatCtxTamper) as exc:
        raise RefusedError(str(exc)) from exc
    ctx = seatctx.seat_context()
    seat = ctx.seat if ctx is not None else (os.environ.get("DF_SEAT", "") or "").strip()
    lines = [
        f"seat={seat}",
        f"state_dir={state_dir()}",
        f"repo={_repo()}",
        f"config_path={_config_path()}",
        f"context={'seat' if ctx is not None else 'host'}",
    ]
    return "\n".join(lines), 0


def cmd_emergency(reason_override: str | None = None, evidence_override: str | None = None) -> tuple[str, int]:
    if seatctx.seat_context() is not None:
        raise RefusedError("bin/turn emergency is hook-only and forbidden in seat context")
    if seatctx.trusted_env("DF_HOOK") != "1":
        raise RefusedError("bin/turn emergency requires DF_HOOK=1 (adapter hook only)")
    if reason_override is not None and reason_override not in ("NO_PROGRESS", "INFRA"):
        raise RefusedError(f"unsupported emergency reason_override={reason_override!r}")
    eff_reason = reason_override or "NO_PROGRESS"
    repo = _repo()
    seat = _seat()

    with gitops.repo_lock():
        procs.reap(seat)
        turn = read_json(_turn_path(seat))
        if not turn:
            raise RefusedError("no turn context for emergency")
        key = turn["key"]
        events = _head_events(repo)
        answered = _answered_map(events)
        if key in answered:
            ev = answered[key]
            target, text = _event_to_message(ev, repo=repo)
            outbox.set_slot(seat, key, "SEND", to=target, message=text, commit=ev["sha"])
            return _format_send(target, text), 0

        n = turn["stage"]
        wo = turn["wo"]
        k = turn.get("attempt", 1)
        case = turn.get("case", "")

        if seat == "core-builder":
            ev_line = evidence_override or f"Emergency close after re-inject cap on {wo}"
            _, target, text = _commit_event(
                repo, seat, key, "E", n, wo, k, "BLOCKED", eff_reason,
                route_for("BLOCKED"), [], [ev_line],
                empty=True, extra_env={"DF_HOOK": "1"},
            )
            return _format_send(target, text), 0

        if seat == "gate-verifier":
            ev_line = evidence_override or f"Emergency close after re-inject cap on {wo}"
            _, target, text = _commit_event(
                repo, seat, key, "E", n, wo, k, "ESCALATE", eff_reason,
                route_for("ESCALATE"), [], [ev_line],
                empty=True, extra_env={"DF_HOOK": "1"},
            )
            return _format_send(target, text), 0

        if seat == "craft-reviewer":
            ev_line = evidence_override or "Emergency craft-review auto-approval after re-inject cap (functional gate already passed)"
            _, target, text = _commit_event(
                repo, seat, key, "E", n, "CRAFT", 1, "CRAFT_APPROVED", eff_reason,
                route_for("CRAFT_APPROVED"), [], [ev_line],
                empty=True, extra_env={"DF_HOOK": "1"},
            )
            return _format_send(target, text), 0

        if seat == "lead-architect" and case == "DISPATCH":
            st_block = {
                "schema": "df.plan/1.2",
                "stage": n,
                "status": "BLOCKED",
                "dispatch_author": turn.get("dispatch_author", "@human"),
                "dispatch_tag": turn.get("dispatch_tag", "D00000000"),
                "interface": "unspecified",
                "health": "unspecified",
                "current": "BLOCKED",
                "n_wo_initial": 0,
                "icap": 5,
                "interventions": 0,
                "baseline_reqs": [],
                "changed_reqs": [],
                "clarified_reqs": [],
                "retest_reqs": [],
                "last_accepted_sha": None,
                "stage_init_sha": turn.get("stage_init_sha"),
                "dispatch_message_id": turn.get("dispatch_message_id", ""),
                "stage_opened_at": turn.get("stage_opened_at") or round(float(turn.get("began") or time.time()), 3),
                "stage_ended_at": round(time.time(), 3),
                "wo_order": [],
                "wo": {},
            }
            if turn.get("queue_run") or turn.get("spec_queue"):
                st_block["spec_queue"] = list(turn.get("spec_queue") or [])
                st_block["queue_run"] = True
            if turn.get("evaluator"):
                ev_raw = dict(turn["evaluator"])
                st_block["evaluator"] = {
                    "file": os.path.basename(str(ev_raw.get("path") or ev_raw.get("file") or "")),
                    "bytes": ev_raw.get("bytes"),
                    "sha256": ev_raw.get("sha256"),
                }
                meta_p = os.path.join(state_dir(), "inbox", f"dispatch-stage-{n}.meta.json")
                meta_doc = read_json(meta_p, {}) or {}
                meta_doc["evaluator_path"] = ev_raw.get("path")
                meta_doc["evaluator_bytes"] = ev_raw.get("bytes")
                meta_doc["evaluator_sha256"] = ev_raw.get("sha256")
                write_json(meta_p, meta_doc)
            state_rel = f"plan/stage-{n}/state.json"
            report_rel = f"plan/stage-{n}/report.md"
            disp_rel = f"plan/stage-{n}/dispatch.md"
            disp_src = os.path.join(state_dir(), "inbox", f"dispatch-stage-{n}.md")
            _write_repo_file(repo, state_rel, json.dumps(st_block, indent=2) + "\n")
            _write_repo_file(repo, report_rel, render_stage_report(st_block, []))
            paths = [state_rel, report_rel]
            if os.path.isfile(disp_src):
                _write_repo_file(repo, disp_rel, _dispatch_text(open(disp_src, encoding="utf-8").read(),
                                                                exact=bool(turn.get("dispatch_source"))))
                paths.append(disp_rel)
            to = route_for("STAGE_BLOCKED", st_block["dispatch_author"])
            ev_line = evidence_override or f"Emergency DISPATCH close on stage {n} after re-inject cap"
            em_lines = [ev_line]
            qline = _queue_notice_line(st_block, blocked=True)
            if qline:
                em_lines.append(qline)
            _, target, text = _commit_event(
                repo, seat, key, "E", n, "BLOCKED", 1, "STAGE_BLOCKED", "INFRA",
                to, paths, em_lines,
                extra_env={"DF_HOOK": "1"},
            )
            return _format_send(target, text), 0

        if seat == "lead-architect":
            stages = _head_stages(repo)
            st = stages.get(n)
            if not st or st.get("status") != "OPEN":
                raise RefusedError(f"stage {n} is not OPEN for emergency")
            if eff_reason == "INFRA":
                ev_line = evidence_override or f"Emergency INFRA blocker on stage {n}"
                _, target, text = _auto_block_stage(
                    repo, st, key, "E", "INFRA", [ev_line], extra_env={"DF_HOOK": "1"}
                )
                return _format_send(target, text), 0
            _, target, text = _auto_protocol_reissue(
                repo, st, events, key, "E", "Emergency lead re-issue", extra_env={"DF_HOOK": "1"}
            )
            return _format_send(target, text), 0

        raise RefusedError(f"unsupported emergency for {seat}")


def _final_report_event_for(events: list[dict], last_n: int) -> dict | None:
    for ev in reversed(events):
        if ev.get("out_action") == "FINAL_REPORT" and int(ev.get("in_stage") or 0) >= last_n:
            return ev
    return None


def _is_queue_active(stages: dict[int, dict], events: list[dict]) -> bool:
    if not stages:
        return False
    last_n = max(stages)
    st = stages.get(last_n) or {}
    if not st.get("spec_queue"):
        return False
    if _final_report_event_for(events, last_n) is not None:
        return False
    return True


def inspect_queue_state(repo: str) -> dict:
    """V1.3.6 B2 T6 (A2-6.4/6.6/6.7): read-only queue state inspection on HEAD."""
    stages = _head_stages(repo)
    events = _head_events(repo)
    if not stages:
        return {"action": "NONE"}
    last_n = max(stages)
    st = stages[last_n]
    if not st.get("queue_run") and not st.get("spec_queue"):
        return {"action": "NONE"}
    fr_ev = _final_report_event_for(events, last_n)
    if fr_ev is not None:
        return {"action": "ALREADY_REPORTED", "stage": last_n, "sha": fr_ev["sha"]}
    status = st.get("status")
    if status == "OPEN":
        return {"action": "STAGE_OPEN", "stage": last_n}
    q = list(st.get("spec_queue") or [])
    if not q:
        reason = "all queued stages completed" if status == "DONE" else f"stage {last_n} blocked"
        return {
            "action": "FINAL_REPORT",
            "stage": last_n,
            "stop_reason": reason,
            "dispatch_author": st.get("dispatch_author"),
        }
    head_q = q[0]
    next_n = last_n + 1
    if head_q.get("stage") != next_n:
        return {
            "action": "FINAL_REPORT",
            "stage": last_n,
            "stop_reason": f"queue head mismatch (expected stage {next_n}, got {head_q.get('stage')})",
            "dispatch_author": st.get("dispatch_author"),
        }
    if next_n in stages:
        return {"action": "ALREADY_OPENED", "stage": last_n, "next_stage": next_n}
    if status == "BLOCKED":
        return {
            "action": "NEED_RELEASE_CHECK",
            "stage": last_n,
            "next_stage": next_n,
            "head": head_q,
            "tail": q[1:],
            "dispatch_author": st.get("dispatch_author"),
        }
    # status == "DONE": check spec stat & queued evaluator sha integrity before advancing
    roots = _kickoff_roots()
    try:
        st_now = specfile.stat_spec(head_q["path"], roots)
        if st_now["bytes"] != head_q.get("bytes") or st_now["mtime_ns"] != head_q.get("mtime_ns"):
            return {
                "action": "SPEC_CHANGED",
                "stage": last_n,
                "next_stage": next_n,
                "stop_reason": "spec changed since queue",
                "dispatch_author": st.get("dispatch_author"),
            }
    except specfile.SpecFileError:
        return {
            "action": "SPEC_CHANGED",
            "stage": last_n,
            "next_stage": next_n,
            "stop_reason": "spec changed since queue",
            "dispatch_author": st.get("dispatch_author"),
        }
    try:
        _check_queued_evaluator(last_n, st, head_q, roots)
    except specfile.SpecFileError:
        return {
            "action": "SPEC_CHANGED",
            "stage": last_n,
            "next_stage": next_n,
            "stop_reason": "evaluator changed since queue",
            "dispatch_author": st.get("dispatch_author"),
        }
    if head_q.get("has_materials"):
        mat_meta = materials.read_meta(state_dir())
        try:
            if mat_meta is None:
                raise materials.MaterialsError("materials_changed")
            materials.load_verified_stage(mat_meta, next_n, roots)
        except materials.MaterialsError:
            return {
                "action": "SPEC_CHANGED",
                "stage": last_n,
                "next_stage": next_n,
                "stop_reason": "materials changed since queue",
                "dispatch_author": st.get("dispatch_author"),
            }
    return {
        "action": "ADVANCE",
        "stage": last_n,
        "next_stage": next_n,
        "head": head_q,
        "tail": q[1:],
        "dispatch_author": st.get("dispatch_author"),
    }


def _collect_final_report_rows(repo: str, stages: dict[int, dict]) -> list[dict]:
    rows: list[dict] = []
    for sn in sorted(stages):
        st = stages[sn]
        receipts = _stage_receipts_from_head(repo, sn)
        rej = sum(1 for r in receipts if r.get("verdict") == "REJECT")
        td = sum(1 for r in receipts if r.get("reason") == "TEST_DEFECT")
        wo_map = st.get("wo") or {}
        wo_order = st.get("wo_order") or list(wo_map.keys())
        wo_acc = sum(1 for w in wo_map.values() if isinstance(w, dict) and w.get("status") == "ACCEPTED")
        claimed = None
        rc_head = _read_head_file(repo, f"review/stage-{sn}/release-check.json")
        rc_doc = None
        if rc_head:
            try:
                rc_doc = json.loads(rc_head)
            except ValueError:
                rc_doc = None
        if not isinstance(rc_doc, dict):
            rc_doc = read_json(os.path.join(state_dir(), "receipts", f"{sn}-release-check.json"), {}) or {}
        if isinstance(rc_doc, dict) and rc_doc.get("claimed_stage") is not None:
            claimed = rc_doc.get("claimed_stage")
        d_at = st.get("stage_opened_at")
        c_at = st.get("stage_ended_at")
        wall_s = None
        if isinstance(d_at, (int, float)) and isinstance(c_at, (int, float)) and c_at >= d_at:
            wall_s = round(float(c_at) - float(d_at), 1)
        rows.append({
            "stage": sn,
            "status": st.get("status", "UNKNOWN"),
            "claimed_stage": claimed,
            "wo_accepted": wo_acc,
            "wo_total": len(wo_order),
            "interventions": int(st.get("interventions", 0) or 0),
            "icap": int(st.get("icap", 0) or 0),
            "wall_s": wall_s,
            "reject_count": rej,
            "test_defect_count": td,
            "report_path": f"plan/stage-{sn}/report.md",
        })
    return rows


def cmd_final_report(
    repo: str,
    stop_reason: str,
    *,
    seat: str = "lead-architect",
) -> tuple[str | None, str | None, str | None]:
    """V1.3.6 B2 T6 (A2-6.7): idempotently commit plan/final-report.md and build FINAL_REPORT message.
    Returns (commit_sha, to, message), or (None, None, None) if already committed & confirmed."""
    with gitops.repo_lock():
        stages = _head_stages(repo)
        events = _head_events(repo)
        if not stages:
            return None, None, None
        last_n = max(stages)
        st_last = stages[last_n]
        existing = _final_report_event_for(events, last_n)
        if existing is not None:
            if not outbox.is_confirmed(seat, existing["sha"]):
                target, text = _event_to_message(existing, via=f"REPLAY {existing['sha'][:7]}", repo=repo)
                outbox.set_slot(seat, existing["in_key"], "SEND", to=target, message=text, commit=existing["sha"])
                return existing["sha"], target, text
            return None, None, None

        rows = _collect_final_report_rows(repo, stages)
        report_md = render_final_report(rows, stop_reason)
        _write_repo_file(repo, "plan/final-report.md", report_md)
        to = route_for("FINAL_REPORT", st_last.get("dispatch_author"))
        fkey = make_key(last_n, "FINAL", 1, "FINAL_REPORT")
        summary = [f"Queue: stopped ({stop_reason})"]
        for row in rows:
            claimed_s = str(row["claimed_stage"]) if row["claimed_stage"] is not None else "n/a"
            wall_s = f"{row['wall_s']:.1f}s" if isinstance(row["wall_s"], (int, float)) else "n/a"
            summary.append(
                f"Stage {row['stage']}: {row['status']} | claimed={claimed_s} | "
                f"WOs={row['wo_accepted']}/{row['wo_total']} | iv={row['interventions']}/{row['icap']} | "
                f"wall={wall_s} | REJECT={row['reject_count']} | TEST_DEFECT={row['test_defect_count']} | {row['report_path']}"
            )
        sha, target, text = _commit_event(
            repo=repo,
            seat=seat,
            in_key=fkey,
            in_tag="P",
            out_stage=last_n,
            out_wo="FINAL",
            out_attempt=1,
            out_action="FINAL_REPORT",
            out_reason="NONE",
            to=to,
            paths=["plan/final-report.md"],
            summary_lines=summary,
            extra_env={"DF_HOOK": "1"},
        )
        return sha, target, text


def cmd_sweep() -> tuple[str, int]:
    if seatctx.seat_context() is not None:
        raise RefusedError("bin/turn sweep is hook-only and forbidden in seat context")
    if seatctx.trusted_env("DF_HOOK") != "1":
        raise RefusedError("bin/turn sweep requires DF_HOOK=1")
    pending = outbox.sweep(SEATS)
    return json.dumps([{"seat": s, "slot": slot} for s, slot in pending]), 0
