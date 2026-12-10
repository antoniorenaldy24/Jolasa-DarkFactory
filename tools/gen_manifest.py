#!/usr/bin/env python3
"""Regenerate the host infra manifest (/opt/darkfactory/manifest.sha256) from a git revision.

usage: tools/gen_manifest.py [--repo DIR] [--rev REV] [--check-clean] [--out PATH]

Every line is `<sha256>  <path>` for a blob at REV whose path starts with one of
dfref.paths.INFRA_PREFIXES, in byte order of the path: the format that
bin/lib/dfturn/protocol.py verify_infra_manifest() reads and `sha256sum -c` accepts.
Hashes are taken from the git blobs at REV, never from the working tree, so the manifest
describes exactly one commit.

--check-clean exits 1 when any INFRA path in the index or the working tree (tracked or
untracked, not ignored) differs from REV. --out writes the manifest atomically (mode 0644).
"""
import argparse
import hashlib
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(DEFAULT_REPO, "bin", "lib"))
from dfref.paths import INFRA_PREFIXES  # noqa: E402


class ManifestError(Exception):
    pass


def _git(repo: str, *args: str, data: bytes | None = None) -> bytes:
    p = subprocess.run(["git", "-C", repo, *args], input=data, capture_output=True)
    if p.returncode != 0:
        raise ManifestError(f"git {' '.join(args[:3])} failed: {p.stderr.decode('utf-8', 'replace').strip()}")
    return p.stdout


def is_infra(rel: str) -> bool:
    return rel.startswith(INFRA_PREFIXES)


def _split_z(raw: bytes) -> list[str]:
    return [e.decode("utf-8", "surrogateescape") for e in raw.split(b"\0") if e]


def rev_blobs(repo: str, rev: str) -> dict[str, str]:
    """{path: blob id} for every INFRA blob at rev."""
    _git(repo, "rev-parse", "--verify", "-q", f"{rev}^{{commit}}")
    out: dict[str, str] = {}
    for entry in _split_z(_git(repo, "ls-tree", "-r", "-z", "--full-tree", rev)):
        meta, path = entry.split("\t", 1)
        _mode, kind, obj = meta.split()
        if kind == "blob" and is_infra(path):
            out[path] = obj
    return out


def read_blobs(repo: str, shas: list[str]) -> dict[str, bytes]:
    shas = list(dict.fromkeys(shas))
    if not shas:
        return {}
    raw = _git(repo, "cat-file", "--batch", data=("\n".join(shas) + "\n").encode())
    res: dict[str, bytes] = {}
    i = 0
    for sha in shas:
        nl = raw.index(b"\n", i)
        header = raw[i:nl].decode().split()
        if len(header) != 3 or header[1] != "blob":
            raise ManifestError(f"cannot read blob {sha}: {' '.join(header)}")
        size = int(header[2])
        res[sha] = raw[nl + 1:nl + 1 + size]
        i = nl + 1 + size + 1
    return res


def build_manifest(repo: str, rev: str) -> str:
    blobs = rev_blobs(repo, rev)
    data = read_blobs(repo, list(blobs.values()))
    lines = [f"{hashlib.sha256(data[blobs[p]]).hexdigest()}  {p}" for p in sorted(blobs, key=lambda s: s.encode())]
    return "".join(line + "\n" for line in lines)


def dirty_paths(repo: str, rev: str) -> list[tuple[str, str]]:
    """[(path, where)] for INFRA paths whose index or working-tree state differs from rev."""
    at_rev = rev_blobs(repo, rev)
    rev_data = read_blobs(repo, list(at_rev.values()))
    rev_sha256 = {p: hashlib.sha256(rev_data[b]).hexdigest() for p, b in at_rev.items()}
    issues: list[tuple[str, str]] = []
    index: dict[str, str] = {}
    for entry in _split_z(_git(repo, "ls-files", "-s", "-z")):
        meta, path = entry.split("\t", 1)
        if is_infra(path):
            index[path] = meta.split()[1]
    for path in sorted(set(at_rev) | set(index), key=lambda s: s.encode()):
        if at_rev.get(path) != index.get(path):
            issues.append((path, "index"))
    untracked = [p for p in _split_z(_git(repo, "ls-files", "-z", "--others", "--exclude-standard")) if is_infra(p)]
    for path in untracked:
        issues.append((path, "untracked"))
    for path in sorted(set(at_rev) | set(index), key=lambda s: s.encode()):
        full = os.path.join(repo, path)
        if not os.path.isfile(full):
            if path in at_rev:
                issues.append((path, "worktree-missing"))
            continue
        with open(full, "rb") as f:
            disk = hashlib.sha256(f.read()).hexdigest()
        if disk != rev_sha256.get(path):
            issues.append((path, "worktree"))
    return issues


def write_atomic(path: str, text: str) -> None:
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".manifest.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="tools/gen_manifest.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", default=DEFAULT_REPO, help="git work tree (default: this repository)")
    ap.add_argument("--rev", default="HEAD", help="revision to hash (default: HEAD)")
    ap.add_argument("--check-clean", action="store_true", help="fail if INFRA paths differ from --rev")
    ap.add_argument("--out", help="write the manifest here atomically instead of stdout")
    args = ap.parse_args(argv)
    repo = os.path.abspath(args.repo)
    try:
        if args.check_clean:
            issues = dirty_paths(repo, args.rev)
            if issues:
                for path, where in issues:
                    print(f"gen_manifest: {path}: {where} differs from {args.rev}", file=sys.stderr)
                print("gen_manifest: INFRA tree is not clean; commit or revert before generating a manifest", file=sys.stderr)
                return 1
        text = build_manifest(repo, args.rev)
    except ManifestError as exc:
        print(f"gen_manifest: {exc}", file=sys.stderr)
        return 2
    if args.out:
        write_atomic(args.out, text)
        print(f"gen_manifest: wrote {text.count(chr(10))} entries for {args.rev} to {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
