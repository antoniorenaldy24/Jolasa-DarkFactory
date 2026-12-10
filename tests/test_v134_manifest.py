"""V1.3.4 T1: tools/gen_manifest.py reproduces the installed host manifest from git."""
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, "tools", "gen_manifest.py")
FIXTURE = os.path.join(ROOT, "tests", "data", "manifest-ce8e072.sha256")
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfref.paths import INFRA_PREFIXES  # noqa: E402

LINE_RX = re.compile(r"^[0-9a-f]{64}  \S.*$")
GIT_ID = ["-c", "user.name=operator", "-c", "user.email=operator@factory.local"]


def _run(*args, cwd=ROOT):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True, cwd=cwd, env=env)


def _has_commit(rev: str) -> bool:
    return subprocess.run(["git", "-C", ROOT, "cat-file", "-e", f"{rev}^{{commit}}"], capture_output=True).returncode == 0


def _write(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _tiny_repo(tmp_path) -> str:
    repo = str(tmp_path / "tiny")
    os.makedirs(repo)
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    _write(repo, "bin/run", "#!/bin/sh\necho run\n")
    _write(repo, "bin/lib/dfref/x.py", "X = 1\n")
    _write(repo, ".githooks/pre-commit", "#!/bin/sh\n")
    _write(repo, "mandates/seat.md", "Harness: OpenCode\n")
    _write(repo, "verification/gate.sh", "#!/bin/sh\n")
    _write(repo, "verification/lib/core.py", "Y = 2\n")
    _write(repo, "verification/stage-1/test_a.py", "def test_a():\n    assert True\n")
    _write(repo, "FACTORY.md", "# F\n")
    _write(repo, "docs/other.md", "not infra\n")
    _write(repo, ".gitignore", "**/__pycache__/**\n")
    subprocess.run(["git", "-C", repo, "add", "."], check=True)
    subprocess.run(["git", "-C", repo, *GIT_ID, "commit", "-q", "-m", "OPERATOR: tiny"], check=True)
    return repo


@pytest.mark.skipif(not _has_commit("ce8e072"), reason="needs V1.3.3 commit ce8e072 in history")
def test_rev_ce8e072_matches_installed_manifest_byte_for_byte():
    p = _run("--rev", "ce8e072")
    assert p.returncode == 0, p.stderr
    with open(FIXTURE, encoding="utf-8", newline="") as f:
        expected = f.read()
    assert p.stdout == expected
    assert p.stdout.count("\n") == 38


def test_only_infra_paths_in_byte_order(tmp_path):
    repo = _tiny_repo(tmp_path)
    p = _run("--repo", repo, "--rev", "HEAD")
    assert p.returncode == 0, p.stderr
    lines = p.stdout.splitlines()
    assert lines and all(LINE_RX.match(l) for l in lines)
    paths = [l.split("  ", 1)[1] for l in lines]
    assert paths == sorted(paths, key=lambda s: s.encode())
    assert all(x.startswith(INFRA_PREFIXES) for x in paths)
    assert "docs/other.md" not in paths and "verification/stage-1/test_a.py" not in paths
    assert {".githooks/pre-commit", "FACTORY.md", "bin/run", "bin/lib/dfref/x.py", "mandates/seat.md",
            "verification/gate.sh", "verification/lib/core.py"} == set(paths)
    import hashlib
    for line in lines:
        digest, rel = line.split("  ", 1)
        with open(os.path.join(repo, rel), "rb") as f:
            assert hashlib.sha256(f.read()).hexdigest() == digest


def test_check_clean_detects_worktree_index_and_untracked_changes(tmp_path):
    repo = _tiny_repo(tmp_path)
    assert _run("--repo", repo, "--check-clean").returncode == 0
    # non-INFRA edits never matter
    _write(repo, "docs/other.md", "changed\n")
    _write(repo, "verification/stage-1/test_b.py", "def test_b():\n    assert True\n")
    assert _run("--repo", repo, "--check-clean").returncode == 0
    # worktree edit of an INFRA file
    _write(repo, "bin/run", "#!/bin/sh\necho changed\n")
    p = _run("--repo", repo, "--check-clean")
    assert p.returncode == 1 and "bin/run" in p.stderr and "worktree" in p.stderr
    subprocess.run(["git", "-C", repo, "checkout", "-q", "--", "bin/run"], check=True)
    assert _run("--repo", repo, "--check-clean").returncode == 0
    # staged edit
    _write(repo, "mandates/seat.md", "Harness: Other\n")
    subprocess.run(["git", "-C", repo, "add", "mandates/seat.md"], check=True)
    p = _run("--repo", repo, "--check-clean")
    assert p.returncode == 1 and "mandates/seat.md" in p.stderr and "index" in p.stderr
    subprocess.run(["git", "-C", repo, "reset", "-q", "--", "mandates/seat.md"], check=True)
    subprocess.run(["git", "-C", repo, "checkout", "-q", "--", "mandates/seat.md"], check=True)
    # untracked INFRA file
    _write(repo, "bin/new-tool", "#!/bin/sh\n")
    p = _run("--repo", repo, "--check-clean")
    assert p.returncode == 1 and "bin/new-tool" in p.stderr and "untracked" in p.stderr
    os.unlink(os.path.join(repo, "bin/new-tool"))
    # ignored files under INFRA prefixes never matter
    _write(repo, "bin/lib/dfref/__pycache__/x.cpython-310.pyc", "junk")
    assert _run("--repo", repo, "--check-clean").returncode == 0


def test_out_writes_atomically_with_mode_0644(tmp_path):
    repo = _tiny_repo(tmp_path)
    outdir = tmp_path / "out"
    outdir.mkdir()
    target = outdir / "manifest.sha256"
    target.write_text("stale\n", encoding="utf-8")
    p = _run("--repo", repo, "--out", str(target))
    assert p.returncode == 0, p.stderr
    assert target.read_text(encoding="utf-8") == _run("--repo", repo).stdout
    assert sorted(os.listdir(outdir)) == ["manifest.sha256"]
    assert (os.stat(target).st_mode & 0o777) == 0o644


def test_unknown_rev_is_a_usage_error(tmp_path):
    repo = _tiny_repo(tmp_path)
    p = _run("--repo", repo, "--rev", "no-such-rev")
    assert p.returncode == 2 and "gen_manifest:" in p.stderr
