import ast
import concurrent.futures
import hashlib
import http.client
import json
import os
import posixpath
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
sys.path.insert(0, os.path.join(_ROOT, "bin", "lib"))

import importlib.util as _ilu
from dfref import gitops, guards, route
try:
    from dfref import seatctx
except ImportError:
    if "dfref.seatctx" in sys.modules:
        seatctx = sys.modules["dfref.seatctx"]
    else:
        _sc_path = os.path.join(_ROOT, "bin", "lib", "dfref", "seatctx.py")
        _sc_spec = _ilu.spec_from_file_location("dfref.seatctx", _sc_path)
        seatctx = _ilu.module_from_spec(_sc_spec)
        sys.modules["dfref.seatctx"] = seatctx
        _sc_spec.loader.exec_module(seatctx)
try:
    from dfref import childenv
except ImportError:
    if "dfref.childenv" in sys.modules:
        childenv = sys.modules["dfref.childenv"]
    else:
        _ce_path = os.path.join(_ROOT, "bin", "lib", "dfref", "childenv.py")
        _ce_spec = _ilu.spec_from_file_location("dfref.childenv", _ce_path)
        childenv = _ilu.module_from_spec(_ce_spec)
        sys.modules["dfref.childenv"] = childenv
        _ce_spec.loader.exec_module(childenv)
from dfref.atomic import read_json, write_json
from dfturn import safeio, secretscan
from dfref.paths import INFRA_PREFIXES, SEATS, state_dir
from dfturn.plan import (
    base_wo_id,
    extract_defects_section,
    parse_ledger,
    render_verdict_frontmatter,
    request_timeout_for,
    resolve_sla,
    resolve_interface,
    scope_hash,
    spec_allow_hosts,
)
from dfturn.protocol import hash_file_map, verify_infra_manifest

ANTI_GAMING_PATTERNS = [
    (re.compile(r"\bX-DF-Test-Id\b"), "inspecting test harness header X-DF-Test-Id"),
    (re.compile(r"/df-execd\b"), "referencing /df-execd harness binary"),
    (re.compile(r"\bDF_MUTANT_MODE\b"), "referencing DF_MUTANT_MODE"),
    (re.compile(r"\bdarkfactory\.run\b"), "referencing darkfactory.run label"),
]


class InfraError(Exception):
    pass


def _repo() -> str:
    return seatctx.trusted_env("DF_REPO", os.getcwd()) or os.getcwd()


def _airgap_bin(repo: str) -> str:
    p = os.path.join(repo, "bin", "lib", "airgap.sh")
    return p if os.path.isfile(p) else os.path.join(_ROOT, "bin", "lib", "airgap.sh")


def _df_req_plugin_path(repo: str) -> str:
    p = os.path.join(repo, "verification", "lib", "df_req.py")
    return p if os.path.isfile(p) else os.path.join(_ROOT, "verification", "lib", "df_req.py")


def _sla_probe_script_path(repo: str) -> str:
    p = os.path.join(repo, "verification", "lib", "sla_probe.py")
    return p if os.path.isfile(p) else os.path.join(_HERE, "sla_probe.py")


def _faultproxy_py_path(repo: str) -> str:
    p = os.path.join(repo, "verification", "lib", "faultproxy", "proxy.py")
    return p if os.path.isfile(p) else os.path.join(_HERE, "faultproxy", "proxy.py")


def _load_sla_probe():
    import importlib.util as _ilu
    p = os.path.join(_HERE, "sla_probe.py")
    spec = _ilu.spec_from_file_location("df_sla_probe_mod", p)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sla_decide(runs: list[dict], limit: float) -> dict:
    return _load_sla_probe().decide(runs, limit)


def sla_run_stats(run: dict, limit: float) -> dict:
    return _load_sla_probe().run_stats(run, limit)


def _format_sla_failure_lines(sla_doc: dict) -> list[str]:
    lines = [
        f"SLA probe {sla_doc.get('status')} (limit={sla_doc.get('limit_s')}s, concurrency={sla_doc.get('concurrency')}):"
    ]
    for idx, rdoc in enumerate(sla_doc.get("runs") or [], 1):
        bp = rdoc.get("by_path") or {}
        if bp:
            for pth, pst in sorted(bp.items()):
                lines.append(
                    f"- run{idx} {pth}: p50={pst.get('p50')}s p99={pst.get('p99')}s "
                    f"max={pst.get('max')}s over_limit={pst.get('over_limit')} errors={pst.get('errors')}"
                )
        else:
            lines.append(
                f"- run{idx}: p50={rdoc.get('p50')}s p99={rdoc.get('p99')}s "
                f"max={rdoc.get('max')}s over_limit={rdoc.get('over_limit')} errors={rdoc.get('errors')}"
            )
    return lines


def _manifest_path() -> str:
    return seatctx.trusted_env("DF_MANIFEST", "/opt/darkfactory/manifest.sha256") or "/opt/darkfactory/manifest.sha256"


def _allowlist_path() -> str:
    return seatctx.trusted_env("DF_BASE_IMAGES_FILE", "/opt/darkfactory/base-images.txt") or "/opt/darkfactory/base-images.txt"


def _execd_path() -> str:
    return seatctx.trusted_env("DF_EXECD_PATH", "/opt/darkfactory/df-execd") or "/opt/darkfactory/df-execd"


def _probe_image() -> str:
    return seatctx.trusted_env("DF_PROBE_IMAGE", "python:3.12-alpine") or "python:3.12-alpine"


def _runner_image() -> str:
    return seatctx.trusted_env("DF_RUNNER_IMAGE", "df-runner:v1") or "df-runner:v1"


def _proxy_image() -> str:
    return seatctx.trusted_env("DF_FAULTPROXY_IMAGE", "df-faultproxy:v1") or "df-faultproxy:v1"


def _read_head_file(repo: str, rel: str) -> str | None:
    r = gitops.git(repo, "show", f"HEAD:{rel}", check=False)
    return r.stdout if r.returncode == 0 else None


def _read_head_tree_files(repo: str, prefix: str) -> dict[str, bytes]:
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


def _resolve_iface_health(repo: str, stage: int, cand_dir: str) -> tuple[str, str, list[str]]:
    """INTERFACE, HEALTH and ORGANIZER_CHECKs from the committed ledger (V1.3.4 T4); a legacy
    gate.env and the candidate's RUN.md are fallbacks (plan.resolve_interface)."""
    run_md_path = os.path.join(cand_dir, "RUN.md")
    run_md = open(run_md_path, encoding="utf-8").read() if os.path.isfile(run_md_path) else None
    return resolve_interface(
        _read_head_file(repo, f"plan/stage-{stage}/ledger.md"),
        _read_head_file(repo, f"plan/stage-{stage}/gate.env"),
        run_md,
    )


def _export_candidate(repo: str, candidate_sha: str, stage: int, dst_dir: str) -> str:
    r = gitops.git(repo, "rev-parse", "--verify", "-q", f"{candidate_sha}:stage-{stage}", check=False)
    if r.returncode != 0:
        raise InfraError(f"candidate {candidate_sha} has no stage-{stage}/ tree")
    tree_sha = r.stdout.strip()
    tar_data = subprocess.run(
        ["git", "-C", repo, "archive", "--format=tar", tree_sha],
        capture_output=True,
        check=True,
    ).stdout
    subprocess.run(["tar", "-x", "-C", dst_dir], input=tar_data, check=True)
    return tree_sha


def _collect_text_files(root: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for cur, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in (".git", "__pycache__"))
        for fn in sorted(files):
            full = os.path.join(cur, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                raw = open(full, "rb").read()
            except OSError:
                continue
            if b"\x00" in raw[:4096]:
                continue
            out[rel] = raw.decode("utf-8", errors="ignore")
    return out


def _check_commit_range_paths(repo: str, stage: int, base_sha: str | None, candidate_sha: str) -> list[str]:
    rev_spec = f"{base_sha}..{candidate_sha}" if base_sha else candidate_sha
    shas = [s.strip() for s in gitops.git(repo, "rev-list", rev_spec, check=False).stdout.splitlines() if s.strip()]
    if not base_sha and len(shas) > 1:
        shas = [candidate_sha]
    errs: list[str] = []
    allowed = {
        "lead-architect": (f"plan/stage-{stage}/", "plan/frozen"),
        "core-builder": (f"stage-{stage}/",),
        "gate-verifier": (f"verification/stage-{stage}/", "review/"),
        "craft-reviewer": (f"review/stage-{stage}/craft-review.md", f"review/stage-{stage}/release-check.json"),
        "factory-bot": (f"stage-{stage}/",),
    }
    for sha in shas:
        author = gitops.git(repo, "show", "-s", "--format=%an", sha).stdout.strip()
        if author == "operator":
            continue
        if author not in allowed:
            errs.append(f"commit {sha[:7]}: unauthorized author {author!r}")
            continue
        files = [f.strip() for f in gitops.git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", sha).stdout.splitlines() if f.strip()]
        prefixes = allowed[author]
        for rel in files:
            if rel.startswith(INFRA_PREFIXES):
                errs.append(f"commit {sha[:7]} ({author}): modified infra path {rel}")
            elif not any(rel == p or (p.endswith("/") and rel.startswith(p)) for p in prefixes):
                errs.append(f"commit {sha[:7]} ({author}): out-of-scope path {rel}")
    return errs


def _check_dockerfile_allowlist(dockerfile: str, allowfile: str) -> list[str]:
    if not os.path.isfile(dockerfile):
        return ["Dockerfile is missing"]
    allow = {l.strip() for l in open(allowfile, encoding="utf-8") if l.strip() and not l.strip().startswith("#")}
    aliases: set[str] = set()
    from_rx = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+[Aa][Ss]\s+(\S+))?", re.IGNORECASE)
    count = 0
    errs: list[str] = []
    for lineno, line in enumerate(open(dockerfile, encoding="utf-8"), 1):
        m = from_rx.match(line)
        if not m:
            continue
        count += 1
        img, alias = m.group(1), m.group(2)
        if img not in allow and img not in aliases:
            errs.append(f"Dockerfile:{lineno}: base image {img!r} not in allowlist")
        if alias:
            aliases.add(alias)
    if count == 0:
        errs.append("Dockerfile has no FROM instruction")
    return errs


def _norm_test_id(test_id: str) -> str:
    """JUnit `stage-1.test_a::test_x` and pytest `stage-1/test_a.py::test_x` to one dotted form."""
    s = test_id.replace("\\", "/")
    s = re.sub(r"\.py(?=::|$)", "", s)
    return s.replace("/", ".").replace("::", ".")


def _failing_req_map(failing_ids: list[str], node_reqs: dict, missing: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    """V1.3.4 T11: the REQs whose tests failed (plus scope REQs with no collected test) and, per
    REQ, up to 5 failing pytest node ids; the node id carries the stage folder of the test."""
    nodes = [(_norm_test_id(nid), nid, list(reqs or [])) for nid, reqs in (node_reqs or {}).items()]
    by_req: dict[str, set[str]] = {}
    for fid in failing_ids:
        key = _norm_test_id(fid)
        for nkey, nid, reqs in nodes:
            if nkey == key or nkey.endswith("." + key) or key.endswith("." + nkey):
                for r in reqs:
                    by_req.setdefault(r, set()).add(nid)
                break
    for r in missing:
        by_req.setdefault(r, set())
    return sorted(by_req), {r: sorted(v)[:5] for r, v in sorted(by_req.items())}


def _prev_signature(rev_st: dict, wo: str) -> dict:
    """V1.3.4 T11: the WO's own last REJECT signature; for a child WO's first run (re-slice, clarify,
    retest) its lineage's last one, so a plan fix that changes nothing escalates (SIGNATURE)."""
    sigs = rev_st.get("signatures") or {}
    return sigs.get(wo) or sigs.get(f"lineage:{base_wo_id(wo)}") or {}


_SIG_HEX_ADDR_RX = re.compile(r"0x[0-9a-fA-F]+")
_SIG_UUID_RX = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)


def _norm_sig_message(msg: str) -> str:
    """Normalize structured failure message for signature v2 (K-P5-3: no frame line numbers)."""
    s = _SIG_UUID_RX.sub("<uuid>", str(msg or ""))
    s = _SIG_HEX_ADDR_RX.sub("0x?", s)
    s = " ".join(s.split())
    return s[:240]


def _compute_signature(
    failed_step: str,
    failing_ids: list[str],
    first_class: str,
    entries: list[dict] | None = None,
) -> str:
    if failed_step == "isolated_suite" and entries:
        pairs = sorted(
            (str(e.get("nodeid") or ""), _norm_sig_message(str(e.get("message") or "")))
            for e in entries
            if isinstance(e, dict)
        )
        if pairs:
            detail = ";".join(f"{nid}={msg}" for nid, msg in pairs)
            payload = f"v2|{failed_step}|{','.join(sorted(failing_ids))}|{first_class}|{detail}"
            return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    payload = f"{failed_step}|{','.join(sorted(failing_ids))}|{first_class}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _docker_image_exists(tag: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", tag], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def _resolve_non_root_user(image: str) -> str:
    p = subprocess.run(["docker", "image", "inspect", "--format", "{{.Config.User}}", image], capture_output=True, text=True)
    u = p.stdout.strip()
    if not u or u in ("root", "0", "0:0"):
        return "65532:65532"
    return u


def _extract_cli_target_json(image: str) -> str:
    p = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True, check=True)
    cfg = json.loads(p.stdout)[0]["Config"]
    argv = list(cfg.get("Entrypoint") or []) + list(cfg.get("Cmd") or [])
    if not argv:
        raise InfraError(f"CLI image {image} has no Entrypoint or Cmd")
    return json.dumps(argv)


def _sweep_run(run_id: str) -> None:
    cids = subprocess.run(["docker", "ps", "-aq", "--filter", f"label=darkfactory.run={run_id}"], capture_output=True, text=True).stdout.split()
    if cids:
        subprocess.run(["docker", "rm", "-f", *cids], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    nets = subprocess.run(["docker", "network", "ls", "-q", "--filter", f"label=darkfactory.run={run_id}"], capture_output=True, text=True).stdout.split()
    if nets:
        subprocess.run(["docker", "network", "rm", *nets], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


_TEST_FRAME_IN_RX = re.compile(r"(?m)^\S*(verification/stage-\d+/[^:\s]+):(\d+): in \S+")
_TEST_FRAME_SETUP_RX = re.compile(
    r"(?m)^\s*(?:file\s+)?\S*(verification/stage-\d+/[^:\s,]+)(?::(\d+)|,\s*line\s+(\d+))\s*$"
)
_EXC_PREFIX_RX = re.compile(r"^([A-Za-z_][\w.]*):\s*")
_SINGLE_IDENT_RX = re.compile(r"^[A-Za-z_][\w.]*$")
_E_LINE_EXC_RX = re.compile(r"(?m)^E\s+([A-Za-z_][\w.]*):\s*")
_FIXTURE_NOT_FOUND_RX = re.compile(r"fixture '[^']+' not found")
_NAMED_EXC_RX = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception|Failure))\b")


def _extract_test_frames(text: str) -> list[str]:
    frames: list[str] = []
    seen: set[str] = set()
    for m in _TEST_FRAME_IN_RX.finditer(text):
        f = f"{m.group(1)}:{m.group(2)}"
        if f not in seen:
            seen.add(f)
            frames.append(f)
    if not frames:
        for m in _TEST_FRAME_SETUP_RX.finditer(text):
            ln = m.group(2) or m.group(3)
            if ln:
                f = f"{m.group(1)}:{ln}"
                if f not in seen:
                    seen.add(f)
                    frames.append(f)
    return frames


def _extract_exc_class(kind: str, raw_msg: str, raw_text: str, attr_type: str | None) -> str:
    # V1.3.6 B1.1 FIX-1: for kind == "failure", extract ONLY from the first-line prefix
    # or a single-identifier message; never fall back to E-lines or free-text regex
    # (which false-positives on product HTTP 500 JSON diffs containing "NameError", etc.).
    msg = (raw_msg or "").strip()
    first_line = msg.splitlines()[0].strip() if msg else ""
    if kind == "failure":
        if first_line:
            m_pref = _EXC_PREFIX_RX.match(first_line)
            if m_pref:
                return m_pref.group(1)
            if _SINGLE_IDENT_RX.match(msg):
                return msg
        return "AssertionError"
    if kind == "setup_error":
        combined = (raw_msg or "") + "\n" + (raw_text or "")
        if _FIXTURE_NOT_FOUND_RX.search(combined):
            return "FixtureLookupError"
        if first_line:
            m_pref = _EXC_PREFIX_RX.match(first_line)
            if m_pref:
                return m_pref.group(1)
        e_hits = _E_LINE_EXC_RX.findall(raw_text or "")
        if e_hits:
            return e_hits[-1]
        return attr_type or "SetupError"
    # collection_error (always DEFECT in classify_failure_entry)
    if first_line:
        m_pref = _EXC_PREFIX_RX.match(first_line)
        if m_pref:
            return m_pref.group(1)
    e_hits = _E_LINE_EXC_RX.findall(raw_text or "")
    if e_hits:
        return e_hits[-1]
    m_named = _NAMED_EXC_RX.search(raw_text or "")
    if m_named:
        return m_named.group(1)
    return attr_type or "CollectionError"


def _compact_excerpt(raw_msg: str, raw_text: str, limit: int = 320) -> str:
    body = (raw_text or raw_msg or "").replace("\r\n", "\n").strip()
    clean = secretscan.redact(body, config=False)
    if len(clean) <= limit:
        return clean
    if _FIXTURE_NOT_FOUND_RX.search(clean):
        return clean[:limit]
    return clean[-limit:]


def _compact_message(kind: str, raw_msg: str, raw_text: str, limit: int = 320) -> str:
    msg = (raw_msg or "").replace("\r\n", "\n").strip()
    if kind == "collection_error" and msg.lower() == "collection failure" and (raw_text or "").strip():
        lines = [ln.strip() for ln in raw_text.replace("\r\n", "\n").splitlines() if ln.strip()]
        e_lines = [ln[1:].strip() for ln in lines if ln.startswith("E ") or ln.startswith("E\t")]
        detail = e_lines[-1] if e_lines else lines[0]
        msg = f"collection failure: {detail}"
    elif not msg and raw_text:
        lines = [ln.strip() for ln in raw_text.replace("\r\n", "\n").splitlines() if ln.strip()]
        msg = lines[-1] if lines else ""
    clean = secretscan.redact(msg, config=False)
    return clean[:limit]


def _parse_junit_details(xml_path: str) -> list[dict]:
    raw = safeio.read_regular_capped(xml_path, limit=10 * 1024 * 1024)
    if not raw:
        return []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []
    entries: list[dict] = []
    for tc in root.iter("testcase"):
        cls = tc.attrib.get("classname", "")
        name = tc.attrib.get("name", "")
        nid = f"{cls}::{name}" if cls else name
        fail = tc.find("failure")
        err = tc.find("error")
        node = fail if fail is not None else err
        if node is None:
            continue
        raw_msg = (node.attrib.get("message") or "").strip()
        raw_text = (node.text or "").strip()
        if fail is not None:
            kind = "failure"
        elif raw_msg.lower().startswith("collection failure"):
            kind = "collection_error"
        else:
            kind = "setup_error"
        exc_class = _extract_exc_class(kind, raw_msg, raw_text, node.attrib.get("type"))
        frames = _extract_test_frames(raw_text or raw_msg)
        if not frames and raw_msg:
            frames = _extract_test_frames(raw_msg)
        entries.append({
            "nodeid": nid,
            "kind": kind,
            "exc_class": exc_class,
            "message": _compact_message(kind, raw_msg, raw_text),
            "test_frames": frames,
            "has_test_frame": bool(frames),
            "excerpt": _compact_excerpt(raw_msg, raw_text, limit=320),
        })
    return entries


def _format_structured_failures(entries: list[dict], max_chars: int = 4500) -> str:
    if not entries:
        return ""
    lines: list[str] = []
    used = 0
    for idx, entry in enumerate(entries):
        kind = str(entry.get("kind") or "failure")
        nid = str(entry.get("nodeid") or "?")
        frames = entry.get("test_frames") or []
        loc = " -> ".join(str(f) for f in frames) if frames else "no-test-frame"
        msg = " ".join(str(entry.get("message") or "").splitlines()).strip()
        msg = secretscan.redact(msg, config=False)
        line = f"- [{kind}] {nid} ({loc}): {msg}"
        remaining = len(entries) - idx - 1
        reserve = len(f"\n... (+{remaining} more failures)") if remaining > 0 else 0
        sep = 1 if lines else 0
        if used + sep + len(line) + reserve > max_chars:
            if not lines:
                avail = max(16, max_chars - reserve)
                lines.append(line[:avail])
                if remaining > 0:
                    lines.append(f"... (+{remaining} more failures)")
            else:
                more = len(entries) - idx
                lines.append(f"... (+{more} more failures)")
            break
        lines.append(line)
        used += sep + len(line)
    out = "\n".join(lines)
    return out[:max_chars]


def _retain_raw_logs(
    log_dir: str,
    max_files: int = 200,
    max_bytes: int = 50 * 1024 * 1024,
) -> list[str]:
    if not os.path.isdir(log_dir):
        return []
    items: list[tuple[int, str, str, int]] = []
    total_bytes = 0
    for fn in os.listdir(log_dir):
        full = os.path.join(log_dir, fn)
        if not os.path.isfile(full) or os.path.islink(full):
            continue
        try:
            st = os.stat(full)
        except OSError:
            continue
        items.append((st.st_mtime_ns, fn, full, st.st_size))
        total_bytes += st.st_size
    items.sort(key=lambda it: (it[0], it[1]))
    deleted: list[str] = []
    while len(items) > 1 and (len(items) > max_files or total_bytes > max_bytes):
        _, _, full, sz = items.pop(0)
        try:
            os.unlink(full)
            deleted.append(full)
        except OSError:
            pass
        total_bytes -= sz
    return deleted


_ATTR_MODULE_RX = re.compile(r"^AttributeError:\s*module '[\w.]+' has no attribute\b")
_ATTR_HARNESS_RX = re.compile(
    r"^AttributeError:\s*'(?:_TimedSession|Session|Response|Page|Locator|BrowserContext)' object has no attribute\b"
)
_TYPE_SIG_RX = re.compile(
    r"^TypeError:\s+[\w.<>]+\(\)\s+(?:"
    r"missing \d+ required (?:positional|keyword-only) arguments?:"
    r"|takes (?:from \d+ to \d+|\d+(?: to \d+)?) positional arguments? but \d+ (?:was|were) given"
    r"|got an unexpected keyword argument\b"
    r"|got multiple values for argument\b"
    r"|got some positional-only arguments passed as keyword arguments:"
    r")"
)
_UNPACK_CALL_RX = re.compile(r"(?:^|[,(\s])\*\*?[A-Za-z_]")


def _lookup_test_source(rel_path: str, test_sources: dict[str, str] | None) -> str | None:
    if not test_sources or not rel_path:
        return None
    norm = rel_path.replace("\\", "/").lstrip("/")
    if norm.startswith("work/"):
        norm = norm[len("work/"):]
    if norm in test_sources:
        return test_sources[norm]
    for k, v in test_sources.items():
        kn = k.replace("\\", "/").lstrip("/")
        if kn == norm or kn.endswith("/" + norm) or norm.endswith("/" + kn):
            return v
    base = os.path.basename(norm)
    matches = [v for k, v in test_sources.items() if os.path.basename(k.replace("\\", "/")) == base]
    return matches[0] if len(matches) == 1 else None


def _call_site_has_unpacking(entry: dict, test_sources: dict[str, str] | None) -> bool:
    """Return True if the deepest test frame call site uses *args or **kwargs unpacking."""
    frames = entry.get("test_frames") or []
    if frames:
        deepest = str(frames[-1])
        if ":" in deepest:
            rel, ln_s = deepest.rsplit(":", 1)
            if ln_s.isdigit():
                ln = int(ln_s)
                src = _lookup_test_source(rel, test_sources)
                if src is not None:
                    try:
                        tree = ast.parse(src)
                    except SyntaxError:
                        lines = src.splitlines()
                        raw_line = lines[ln - 1] if 1 <= ln <= len(lines) else ""
                        return bool(_UNPACK_CALL_RX.search(raw_line))
                    calls_at_line = [
                        n for n in ast.walk(tree)
                        if isinstance(n, ast.Call)
                        and getattr(n, "lineno", 0) <= ln <= getattr(n, "end_lineno", getattr(n, "lineno", 0))
                    ]
                    if calls_at_line:
                        # Prefer calls whose own lineno == ln, else innermost spanning call
                        exact = [c for c in calls_at_line if getattr(c, "lineno", 0) == ln]
                        cand_calls = exact or calls_at_line
                        for c in cand_calls:
                            if any(isinstance(a, ast.Starred) for a in c.args) or any(k.arg is None for k in c.keywords):
                                return True
                        return False
                    lines = src.splitlines()
                    raw_line = lines[ln - 1] if 1 <= ln <= len(lines) else ""
                    return bool(_UNPACK_CALL_RX.search(raw_line))
    # Fallback when test_sources not supplied: inspect deepest frame line in excerpt
    excerpt = str(entry.get("excerpt") or "")
    if frames and excerpt:
        deepest = str(frames[-1])
        ex_lines = excerpt.splitlines()
        for idx, exl in enumerate(ex_lines):
            if deepest in exl and idx + 1 < len(ex_lines):
                code_line = ex_lines[idx + 1].strip()
                try:
                    t = ast.parse(code_line)
                    for n in ast.walk(t):
                        if isinstance(n, ast.Call):
                            if any(isinstance(a, ast.Starred) for a in n.args) or any(k.arg is None for k in n.keywords):
                                return True
                    return False
                except SyntaxError:
                    return bool(_UNPACK_CALL_RX.search(code_line))
    return False


def classify_failure_entry(
    entry: dict,
    test_sources: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Classify one _parse_junit_details entry as ('DEFECT' | 'PRODUCT', reason_tag)."""
    kind = str(entry.get("kind") or "failure")
    exc = str(entry.get("exc_class") or "")
    msg = str(entry.get("message") or "").strip()
    excerpt = str(entry.get("excerpt") or "")

    if kind == "collection_error":
        return "DEFECT", "collection_error"
    if kind == "setup_error":
        if exc == "FixtureLookupError" or _FIXTURE_NOT_FOUND_RX.search(msg + "\n" + excerpt):
            return "DEFECT", "missing_fixture"
        return "PRODUCT", "setup_error"
    if exc == "NameError":
        return "DEFECT", "name_error"
    if exc in ("ImportError", "ModuleNotFoundError", "SyntaxError", "IndentationError"):
        return "DEFECT", "import_or_syntax"
    if exc == "AttributeError":
        if _ATTR_MODULE_RX.match(msg):
            return "DEFECT", "attr_module"
        if _ATTR_HARNESS_RX.match(msg):
            return "DEFECT", "attr_harness_obj"
        return "PRODUCT", "data_attr_error"
    if exc == "TypeError":
        if _TYPE_SIG_RX.match(msg):
            if _call_site_has_unpacking(entry, test_sources):
                return "PRODUCT", "signature_unpacking"
            return "DEFECT", "signature_error"
        return "PRODUCT", "data_type_error"
    return "PRODUCT", "product_failure"


def classify_test_defect(
    entries: list[dict],
    *,
    rc: int = 1,
    test_sources: dict[str, str] | None = None,
    tests_total: int | None = None,
) -> dict:
    """Classify a pytest run into TEST_DEFECT / INFRA / PRODUCT (independent of HTTP traffic)."""
    defects: list[dict] = []
    product_failures: list[dict] = []
    by_nodeid: dict[str, str] = {}

    for e in (entries or []):
        label, tag = classify_failure_entry(e, test_sources=test_sources)
        by_nodeid[str(e.get("nodeid") or "")] = label
        tagged = dict(e, classification=label, defect_reason=tag)
        if label == "DEFECT":
            defects.append(tagged)
        else:
            product_failures.append(tagged)

    if rc == 3:
        return {
            "classification": "INFRA",
            "reason": "pytest_internal_error_rc_3",
            "defects": defects,
            "product_failures": product_failures,
            "by_nodeid": by_nodeid,
        }
    if any(e.get("kind") == "collection_error" for e in (entries or [])):
        return {
            "classification": "TEST_DEFECT",
            "reason": "collection_error",
            "defects": defects,
            "product_failures": product_failures,
            "by_nodeid": by_nodeid,
        }
    if rc == 4:
        return {
            "classification": "TEST_DEFECT",
            "reason": "pytest_usage_error_rc_4",
            "defects": defects,
            "product_failures": product_failures,
            "by_nodeid": by_nodeid,
        }
    if rc == 5:
        return {
            "classification": "TEST_DEFECT",
            "reason": "pytest_no_tests_collected_rc_5",
            "defects": defects,
            "product_failures": product_failures,
            "by_nodeid": by_nodeid,
        }
    if rc == 2 and not entries:
        return {
            "classification": "TEST_DEFECT",
            "reason": "pytest_collection_rc_2",
            "defects": defects,
            "product_failures": product_failures,
            "by_nodeid": by_nodeid,
        }
    if defects:
        return {
            "classification": "TEST_DEFECT",
            "reason": defects[0]["defect_reason"],
            "defects": defects,
            "product_failures": product_failures,
            "by_nodeid": by_nodeid,
        }
    return {
        "classification": "PRODUCT",
        "reason": "product_failure",
        "defects": defects,
        "product_failures": product_failures,
        "by_nodeid": by_nodeid,
    }


def _parse_junit(xml_path: str) -> tuple[int, int, list[str], str]:
    raw = safeio.read_regular_capped(xml_path, limit=10 * 1024 * 1024)
    if raw is None:
        return 0, 0, [], "NoJUnitXML"
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return 0, 0, [], "JUnitParseError"
    total = sum(1 for _ in root.iter("testcase"))
    details = _parse_junit_details(xml_path)
    failing_ids = sorted(e["nodeid"] for e in details)
    first_class = details[0]["exc_class"] if details else "None"
    return total, len(failing_ids), failing_ids, first_class


def _wait_proxy_ready(net_name: str, run_id: str, iface: str, health: str, timeout_s: float = 20.0) -> bool:
    probe_script = r"""
import http.client, os, socket, sys, time
iface = os.environ["IFACE"]
health = os.environ["HEALTH"]
deadline = time.monotonic() + float(os.environ.get("TMO", "20"))
while time.monotonic() < deadline:
    try:
        if iface == "cli":
            conn = http.client.HTTPConnection("sut", 8080, timeout=2.0)
            conn.request("GET", "/__df_ping")
            r = conn.getresponse()
            r.read()
            conn.close()
            if r.status == 200:
                sys.exit(0)
        elif health == "tcp":
            s = socket.create_connection(("cand", 8080), timeout=1.0)
            s.close()
            s2 = socket.create_connection(("sut", 8080), timeout=1.0)
            s2.close()
            sys.exit(0)
        else:
            path = health if health.startswith("/") else "/" + health
            conn = http.client.HTTPConnection("sut", 8080, timeout=2.0)
            conn.request("GET", path)
            r = conn.getresponse()
            r.read()
            conn.close()
            if 200 <= r.status < 400:
                sys.exit(0)
    except Exception:
        pass
    time.sleep(0.25)
sys.exit(1)
"""
    p = subprocess.run(
        [
            "docker", "run", "--rm",
            "--label", f"darkfactory.run={run_id}",
            "--network", net_name,
            "-e", f"IFACE={iface}",
            "-e", f"HEALTH={health}",
            "-e", f"TMO={timeout_s}",
            "python:3.12-alpine", "python3", "-c", probe_script,
        ],
        capture_output=True,
        text=True,
    )
    return p.returncode == 0


_UI_AUDIT_SCRIPT = r'''
import json, os, re, sys
from playwright.sync_api import sync_playwright

base_url = os.environ.get("DF_UI_BASE_URL", "http://sut:8080").rstrip("/")
try:
    ui_paths = json.loads(os.environ.get("DF_UI_PATHS", '["/"]'))
    if not isinstance(ui_paths, list) or not ui_paths:
        ui_paths = ["/"]
except Exception:
    ui_paths = ["/"]
ui_paths = [str(p) for p in ui_paths[:4] if isinstance(p, str) and p.startswith("/")] or ["/"]

_EXT_URL_RX = re.compile(r"^https?://(?!(?:sut|localhost|127\.0\.0\.1)(?::|/|$))", re.IGNORECASE)
pages = []

def _preview_names(idx):
    if idx == 0:
        return "/df-out/ui-preview.jpg", "/df-out/ui-preview-mobile.jpg"
    return f"/df-out/ui-preview-{idx}.jpg", f"/df-out/ui-preview-{idx}-mobile.jpg"

def _shot(page, dst):
    try:
        page.screenshot(path=dst, full_page=False, type="jpeg", quality=75)
        sz = os.path.getsize(dst)
        if sz > 1024 * 1024:
            page.screenshot(path=dst, full_page=False, type="jpeg", quality=50)
            sz = os.path.getsize(dst)
        return sz
    except Exception as exc:
        return {"error": str(exc)[:120]}

try:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for idx, path in enumerate(ui_paths):
            url = base_url + path
            audit = {
                "path": path,
                "url": url,
                "status": None,
                "content_type": "",
                "is_html": False,
                "has_csp": False,
                "has_nosniff": False,
                "has_viewport": False,
                "has_title": False,
                "has_h1": False,
                "interactive_controls": 0,
                "control_breakdown": {},
                "unlabeled_inputs": 0,
                "mobile_overflow_px": 0,
                "console_errors": [],
                "page_errors": [],
                "external_requests": [],
                "text_length": 0,
                "previews": {},
            }
            ctx = browser.new_context(viewport={"width": 1280, "height": 800})
            page = ctx.new_page()

            def _make_route(cur_audit):
                def _route_ext(route):
                    cur_audit["external_requests"].append(route.request.url[:160])
                    route.abort()
                return _route_ext

            page.route(_EXT_URL_RX, _make_route(audit))
            page.on("console", lambda m, a=audit: a["console_errors"].append(m.text[:160]) if m.type == "error" and "favicon" not in m.text.lower() else None)
            page.on("pageerror", lambda e, a=audit: a["page_errors"].append(str(e)[:160]))
            try:
                resp = page.goto(url, wait_until="networkidle", timeout=12000)
                if resp is not None:
                    audit["status"] = resp.status
                    hdrs = {k.lower(): v for k, v in resp.headers.items()}
                    ct = hdrs.get("content-type", "")
                    audit["content_type"] = ct
                    audit["is_html"] = "text/html" in ct.lower()
                    audit["has_csp"] = bool(hdrs.get("content-security-policy"))
                    audit["has_nosniff"] = "nosniff" in hdrs.get("x-content-type-options", "").lower()
                if audit["is_html"]:
                    info = page.evaluate("""() => {
                        const counts = {
                            form: document.querySelectorAll('form').length,
                            button: document.querySelectorAll('button, input[type="submit"], input[type="button"]').length,
                            input: document.querySelectorAll('input:not([type="hidden"]):not([type="submit"]):not([type="button"]), textarea, select').length,
                            link: document.querySelectorAll('a[href]').length,
                        };
                        const fields = Array.from(document.querySelectorAll('input:not([type="hidden"]):not([type="submit"]):not([type="button"]), textarea, select'));
                        let unlabeled = 0;
                        for (const el of fields) {
                            const hasAria = !!(el.getAttribute('aria-label') || el.getAttribute('aria-labelledby'));
                            const hasFor = el.id ? !!document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : false;
                            const inLabel = !!el.closest('label');
                            if (!hasAria && !hasFor && !inLabel) unlabeled += 1;
                        }
                        return {
                            has_viewport: !!document.querySelector('meta[name="viewport"]'),
                            has_title: (document.title || '').trim().length > 0,
                            has_h1: !!document.querySelector('h1'),
                            counts,
                            total_controls: counts.form + counts.button + counts.input + counts.link,
                            unlabeled_inputs: unlabeled,
                            text_length: (document.body ? (document.body.innerText || '').trim().length : 0),
                        };
                    }""")
                    audit["has_viewport"] = bool(info["has_viewport"])
                    audit["has_title"] = bool(info["has_title"])
                    audit["has_h1"] = bool(info["has_h1"])
                    audit["control_breakdown"] = info["counts"]
                    audit["interactive_controls"] = int(info["total_controls"])
                    audit["unlabeled_inputs"] = int(info["unlabeled_inputs"])
                    audit["text_length"] = int(info["text_length"])
                    desk_path, mob_path = _preview_names(idx)
                    audit["previews"][os.path.basename(desk_path)] = _shot(page, desk_path)
                    page.set_viewport_size({"width": 375, "height": 812})
                    page.wait_for_timeout(150)
                    ov = page.evaluate("() => Math.max(0, document.documentElement.scrollWidth - window.innerWidth)")
                    audit["mobile_overflow_px"] = int(ov or 0)
                    audit["previews"][os.path.basename(mob_path)] = _shot(page, mob_path)
            except Exception as exc:
                audit["error"] = str(exc)[:200]
            finally:
                ctx.close()
            pages.append(audit)
        browser.close()
except Exception as exc:
    pages.append({"path": ui_paths[0], "error": str(exc)[:200]})

def _worst_status(ps):
    codes = [p.get("status") for p in ps if p.get("status") is not None]
    if not codes:
        return None
    bad = [c for c in codes if c >= 400]
    return max(bad) if bad else codes[0]

summary = {
    "status": _worst_status(pages),
    "is_html": all(bool(p.get("is_html")) for p in pages) if pages else False,
    "interactive_controls": min((int(p.get("interactive_controls") or 0) for p in pages), default=0),
    "mobile_overflow_px": max((int(p.get("mobile_overflow_px") or 0) for p in pages), default=0),
    "console_errors": max((len(p.get("console_errors") or []) for p in pages), default=0),
    "page_errors": max((len(p.get("page_errors") or []) for p in pages), default=0),
    "external_requests": max((len(p.get("external_requests") or []) for p in pages), default=0),
    "has_csp": all(bool(p.get("has_csp")) for p in pages) if pages else False,
    "has_nosniff": all(bool(p.get("has_nosniff")) for p in pages) if pages else False,
    "unlabeled_inputs": max((int(p.get("unlabeled_inputs") or 0) for p in pages), default=0),
}
payload = {"pages": pages, "summary": summary}
if len(pages) == 1:
    for _k, _v in pages[0].items():
        if _k not in ("pages", "summary"):
            payload[_k] = _v
with open("/df-out/ui-audit.json", "w", encoding="utf-8") as f:
    json.dump(payload, f, indent=2)
'''

UI_PREVIEWS = ("ui-preview.jpg", "ui-preview-mobile.jpg")
UI_PREVIEW_NAME_RX = re.compile(r"^ui-preview(?:-[1-3])?(?:-mobile)?\.jpg$")
UI_PREVIEW_MAX_BYTES = 1024 * 1024

UI_STATE_MAX = 6
UI_STATE_MAX_JPEG = 1024 * 1024
UI_STATE_MAX_MANIFEST = 64 * 1024
UI_STATE_SLUG_RX = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
UI_STATE_NAME_RX = re.compile(r"^ui-state-[1-6](?:-mobile)?\.jpg$")
UI_STATE_PATH_RX = re.compile(r"^/[A-Za-z0-9._~/%?=&+:,;@!$'()*\[\]-]{0,199}$")
UI_STATE_INT_FIELDS = ("desktop_overflow_px", "mobile_overflow_px", "interactive_controls", "unlabeled_inputs")
UI_STATE_ERROR_CODES = ("screenshot_failed", "mobile_failed", "dom_failed")
JPEG_MAGIC = b"\xff\xd8\xff"


def _ui_state_int_or_none(v):
    return v if (isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100000) else None


def _sanitize_ui_state_entry(e) -> dict | None:
    if not isinstance(e, dict):
        return None
    slot = e.get("slot")
    if isinstance(slot, bool) or not isinstance(slot, int) or not 1 <= slot <= UI_STATE_MAX:
        return None
    name = e.get("name")
    if not isinstance(name, str) or not UI_STATE_SLUG_RX.fullmatch(name):
        return None
    path = e.get("path")
    out = {
        "slot": slot,
        "name": name,
        "path": path if (isinstance(path, str) and UI_STATE_PATH_RX.fullmatch(path)) else None,
        "error": e.get("error") if e.get("error") in UI_STATE_ERROR_CODES else None,
    }
    for k in UI_STATE_INT_FIELDS:
        out[k] = _ui_state_int_or_none(e.get(k))
    return out


def _collect_ui_states(ui_states_dir: str) -> tuple[list[dict], dict[str, bytes]]:
    """Safely collect sanitized ui-states manifest & JPEG slots (O_DIRECTORY|O_NOFOLLOW + dir_fd)."""
    dfd = safeio.open_dir_nofollow(ui_states_dir)
    if dfd is None:
        return [], {}
    try:
        raw_man = safeio.read_regular_at(dfd, "ui-states.json", limit=UI_STATE_MAX_MANIFEST)
        if raw_man is None:
            return [], {}
        try:
            man = json.loads(raw_man.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return [], {}
        if not isinstance(man, dict) or man.get("schema") != "df.ui_states/1":
            return [], {}
        raw_list = man.get("states")
        if not isinstance(raw_list, list):
            return [], {}
        by_slot: dict[int, dict] = {}
        files_out: dict[str, bytes] = {}
        for e in raw_list[: 4 * UI_STATE_MAX]:
            se = _sanitize_ui_state_entry(e)
            if se is None or se["slot"] in by_slot:
                continue
            d_name = f"ui-state-{se['slot']}.jpg"
            m_name = f"ui-state-{se['slot']}-mobile.jpg"
            d_bytes = safeio.read_regular_at(dfd, d_name, limit=UI_STATE_MAX_JPEG)
            if not d_bytes or d_bytes[:3] != JPEG_MAGIC:
                continue
            m_bytes = safeio.read_regular_at(dfd, m_name, limit=UI_STATE_MAX_JPEG)
            m_ok = bool(m_bytes and m_bytes[:3] == JPEG_MAGIC)
            se["desktop_file"] = d_name
            se["mobile_file"] = m_name if m_ok else None
            by_slot[se["slot"]] = se
            files_out[d_name] = d_bytes
            if m_ok and m_bytes is not None:
                files_out[m_name] = m_bytes
        return [by_slot[k] for k in sorted(by_slot)], files_out
    finally:
        try:
            os.close(dfd)
        except OSError:
            pass


def _ui_preview_names_for_index(idx: int) -> tuple[str, str]:
    if idx == 0:
        return "ui-preview.jpg", "ui-preview-mobile.jpg"
    return f"ui-preview-{idx}.jpg", f"ui-preview-{idx}-mobile.jpg"


def _summarize_ui_audit_pages(ui_audit: dict | None) -> dict | None:
    if not isinstance(ui_audit, dict):
        return None
    if isinstance(ui_audit.get("summary"), dict):
        return dict(ui_audit["summary"])
    return {
        "status": ui_audit.get("status"),
        "is_html": ui_audit.get("is_html"),
        "interactive_controls": ui_audit.get("interactive_controls", 0),
        "mobile_overflow_px": ui_audit.get("mobile_overflow_px", 0),
        "console_errors": len(ui_audit.get("console_errors") or []),
        "page_errors": len(ui_audit.get("page_errors") or []),
        "external_requests": len(ui_audit.get("external_requests") or []),
        "has_csp": ui_audit.get("has_csp", False),
        "has_nosniff": ui_audit.get("has_nosniff", False),
        "unlabeled_inputs": ui_audit.get("unlabeled_inputs", 0),
    }


def _capture_ui_audit(
    run_id: str,
    net_name: str,
    out_dir: str,
    ui_paths: list[str] | None = None,
) -> tuple[dict | None, dict[str, bytes]]:
    paths = [p for p in (ui_paths or ["/"]) if isinstance(p, str) and p.startswith("/")][:4] or ["/"]
    try:
        subprocess.run(
            [
                "docker", "run", "--rm",
                "--label", f"darkfactory.run={run_id}",
                "--network", net_name,
                "--cpus", "1.0",
                "--memory", "1024m",
                "--pids-limit", "512",
                "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges",
                "-v", f"{out_dir}:/df-out",
                "-e", "DF_UI_BASE_URL=http://sut:8080",
                "-e", f"DF_UI_PATHS={json.dumps(paths)}",
                "--entrypoint", "python3",
                _runner_image(),
                "-c", _UI_AUDIT_SCRIPT,
            ],
            capture_output=True,
            text=True,
            timeout=35 + 10 * len(paths),
        )
    except (subprocess.TimeoutExpired, OSError):
        return None, {}
    audit = safeio.read_json_regular(os.path.join(out_dir, "ui-audit.json"), None, limit=512 * 1024)
    if not isinstance(audit, dict):
        audit = None
    previews: dict[str, bytes] = {}
    dfd = safeio.open_dir_nofollow(out_dir)
    if dfd is not None:
        try:
            for name in sorted(os.listdir(out_dir)):
                if not UI_PREVIEW_NAME_RX.fullmatch(name):
                    continue
                data = safeio.read_regular_at(dfd, name, limit=UI_PREVIEW_MAX_BYTES)
                if data:
                    previews[name] = data
        finally:
            try:
                os.close(dfd)
            except OSError:
                pass
    return audit, previews


def _extract_image_rootfs(cand_image: str, dst_dir: str) -> None:
    os.makedirs(dst_dir, exist_ok=True)
    r_c = subprocess.run(["docker", "create", cand_image], capture_output=True, text=True)
    if r_c.returncode != 0:
        raise InfraError(f"docker create {cand_image} failed: {r_c.stderr}")
    cid = r_c.stdout.strip()
    try:
        p_exp = subprocess.Popen(["docker", "export", cid], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert p_exp.stdout is not None
        hardlinks: list[tuple[str, str]] = []
        with tarfile.open(fileobj=p_exp.stdout, mode="r|*") as tf:
            for member in tf:
                rel = posixpath.normpath(member.name.lstrip("./"))
                if not rel or rel == "." or rel.startswith(".."):
                    continue
                target = os.path.join(dst_dir, rel)
                parent = os.path.dirname(target)
                os.makedirs(parent, exist_ok=True)
                if member.isdir():
                    os.makedirs(target, exist_ok=True)
                    os.chmod(target, (member.mode & 0o777) or 0o755)
                elif member.issym():
                    if os.path.lexists(target):
                        os.unlink(target)
                    os.symlink(member.linkname, target)
                elif member.islnk():
                    link_rel = posixpath.normpath(member.linkname.lstrip("./"))
                    if link_rel and not link_rel.startswith(".."):
                        hardlinks.append((target, os.path.join(dst_dir, link_rel)))
                elif member.isfile():
                    src_f = tf.extractfile(member)
                    if src_f is not None:
                        with open(target, "wb") as out_f:
                            shutil.copyfileobj(src_f, out_f)
                        mode = member.mode & 0o777
                        os.chmod(target, mode if mode else 0o644)
        for target, existing in hardlinks:
            if os.path.exists(existing):
                if os.path.lexists(target):
                    os.unlink(target)
                try:
                    os.link(existing, target)
                except OSError:
                    shutil.copy2(existing, target)
        _, stderr_bytes = p_exp.communicate(timeout=30)
        if p_exp.returncode != 0:
            raise InfraError(f"docker export {cand_image} failed: {(stderr_bytes or b'').decode('utf-8', 'replace')}")
        os.chmod(dst_dir, 0o755)
    finally:
        subprocess.run(["docker", "rm", "-f", cid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _run_cli_organizer_check(
    run_id: str,
    cand_image: str,
    user_arg: str,
    tmp_out: str,
    cmd_str: str,
) -> subprocess.CompletedProcess:
    ep0 = ""
    workdir = ""
    r_ins = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{json .Config}}", cand_image],
        capture_output=True,
        text=True,
    )
    if r_ins.returncode == 0 and r_ins.stdout.strip():
        try:
            cfg = json.loads(r_ins.stdout.strip()) or {}
            ep = cfg.get("Entrypoint") or cfg.get("Cmd") or []
            workdir = str(cfg.get("WorkingDir") or "")
            if isinstance(ep, list) and ep:
                ep0 = str(ep[0] or "")
        except ValueError:
            pass
    if ep0 and not ep0.startswith("/") and workdir.startswith("/"):
        ep0 = posixpath.normpath(posixpath.join(workdir, ep0))
    ep_dir = posixpath.dirname(ep0) if ep0.startswith("/") else ""

    has_sh = (
        subprocess.run(
            [
                "docker", "run", "--rm",
                "--label", f"darkfactory.run={run_id}",
                "--network", "none",
                "--user", user_arg,
                "--entrypoint", "/bin/sh",
                cand_image, "-c", "true",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        ).returncode
        == 0
    )
    if has_sh and "jq" not in cmd_str:
        env_path = f"{ep_dir}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" if ep_dir else "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        r_direct = subprocess.run(
            [
                "docker", "run", "--rm",
                "--label", f"darkfactory.run={run_id}",
                "--network", "none",
                "--user", user_arg,
                "-e", f"PATH={env_path}",
                "--entrypoint", "/bin/sh",
                cand_image, "-c", cmd_str,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if r_direct.returncode != 127:
            return r_direct

    rootfs_dir = os.path.join(tmp_out, "cand_rootfs")
    if not os.path.isdir(rootfs_dir):
        _extract_image_rootfs(cand_image, rootfs_dir)

    mounts = ["-v", f"{rootfs_dir}:/df-cand-root:ro"]
    sys_prefixes = ("/bin/", "/sbin/", "/usr/bin/", "/usr/sbin/", "/usr/lib/", "/lib/", "/lib64/", "/etc/", "/proc/", "/sys/", "/dev/")
    if ep0.startswith("/") and not ep0.startswith(sys_prefixes):
        host_ep = os.path.join(rootfs_dir, ep0.lstrip("/"))
        if os.path.exists(host_ep):
            mounts.extend(["-v", f"{host_ep}:{ep0}:ro"])

    path_parts = ["/df-cand-root"]
    if ep_dir and ep_dir != "/":
        path_parts.append(f"/df-cand-root{ep_dir}")
    path_parts.extend([
        "/df-cand-root/usr/local/bin",
        "/df-cand-root/usr/bin",
        "/df-cand-root/bin",
        "/usr/local/sbin",
        "/usr/local/bin",
        "/usr/sbin",
        "/usr/bin",
        "/sbin",
        "/bin",
    ])
    return subprocess.run(
        [
            "docker", "run", "--rm",
            "--label", f"darkfactory.run={run_id}",
            "--network", "none",
            *mounts,
            "-e", f"PATH={':'.join(path_parts)}",
            "--entrypoint", "sh",
            _runner_image(),
            "-c", cmd_str,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )


def _handle_restart_request(
    ctrl_dir: str,
    req_name: str,
    cand_name: str,
    net_name: str,
    run_id: str,
    iface: str,
    health: str,
    stop_ev: threading.Event | None = None,
) -> None:
    req_path = os.path.join(ctrl_dir, req_name)
    raw_bytes = safeio.read_regular_capped(req_path, limit=65536)
    try:
        os.unlink(req_path)
    except OSError:
        pass
    if raw_bytes is None:
        return
    raw = raw_bytes.decode("utf-8", errors="replace")
    try:
        req = json.loads(raw)
    except ValueError:
        return
    req_id = str((req.get("id") if isinstance(req, dict) else "") or "").strip()
    if not req_id:
        return
    if stop_ev is not None and stop_ev.is_set():
        return
    ack_tmp = os.path.join(ctrl_dir, f".ack-{req_id}.tmp")
    ack_path = os.path.join(ctrl_dir, f"ack-{req_id}.json")
    try:
        r_kill = subprocess.run(
            ["docker", "kill", "-s", "SIGKILL", cand_name],
            capture_output=True, text=True, timeout=15,
        )
        if r_kill.returncode != 0:
            st = subprocess.run(
                ["docker", "inspect", "-f", "{{.State.Running}}", cand_name],
                capture_output=True, text=True, timeout=10,
            )
            if st.returncode != 0 or st.stdout.strip().lower() == "true":
                raise RuntimeError(f"docker kill failed: {(r_kill.stderr or r_kill.stdout).strip()[:200]}")
        stopped = False
        wait_stop = time.monotonic() + 10.0
        while time.monotonic() < wait_stop:
            st = subprocess.run(
                ["docker", "inspect", "-f", "{{.State.Running}}", cand_name],
                capture_output=True, text=True, timeout=10,
            )
            if st.returncode == 0 and st.stdout.strip().lower() == "false":
                stopped = True
                break
            time.sleep(0.1)
        if not stopped:
            raise RuntimeError("candidate container still running 10s after SIGKILL")
        if stop_ev is not None and stop_ev.is_set():
            return
        r_start = subprocess.run(
            ["docker", "start", cand_name],
            capture_output=True, text=True, timeout=20,
        )
        if r_start.returncode != 0:
            raise RuntimeError(f"docker start failed: {(r_start.stderr or r_start.stdout).strip()[:200]}")
        if not _wait_proxy_ready(net_name, run_id, iface, health, timeout_s=55.0):
            raise RuntimeError(f"candidate did not become healthy on {health} within 55s after SIGKILL restart")
        payload = {"ok": True, "id": req_id}
    except Exception as exc:
        payload = {"ok": False, "id": req_id, "error": str(exc)[:300]}
    if stop_ev is not None and stop_ev.is_set():
        return
    try:
        with open(ack_tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.chmod(ack_tmp, 0o666)
        os.replace(ack_tmp, ack_path)
    except OSError:
        pass


def _watch_restart_requests(
    ctrl_dir: str,
    cand_name: str,
    net_name: str,
    run_id: str,
    iface: str,
    health: str,
    stop_ev: threading.Event,
) -> None:
    while not stop_ev.is_set():
        try:
            names = sorted(os.listdir(ctrl_dir))
        except OSError:
            break
        for name in names:
            if stop_ev.is_set():
                break
            if name.startswith("req-") and name.endswith(".json"):
                _handle_restart_request(ctrl_dir, name, cand_name, net_name, run_id, iface, health, stop_ev=stop_ev)
        stop_ev.wait(0.15)


def _candidate_build_plan(wo: str, wo_status: dict[str, str], tree_sha: str) -> dict[str, str]:
    """Choose build mode & tag namespace (K17.7): separate df-cand-c: prevents cached reuse on no-cache WOs."""
    is_last = all(w == wo or s in ("ACCEPTED", "SUPERSEDED") for w, s in (wo_status or {}).items())
    if is_last or wo.startswith("WO-POLISH") or wo.startswith("WO-SCORE"):
        return {"mode": "build", "tag": f"df-cand:{tree_sha[:16]}"}
    return {"mode": "build-cached", "tag": f"df-cand-c:{tree_sha[:16]}"}


def _allow_build_net_env() -> dict[str, str]:
    cfg_p = seatctx.trusted_env("DF_CONFIG", "/opt/darkfactory/config.json") or "/opt/darkfactory/config.json"
    cfg = read_json(cfg_p, {}) or {}
    env = childenv.airgap_env(os.environ, cfg)
    env["DF_BASE_IMAGES_FILE"] = _allowlist_path()
    env["DF_EXECD_PATH"] = _execd_path()
    env["DF_PROBE_IMAGE"] = _probe_image()
    allow_net = (seatctx.trusted_env("DF_ALLOW_BUILD_NET", "") or "").strip()
    if not allow_net:
        if cfg.get("allow_build_net") is True:
            allow_net = "1"
    if allow_net:
        env["DF_ALLOW_BUILD_NET"] = allow_net
    else:
        env.pop("DF_ALLOW_BUILD_NET", None)
    return env


def _spec_allow_hosts(repo: str, stage: int) -> set[str]:
    return spec_allow_hosts(repo, stage)


def _wait_host_ready(net_name: str, run_id: str, host_alias: str, iface: str, health: str, timeout_s: float = 20.0) -> bool:
    probe_script = (
        "import os, socket, sys, time, urllib.request, urllib.error\n"
        "host = os.environ['HOST_ALIAS']; iface = os.environ['IFACE']; health = os.environ['HEALTH']; end = time.time() + float(os.environ['TMO'])\n"
        "while time.time() < end:\n"
        "  try:\n"
        "    if iface == 'http' and health.startswith('/'):\n"
        "      with urllib.request.urlopen(f'http://{host}:8080' + health, timeout=2) as r:\n"
        "        if 200 <= r.status < 300: sys.exit(0)\n"
        "    else:\n"
        "      s = socket.create_connection((host, 8080), timeout=2); s.close(); sys.exit(0)\n"
        "  except Exception:\n"
        "    time.sleep(0.25)\n"
        "sys.exit(1)\n"
    )
    p = subprocess.run(
        [
            "docker", "run", "--rm",
            "--label", f"darkfactory.run={run_id}",
            "--network", net_name,
            "-e", f"HOST_ALIAS={host_alias}",
            "-e", f"IFACE={iface}",
            "-e", f"HEALTH={health}",
            "-e", f"TMO={timeout_s}",
            "python:3.12-alpine", "python3", "-c", probe_script,
        ],
        capture_output=True,
        text=True,
    )
    return p.returncode == 0


def _flush_proxy_stats(run_id: str, net_name: str) -> None:
    """Explicit synchronous flush handshake before reading proxy.json (A2-7.6 / T7-12b)."""
    try:
        subprocess.run(
            [
                "docker", "run", "--rm",
                "--label", f"darkfactory.run={run_id}",
                "--network", net_name,
                "python:3.12-alpine", "python3", "-c",
                "import urllib.request; urllib.request.urlopen('http://sut:8080' + '/__df_flush', timeout=5).read()",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (subprocess.TimeoutExpired, OSError):
        pass


def _run_sla_probe_in_pair(
    *,
    run_id: str,
    net_name: str,
    out_dir: str,
    sla_script_path: str,
    sla_cfg: dict,
) -> dict:
    limit_s = float(sla_cfg["request_limit"])
    conc = int(sla_cfg.get("concurrency_limit") or 1)
    paths = list(sla_cfg.get("sla_probe_paths") or [])
    out_file = os.path.join(out_dir, "sla-probe.json")
    cmd = [
        "docker", "run", "--rm",
        "--label", f"darkfactory.run={run_id}",
        "--network", net_name,
        "--cpus", "2",
        "--memory", "2g",
        "--pids-limit", "512",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--read-only",
        "--tmpfs", "/tmp:rw,size=256m",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        "-v", f"{sla_script_path}:/df-sla/sla_probe.py:ro",
        "-v", f"{out_dir}:/df-out",
        "--entrypoint", "python3",
        _runner_image(),
        "/df-sla/sla_probe.py",
        "http://cand:8080",
        str(limit_s),
        str(conc),
        "/df-out/sla-probe.json",
        *paths,
    ]
    try:
        subprocess.run(cmd, capture_output=True, text=True, timeout=95.0)
    except subprocess.TimeoutExpired:
        return {
            "status": "TIMEOUT",
            "limit_s": limit_s,
            "concurrency": conc,
            "paths": paths,
            "runs": [],
            "flaky_first": False,
        }
    doc = safeio.read_json_regular(out_file, None, limit=512 * 1024)
    if isinstance(doc, dict) and doc.get("status"):
        return doc
    return {
        "status": "TIMEOUT",
        "limit_s": limit_s,
        "concurrency": conc,
        "paths": paths,
        "runs": [],
        "flaky_first": False,
    }


def _build_runner_cmd(
    *,
    run_id: str,
    net_name: str,
    tests_dir: str,
    plugin_path: str,
    out_dir: str,
    ctrl_dir: str,
    scope: list[str],
    changed: list[str],
    proxy_mode: str = "pass",
    extra_env: dict[str, str] | None = None,
    extra_pytest_args: list[str] | None = None,
    pair_tag: str | None = None,
    sla_cfg: dict | None = None,
    previous_base_url: str | None = None,
) -> list[str]:
    eff_pair = pair_tag if pair_tag is not None else ("pb" if proxy_mode == "pass" else proxy_mode.lower())
    is_mutant = proxy_mode in ("M1", "M2", "M3") or eff_pair != "pb"
    req_tmo = request_timeout_for(sla_cfg, "mutant" if is_mutant else "pb")
    sla_lim = (sla_cfg or {}).get("request_limit")
    cmd = [
        "docker", "run", "--rm",
        "--label", f"darkfactory.run={run_id}",
        "--network", net_name,
        "--pids-limit", "512",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "-v", f"{tests_dir}:/work/verification:ro",
        "-v", f"{plugin_path}:/df-plugins/df_req.py:ro",
        "-v", f"{out_dir}:/df-out",
        "-v", f"{ctrl_dir}:/df-ctrl",
        "-e", "DF_BASE_URL=http://sut:8080",
        "-e", "DF_CONTROL_DIR=/df-ctrl",
        "-e", "COLUMNS=240",
    ]
    env_map = dict(extra_env or {})
    env_map.setdefault("DF_REQUEST_LIMIT", str(req_tmo))
    env_map.setdefault("DF_SLA_LIMIT", "" if (is_mutant or sla_lim is None) else str(sla_lim))
    if previous_base_url and not is_mutant:
        env_map.setdefault("DF_PREVIOUS_BASE_URL", previous_base_url)
    if not is_mutant:
        env_map.setdefault("DF_UI_STATE_DIR", "/df-out/ui-states")
    for ek, ev in sorted(env_map.items()):
        cmd.extend(["-e", f"{ek}={ev}"])
    cmd.extend([
        _runner_image(),
        "/work/verification",
        "--import-mode=importlib",
        "--strict-markers",
        "-W", "error::pytest.PytestUnknownMarkWarning",
        f"--df-req-scope={','.join(scope)}",
        f"--df-req-changed={','.join(changed)}",
        "--df-req-report=/df-out/report.json",
        "--junitxml=/df-out/junit.xml",
        "-q",
        "--tb=short",
    ])
    if is_mutant:
        cmd.extend(["-m", "not sla and not upgrade", "-x"])
    if extra_pytest_args:
        cmd.extend(extra_pytest_args)
    return cmd


def _run_suite_pair(
    *,
    run_id: str,
    pair_tag: str,
    cand_image: str,
    iface: str,
    health: str,
    proxy_mode: str,
    mutant_seed: str,
    tests_dir: str,
    plugin_path: str,
    scope: list[str],
    changed: list[str],
    cpus: str,
    memory: str,
    timeout_s: int,
    org_checks: list[str] | None = None,
    sla_cfg: dict | None = None,
    sla_script_path: str | None = None,
    proxy_py_path: str | None = None,
    prev_image: str | None = None,
    prev_health: str | None = None,
) -> dict:
    sub_id = f"{run_id}-{pair_tag}"
    net_name = f"df-net-{sub_id}"
    cand_name = f"df-cand-{sub_id}"
    proxy_name = f"df-proxy-{sub_id}"
    prev_name = f"df-prev-{sub_id}"
    tmp_out = tempfile.mkdtemp(prefix=f"df-pair-{pair_tag}-")
    os.chmod(tmp_out, 0o777)
    stats_dir = os.path.join(tmp_out, "stats")
    out_dir = os.path.join(tmp_out, "out")
    ctrl_dir = os.path.join(tmp_out, "ctrl")
    os.makedirs(stats_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(ctrl_dir, exist_ok=True)
    os.chmod(stats_dir, 0o777)
    os.chmod(out_dir, 0o777)
    os.chmod(ctrl_dir, 0o777)
    if pair_tag == "pb" and proxy_mode not in ("M1", "M2", "M3"):
        ui_states_dir = os.path.join(out_dir, "ui-states")
        os.makedirs(ui_states_dir, exist_ok=True)
        os.chmod(ui_states_dir, 0o777)

    try:
        r_net = subprocess.run(
            ["docker", "network", "create", "--internal", "--label", f"darkfactory.run={run_id}", net_name],
            capture_output=True,
            text=True,
        )
        if r_net.returncode != 0:
            raise InfraError(f"network create failed: {r_net.stderr}")

        user_arg = _resolve_non_root_user(cand_image)
        cand_cmd = [
            "docker", "run", "-d",
            "--name", cand_name,
            "--label", f"darkfactory.run={run_id}",
            "--network", net_name,
            "--network-alias", "cand",
            "--cpus", cpus,
            "--memory", memory,
            "--user", user_arg,
            "-e", "PORT=8080",
        ]
        if iface == "cli":
            cli_target = _extract_cli_target_json(cand_image)
            cand_cmd += [
                "-v", f"{_execd_path()}:/df-execd:ro",
                "--entrypoint", "/df-execd",
                "-e", f"DF_CLI_TARGET={cli_target}",
            ]
            if proxy_mode in ("M1", "M2", "M3"):
                cand_cmd += ["-e", f"DF_MUTANT_MODE={proxy_mode}"]
        cand_cmd.append(cand_image)
        r_c = subprocess.run(cand_cmd, capture_output=True, text=True)
        if r_c.returncode != 0:
            raise InfraError(f"candidate start failed: {r_c.stderr}")

        prev_base_url: str | None = None
        if prev_image and pair_tag == "pb" and iface == "http":
            prev_user = _resolve_non_root_user(prev_image)
            prev_cmd = [
                "docker", "run", "-d",
                "--name", prev_name,
                "--label", f"darkfactory.run={run_id}",
                "--network", net_name,
                "--network-alias", "prev",
                "--cpus", cpus,
                "--memory", memory,
                "--pids-limit", "512",
                "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges",
                "--user", prev_user,
                "-e", "PORT=8080",
                prev_image,
            ]
            r_pv = subprocess.run(prev_cmd, capture_output=True, text=True)
            if r_pv.returncode != 0:
                raise InfraError(f"previous stage container start failed: {r_pv.stderr}")
            if not _wait_host_ready(net_name, run_id, "prev", "http", prev_health or health, timeout_s=20.0):
                p_logs = subprocess.run(["docker", "logs", prev_name], capture_output=True, text=True)
                raise InfraError(f"previous stage container failed readiness check: {(p_logs.stdout + p_logs.stderr)[-600:]}")
            prev_base_url = "http://prev:8080"

        eff_proxy_py = proxy_py_path or os.path.join(_HERE, "faultproxy", "proxy.py")
        proxy_cmd = [
            "docker", "run", "-d",
            "--name", proxy_name,
            "--label", f"darkfactory.run={run_id}",
            "--network", net_name,
            "--network-alias", "sut",
            "-v", f"{stats_dir}:/df-stats",
            *(["-v", f"{eff_proxy_py}:/proxy.py:ro"] if os.path.isfile(eff_proxy_py) else []),
            "-e", "UPSTREAM_URL=http://cand:8080",
            "-e", f"PROXY_MODE={proxy_mode if iface == 'http' else 'pass'}",
            "-e", f"PROXY_INTERFACE={iface}",
            "-e", f"HEALTH_PATH={health}",
            "-e", f"MUTANT_SEED={mutant_seed}",
            "-e", "STATS_PATH=/df-stats/proxy.json",
            "-e", "PORT=8080",
            _proxy_image(),
        ]
        r_p = subprocess.run(proxy_cmd, capture_output=True, text=True)
        if r_p.returncode != 0:
            raise InfraError(f"proxy start failed: {r_p.stderr}")

        if not _wait_proxy_ready(net_name, run_id, iface, health, timeout_s=20.0):
            r_logs = subprocess.run(["docker", "logs", cand_name], capture_output=True, text=True)
            cand_logs = ((r_logs.stdout or "") + "\n" + (r_logs.stderr or "")).strip()
            r_px = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", proxy_name], capture_output=True, text=True)
            proxy_running = r_px.returncode == 0 and r_px.stdout.strip().lower() == "true"
            if pair_tag == "pb" and proxy_running:
                return {
                    "rc": 1,
                    "output": f"candidate failed readiness check on {health}:\n{cand_logs[-1200:]}",
                    "report": {},
                    "stats": {"requests_seen": 0, "mutant_applied": 0, "by_test": {}},
                    "tests_total": 1,
                    "tests_failed": 1,
                    "failing_ids": ["candidate_readiness"],
                    "first_class": "ReadinessError",
                    "failure_details": [],
                    "organizer_checks_ok": True,
                    "organizer_output": "",
                }
            raise InfraError(f"pair {pair_tag} failed readiness check; cand logs:\n{cand_logs[-600:]}")

        runner_cmd = _build_runner_cmd(
            run_id=run_id,
            net_name=net_name,
            tests_dir=tests_dir,
            plugin_path=plugin_path,
            out_dir=out_dir,
            ctrl_dir=ctrl_dir,
            scope=scope,
            changed=changed,
            proxy_mode=proxy_mode,
            pair_tag=pair_tag,
            sla_cfg=sla_cfg,
            previous_base_url=prev_base_url,
        )
        stop_restart = threading.Event()
        restart_thr = threading.Thread(
            target=_watch_restart_requests,
            args=(ctrl_dir, cand_name, net_name, run_id, iface, health, stop_restart),
            daemon=True,
        )
        restart_thr.start()
        try:
            r_run = subprocess.run(runner_cmd, capture_output=True, text=True, timeout=timeout_s)
            rc = r_run.returncode
            output = (r_run.stdout or "") + "\n" + (r_run.stderr or "")
        except subprocess.TimeoutExpired:
            rc = 124
            output = f"runner timed out after {timeout_s}s"
        finally:
            stop_restart.set()
            restart_thr.join(timeout=3.0)

        org_ok = True
        org_out = ""
        if rc == 0 and org_checks:
            for idx, cmd_str in enumerate(org_checks, 1):
                if iface == "http":
                    r_org = subprocess.run(
                        [
                            "docker", "run", "--rm",
                            "--label", f"darkfactory.run={run_id}",
                            "--network", f"container:{proxy_name}",
                            "-e", "BASE_URL=http://127.0.0.1:8080",
                            "-e", "PORT=8080",
                            "--entrypoint", "sh",
                            _runner_image(),
                            "-c", cmd_str,
                        ],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                else:
                    r_org = _run_cli_organizer_check(run_id, cand_image, user_arg, tmp_out, cmd_str)
                org_out += f"[ORG_{idx} rc={r_org.returncode}] {r_org.stdout}{r_org.stderr}\n"
                if r_org.returncode != 0:
                    org_ok = False
                    break

        _flush_proxy_stats(run_id, net_name)
        report = safeio.read_json_regular(os.path.join(out_dir, "report.json"), {}, limit=5 * 1024 * 1024)
        if not isinstance(report, dict):
            report = {}
        stats = safeio.read_json_regular(
            os.path.join(stats_dir, "proxy.json"),
            {"requests_seen": 0, "mutant_applied": 0, "by_test": {}},
            limit=5 * 1024 * 1024,
        )
        if not isinstance(stats, dict):
            stats = {"requests_seen": 0, "mutant_applied": 0, "by_test": {}}
        junit_path = os.path.join(out_dir, "junit.xml")
        total, failed, failing_ids, first_class = _parse_junit(junit_path)
        failure_details = _parse_junit_details(junit_path)

        sla_result = None
        if (
            pair_tag == "pb"
            and iface == "http"
            and rc == 0
            and failed == 0
            and org_ok
            and isinstance(sla_cfg, dict)
            and sla_cfg.get("request_limit") is not None
            and sla_cfg.get("sla_probe_paths")
        ):
            eff_sla_script = sla_script_path or os.path.join(_HERE, "sla_probe.py")
            sla_result = _run_sla_probe_in_pair(
                run_id=run_id,
                net_name=net_name,
                out_dir=out_dir,
                sla_script_path=eff_sla_script,
                sla_cfg=sla_cfg,
            )

        ui_audit = None
        ui_previews: dict[str, bytes] = {}
        sla_ok_for_ui = sla_result is None or sla_result.get("status") not in ("FAIL", "TIMEOUT")
        if pair_tag == "pb" and iface == "http" and rc == 0 and failed == 0 and org_ok and sla_ok_for_ui:
            ui_paths = (sla_cfg or {}).get("ui_paths") if isinstance(sla_cfg, dict) else None
            ui_audit, ui_previews = _capture_ui_audit(run_id, net_name, out_dir, ui_paths=ui_paths)
            ui_states, ui_state_files = _collect_ui_states(os.path.join(out_dir, "ui-states"))
            if ui_states:
                if isinstance(ui_audit, dict):
                    ui_audit["states"] = ui_states
                else:
                    ui_audit = {"states": ui_states}
                ui_previews.update(ui_state_files)
        return {
            "rc": rc,
            "output": output,
            "report": report,
            "stats": stats,
            "tests_total": total,
            "tests_failed": failed,
            "failing_ids": failing_ids,
            "first_class": first_class,
            "failure_details": failure_details,
            "organizer_checks_ok": org_ok,
            "organizer_output": org_out,
            "sla_result": sla_result,
            "ui_audit": ui_audit,
            "ui_previews": ui_previews,
        }
    finally:
        for cname in (proxy_name, cand_name, prev_name):
            subprocess.run(["docker", "rm", "-f", cname], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["docker", "network", "rm", net_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(tmp_out, ignore_errors=True)


def _export_tests_for_gate(repo: str, stage: int, use_worktree: bool, dst_dir: str) -> tuple[str, dict[str, bytes]]:
    for s in range(1, stage + 1):
        prefix = f"verification/stage-{s}/"
        files = _read_worktree_files(repo, prefix) if (use_worktree and s == stage) else _read_head_tree_files(repo, prefix)
        for rel, data in files.items():
            sub_rel = rel[len("verification/"):]
            full = os.path.join(dst_dir, sub_rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(data)
    cur_prefix = f"verification/stage-{stage}/"
    cur_files = _read_worktree_files(repo, cur_prefix) if use_worktree else _read_head_tree_files(repo, cur_prefix)
    return hash_file_map(cur_files), cur_files


def _write_outputs(
    repo: str,
    receipt: dict,
    details: str,
    *,
    ui_audit: dict | None = None,
    ui_previews: dict[str, bytes] | None = None,
) -> tuple[str, str]:
    n = receipt["stage"]
    wo = receipt["work_order"]
    k = receipt["attempt"]
    master_dir = os.path.join(state_dir(), "receipts")
    os.makedirs(master_dir, exist_ok=True)
    master_path = os.path.join(master_dir, f"{n}-{wo}-a{k}.json")
    # V1.3.4 T3: receipts are JSON config to the organizers' scan; `=` is written as \u003d
    # (a test id such as `[api_key=x]` would read as an env-assignment) and the master and
    # its repo copy stay byte-identical.
    raw_bytes = (secretscan.safe_json_text(json.dumps(receipt, indent=2, sort_keys=True)) + "\n").encode("utf-8")
    tmp = f"{master_path}.tmp.{os.getpid()}"
    with open(tmp, "wb") as f:
        f.write(raw_bytes)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, master_path)

    copy_rel = f"review/stage-{n}/receipts/{wo}-a{k}.json"
    copy_full = os.path.join(repo, copy_rel)
    os.makedirs(os.path.dirname(copy_full), exist_ok=True)
    with open(copy_full, "wb") as f:
        f.write(raw_bytes)

    if ui_audit is not None:
        audit_bytes = (secretscan.safe_json_text(json.dumps(ui_audit, indent=2, sort_keys=True)) + "\n").encode("utf-8")
        with open(os.path.join(master_dir, f"{n}-{wo}-a{k}-ui-audit.json"), "wb") as f:
            f.write(audit_bytes)
        if receipt.get("verdict") == "ACCEPT":
            with open(os.path.join(repo, f"review/stage-{n}/ui-audit.json"), "wb") as f:
                f.write(audit_bytes)
        if isinstance(ui_audit, dict) and isinstance(ui_audit.get("states"), list) and ui_audit["states"]:
            states_doc = {"schema": "df.ui_states/1", "states": ui_audit["states"]}
            states_bytes = (secretscan.safe_json_text(json.dumps(states_doc, indent=2, sort_keys=True)) + "\n").encode("utf-8")
            with open(os.path.join(master_dir, f"{n}-{wo}-a{k}-ui-states.json"), "wb") as f:
                f.write(states_bytes)
            if receipt.get("verdict") == "ACCEPT":
                os.makedirs(os.path.join(repo, f"review/stage-{n}"), exist_ok=True)
                with open(os.path.join(repo, f"review/stage-{n}/ui-states.json"), "wb") as f:
                    f.write(states_bytes)
    for name, data in sorted((ui_previews or {}).items()):
        if not (UI_PREVIEW_NAME_RX.fullmatch(name) or UI_STATE_NAME_RX.fullmatch(name)) or not data or len(data) > UI_PREVIEW_MAX_BYTES:
            continue
        with open(os.path.join(master_dir, f"{n}-{wo}-a{k}-{name}"), "wb") as f:
            f.write(data)
        if receipt.get("verdict") == "ACCEPT":
            os.makedirs(os.path.join(repo, f"review/stage-{n}"), exist_ok=True)
            with open(os.path.join(repo, f"review/stage-{n}/{name}"), "wb") as f:
                f.write(data)

    fm = render_verdict_frontmatter(receipt, copy_rel)
    verdict_full = os.path.join(repo, "review", "VERDICT.md")
    os.makedirs(os.path.dirname(verdict_full), exist_ok=True)
    sla_m = (receipt.get("metrics") or {}).get("sla") if isinstance(receipt.get("metrics"), dict) else None
    if receipt["verdict"] == "REJECT" and receipt.get("reason") == "TEST_DEFECT":
        body = "\n## DEFECTS\n\n- Test suite defect detected; verifier retest required.\n"
    elif receipt["verdict"] == "REJECT" and isinstance(sla_m, dict) and sla_m.get("status") in ("FAIL", "TIMEOUT"):
        body = "\n## DEFECTS\n\n" + "\n".join(_format_sla_failure_lines(sla_m)) + "\n"
    elif receipt["verdict"] == "REJECT":
        body = "\n## DEFECTS\n\n"
    else:
        body = "\n## DEFECTS\n\nnone\n"
    with open(verdict_full, "w", encoding="utf-8", newline="\n") as f:
        f.write(secretscan.redact(fm + body, config=False))

    log_dir = os.path.join(state_dir(), "logs", "gate")
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, f"{n}-{wo}-a{k}-{receipt['run_id']}.log")
    with open(log_path, "w", encoding="utf-8") as f:
        f.write(details)
    _retain_raw_logs(log_dir)
    return master_path, log_path


def _cumulative_changed_specs(repo: str, stage: int, plan_st: dict) -> list[str]:
    last_changed: dict[str, int] = {}
    for s in range(2, stage + 1):
        raw_l = _read_head_file(repo, f"plan/stage-{s}/ledger.md")
        if not raw_l:
            continue
        parsed_l, _ = parse_ledger(raw_l)
        if not parsed_l:
            continue
        for rid, rinfo in (parsed_l.get("reqs") or {}).items():
            if rinfo.get("status") in ("CHANGED", "REMOVED"):      # V1.3.4 T10: a REMOVED REQ's older tests leave too
                last_changed[rid] = s
    for rid in list(plan_st.get("changed_reqs") or []) + list(plan_st.get("removed_reqs") or []):
        last_changed[rid] = max(last_changed.get(rid, 0), stage)
    return [f"{rid}:{stg}" for rid, stg in sorted(last_changed.items())]


def _execute_gate_once(run_id: str) -> tuple[dict, str, dict | None, bytes | None]:
    repo = _repo()
    turn = read_json(os.path.join(state_dir(), "turn", "gate-verifier.json"))
    if not turn or turn.get("case") != "VERIFY":
        raise InfraError("no active VERIFY turn in $DF_STATE/turn/gate-verifier.json")

    n = int(turn["stage"])
    wo = str(turn["wo"])
    k = int(turn["attempt"])
    key = str(turn["key"])
    cand_sha = str(turn["in_commit_sha"])

    plan_raw = _read_head_file(repo, f"plan/stage-{n}/state.json")
    rev_raw = _read_head_file(repo, f"review/stage-{n}/state.json")
    if not plan_raw or not rev_raw:
        raise InfraError(f"missing plan or review state for stage {n}")
    plan_st = json.loads(plan_raw)
    rev_st = json.loads(rev_raw)

    wo_info = (plan_st.get("wo") or {}).get(wo)
    if not wo_info:
        raise InfraError(f"WO {wo} not found in plan/stage-{n}/state.json")
    wo_reqs = list(wo_info.get("reqs") or [])
    scope = list(dict.fromkeys(
        list(plan_st.get("baseline_reqs") or [])
        + [r for wid, winfo in plan_st.get("wo", {}).items() if winfo.get("status") == "ACCEPTED" for r in winfo.get("reqs", [])]
        + wo_reqs
    ))
    changed_reqs = _cumulative_changed_specs(repo, n, plan_st)
    sc_hash = scope_hash(scope)

    gate_sh_path = os.path.join(repo, "verification", "gate.sh")
    gate_sha = hashlib.sha256(open(gate_sh_path, "rb").read()).hexdigest() if os.path.isfile(gate_sh_path) else None

    mut_path = os.path.join(state_dir(), "mutants", key.replace("/", "_") + ".json")
    mut_rec = read_json(mut_path, {"survivals": 0, "tests": []}) or {"survivals": 0, "tests": []}
    use_worktree = mut_rec.get("survivals", 0) >= 1
    tests_source = "worktree-after-mutant" if use_worktree else "HEAD"

    ledger_head_raw = _read_head_file(repo, f"plan/stage-{n}/ledger.md")
    sla_cfg = resolve_sla(plan_st, ledger_head_raw)
    exit_codes: dict[str, int | None] = {
        "diff_audit": None,
        "static_scan": None,
        "docker_build": None,
        "airgap_boot": None,
        "isolated_suite": None,
        "sla_probe": None,
        "mutation_smoke": None,
    }
    durations: dict[str, float] = {}
    metrics = {
        "tests_total": 0,
        "tests_failed": 0,
        "failing_ids": [],
        "failing_reqs": [],
        "failing_tests_by_req": {},
        "structured_failures": [],
        "requests_seen": 0,
        "requests_by_failing_test": {},
        "mutants": {},
        "mutant_details": {},
        "mutation": "ok",
        "organizer_checks_ok": True,
        "durations_s": durations,
    }
    logs: list[str] = []

    tmp_root = tempfile.mkdtemp(prefix=f"df-gate-{run_id}-")
    cand_dir = os.path.join(tmp_root, "cand")
    tests_dir = os.path.join(tmp_root, "tests")
    os.makedirs(cand_dir)
    os.makedirs(tests_dir)

    def make_receipt(verdict: str, route_val: str, reason_val: str, tree_sha: str, tests_sha: str, sig: str | None = None) -> dict:
        return {
            "schema": "df.receipt/1.2",
            "run_id": run_id,
            "key": key,
            "stage": n,
            "work_order": wo,
            "attempt": k,
            "commit_sha": cand_sha,
            "tree_sha": tree_sha,
            "tests_sha256": tests_sha,
            "tests_source": tests_source,
            "scope": scope,
            "scope_hash": sc_hash,
            "verdict": verdict,
            "route": route_val,
            "reason": reason_val,
            "signature": sig,
            "exit_codes": exit_codes,
            "metrics": metrics,
            "gate_sha256": gate_sha,
            "hmac": None,
        }

    def fail_step(
        step: str,
        failing_ids: list[str],
        first_class: str,
        msg: str,
        tree_sha: str,
        tests_sha: str,
        entries: list[dict] | None = None,
    ) -> tuple[dict, str, dict | None, bytes | None]:
        exit_codes[step] = 1
        logs.append(f"[{step} FAIL] {msg}")
        sig = _compute_signature(step, failing_ids, first_class, entries=entries)
        prev = _prev_signature(rev_st, wo)
        n_failed = max(1, len(failing_ids))
        metrics["tests_failed"] = max(metrics["tests_failed"], n_failed)
        if not metrics["failing_ids"]:
            metrics["failing_ids"] = failing_ids
        r_act, r_reason = route.route_reject(
            k,
            sig,
            prev.get("sig"),
            n_failed,
            prev.get("n_failed"),
            rev_st.get("repairs_sent", 0),
            rev_st.get("cap", 6),
        )
        return make_receipt("REJECT", r_act, r_reason, tree_sha, tests_sha, sig), "\n".join(logs), None, None

    try:
        tree_sha = _export_candidate(repo, cand_sha, n, cand_dir)
        tests_sha, cur_test_files = _export_tests_for_gate(repo, n, use_worktree, tests_dir)

        t0 = time.monotonic()
        manifest_errs = verify_infra_manifest(repo, _manifest_path())
        base_sha = plan_st.get("last_accepted_sha") or plan_st.get("stage_init_sha")
        range_errs = _check_commit_range_paths(repo, n, base_sha, cand_sha)
        if manifest_errs or range_errs:
            exit_codes["diff_audit"] = 1
            durations["diff_audit"] = max(0.0, round(time.monotonic() - t0, 3))
            logs.append("[diff_audit INFRA] " + "; ".join(manifest_errs + range_errs))
            return make_receipt("INFRA", "ESCALATE", "INFRA", tree_sha, tests_sha), "\n".join(logs), None, None

        head_cur_files = _read_head_tree_files(repo, f"verification/stage-{n}/")
        head_py = {p: b.decode("utf-8", errors="replace") for p, b in head_cur_files.items() if p.endswith(".py")}
        cur_py = {p: b.decode("utf-8", errors="replace") for p, b in cur_test_files.items() if p.endswith(".py")}
        s_errs = guards.strengthen_only(head_py, cur_py, retest=set())
        if s_errs:
            durations["diff_audit"] = max(0.0, round(time.monotonic() - t0, 3))
            return fail_step("diff_audit", ["strengthen_only"], "StrengthenOnlyError", "; ".join(s_errs), tree_sha, tests_sha)

        for rej in rev_st.get("rejected") or []:
            if rej.get("tree") == tree_sha and rej.get("tests") == tests_sha and rej.get("scope") == sc_hash:
                exit_codes["diff_audit"] = 1
                durations["diff_audit"] = max(0.0, round(time.monotonic() - t0, 3))
                logs.append("[diff_audit TREE] duplicate (tree, tests, scope) already rejected")
                return make_receipt("REJECT", "ESCALATE", "TREE", tree_sha, tests_sha), "\n".join(logs), None, None

        cand_texts = _collect_text_files(cand_dir)
        non_vendor = {rel: txt for rel, txt in cand_texts.items() if not rel.startswith("vendor/") and "/vendor/" not in rel}
        ag_hits: list[str] = []
        for rel, txt in non_vendor.items():
            for rx, desc in ANTI_GAMING_PATTERNS:
                if rx.search(txt):
                    ag_hits.append(f"{rel}: {desc}")
        if ag_hits:
            durations["diff_audit"] = max(0.0, round(time.monotonic() - t0, 3))
            return fail_step("diff_audit", ["anti_gaming"], "AntiGamingError", "; ".join(ag_hits[:10]), tree_sha, tests_sha)

        prev_defects = []
        for vpath in rev_st.get("verdicts") or []:
            raw_v = _read_head_file(repo, vpath)
            if raw_v:
                prev_defects.append(extract_defects_section(raw_v))
        if prev_defects:
            spec_text = (_read_head_file(repo, f"plan/stage-{n}/ledger.md") or "") + "\n" + (_read_head_file(repo, f"plan/stage-{n}/dispatch.md") or "")
            repro_hits = guards.repro_literal_hits(non_vendor, "\n".join(prev_defects), spec_text)
            if repro_hits:
                durations["diff_audit"] = max(0.0, round(time.monotonic() - t0, 3))
                desc = ", ".join(f"{p}:{lit}" for p, lit in repro_hits[:10])
                return fail_step("diff_audit", ["repro_hardcoding"], "ReproHardcodingError", desc, tree_sha, tests_sha)

        df_errs = _check_dockerfile_allowlist(os.path.join(cand_dir, "Dockerfile"), _allowlist_path())
        if df_errs:
            durations["diff_audit"] = max(0.0, round(time.monotonic() - t0, 3))
            return fail_step("diff_audit", ["dockerfile_allowlist"], "AllowlistError", "; ".join(df_errs), tree_sha, tests_sha)

        exit_codes["diff_audit"] = 0
        durations["diff_audit"] = max(0.0, round(time.monotonic() - t0, 3))
        logs.append("[diff_audit PASS]")

        t0 = time.monotonic()
        scan_hits = guards.static_scan(cand_texts, extra_allow_hosts=_spec_allow_hosts(repo, n))
        durations["static_scan"] = max(0.0, round(time.monotonic() - t0, 3))
        if scan_hits:
            desc = "; ".join(f"{rel}: {host}" for rel, host in scan_hits[:20])
            return fail_step("static_scan", sorted({f"{rel}:{host}" for rel, host in scan_hits}), "ExternalHostError", desc, tree_sha, tests_sha)
        exit_codes["static_scan"] = 0
        logs.append("[static_scan PASS]")

        t0 = time.monotonic()
        wo_status_map = {
            wid: str((winfo or {}).get("status") or "")
            for wid, winfo in (plan_st.get("wo") or {}).items()
        }
        bplan = _candidate_build_plan(wo, wo_status_map, tree_sha)
        cand_tag = bplan["tag"]
        if not _docker_image_exists(cand_tag):
            r_b = subprocess.run(
                [_airgap_bin(repo), bplan["mode"], cand_dir, cand_tag],
                capture_output=True,
                text=True,
                timeout=600,
                env=_allow_build_net_env(),
            )
            durations["docker_build"] = max(0.0, round(time.monotonic() - t0, 3))
            if r_b.returncode != 0:
                return fail_step("docker_build", ["docker_build"], "DockerBuildError", (r_b.stdout + "\n" + r_b.stderr)[-1200:], tree_sha, tests_sha)
        else:
            durations["docker_build"] = max(0.0, round(time.monotonic() - t0, 3))
        exit_codes["docker_build"] = 0
        logs.append(f"[docker_build PASS] tag={cand_tag}")

        iface, health, org_checks = _resolve_iface_health(repo, n, cand_dir)
        if iface not in ("http", "cli") or not health or health == "unspecified":
            return fail_step("airgap_boot", ["invalid_interface_health"], "ConfigError", f"INTERFACE={iface} HEALTH={health}", tree_sha, tests_sha)

        t0 = time.monotonic()
        r_pa = subprocess.run(
            [_airgap_bin(repo), "phase-a", cand_tag, iface, health, run_id, "25"],
            capture_output=True,
            text=True,
            timeout=45,
            env=_allow_build_net_env(),
        )
        durations["airgap_boot"] = max(0.0, round(time.monotonic() - t0, 3))
        if r_pa.returncode != 0:
            return fail_step("airgap_boot", ["airgap_boot"], "AirgapBootError", (r_pa.stdout + "\n" + r_pa.stderr)[-1000:], tree_sha, tests_sha)
        exit_codes["airgap_boot"] = 0
        logs.append(f"[airgap_boot PASS] {r_pa.stdout.strip()}")

        prev_tag: str | None = None
        prev_health: str | None = None
        if n >= 2 and iface == "http":
            prev_dir = os.path.join(tmp_root, "prev")
            os.makedirs(prev_dir, exist_ok=True)
            prev_tree_sha = _export_candidate(repo, cand_sha, n - 1, prev_dir)
            if not os.path.isfile(os.path.join(prev_dir, "Dockerfile")):
                raise InfraError(f"previous stage-{n - 1}/ has no Dockerfile in candidate tree")
            prev_tag = f"df-prev:{prev_tree_sha[:12]}"
            if not _docker_image_exists(prev_tag):
                r_pb = subprocess.run(
                    [_airgap_bin(repo), "build", prev_dir, prev_tag],
                    capture_output=True,
                    text=True,
                    timeout=600,
                    env=_allow_build_net_env(),
                )
                if r_pb.returncode != 0:
                    raise InfraError(f"previous stage-{n - 1} docker build failed: {(r_pb.stdout + r_pb.stderr)[-800:]}")
            prev_st_raw = _read_head_file(repo, f"plan/stage-{n - 1}/state.json")
            if prev_st_raw:
                try:
                    prev_health = json.loads(prev_st_raw).get("health")
                except ValueError:
                    prev_health = None
            if not prev_health or prev_health == "unspecified":
                prev_health = health
            logs.append(f"[prev_stage PASS] stage={n - 1} tag={prev_tag} health={prev_health}")

        is_last_wo = all(
            wid == wo or winfo.get("status") in ("ACCEPTED", "SUPERSEDED")
            for wid, winfo in (plan_st.get("wo") or {}).items()
        )
        t0 = time.monotonic()
        pb = _run_suite_pair(
            run_id=run_id,
            pair_tag="pb",
            cand_image=cand_tag,
            iface=iface,
            health=health,
            proxy_mode="pass",
            mutant_seed=tree_sha,
            tests_dir=tests_dir,
            plugin_path=_df_req_plugin_path(repo),
            scope=scope,
            changed=changed_reqs,
            cpus="2",
            memory="3g",
            timeout_s=450,
            org_checks=org_checks if is_last_wo else None,
            sla_cfg=sla_cfg,
            sla_script_path=_sla_probe_script_path(repo),
            proxy_py_path=_faultproxy_py_path(repo),
            prev_image=prev_tag,
            prev_health=prev_health,
        )
        durations["isolated_suite"] = max(0.0, round(time.monotonic() - t0, 3))
        metrics["tests_total"] = pb["tests_total"]
        metrics["tests_failed"] = pb["tests_failed"]
        metrics["failing_ids"] = pb["failing_ids"]
        metrics["organizer_checks_ok"] = pb["organizer_checks_ok"]
        pb_details = list(pb.get("failure_details") or [])
        metrics["structured_failures"] = [
            {
                **item,
                "message": secretscan.redact(str(item.get("message") or ""), config=False),
                "excerpt": secretscan.redact(str(item.get("excerpt") or ""), config=False)[:320],
            }
            for item in pb_details[:10]
        ]

        node_reqs = (pb["report"] or {}).get("node_reqs") or {}
        wo_req_set = set(wo_reqs)
        wo_nodes = {nid for nid, rlist in node_reqs.items() if any(r in wo_req_set for r in rlist)}
        by_test = (pb["stats"] or {}).get("by_test") or {}
        if wo_nodes and by_test:
            norm_wo = {_norm_test_id(n) for n in wo_nodes}
            wo_reqs_seen = sum(
                int(cnt) for tid, cnt in by_test.items()
                if tid in wo_nodes or _norm_test_id(tid) in norm_wo
            )
        else:
            wo_reqs_seen = int((pb["stats"] or {}).get("requests_seen", 0))
        metrics["requests_seen"] = wo_reqs_seen

        # Populate per-failing-test HTTP traffic count on both PASS (empty) and REJECT paths.
        norm_by_test = [(_norm_test_id(tid), int(cnt)) for tid, cnt in by_test.items()]
        req_by_fail: dict[str, int] = {}
        for fid in pb["failing_ids"]:
            if fid in by_test:
                req_by_fail[fid] = int(by_test[fid])
                continue
            fkey = _norm_test_id(fid)
            matched = 0
            for nkey, cnt in norm_by_test:
                if nkey == fkey or nkey.endswith("." + fkey) or fkey.endswith("." + nkey):
                    matched = cnt
                    break
            req_by_fail[fid] = matched
        metrics["requests_by_failing_test"] = req_by_fail

        req_counts = (pb["report"] or {}).get("req_counts") or {}
        missing_scope = [r for r in scope if req_counts.get(r, 0) < 1]
        def _sla_skipped(reason: str) -> dict:
            return {
                "status": "SKIPPED",
                "limit_s": sla_cfg.get("request_limit"),
                "concurrency": sla_cfg.get("concurrency_limit"),
                "paths": list(sla_cfg.get("sla_probe_paths") or []),
                "runs": [],
                "flaky_first": False,
                "skip_reason": reason,
                "source": sla_cfg.get("source", "legacy"),
            }

        if pb["rc"] != 0 or pb["tests_failed"] > 0 or not pb["organizer_checks_ok"] or missing_scope:
            metrics["sla"] = _sla_skipped("suite_failed")
            fids = list(pb["failing_ids"])
            if missing_scope:
                fids.extend(f"missing_req:{r}" for r in missing_scope)
            if not pb["organizer_checks_ok"]:
                fids.append("organizer_check")
            if not fids:
                fids = [f"pytest_rc_{pb['rc']}"]
            metrics["failing_reqs"], metrics["failing_tests_by_req"] = _failing_req_map(
                list(pb["failing_ids"]), node_reqs, missing_scope)
            formatted_sf = _format_structured_failures(pb_details, max_chars=4500)
            parts = [pb["output"]]
            if pb["organizer_output"]:
                parts.append(pb["organizer_output"])
            if missing_scope:
                parts.append(f"Missing collected tests for scope REQs: {', '.join(missing_scope)}")
            if formatted_sf:
                parts.append("[structured_failures]\n" + formatted_sf)
            msg = "\n".join(part for part in parts if part)

            # Collect all test sources exported into tests_dir for AST unpacking check (A1-4)
            all_test_sources: dict[str, str] = {}
            for cur_root, dirs, files in os.walk(tests_dir):
                dirs[:] = sorted(d for d in dirs if d != "__pycache__")
                for fn in sorted(files):
                    if fn.endswith(".py"):
                        full_p = os.path.join(cur_root, fn)
                        rel_p = "verification/" + os.path.relpath(full_p, tests_dir).replace(os.sep, "/")
                        try:
                            all_test_sources[rel_p] = open(full_p, encoding="utf-8", errors="replace").read()
                        except OSError:
                            pass
            cls_res = classify_test_defect(
                pb_details,
                rc=int(pb["rc"]),
                test_sources=all_test_sources,
                tests_total=int(pb["tests_total"]),
            )
            if cls_res["classification"] == "INFRA":
                exit_codes["isolated_suite"] = 1
                logs.append(f"[isolated_suite INFRA] {cls_res['reason']}\n{msg}")
                return make_receipt("INFRA", "ESCALATE", "INFRA", tree_sha, tests_sha), "\n".join(logs), None, None
            if cls_res["classification"] == "TEST_DEFECT":
                exit_codes["isolated_suite"] = 1
                logs.append(f"[isolated_suite TEST_DEFECT] {cls_res['reason']}\n{msg}")
                defect_list = [
                    {
                        "nodeid": d["nodeid"],
                        "kind": d["kind"],
                        "exc_class": d["exc_class"],
                        "message": secretscan.redact(str(d.get("message") or ""), config=False),
                        "test_frames": list(d.get("test_frames") or []),
                        "defect_reason": d.get("defect_reason", ""),
                    }
                    for d in cls_res["defects"][:20]
                ]
                product_list = [
                    {
                        "nodeid": d["nodeid"],
                        "kind": d["kind"],
                        "exc_class": d["exc_class"],
                        "message": secretscan.redact(str(d.get("message") or ""), config=False),
                        "test_frames": list(d.get("test_frames") or []),
                    }
                    for d in cls_res["product_failures"][:20]
                ]
                defect_fids = [d["nodeid"] for d in cls_res["defects"]]
                defect_reqs, _ = _failing_req_map(
                    defect_fids, node_reqs, missing_scope if not defect_fids else []
                )
                metrics["test_defects"] = defect_list
                metrics["product_failures"] = product_list
                metrics["test_defect_reqs"] = defect_reqs or list(metrics["failing_reqs"])
                sig = _compute_signature("isolated_suite", fids, pb["first_class"], entries=pb_details)
                return make_receipt("REJECT", "ESCALATE", "TEST_DEFECT", tree_sha, tests_sha, sig), "\n".join(logs), None, None
            return fail_step("isolated_suite", fids, pb["first_class"], msg, tree_sha, tests_sha, entries=pb_details)
        metrics["requests_seen"] = wo_reqs_seen
        exit_codes["isolated_suite"] = 0
        logs.append(f"[isolated_suite PASS] total={pb['tests_total']} wo_requests_seen={wo_reqs_seen}")

        sla_res = pb.get("sla_result")
        if sla_cfg.get("request_limit") is None:
            metrics["sla"] = _sla_skipped("no_request_limit")
        elif iface != "http":
            metrics["sla"] = _sla_skipped("non_http_interface")
        elif not sla_cfg.get("sla_probe_paths"):
            metrics["sla"] = _sla_skipped("no_probe_paths")
        elif isinstance(sla_res, dict):
            metrics["sla"] = {
                "status": sla_res.get("status", "TIMEOUT"),
                "limit_s": sla_cfg.get("request_limit"),
                "concurrency": sla_cfg.get("concurrency_limit") or 1,
                "paths": list(sla_cfg.get("sla_probe_paths") or []),
                "runs": list(sla_res.get("runs") or []),
                "flaky_first": bool(sla_res.get("flaky_first", False)),
                "skip_reason": None,
                "source": sla_cfg.get("source", "state"),
            }
            if "auth_401_403" in sla_res:
                metrics["sla"]["auth_401_403"] = sla_res["auth_401_403"]
            if "total_responses" in sla_res:
                metrics["sla"]["total_responses"] = sla_res["total_responses"]
            if metrics["sla"]["status"] in ("FAIL", "TIMEOUT"):
                lim_v = float(sla_cfg["request_limit"])
                bad_paths: list[str] = []
                for rdoc in metrics["sla"]["runs"]:
                    for pth, pst in (rdoc.get("by_path") or {}).items():
                        if pst.get("over_limit", 0) >= 1 or pst.get("p99", 0.0) > 0.5 * lim_v or pst.get("errors", 0) >= 1:
                            if pth not in bad_paths:
                                bad_paths.append(pth)
                if not bad_paths:
                    bad_paths = list(metrics["sla"]["paths"])
                sla_fids = [f"sla_probe::{p}" for p in bad_paths]
                metrics["failing_ids"] = sla_fids
                sla_msg = "\n".join(_format_sla_failure_lines(metrics["sla"]))
                return fail_step("sla_probe", sla_fids, "SlaViolation", sla_msg, tree_sha, tests_sha)
            exit_codes["sla_probe"] = 0
            if metrics["sla"]["status"] == "INVALID_PATHS":
                logs.append("[sla_probe ADVISORY] INVALID_PATHS (>=50% 404/405 in run 1; not rejecting)")
            elif metrics["sla"]["status"] == "AUTH_REQUIRED":
                logs.append("[sla_probe ADVISORY] AUTH_REQUIRED (>=50% 401/403 in run 1; not rejecting)")
            else:
                logs.append(f"[sla_probe PASS] runs={len(metrics['sla']['runs'])} flaky_first={metrics['sla']['flaky_first']}")
        else:
            metrics["sla"] = _sla_skipped("probe_not_run")

        ui_audit = pb.get("ui_audit")
        ui_previews = pb.get("ui_previews") or {}
        ui_sum = _summarize_ui_audit_pages(ui_audit)
        if ui_sum is not None:
            metrics["ui_audit"] = ui_sum

        t0 = time.monotonic()
        killed: dict[str, bool | None] = {}
        mutant_status: dict[str, str] = {}
        mutant_details: dict[str, dict] = {}

        if wo_reqs_seen > 0:
            def _run_mut(m_name: str) -> tuple[str, dict, float]:
                mt0 = time.monotonic()
                res = _run_suite_pair(
                    run_id=run_id,
                    pair_tag=m_name.lower(),
                    cand_image=cand_tag,
                    iface=iface,
                    health=health,
                    proxy_mode=m_name,
                    mutant_seed=tree_sha,
                    tests_dir=tests_dir,
                    plugin_path=_df_req_plugin_path(repo),
                    scope=wo_reqs,
                    changed=changed_reqs,
                    cpus="1.0",
                    memory="1536m",
                    timeout_s=180,
                    sla_cfg=sla_cfg,
                    proxy_py_path=_faultproxy_py_path(repo),
                )
                return m_name, res, max(0.0, round(time.monotonic() - mt0, 3))

            modes = ("M1", "M2", "M3")
            workers = 3 if (os.cpu_count() or 1) >= 4 else 1
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(_run_mut, m) for m in modes]
                for fut in futs:
                    m_name, m_res, m_dur = fut.result()
                    applied = int((m_res["stats"] or {}).get("mutant_applied", 0))
                    if m_res["rc"] == 124:
                        killed[m_name] = None
                        mutant_status[m_name] = "timeout"
                    elif applied == 0:
                        killed[m_name] = None
                        mutant_status[m_name] = "invalid"
                    elif m_res["rc"] != 0 or m_res["tests_failed"] > 0:
                        killed[m_name] = True
                        mutant_status[m_name] = "killed"
                    else:
                        killed[m_name] = False
                        mutant_status[m_name] = "survived"
                    mutant_details[m_name] = {
                        "status": mutant_status[m_name],
                        "rc": int(m_res["rc"]),
                        "duration_s": float(m_dur),
                    }
        else:
            killed = {"M1": None, "M2": None, "M3": None}
            mutant_status = {"M1": "invalid", "M2": "invalid", "M3": "invalid"}
            mutant_details = {
                m: {"status": "invalid", "rc": 0, "duration_s": 0.0}
                for m in ("M1", "M2", "M3")
            }

        verdict, route_val, reason_val, mut_flag = route.mutation_decision(
            key, tests_sha, wo_reqs_seen, killed, path=mut_path
        )
        durations["mutation_smoke"] = max(0.0, round(time.monotonic() - t0, 3))
        metrics["mutants"] = mutant_status
        metrics["mutant_details"] = mutant_details
        metrics["mutation"] = "weak" if mut_flag == "weak" else "ok"
        exit_codes["mutation_smoke"] = 0 if verdict == "ACCEPT" else 1
        logs.append(f"[mutation_smoke {verdict}] mutants={mutant_status} flag={mut_flag}")

        return make_receipt(verdict, route_val, reason_val, tree_sha, tests_sha), "\n".join(logs), ui_audit, ui_previews
    finally:
        _sweep_run(run_id)
        shutil.rmtree(tmp_root, ignore_errors=True)


def main(argv: list[str]) -> int:
    if argv != ["run"]:
        print("usage: verification/gate.sh run", file=sys.stderr)
        return 2

    repo = _repo()
    run_id = seatctx.trusted_env("DF_RUN_ID") or f"gate-{uuid.uuid4().hex[:10]}"
    _sweep_run(run_id)

    last_err = None
    receipt = None
    details = ""
    ui_audit = None
    ui_previews = None
    for attempt in range(2):
        sub_run = f"{run_id}-t{attempt + 1}"
        _sweep_run(sub_run)
        try:
            receipt, details, ui_audit, ui_previews = _execute_gate_once(sub_run)
            break
        except InfraError as exc:
            last_err = str(exc)
            _sweep_run(sub_run)
            if attempt == 0:
                continue
            turn = read_json(os.path.join(state_dir(), "turn", "gate-verifier.json"), {}) or {}
            receipt = {
                "schema": "df.receipt/1.2",
                "run_id": sub_run,
                "key": turn.get("key", "UNKNOWN"),
                "stage": int(turn.get("stage", 1)),
                "work_order": str(turn.get("wo", "WO-00")),
                "attempt": int(turn.get("attempt", 1)),
                "commit_sha": turn.get("in_commit_sha", ""),
                "tree_sha": "",
                "tests_sha256": "",
                "tests_source": "HEAD",
                "scope": [],
                "scope_hash": "",
                "verdict": "INFRA",
                "route": "ESCALATE",
                "reason": "INFRA",
                "signature": None,
                "exit_codes": {"diff_audit": None, "static_scan": None, "docker_build": None, "airgap_boot": None, "isolated_suite": None, "mutation_smoke": None},
                "metrics": {"tests_total": 0, "tests_failed": 0, "failing_ids": [], "requests_seen": 0, "mutants": {}, "mutation": "ok", "durations_s": {}},
                "gate_sha256": None,
                "hmac": None,
            }
            details = f"[INFRA after retry] {last_err}"

    master_path, log_path = _write_outputs(repo, receipt, details, ui_audit=ui_audit, ui_previews=ui_previews)
    print(f"VERDICT: {receipt['verdict']}")
    print(f"ROUTE: {receipt['route']}")
    print(f"REASON: {receipt['reason']}")
    print(f"RECEIPT: {master_path}")
    print("VERDICT_FILE: review/VERDICT.md")
    print(f"LOG: {log_path}")
    for step, code in receipt["exit_codes"].items():
        status = "SKIP" if code is None else ("PASS" if code == 0 else f"FAIL({code})")
        print(f"  {step}: {status}")
    if receipt["verdict"] != "ACCEPT":
        sf_list = (receipt.get("metrics") or {}).get("structured_failures") or []
        if sf_list:
            print("--- DETAILS ---")
            print(_format_structured_failures(sf_list, max_chars=4500))
        else:
            tail = details.strip().splitlines()[-55:]
            if tail:
                print("--- DETAILS ---")
                print("\n".join(tail))
    return 4 if receipt["verdict"] == "INFRA" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
