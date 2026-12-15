#!/usr/bin/env python3
"""Doc 27 K18a.1-K18a.3 oracle: the MATERIALS dispatch grammar, directory layout, manifest
check and per-stage digest (generic, Python 3.10).

parse_dispatch(body) -> dict | raises DispatchError
    Keys: spec_paths, evaluator_path, materials_dir, materials_manifest.
    Lines are cleaned exactly like specfile._clean_lines (BAND mention markup and leading
    @handles removed, blank lines dropped). Directive prefixes: `SPEC_FILE:` (case-sensitive),
    `EVALUATOR:` (case-insensitive, as in B3), `MATERIALS:` and `MATERIALS_MANIFEST:`
    (case-sensitive). Any other non-empty line in a directive dispatch is prose -> error.
    An inline dispatch (no directive line at all) returns the all-empty dict.
    The repo function is `specfile.parse_dispatch(body)`; `parse_dispatch_directives()` and
    `requested_paths()` are NOT changed (they keep refusing MATERIALS lines as prose).

scan(tree) -> {stage: {name: sha256}} | raises LayoutError(code)
    `tree` describes the MATERIALS directory: {relpath: entry}, entry one of
    {"kind": "file", "text": str} | {"kind": "file", "fill": n} (n bytes of b"x") |
    {"kind": "dir"} | {"kind": "symlink", "target": str} | {"kind": "fifo"}.
    The repo function `materials.scan(root)` must raise MaterialsError with `.code` equal to
    the oracle code, or return the same mapping, for the same tree built on disk.

check_manifest(manifest_bytes, files) -> None | raises LayoutError("manifest_invalid"|"manifest_mismatch")
digest(files_of_one_stage) -> sha256 hex of "".join(f"{name}\\0{sha}\\n" for name in sorted)

usage: python3 -B -I materials_oracle.py --selftest
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys

MENTION_RX = re.compile(r"@\[\[[^\]\s]*\]\]")
LEADING_HANDLES_RX = re.compile(r"^(?:@\S+(?:\s+|$))+")
MAX_SPECS = 8
STAGE_DIR_RX = re.compile(r"^stage-([1-9])$")
NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
MAX_STAGE = 8
MAX_FILE = 2 * 1024 * 1024
MAX_FILES = 64
MAX_STAGE_BYTES = 16 * 1024 * 1024
MAX_MANIFEST = 1024 * 1024
HEX64 = re.compile(r"^[0-9a-f]{64}$")
CODES = ("no_stage_dirs", "root_entry_not_stage_dir", "bad_stage_name", "stage_out_of_range",
         "nested_dir", "not_regular_file", "bad_file_name", "file_too_large", "too_many_files",
         "stage_too_large", "manifest_invalid", "manifest_mismatch")


class DispatchError(Exception):
    pass


class LayoutError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _clean_lines(body):
    text = MENTION_RX.sub(" ", body or "").replace("\r\n", "\n")
    lines = [LEADING_HANDLES_RX.sub("", l.strip()) for l in text.split("\n")]
    return [l for l in lines if l]


def _abs_path(line, prefix, what):
    p = line[len(prefix):].strip()
    if not p:
        raise DispatchError(f"{what} names no path")
    if not os.path.isabs(p):
        raise DispatchError(f"{what} path must be absolute")
    return p


def parse_dispatch(body):
    empty = {"spec_paths": [], "evaluator_path": None, "materials_dir": None, "materials_manifest": None}
    lines = _clean_lines(body)
    if not lines:
        return empty
    spec = [l for l in lines if l.startswith("SPEC_FILE:")]
    ev = [l for l in lines if l.upper().startswith("EVALUATOR:")]
    man = [l for l in lines if l.startswith("MATERIALS_MANIFEST:")]
    mat = [l for l in lines if l.startswith("MATERIALS:")]
    if not (spec or ev or man or mat):
        return empty
    if len(spec) + len(ev) + len(man) + len(mat) != len(lines):
        raise DispatchError("prose in a directive dispatch")
    if not spec:
        raise DispatchError("directives require at least one SPEC_FILE")
    if len(spec) > MAX_SPECS:
        raise DispatchError("too many SPEC_FILE lines")
    if len(ev) > 1 or len(mat) > 1 or len(man) > 1:
        raise DispatchError("duplicate EVALUATOR / MATERIALS / MATERIALS_MANIFEST")
    if man and not mat:
        raise DispatchError("MATERIALS_MANIFEST requires MATERIALS")
    out = dict(empty)
    seen = set()
    for l in spec:
        p = _abs_path(l, "SPEC_FILE:", "SPEC_FILE")
        if os.path.normpath(p) in seen:
            raise DispatchError("duplicate SPEC_FILE path")
        seen.add(os.path.normpath(p))
        out["spec_paths"].append(p)
    if ev:
        out["evaluator_path"] = _abs_path(ev[0], "EVALUATOR:", "EVALUATOR")
    if mat:
        out["materials_dir"] = _abs_path(mat[0], "MATERIALS:", "MATERIALS")
    if man:
        out["materials_manifest"] = _abs_path(man[0], "MATERIALS_MANIFEST:", "MATERIALS_MANIFEST")
    return out


def _bytes(entry):
    if "text" in entry:
        return entry["text"].encode("utf-8")
    return b"x" * int(entry["fill"])


def scan(tree):
    """Checks run in this order; the first violation found wins (deterministic)."""
    roots = sorted({p.split("/", 1)[0] for p in tree})
    if not roots:
        raise LayoutError("no_stage_dirs")
    for r in roots:
        top = tree.get(r)
        if top is not None and top.get("kind") != "dir":
            raise LayoutError("root_entry_not_stage_dir")
        m = STAGE_DIR_RX.match(r)
        if not m:
            raise LayoutError("bad_stage_name")
        if int(m.group(1)) > MAX_STAGE:
            raise LayoutError("stage_out_of_range")
    out = {}
    for r in roots:
        k = int(STAGE_DIR_RX.match(r).group(1))
        files = {}
        total = 0
        names = sorted(p.split("/", 1)[1] for p in tree if p.startswith(r + "/"))
        for name in names:
            entry = tree[f"{r}/{name}"]
            if "/" in name or entry["kind"] == "dir":
                raise LayoutError("nested_dir")
            if entry["kind"] != "file":
                raise LayoutError("not_regular_file")
            if not NAME_RX.match(name):
                raise LayoutError("bad_file_name")
            data = _bytes(entry)
            if len(data) > MAX_FILE:
                raise LayoutError("file_too_large")
            total += len(data)
            files[name] = hashlib.sha256(data).hexdigest()
        if len(files) > MAX_FILES:
            raise LayoutError("too_many_files")
        if total > MAX_STAGE_BYTES:
            raise LayoutError("stage_too_large")
        out[k] = files
    return out


def check_manifest(manifest_bytes, files):
    if len(manifest_bytes) > MAX_MANIFEST:
        raise LayoutError("manifest_invalid")
    try:
        doc = json.loads(manifest_bytes)
    except ValueError:
        raise LayoutError("manifest_invalid") from None
    if not isinstance(doc, dict) or not doc:
        raise LayoutError("manifest_invalid")
    by_name = {}
    for key, val in doc.items():
        if not isinstance(key, str) or not isinstance(val, str) or not HEX64.match(val):
            raise LayoutError("manifest_invalid")
        by_name.setdefault(key.rsplit("/", 1)[-1], set()).add(val)
    for stage in sorted(files):
        for name, sha in sorted(files[stage].items()):
            if sha not in by_name.get(name, ()):
                raise LayoutError("manifest_mismatch")


def digest(stage_files):
    return hashlib.sha256("".join(f"{n}\0{stage_files[n]}\n" for n in sorted(stage_files)).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- vectors
P_OK = "SPEC_FILE: /k/s1.md\nSPEC_FILE: /k/s2.md\nMATERIALS: /k/mat\nMATERIALS_MANIFEST: /k/manifest.json"
DISPATCH_VECTORS = [
    # (id, body, expected dict or "ERR")
    ("D01", "Build a small service", {"spec_paths": [], "evaluator_path": None, "materials_dir": None, "materials_manifest": None}),
    ("D02", P_OK, {"spec_paths": ["/k/s1.md", "/k/s2.md"], "evaluator_path": None, "materials_dir": "/k/mat", "materials_manifest": "/k/manifest.json"}),
    ("D03", "@[[uid-9]] MATERIALS: /k/mat\n@lead-architect SPEC_FILE: /k/s1.md", {"spec_paths": ["/k/s1.md"], "evaluator_path": None, "materials_dir": "/k/mat", "materials_manifest": None}),
    ("D04", "SPEC_FILE: /k/s1.md\nEVALUATOR: /k/e.py\nMATERIALS: /k/mat", {"spec_paths": ["/k/s1.md"], "evaluator_path": "/k/e.py", "materials_dir": "/k/mat", "materials_manifest": None}),
    ("D05", "SPEC_FILE: /k/s1.md", {"spec_paths": ["/k/s1.md"], "evaluator_path": None, "materials_dir": None, "materials_manifest": None}),
    ("D06", "MATERIALS: /k/mat", "ERR"),
    ("D07", "SPEC_FILE: /k/s1.md\nMATERIALS: /k/a\nMATERIALS: /k/b", "ERR"),
    ("D08", "SPEC_FILE: /k/s1.md\nMATERIALS_MANIFEST: /k/m.json", "ERR"),
    ("D09", "SPEC_FILE: /k/s1.md\nMATERIALS: rel/mat", "ERR"),
    ("D10", "SPEC_FILE: /k/s1.md\nMATERIALS:", "ERR"),
    ("D11", "SPEC_FILE: /k/s1.md\nMATERIALS: /k/mat\nplease use these", "ERR"),
    ("D12", "SPEC_FILE: /k/s1.md\nmaterials: /k/mat", "ERR"),
    ("D13", "SPEC_FILE: /k/s1.md\nMATERIALS: /k/mat\nMATERIALS_MANIFEST: /k/a.json\nMATERIALS_MANIFEST: /k/b.json", "ERR"),
    ("D14", "SPEC_FILE: /k/s1.md\nMATERIALS: /k/mat\nMATERIALS_MANIFEST: m.json", "ERR"),
    ("D15", "SPEC_FILE: /k/s1.md\nSPEC_FILE: /k/s1.md\nMATERIALS: /k/mat", "ERR"),
    ("D16", "\n".join(f"SPEC_FILE: /k/s{i}.md" for i in range(9)) + "\nMATERIALS: /k/mat", "ERR"),
    ("D17", "SPEC_FILE: /k/s1.md\nEVALUATOR: /k/e1.py\nEVALUATOR: /k/e2.py\nMATERIALS: /k/mat", "ERR"),
]

_A = {"kind": "file", "text": "alpha = 1\n"}
_B = {"kind": "file", "text": "beta = 2\n"}
_D = {"kind": "dir"}
LAYOUT_VECTORS = [
    # (id, tree, expected code or "OK")
    ("L01", {"stage-1": _D, "stage-1/a.py": _A, "stage-2": _D, "stage-2/a.py": _A, "stage-2/b.py": _B}, "OK"),
    ("L02", {"stage-1": _D, "stage-1/requirements.txt": {"kind": "file", "text": "pkg==1.0\n"}}, "OK"),
    ("L03", {"stage-3": _D}, "OK"),
    ("L04", {}, "no_stage_dirs"),
    ("L05", {"stage-1": _D, "stage-1/a.py": _A, "README.md": {"kind": "file", "text": "x"}}, "root_entry_not_stage_dir"),
    ("L06", {"stage-01": _D, "stage-01/a.py": _A}, "bad_stage_name"),
    ("L07", {"stage-0": _D}, "bad_stage_name"),
    ("L08", {"stage-9": _D, "stage-9/a.py": _A}, "stage_out_of_range"),
    ("L09", {"stage-1": _D, "stage-1/sub": _D, "stage-1/sub/a.py": _A}, "nested_dir"),
    ("L10", {"stage-1": _D, "stage-1/link.py": {"kind": "symlink", "target": "/etc/hostname"}}, "not_regular_file"),
    ("L11", {"stage-1": _D, "stage-1/pipe": {"kind": "fifo"}}, "not_regular_file"),
    ("L12", {"stage-1": _D, "stage-1/.hidden": _A}, "bad_file_name"),
    ("L13", {"stage-1": _D, "stage-1/big.bin": {"kind": "file", "fill": MAX_FILE + 1}}, "file_too_large"),
    ("L14", dict({"stage-1": _D}, **{f"stage-1/f{i:02d}.py": _A for i in range(MAX_FILES + 1)}), "too_many_files"),
    ("L15", dict({"stage-1": _D}, **{f"stage-1/g{i}.bin": {"kind": "file", "fill": MAX_FILE} for i in range(9)}), "stage_too_large"),
    ("L16", {"stage-1": _D, "stage-1/sp ace.py": _A}, "bad_file_name"),
    ("L17", {"stage-2": {"kind": "symlink", "target": "/tmp"}}, "root_entry_not_stage_dir"),
]

_SHA_A = hashlib.sha256(_A["text"].encode()).hexdigest()
_SHA_B = hashlib.sha256(_B["text"].encode()).hexdigest()
MANIFEST_VECTORS = [
    # (id, manifest bytes, files, expected "OK" | code)
    ("M01", json.dumps({"pkg/test/a.py": _SHA_A, "pkg/test/b.py": _SHA_B}).encode(), {1: {"a.py": _SHA_A}, 2: {"a.py": _SHA_A, "b.py": _SHA_B}}, "OK"),
    ("M02", json.dumps({"pkg/test/a.py": _SHA_A}).encode(), {1: {"b.py": _SHA_B}}, "manifest_mismatch"),
    ("M03", json.dumps({"pkg/test/a.py": _SHA_B}).encode(), {1: {"a.py": _SHA_A}}, "manifest_mismatch"),
    ("M04", json.dumps({"x/a.py": _SHA_B, "y/a.py": _SHA_A}).encode(), {1: {"a.py": _SHA_A}}, "OK"),
    ("M05", json.dumps({"pkg/test/b.py": _SHA_A}).encode(), {1: {"a.py": _SHA_A}}, "manifest_mismatch"),
    ("M06", b"[1, 2]", {1: {"a.py": _SHA_A}}, "manifest_invalid"),
    ("M07", b"{not json", {1: {"a.py": _SHA_A}}, "manifest_invalid"),
    ("M08", json.dumps({"a.py": "ABC"}).encode(), {1: {"a.py": _SHA_A}}, "manifest_invalid"),
    ("M09", b"{}", {1: {"a.py": _SHA_A}}, "manifest_invalid"),
    ("M10", json.dumps({"a.py": _SHA_A}).encode(), {}, "OK"),
]


def _selftest():
    bad = []
    for vid, body, exp in DISPATCH_VECTORS:
        try:
            got = parse_dispatch(body)
        except DispatchError:
            got = "ERR"
        if got != exp:
            bad.append(vid)
    for vid, tree, exp in LAYOUT_VECTORS:
        try:
            scan(tree)
            got = "OK"
        except LayoutError as e:
            got = e.code
        if got != exp:
            bad.append(vid)
    for vid, mb, files, exp in MANIFEST_VECTORS:
        try:
            check_manifest(mb, files)
            got = "OK"
        except LayoutError as e:
            got = e.code
        if got != exp:
            bad.append(vid)
    if scan({"stage-3": _D}) != {3: {}}:
        bad.append("L03-shape")
    d1 = digest({"b.py": _SHA_B, "a.py": _SHA_A})
    if d1 != digest({"a.py": _SHA_A, "b.py": _SHA_B}) or d1 == digest({"a.py": _SHA_A}):
        bad.append("G01")
    if digest({}) != hashlib.sha256(b"").hexdigest():
        bad.append("G02")
    n = len(DISPATCH_VECTORS) + len(LAYOUT_VECTORS) + len(MANIFEST_VECTORS) + 3
    print(f"materials_oracle: {n} checks, {len(bad)} mismatches {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(_selftest())
    print(__doc__)
    sys.exit(2)
