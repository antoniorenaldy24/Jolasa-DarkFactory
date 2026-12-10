"""V1.3.4 T7: tools/submission_check.py runs the organizers' `harness check` from each kickoff
package plus our strict offline scans, and never prints a matched value."""
import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(ROOT, "tools", "submission_check.py")
SF = os.environ.get("DF_KICKOFF_SF", "/mnt/c/Users/renal/.gemini/antigravity/brain/"
                    "9313b9dc-a3c3-4434-9299-6661abe70aa2/scratch/sf-buildathon-2026")
TLV = os.environ.get("DF_KICKOFF_TLV", "/home/wsl/df-audit-bridge/refs/tlv-buildathon-2026")
HAVE = all(os.path.isfile(os.path.join(p, "harness", "check.py")) for p in (SF, TLV))
API = "sk-" + "q" * 40                                    # built at run time


def _env():
    return dict(os.environ, PYTHONDONTWRITEBYTECODE="1")


def _repo(tmp_path, *, bad):
    repo = tmp_path / "sub"
    (repo / "mandates").mkdir(parents=True)
    for seat in ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer"):
        shutil.copy2(os.path.join(ROOT, "mandates", f"{seat}.md"), repo / "mandates" / f"{seat}.md")
    (repo / "stage-1").mkdir()
    (repo / "stage-1" / "app.py").write_text("print('ok')\n")
    if bad:
        with open(repo / "mandates" / "lead-architect.md", "a", encoding="utf-8") as f:
            f.write("Read plan/stage-<n>/ledger.md first.\n")
        (repo / "stage-1" / "app.py").write_text(f"KEY = '{API}'\n")
    return repo


def _run(*args):
    return subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True, env=_env())


@pytest.mark.skipif(not HAVE, reason="needs the sf-buildathon-2026 and tlv-buildathon-2026 packages")
def test_official_and_strict_findings_are_reported_without_values(tmp_path):
    repo = _repo(tmp_path, bad=True)
    p = _run(str(repo), "--check", SF, "toy", "--check", TLV, "dispatch", "--json")
    assert p.returncode == 1, p.stderr
    assert API not in p.stdout + p.stderr
    doc = json.loads(p.stdout)
    sf, tlv = doc["official"]
    assert (sf["package"], sf["track"], tlv["package"], tlv["track"]) == (
        "sf-buildathon-2026", "toy", "tlv-buildathon-2026", "dispatch")
    assert any(l.startswith("stage-1/app.py looks like it holds an api-key") for l in sf["problems"])
    assert any(l.startswith("gate 4: mandates/lead-architect.md:") and "`/ledger`" in l for l in tlv["problems"])
    assert doc["strict_credentials"] == [{"path": "stage-1/app.py", "pattern": "api-key"}]
    terms = {(v["file"], v["term"]) for v in doc["strict_vocabulary"]}
    assert ("lead-architect.md", "/ledger") in terms and ("lead-architect.md", "/wo") not in terms
    assert doc["ok"] is False and doc["vocabularies"] >= 3


@pytest.mark.skipif(not HAVE, reason="needs the sf-buildathon-2026 and tlv-buildathon-2026 packages")
def test_counts_match_a_direct_official_run(tmp_path):
    repo = _repo(tmp_path, bad=True)
    direct = subprocess.run([sys.executable, "-B", "-m", "harness", "check", str(repo), "--track", "dispatch"],
                            cwd=TLV, capture_output=True, text=True, env=_env())
    want = int(direct.stderr.strip().splitlines()[-1].split()[0])
    doc = json.loads(_run(str(repo), "--check", TLV, "dispatch", "--json").stdout)
    assert doc["official"][0]["count"] == want and len(doc["official"][0]["problems"]) == want


@pytest.mark.skipif(not HAVE, reason="needs the sf-buildathon-2026 and tlv-buildathon-2026 packages")
def test_clean_mandates_and_text_summary(tmp_path):
    repo = _repo(tmp_path, bad=False)
    p = _run(str(repo), "--check", SF, "toy", "--check", TLV, "dispatch")
    out = p.stdout
    assert "== strict credential scan: 0 finding(s)" in out
    assert "== strict mandate vocabulary" in out and ": 0 finding(s)" in out.split("== strict mandate vocabulary", 1)[1]
    assert "gate 1:" not in out and "gate 4:" not in out          # headers and notation are clean
    last = out.strip().splitlines()[-1]
    assert last.startswith("SUBMISSION_CHECK: official ") and "; strict 0 -> " in last


def test_usage_errors_exit_2(tmp_path):
    assert _run(str(tmp_path / "missing"), "--check", str(tmp_path), "toy").returncode == 2
    assert _run(str(tmp_path)).returncode == 2
    assert _run(str(tmp_path), "--check", str(tmp_path), "toy").returncode == 2      # no harness/check.py
