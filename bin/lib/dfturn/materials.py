"""Stage-scoped reference materials validation, meta persistence, and materialization (K18a.2-K18a.4)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat

from dfturn import safeio

STAGE_DIR_RX = re.compile(r"^stage-([1-9])$")
NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
MAX_STAGE = 8
MAX_FILE = 2 * 1024 * 1024
MAX_FILES = 64
MAX_STAGE_BYTES = 16 * 1024 * 1024
MAX_MANIFEST = 1024 * 1024
HEX64 = re.compile(r"^[0-9a-f]{64}$")


class MaterialsError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _inside(real: str, root: str) -> bool:
    root_real = os.path.realpath(root)
    return real == root_real or real.startswith(root_real.rstrip("/") + "/")


def scan(root: str) -> dict[int, dict[str, str]]:
    """Scan a materials root directory on disk without following symlinks (deterministic check order)."""
    try:
        st_root = os.lstat(root)
    except OSError:
        raise MaterialsError("root_entry_not_stage_dir") from None
    if not stat.S_ISDIR(st_root.st_mode):
        raise MaterialsError("root_entry_not_stage_dir")
    try:
        roots = sorted(os.listdir(root))
    except OSError:
        raise MaterialsError("root_entry_not_stage_dir") from None
    if not roots:
        raise MaterialsError("no_stage_dirs")
    for r in roots:
        full_r = os.path.join(root, r)
        try:
            st_r = os.lstat(full_r)
        except OSError:
            raise MaterialsError("root_entry_not_stage_dir") from None
        if not stat.S_ISDIR(st_r.st_mode):
            raise MaterialsError("root_entry_not_stage_dir")
        m = STAGE_DIR_RX.match(r)
        if not m:
            raise MaterialsError("bad_stage_name")
        if int(m.group(1)) > MAX_STAGE:
            raise MaterialsError("stage_out_of_range")

    out: dict[int, dict[str, str]] = {}
    for r in roots:
        k = int(STAGE_DIR_RX.match(r).group(1))
        stage_dir = os.path.join(root, r)
        files: dict[str, str] = {}
        total = 0
        try:
            names = sorted(os.listdir(stage_dir))
        except OSError:
            raise MaterialsError("root_entry_not_stage_dir") from None
        for name in names:
            full = os.path.join(stage_dir, name)
            try:
                st = os.lstat(full)
            except OSError:
                raise MaterialsError("not_regular_file") from None
            if stat.S_ISDIR(st.st_mode):
                raise MaterialsError("nested_dir")
            if not stat.S_ISREG(st.st_mode):
                raise MaterialsError("not_regular_file")
            if not NAME_RX.match(name):
                raise MaterialsError("bad_file_name")
            data = safeio.read_regular(full, limit=MAX_FILE)
            if data is None:
                raise MaterialsError("not_regular_file")
            if len(data) > MAX_FILE:
                raise MaterialsError("file_too_large")
            total += len(data)
            files[name] = hashlib.sha256(data).hexdigest()
        if len(files) > MAX_FILES:
            raise MaterialsError("too_many_files")
        if total > MAX_STAGE_BYTES:
            raise MaterialsError("stage_too_large")
        out[k] = files
    return out


def check_manifest(manifest_bytes: bytes, files: dict[int, dict[str, str]]) -> None:
    if not isinstance(manifest_bytes, (bytes, bytearray)) or len(manifest_bytes) > MAX_MANIFEST:
        raise MaterialsError("manifest_invalid")
    try:
        doc = json.loads(bytes(manifest_bytes).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise MaterialsError("manifest_invalid") from None
    if not isinstance(doc, dict) or not doc:
        raise MaterialsError("manifest_invalid")
    by_name: dict[str, set[str]] = {}
    for key, val in doc.items():
        if not isinstance(key, str) or not isinstance(val, str) or not HEX64.match(val):
            raise MaterialsError("manifest_invalid")
        by_name.setdefault(key.rsplit("/", 1)[-1], set()).add(val)
    for stage in sorted(files):
        for name, sha in sorted(files[stage].items()):
            if sha not in by_name.get(name, ()):
                raise MaterialsError("manifest_mismatch")


def digest(stage_files: dict[str, str]) -> str:
    payload = "".join(f"{n}\0{stage_files[n]}\n" for n in sorted(stage_files))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def validate_dispatch_materials(
    materials_dir: str,
    manifest_path: str | None,
    roots: list[str] | None,
) -> dict:
    """Validate MATERIALS: (+ optional MATERIALS_MANIFEST:) inside kickoff_roots before side effects.

    Returns the df.materials/1 metadata dict (names + hashes only, never content bytes).
    """
    valid_roots = [r for r in (roots or []) if isinstance(r, str) and r and os.path.isabs(r)]
    if not valid_roots or not materials_dir or not os.path.isabs(materials_dir):
        raise MaterialsError("outside_kickoff_roots")
    real_dir = os.path.realpath(materials_dir)
    if not any(_inside(real_dir, r) for r in valid_roots):
        raise MaterialsError("outside_kickoff_roots")
    if not os.path.isdir(real_dir):
        raise MaterialsError("root_entry_not_stage_dir")

    files_by_stage = scan(real_dir)

    if manifest_path is not None:
        if not os.path.isabs(manifest_path):
            raise MaterialsError("outside_kickoff_roots")
        real_man = os.path.realpath(manifest_path)
        if not any(_inside(real_man, r) for r in valid_roots):
            raise MaterialsError("outside_kickoff_roots")
        raw_man = safeio.read_regular(real_man, limit=MAX_MANIFEST)
        if raw_man is None:
            raise MaterialsError("manifest_invalid")
        check_manifest(raw_man, files_by_stage)

    return {
        "schema": "df.materials/1",
        "dir": real_dir,
        "stages": {
            str(k): {
                "files": dict(fmap),
                "sha256": digest(fmap),
            }
            for k, fmap in sorted(files_by_stage.items())
        },
    }


def meta_path(state_dir: str) -> str:
    return os.path.join(state_dir, "materials", "meta.json")


def write_meta(state_dir: str, meta: dict) -> str:
    p = meta_path(state_dir)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    raw = (json.dumps(meta, indent=2, sort_keys=True) + "\n").encode("utf-8")
    tmp = f"{p}.{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        f.write(raw)
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    return p


def remove_meta(state_dir: str) -> None:
    try:
        os.unlink(meta_path(state_dir))
    except FileNotFoundError:
        pass


def read_meta(state_dir: str) -> dict | None:
    raw = safeio.read_regular(meta_path(state_dir), limit=2 * 1024 * 1024)
    if raw is None:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("schema") == "df.materials/1" else None


def stage_meta(meta: dict | None, stage: int) -> dict | None:
    if not isinstance(meta, dict):
        return None
    stages = meta.get("stages")
    if not isinstance(stages, dict):
        return None
    st = stages.get(str(stage))
    return st if isinstance(st, dict) else None


def load_verified_stage(
    meta: dict | None,
    stage: int,
    roots: list[str] | None = None,
) -> dict[str, bytes] | None:
    """Re-read source stage-N/* files via O_NOFOLLOW and verify exact set + sha256 against meta.

    Returns None when stage-N has no entry in meta; raises MaterialsError('materials_changed')
    if any file was added, removed, replaced by symlink, or altered.
    """
    st_m = stage_meta(meta, stage)
    if st_m is None:
        return None
    base_dir = str((meta or {}).get("dir") or "")
    if not base_dir or not os.path.isabs(base_dir):
        raise MaterialsError("materials_changed")
    if roots is not None:
        valid_roots = [r for r in roots if isinstance(r, str) and r and os.path.isabs(r)]
        if not valid_roots or not any(_inside(os.path.realpath(base_dir), r) for r in valid_roots):
            raise MaterialsError("materials_changed")
    src_dir = os.path.join(base_dir, f"stage-{stage}")
    try:
        st_d = os.lstat(src_dir)
    except OSError:
        raise MaterialsError("materials_changed") from None
    if not stat.S_ISDIR(st_d.st_mode):
        raise MaterialsError("materials_changed")
    exp_files = st_m.get("files")
    if not isinstance(exp_files, dict):
        raise MaterialsError("materials_changed")
    try:
        actual_names = sorted(os.listdir(src_dir))
    except OSError:
        raise MaterialsError("materials_changed") from None
    if actual_names != sorted(exp_files.keys()):
        raise MaterialsError("materials_changed")

    blobs: dict[str, bytes] = {}
    actual_shas: dict[str, str] = {}
    for name in actual_names:
        data = safeio.read_regular(os.path.join(src_dir, name), limit=MAX_FILE)
        if data is None or len(data) > MAX_FILE:
            raise MaterialsError("materials_changed")
        sha = hashlib.sha256(data).hexdigest()
        if sha != exp_files[name]:
            raise MaterialsError("materials_changed")
        blobs[name] = data
        actual_shas[name] = sha

    if digest(actual_shas) != st_m.get("sha256"):
        raise MaterialsError("materials_changed")
    return blobs


def materialize_stage(repo: str, stage: int, blobs: dict[str, bytes]) -> list[str]:
    """Write verified stage-N materials into plan/stage-N/materials/<name> (mode 0644)."""
    dst_dir = os.path.join(repo, "plan", f"stage-{stage}", "materials")
    if os.path.isdir(dst_dir):
        shutil.rmtree(dst_dir, ignore_errors=True)
    if not blobs:
        return []
    os.makedirs(dst_dir, exist_ok=True)
    rels: list[str] = []
    for name in sorted(blobs):
        full = os.path.join(dst_dir, name)
        with open(full, "wb") as f:
            f.write(blobs[name])
        os.chmod(full, 0o644)
        rels.append(f"plan/stage-{stage}/materials/{name}")
    return rels
