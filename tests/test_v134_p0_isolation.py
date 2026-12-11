"""V1.3.4 P0 Commit 2: F3 (3-layer builder receipts/state isolation — Layers 2-3), F4 (per-seat
TMPDIR isolation in bin/run and factory-ctl), and A6-sec (kickoff_roots deny in bin/run)."""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfturn.plan import render_verdict_frontmatter  # noqa: E402

SEATS = ("lead-architect", "core-builder", "gate-verifier", "craft-reviewer")


def test_f3_layer3_verdict_frontmatter_strips_failing_ids_and_tests_by_req():
    receipt = {
        "stage": 2,
        "work_order": "WO-01",
        "attempt": 1,
        "commit_sha": "a" * 40,
        "verdict": "REJECT",
        "route": "REPAIR",
        "reason": "NONE",
        "tests_sha256": "b" * 64,
        "exit_codes": {"isolated_suite": 1},
        "metrics": {
            "tests_total": 10,
            "tests_failed": 2,
            "failing_reqs": ["REQ-02"],
            "failing_ids": ["stage-1.test_secret_impl::test_internal_edge"],
            "failing_tests_by_req": {"REQ-02": ["stage-1/test_secret_impl.py::test_internal_edge"]},
            "requests_seen": 10,
            "mutants": {"M1": "killed"},
            "mutation": "ok",
        },
    }
    fm = render_verdict_frontmatter(receipt, "review/stage-2/receipts/WO-01-a1.json")
    assert "failing_ids" not in fm
    assert "failing_tests_by_req" not in fm
    assert "test_secret_impl" not in fm
    assert "failing_reqs" in fm and "REQ-02" in fm
    assert "tests_total" in fm and "mutants" in fm
    # Caller's receipt dict must NOT be mutated
    assert "failing_ids" in receipt["metrics"]
    assert "failing_tests_by_req" in receipt["metrics"]


def test_f3_layer2_builder_denied_review_receipts_and_state_but_app_receipts_allowed(tmp_path):
    from test_topology_d import _env as topo_env, _setup_repo, _write

    repo, state, cfg = _setup_repo(tmp_path)
    _write(repo, "review/stage-1/receipts/WO-01-a1.json", '{"secret_test":"LEAK_RECEIPT"}\n')
    _write(repo, "review/stage-1/state.json", '{"schema":"df.review/1","stage":1,"sig":"LEAK_STATE"}\n')
    _write(repo, "review/VERDICT.md", "---\nverdict: REJECT\n---\n\n## DEFECTS\n- fix 1\n")
    _write(repo, "review/stage-1/craft-review.md", "VERDICT: APPROVED\n")
    _write(repo, "stage-1/receipts.py", 'RECEIPTS_ROUTE = "/receipts"\n')
    env_op = dict(os.environ, GIT_AUTHOR_NAME="operator", GIT_AUTHOR_EMAIL="operator@factory.local",
                  GIT_COMMITTER_NAME="operator", GIT_COMMITTER_EMAIL="operator@factory.local", PYTHONDONTWRITEBYTECODE="1")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True, env=env_op)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed review files"], check=True, env=env_op)

    def run_b(*args):
        env = topo_env(repo, state, cfg, "core-builder")
        return subprocess.run([os.path.join(repo, "bin", "run"), *args], capture_output=True, text=True, cwd=repo, env=env)

    # All 6 builder exploit vectors against review receipts & review state.json MUST be denied
    exploits = [
        ("e1", "--", "cat", "review/stage-1/receipts/WO-01-a1.json"),
        ("e2", "--", "git", "show", "HEAD:review/stage-1/receipts/WO-01-a1.json"),
        ("e3", "--", "cat", "review/stage-1/state.json"),
        ("e4", "--", "git", "show", "HEAD:review/stage-1/state.json"),
        ("e5", "-c", "cd review/stage-1\ncat receipts/WO-01-a1.json"),
        ("e6", "-c", "cat review/*/*/*.json"),
    ]
    for args in exploits:
        r = run_b(*args)
        assert r.returncode == 126 and r.stdout.startswith("DENIED:"), (args, r.returncode, r.stdout)
        assert "LEAK_RECEIPT" not in r.stdout and "LEAK_STATE" not in r.stdout

    # Legitimate builder reads MUST stay allowed (including an app's own stage-1/receipts.py!)
    for args, want in [
        (("a1", "--", "cat", "stage-1/receipts.py"), 'RECEIPTS_ROUTE = "/receipts"'),
        (("a2", "--", "cat", "review/VERDICT.md"), "verdict: REJECT"),
        (("a3", "--", "cat", "review/stage-1/craft-review.md"), "VERDICT: APPROVED"),
    ]:
        r = run_b(*args)
        assert r.returncode == 0 and want in r.stdout, (args, r.returncode, r.stdout)


@pytest.mark.parametrize("seat", SEATS)
def test_f4_per_seat_tmpdir_and_cross_seat_deny(tmp_path, seat):
    from test_topology_d import _env as topo_env, _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    env = topo_env(repo, state, cfg, seat)
    env.pop("TMPDIR", None)
    r = subprocess.run([os.path.join(repo, "bin", "run"), "t1", "-c", 'printf "TMP=%s\\n" "$TMPDIR"'],
                       capture_output=True, text=True, cwd=repo, env=env)
    assert r.returncode == 0 and f"TMP=/tmp/df-{seat}" in r.stdout.splitlines(), (seat, r.stdout)

    # Reading another seat's /tmp/df-* or wildcarding /tmp/df-* MUST be denied
    other = next(s for s in SEATS if s != seat)
    r2 = subprocess.run([os.path.join(repo, "bin", "run"), "t2", "--", "cat", f"/tmp/df-{other}/bg.log"],
                        capture_output=True, text=True, cwd=repo, env=env)
    assert r2.returncode == 126 and r2.stdout.startswith("DENIED:"), (seat, other, r2.stdout)

    r3 = subprocess.run([os.path.join(repo, "bin", "run"), "t3", "-c", "cat /tmp/df-*/*"],
                        capture_output=True, text=True, cwd=repo, env=env)
    assert r3.returncode == 126 and r3.stdout.startswith("DENIED:"), (seat, r3.stdout)


@pytest.mark.parametrize("seat", SEATS)
def test_a6_sec_kickoff_roots_denied_for_every_seat_while_spec_file_works(tmp_path, seat):
    from test_topology_d import _env as topo_env, _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    kickoff = tmp_path / "kickoff-secret"
    kickoff.mkdir()
    secret_spec = kickoff / "stage-4.md"
    secret_spec.write_text("SECRET_STAGE_4_SPEC\n", encoding="utf-8")

    env = topo_env(repo, state, cfg, seat, {"DF_KICKOFF_ROOTS": str(kickoff)})
    r = subprocess.run([os.path.join(repo, "bin", "run"), "k1", "--", "cat", str(secret_spec)],
                       capture_output=True, text=True, cwd=repo, env=env)
    assert r.returncode == 126 and r.stdout.startswith("DENIED:"), (seat, r.returncode, r.stdout)
    assert "SECRET_STAGE_4_SPEC" not in r.stdout

    r2 = subprocess.run([os.path.join(repo, "bin", "run"), "k2", "-c", f"ls {kickoff}"],
                        capture_output=True, text=True, cwd=repo, env=env)
    assert r2.returncode == 126 and r2.stdout.startswith("DENIED:"), (seat, r2.returncode, r2.stdout)


def test_a6_sec_spec_file_still_works_through_allowlisted_bin_turn_begin(tmp_path):
    from test_topology_d import _env as topo_env, _preturn, _setup_repo

    repo, state, cfg = _setup_repo(tmp_path)
    kickoff = tmp_path / "kickoff-ok"
    kickoff.mkdir()
    spec = kickoff / "stage-1.md"
    spec.write_text("# Stage 1 Spec\nBuild /health returning 200.\n", encoding="utf-8")

    env_extra = {"DF_KICKOFF_ROOTS": str(kickoff)}
    os.environ["DF_KICKOFF_ROOTS"] = str(kickoff)
    try:
        res = _preturn(repo, state, cfg, "lead-architect", "@human", "m-sf-1", f"SPEC_FILE: {spec}")
        assert res["outcome"] == "WORK"
    finally:
        os.environ.pop("DF_KICKOFF_ROOTS", None)

    env = topo_env(repo, state, cfg, "lead-architect", env_extra)
    r = subprocess.run([os.path.join(repo, "bin", "run"), "begin", "--", "bin/turn", "begin"],
                       capture_output=True, text=True, cwd=repo, env=env)
    assert r.returncode == 0 and "OUTCOME: WORK" in r.stdout and "Build /health returning 200." in r.stdout, r.stdout


def test_f4_factory_ctl_exports_per_seat_tmpdir():
    src = open(os.path.join(ROOT, "host", "factory-ctl"), encoding="utf-8").read()
    assert src.count('local seat_tmp="/tmp/df-${seat}"') == 2
    assert src.count('export TMPDIR="$seat_tmp"') == 2
