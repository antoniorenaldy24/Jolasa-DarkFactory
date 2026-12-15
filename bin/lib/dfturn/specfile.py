"""V1.3.4 T8 + V1.3.6 B2 T6: `SPEC_FILE: <path>` single and multi-spec queue dispatches.

The BAND web UI accepts at most 5,000 characters of pasted text and the room export drops
attachments, while real stage-1 specs run from 12 KB to 33 KB. So the human dispatches one
or more `SPEC_FILE: <absolute path>` lines. bin/turn (never a seat: seats cannot read outside
the repo) reads specs[0] byte-for-byte into plan/stage-N/dispatch.md and validates specs[1:]
via os.stat ONLY (0 bytes read) to form the crash-safe spec_queue.
"""
import hashlib
import os
import re
import stat

MENTION_RX = re.compile(r"@\[\[[^\]\s]*\]\]")        # BAND mention markup: @[[<participant id>]]
LEADING_HANDLES_RX = re.compile(r"^(?:@\S+(?:\s+|$))+")
SPEC_FILE_PREFIX = "SPEC_FILE:"
EVALUATOR_PREFIX = "EVALUATOR:"
MATERIALS_PREFIX = "MATERIALS:"
MATERIALS_MANIFEST_PREFIX = "MATERIALS_MANIFEST:"
MAX_SPEC_BYTES = 1024 * 1024
MAX_QUEUE_SPECS = 8


class SpecFileError(Exception):
    """The dispatch names a SPEC_FILE that bin/turn will not read; str() says why."""


def _clean_lines(body):
    text = MENTION_RX.sub(" ", body or "").replace("\r\n", "\n")
    lines = [LEADING_HANDLES_RX.sub("", l.strip()) for l in text.split("\n")]
    return [l for l in lines if l]


def requested_paths(body, max_specs=MAX_QUEUE_SPECS):
    """Return [] for an ordinary inline dispatch, or [path1, ...] (1..max_specs) for
    `SPEC_FILE: <absolute path>` dispatches (mentions around lines are ignored).
    Refuses mixed prose, duplicates, >max_specs lines, empty paths, or EVALUATOR: lines."""
    lines = _clean_lines(body)
    if not lines:
        return []
    for line in lines:
        if line.upper().startswith(EVALUATOR_PREFIX):
            raise SpecFileError("EVALUATOR: directives are not supported; dispatch SPEC_FILE: lines only")
    hits = [l for l in lines if l.startswith(SPEC_FILE_PREFIX)]
    if not hits:
        return []
    if len(hits) != len(lines):
        raise SpecFileError(
            "a SPEC_FILE dispatch may contain only `SPEC_FILE: <absolute path>` lines "
            "(single line or 1-8 SPEC_FILE lines); put everything else in the file"
        )
    if len(hits) > max_specs:
        raise SpecFileError(f"at most {max_specs} SPEC_FILE lines are allowed per dispatch (got {len(hits)})")
    paths = []
    seen = set()
    for line in hits:
        p = line[len(SPEC_FILE_PREFIX):].strip()
        if not p:
            raise SpecFileError("SPEC_FILE names no path")
        norm = os.path.normpath(p)
        if norm in seen:
            raise SpecFileError(f"duplicate SPEC_FILE path: {p}")
        seen.add(norm)
        paths.append(p)
    return paths


def parse_dispatch_directives(body, max_specs=MAX_QUEUE_SPECS):
    """V1.3.6 B3 T12 (K12.1): parse 1-8 `SPEC_FILE:` lines + 0-1 `EVALUATOR:` line in any order.
    Returns `{"spec_paths": [...], "evaluator_path": str | None}` (empty/None for inline dispatch).
    Raises SpecFileError on >1 EVALUATOR, EVALUATOR without SPEC_FILE, empty/relative path, duplicates, or mixed prose."""
    lines = _clean_lines(body)
    if not lines:
        return {"spec_paths": [], "evaluator_path": None}
    spec_hits = [l for l in lines if l.startswith(SPEC_FILE_PREFIX)]
    eval_hits = [l for l in lines if l.upper().startswith(EVALUATOR_PREFIX)]
    if not spec_hits and not eval_hits:
        return {"spec_paths": [], "evaluator_path": None}
    if len(spec_hits) + len(eval_hits) != len(lines):
        raise SpecFileError(
            "a SPEC_FILE dispatch may contain only directive lines "
            "(single line or 1-8 SPEC_FILE and 0-1 EVALUATOR); put everything else in the file"
        )
    if eval_hits and not spec_hits:
        raise SpecFileError("EVALUATOR: requires at least one SPEC_FILE: line")
    if len(eval_hits) > 1:
        raise SpecFileError(f"at most 1 EVALUATOR: line is allowed per dispatch (got {len(eval_hits)})")
    if len(spec_hits) > max_specs:
        raise SpecFileError(f"at most {max_specs} SPEC_FILE lines are allowed per dispatch (got {len(spec_hits)})")
    spec_paths = []
    seen = set()
    for line in spec_hits:
        p = line[len(SPEC_FILE_PREFIX):].strip()
        if not p:
            raise SpecFileError("SPEC_FILE names no path")
        if not os.path.isabs(p):
            raise SpecFileError(f"SPEC_FILE path must be absolute: {p}")
        norm = os.path.normpath(p)
        if norm in seen:
            raise SpecFileError(f"duplicate SPEC_FILE path: {p}")
        seen.add(norm)
        spec_paths.append(p)
    evaluator_path = None
    if eval_hits:
        ep = eval_hits[0][len(EVALUATOR_PREFIX):].strip()
        if not ep:
            raise SpecFileError("EVALUATOR names no path")
        if not os.path.isabs(ep):
            raise SpecFileError(f"EVALUATOR path must be absolute: {ep}")
        evaluator_path = ep
    return {"spec_paths": spec_paths, "evaluator_path": evaluator_path}


def _directive_abs_path(line, prefix, what):
    p = line[len(prefix):].strip()
    if not p:
        raise SpecFileError(f"{what} names no path")
    if not os.path.isabs(p):
        raise SpecFileError(f"{what} path must be absolute: {p}")
    return p


def parse_dispatch(body, max_specs=MAX_QUEUE_SPECS):
    """V1.3.7 B4 T18a (K18a.1): parse SPEC_FILE (1-8), optional EVALUATOR, MATERIALS, MATERIALS_MANIFEST.
    Returns {spec_paths, evaluator_path, materials_dir, materials_manifest}; inline dispatch returns empty."""
    empty = {
        "spec_paths": [],
        "evaluator_path": None,
        "materials_dir": None,
        "materials_manifest": None,
    }
    lines = _clean_lines(body)
    if not lines:
        return empty
    spec_hits = [l for l in lines if l.startswith(SPEC_FILE_PREFIX)]
    eval_hits = [l for l in lines if l.upper().startswith(EVALUATOR_PREFIX)]
    man_hits = [l for l in lines if l.startswith(MATERIALS_MANIFEST_PREFIX)]
    mat_hits = [l for l in lines if l.startswith(MATERIALS_PREFIX)]
    if not (spec_hits or eval_hits or man_hits or mat_hits):
        return empty
    if len(spec_hits) + len(eval_hits) + len(man_hits) + len(mat_hits) != len(lines):
        raise SpecFileError(
            "a SPEC_FILE dispatch may contain only directive lines "
            "(single line or 1-8 SPEC_FILE, 0-1 EVALUATOR, 0-1 MATERIALS, 0-1 MATERIALS_MANIFEST); "
            "put everything else in the file"
        )
    if not spec_hits:
        raise SpecFileError("directives require at least one SPEC_FILE: line")
    if len(spec_hits) > max_specs:
        raise SpecFileError(f"at most {max_specs} SPEC_FILE lines are allowed per dispatch (got {len(spec_hits)})")
    if len(eval_hits) > 1 or len(mat_hits) > 1 or len(man_hits) > 1:
        raise SpecFileError("at most 1 EVALUATOR, MATERIALS, and MATERIALS_MANIFEST line is allowed per dispatch")
    if man_hits and not mat_hits:
        raise SpecFileError("MATERIALS_MANIFEST: requires a MATERIALS: line")
    out = dict(empty)
    out["spec_paths"] = []
    seen = set()
    for line in spec_hits:
        p = _directive_abs_path(line, SPEC_FILE_PREFIX, "SPEC_FILE")
        norm = os.path.normpath(p)
        if norm in seen:
            raise SpecFileError(f"duplicate SPEC_FILE path: {p}")
        seen.add(norm)
        out["spec_paths"].append(p)
    if eval_hits:
        out["evaluator_path"] = _directive_abs_path(eval_hits[0], EVALUATOR_PREFIX, "EVALUATOR")
    if mat_hits:
        out["materials_dir"] = _directive_abs_path(mat_hits[0], MATERIALS_PREFIX, "MATERIALS")
    if man_hits:
        out["materials_manifest"] = _directive_abs_path(man_hits[0], MATERIALS_MANIFEST_PREFIX, "MATERIALS_MANIFEST")
    return out


def requested_path(body):
    """None for an ordinary dispatch; the path for a single-line `SPEC_FILE: <path>`.
    Kept compatible with V1.3.4 single-line callers."""
    paths = requested_paths(body)
    if not paths:
        return None
    if len(paths) != 1:
        raise SpecFileError("a SPEC_FILE dispatch is the single line `SPEC_FILE: <absolute path>`; "
                            "use requested_paths() for multi-spec queues")
    return paths[0]


def _inside(real, root):
    root = os.path.realpath(root)
    return real == root or real.startswith(root.rstrip("/") + "/")


def stat_spec(path, roots, max_bytes=MAX_SPEC_BYTES):
    """Validate a queued SPEC_FILE path using os.stat ONLY (0 bytes read; works on mode 000).
    Returns {path, bytes, mtime_ns} or raises SpecFileError."""
    if not os.path.isabs(path):
        raise SpecFileError(f"SPEC_FILE path must be absolute: {path}")
    roots = [r for r in (roots or []) if r and os.path.isabs(r)]
    if not roots:
        raise SpecFileError("no kickoff_roots are configured (config.json kickoff_roots or DF_KICKOFF_ROOTS)")
    real = os.path.realpath(path)
    if not any(_inside(real, r) for r in roots):
        raise SpecFileError(f"{path} is outside the kickoff roots ({', '.join(roots)})")
    try:
        st = os.stat(real)
    except OSError as exc:
        raise SpecFileError(f"{path} is not a readable file ({exc})") from None
    if not stat.S_ISREG(st.st_mode):
        raise SpecFileError(f"{path} is not a regular file")
    if st.st_size <= 0:
        raise SpecFileError(f"{path} is empty")
    if st.st_size > max_bytes:
        raise SpecFileError(f"{path} is larger than {max_bytes} bytes")
    return {"path": path, "bytes": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)}


def load(path, roots, max_bytes=MAX_SPEC_BYTES):
    """(text, info) for a spec file inside one of `roots`; SpecFileError otherwise.
    info = {path, bytes, sha256} of the file as read; the text is the exact UTF-8 content."""
    if not os.path.isabs(path):
        raise SpecFileError(f"SPEC_FILE path must be absolute: {path}")
    roots = [r for r in (roots or []) if r and os.path.isabs(r)]
    if not roots:
        raise SpecFileError("no kickoff_roots are configured (config.json kickoff_roots or DF_KICKOFF_ROOTS)")
    real = os.path.realpath(path)
    if not any(_inside(real, r) for r in roots):
        raise SpecFileError(f"{path} is outside the kickoff roots ({', '.join(roots)})")
    try:
        st_info = os.stat(real)
    except OSError as exc:
        raise SpecFileError(f"{path} is not a readable file ({exc})") from None
    if not stat.S_ISREG(st_info.st_mode):
        raise SpecFileError(f"{path} is not a readable file (not a regular file)")
    with open(real, "rb") as f:
        data = f.read(max_bytes + 1)
    if not data:
        raise SpecFileError(f"{path} is empty")
    if len(data) > max_bytes:
        raise SpecFileError(f"{path} is larger than {max_bytes} bytes")
    if b"\x00" in data:
        raise SpecFileError(f"{path} is not a text file")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SpecFileError(f"{path} is not UTF-8 ({exc.reason} at byte {exc.start})") from None
    return text, {"path": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
