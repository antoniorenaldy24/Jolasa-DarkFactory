"""V1.3.7 P2 pre-flight score fixes (doc 34 §3.2 — F-1 + F-2).

5 tests:
  - P2-01 (R->G): BUILD TASK with SCORE_OBJECTIVE communicates higher-is-better, negation, STAGE env, and per-stage bench update.
  - P2-02 (R->G): WO-SCORE-k BUILD TASK communicates higher-bench-value-is-better while preserving exact T18b-02 suffix.
  - P2-03 (G->G): BUILD TASK without SCORE_OBJECTIVE does not leak score-direction or bench-stage text.
  - P2-04 (R->G): Stage >= 2 with unchanged inherited stage-N/bench/ (same tree as stage_init_sha) skips WO-SCORE-1 -> CRAFT_REVIEW.
  - P2-05 (G->G): Stage >= 2 with updated stage-N/bench/run.py relative to stage_init_sha opens WO-SCORE-1.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))

from dfref import gitops  # noqa: E402
from dfref.atomic import write_json  # noqa: E402
from dfturn import bench, protocol  # noqa: E402


def _write(base: str, rel: str, text: str) -> str:
    p = os.path.join(base, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def _git_env(state: str, author: str = "operator", *, turn: bool = False) -> dict:
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("DF_"):
            env.pop(k, None)
    env.update(
        **gitops.ident_env(author),
        DF_STATE=state,
        DF_MANIFEST=os.path.join(state, "no-manifest"),
        PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib"),
    )
    if turn:
        env["DF_TURN"] = "1"
    return env


def _setup_repo(tmp_path, *, score_opt_cap: int = 3, craft_enabled: bool = True):
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo, exist_ok=True)
    os.makedirs(state, exist_ok=True)
    subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    subprocess.run(["git", "-C", repo, "config", "core.hooksPath", os.path.join(REPO_ROOT, ".githooks")], check=True)
    _write(repo, ".gitignore", "__pycache__/\n*.pyc\n")
    subprocess.run(["git", "-C", repo, "add", ".gitignore"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: init"], check=True, env=_git_env(state))
    write_json(cfg, {
        "craft_review_enabled": craft_enabled,
        "health_require_status_ok": False,
        "score_opt_cap": score_opt_cap,
        "kickoff_roots": [],
    })
    return repo, state, cfg


def _head_sha(repo: str) -> str:
    return subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def _tree_sha(repo: str, ref: str, rel: str) -> str:
    return subprocess.run(["git", "-C", repo, "rev-parse", f"{ref}:{rel}"], check=True, capture_output=True, text=True).stdout.strip()


def _head_state(repo: str, stage: int) -> dict:
    raw = subprocess.run(["git", "-C", repo, "show", f"HEAD:plan/stage-{stage}/state.json"], check=True, capture_output=True, text=True).stdout
    return json.loads(raw)


def _preturn(repo: str, state: str, cfg: str, seat: str, sender: str, msg_id: str, body: str) -> dict:
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("DF_"):
            env.pop(k, None)
    env.update(
        DF_REPO=repo,
        DF_STATE=state,
        DF_CONFIG=cfg,
        DF_SEAT=seat,
        DF_HOOK="1",
        DF_MANIFEST=os.path.join(state, "no-manifest"),
        PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib"),
    )
    p = subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "bin", "preturn-hook"), "--sender", sender, "--message-id", msg_id],
        input=body,
        text=True,
        capture_output=True,
        env=env,
        cwd=repo,
    )
    assert p.returncode == 0, p.stderr + p.stdout
    return json.loads(p.stdout)


def _seed_stage(
    repo: str,
    state: str,
    stage: int,
    *,
    with_score_obj: bool = True,
    wo_id: str = "WO-01",
    stage_init_sha: str | None = None,
    score_state: dict | None = None,
):
    score_hdr = "SCORE_OBJECTIVE: optimise primary metric\n" if with_score_obj else ""
    _write(repo, f"plan/stage-{stage}/dispatch.md", f"# Stage {stage}\nBuild health.\n")
    _write(
        repo,
        f"plan/stage-{stage}/ledger.md",
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        f"{score_hdr}"
        'REQ-01 | NEW | GET /health returns ok | GET /health 200 | "health"\n',
    )
    _write(repo, f"plan/stage-{stage}/wo.md", f"WO-01 | REQ-01 | Core | stage-{stage}/app.py\n")
    st = {
        "schema": "df.plan/1.2",
        "stage": stage,
        "status": "OPEN",
        "dispatch_author": "@human",
        "dispatch_tag": "D12345678",
        "interface": "http",
        "health": "/health",
        "request_limit": None,
        "concurrency_limit": None,
        "sla_probe_paths": [],
        "ui_paths": ["/"],
        "current": wo_id,
        "n_wo_initial": 1,
        "icap": 5,
        "interventions": 0,
        "baseline_reqs": [],
        "changed_reqs": [],
        "removed_reqs": [],
        "clarified_reqs": [],
        "retest_reqs": [],
        "last_accepted_sha": None,
        "stage_init_sha": stage_init_sha,
        "craft_review": "PENDING",
        "wo_order": [wo_id],
        "wo": {wo_id: {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "restore": "last_accepted", "accepted_sha": None, "parent": None}},
    }
    if score_state is not None:
        st["score"] = score_state
    _write(repo, f"plan/stage-{stage}/state.json", json.dumps(st, indent=2) + "\n")
    _write(repo, f"verification/stage-{stage}/test_req01.py", "def test_ok(): assert True\n")
    rev_st = {"schema": "df.review/1", "stage": stage, "cap": 6, "repairs_sent": 0, "tests_version": 1, "tests_sha256": "a" * 64, "rejected": [], "signatures": {}, "verdicts": []}
    _write(repo, f"review/stage-{stage}/state.json", json.dumps(rev_st, indent=2) + "\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", f"OPERATOR: seed stage {stage}"], check=True, env=_git_env(state))
    return _head_sha(repo)


def _commit_builder_and_accept(repo: str, state: str, stage: int, wo: str, attempt: int, app_body: str, *, bench_body: str | None = None):
    _write(repo, f"stage-{stage}/app.py", app_body + "\n")
    if bench_body is not None:
        _write(repo, f"stage-{stage}/bench/run.py", bench_body + "\n")
    subprocess.run(["git", "-C", repo, "add", "-A", "--", f"stage-{stage}"], check=True)
    b_subj = f"S{stage}/{wo}/A{attempt}/BUILD -> VERIFY in:B"
    subprocess.run(["git", "-C", repo, "commit", "-q", "--allow-empty", "-m", b_subj], check=True, env=_git_env(state, "core-builder", turn=True))
    builder_sha = _head_sha(repo)
    tree_sha = _tree_sha(repo, builder_sha, f"stage-{stage}")

    rc = {
        "stage": stage,
        "work_order": wo,
        "attempt": attempt,
        "key": f"S{stage}/{wo}/A{attempt}/VERIFY",
        "commit_sha": builder_sha,
        "tree_sha": tree_sha,
        "verdict": "ACCEPT",
        "route": "ACCEPTED",
        "reason": "NONE",
        "tests_sha256": "a" * 64,
        "scope": ["REQ-01"],
        "exit_codes": {"unit": 0},
        "metrics": {"mutation": "ok", "organizer_checks_ok": True},
    }
    rc_bytes = (json.dumps(rc, indent=2, sort_keys=True) + "\n").encode("utf-8")
    os.makedirs(os.path.join(state, "receipts"), exist_ok=True)
    with open(os.path.join(state, "receipts", f"{stage}-{wo}-a{attempt}.json"), "wb") as f:
        f.write(rc_bytes)
    _write(repo, f"review/stage-{stage}/receipts/{wo}-a{attempt}.json", rc_bytes.decode("utf-8"))
    verdict_md = (
        f"---\nstage: {stage}\nwork_order: {wo}\nattempt: {attempt}\ncommit_sha: {builder_sha}\n"
        f"verdict: ACCEPT\nroute: ACCEPTED\nreason: NONE\ntests_sha256: {'a' * 64}\n---\nOK\n"
    )
    _write(repo, "review/VERDICT.md", verdict_md)
    _write(repo, f"review/stage-{stage}/{wo}-a{attempt}.md", verdict_md)
    subprocess.run(["git", "-C", repo, "add", "-A", "--", "review"], check=True)
    v_subj = f"S{stage}/{wo}/A{attempt}/VERIFY -> ACCEPTED in:B"
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", v_subj], check=True, env=_git_env(state, "gate-verifier", turn=True))
    v_sha = _head_sha(repo)
    msg = protocol.format_message("@lead-architect", stage, wo, attempt, v_sha, "review/VERDICT.md", "ACCEPTED", "NONE", ["Accepted"])
    return builder_sha, tree_sha, v_sha, msg


def _write_bench_receipt(state: str, stage: int, stage_tree: str, value: float):
    _, seeds_sha = bench.ensure_seeds(state, stage, 3)
    rec = {
        "schema": "df.bench/1",
        "stage": stage,
        "status": "PASS",
        "reason": None,
        "stage_tree": stage_tree,
        "bench_tree": None,
        "materials_sha256": None,
        "seeds_sha256": seeds_sha,
        "value": value,
        "baseline_value": None,
        "broken": 0,
        "late": 0,
        "seeds": 3,
        "started": 1.0,
        "duration_s": 0.1,
    }
    write_json(os.path.join(state, "receipts", f"{stage}-bench.json"), rec)


def test_p2_01_build_task_score_direction_and_stage_env(tmp_path):
    """P2-01 (R->G): BUILD TASK with SCORE_OBJECTIVE states higher-is-better, negation, STAGE env, and per-stage bench update."""
    repo, state, cfg = _setup_repo(tmp_path)
    sha = _seed_stage(repo, state, 2, with_score_obj=True)
    msg = protocol.format_message("@core-builder", 2, "WO-01", 1, sha, "plan/stage-2/state.json", "BUILD", "NONE", ["Go"])
    res = _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-p2-01", msg)
    assert res["outcome"] == "WORK"
    out = res["raw_output"]
    bench_lines = [ln for ln in out.splitlines() if ln.startswith("Score bench:")]
    assert len(bench_lines) == 1
    line = bench_lines[0]
    assert "Higher value is better: when lower is better" in line
    assert "write its negation." in line
    assert "bin/bench sets STAGE to this stage;" in line
    assert "stage-2/bench/run.py came from an earlier stage, update it for this stage before the last functional WO." in line
    assert "...[truncated;" not in out


def test_p2_02_wo_score_task_direction_and_t18b_suffix(tmp_path):
    """P2-02 (R->G): WO-SCORE-1 TASK preserves exact T18b-02 suffix AND appends 'Higher bench value is better.'."""
    repo, state, cfg = _setup_repo(tmp_path, score_opt_cap=3)
    sha = _seed_stage(
        repo,
        state,
        1,
        with_score_obj=True,
        wo_id="WO-SCORE-1",
        score_state={"phase": "RUNNING", "k": 1, "cap": 3, "best_sha": "a" * 40, "best_tree": "b" * 40, "best_value": -10.0, "bench_tree": "c" * 40, "history": []},
    )
    msg = protocol.format_message("@core-builder", 1, "WO-SCORE-1", 1, sha, "plan/stage-1/state.json", "BUILD", "NONE", ["Optimize"])
    res = _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-p2-02", msg)
    assert res["outcome"] == "WORK"
    out = res["raw_output"]
    t18b_suffix = (
        "SCORE MODE (WO-SCORE-1 of 3): improve the bench value for SCORE_OBJECTIVE without breaking any target REQ; "
        "run bin/run bench -- bin/bench 1 before committing VERIFY; do not edit stage-1/bench/; "
        "if no further gain is realistic, commit --action BLOCKED --reason NO_PROGRESS."
    )
    assert t18b_suffix in out
    assert f"{t18b_suffix} Higher bench value is better." in out


def test_p2_03_build_task_without_score_objective_no_leak(tmp_path):
    """P2-03 (G->G): BUILD TASK without SCORE_OBJECTIVE contains no score-direction or bench-stage guidance."""
    repo, state, cfg = _setup_repo(tmp_path)
    sha = _seed_stage(repo, state, 1, with_score_obj=False)
    msg = protocol.format_message("@core-builder", 1, "WO-01", 1, sha, "plan/stage-1/state.json", "BUILD", "NONE", ["Go"])
    res = _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-p2-03", msg)
    assert res["outcome"] == "WORK"
    out = res["raw_output"]
    assert "Score bench:" not in out
    assert "Higher value is better" not in out
    assert "Higher bench value is better" not in out
    assert "bin/bench sets STAGE" not in out


def _seed_stage2_with_inherited_bench(tmp_path):
    """Create stage-1 + stage_init(2) inheriting stage-2/bench/run.py, then open stage 2 at WO-01."""
    repo, state, cfg = _setup_repo(tmp_path, score_opt_cap=3, craft_enabled=True)
    _write(repo, "stage-1/app.py", "s1_v1\n")
    _write(repo, "stage-1/bench/run.py", "# stage 1 bench\nprint('s1')\n")
    subprocess.run(["git", "-C", repo, "add", "-A", "--", "stage-1"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed stage-1 with bench"], check=True, env=_git_env(state))
    # Inherit stage-1 -> stage-2 via stage-init commit (same layout as gitops.stage_init)
    _write(repo, "stage-2/app.py", "s1_v1\n")
    _write(repo, "stage-2/bench/run.py", "# stage 1 bench\nprint('s1')\n")
    subprocess.run(["git", "-C", repo, "add", "-A", "--", "stage-2"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: S2/INIT copy stage-1 -> stage-2"], check=True, env=_git_env(state))
    init_sha = _head_sha(repo)
    _seed_stage(repo, state, 2, with_score_obj=True, stage_init_sha=init_sha)
    return repo, state, cfg, init_sha


def test_p2_04_stage2_inherited_unchanged_bench_skips_wo_score(tmp_path):
    """P2-04 (R->G, F-2): Stage 2 with bench/ byte-identical to stage_init_sha skips WO-SCORE-1 and routes to CRAFT_REVIEW."""
    repo, state, cfg, _ = _seed_stage2_with_inherited_bench(tmp_path)
    # Builder updates stage-2/app.py ONLY; stage-2/bench/run.py remains unchanged from stage_init_sha
    _, tree2, _, acc_msg = _commit_builder_and_accept(repo, state, 2, "WO-01", 1, "s2_app_only", bench_body=None)
    _write_bench_receipt(state, 2, tree2, -12.0)

    res = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-p2-04", acc_msg)
    assert res["outcome"] == "SEND", res
    assert res["to"] == "@craft-reviewer", res
    assert "ACTION_REQUIRED: CRAFT_REVIEW" in res["message"]
    assert "WO-SCORE-1" not in res["message"]
    st = _head_state(repo, 2)
    assert not st.get("score")
    assert "WO-SCORE-1" not in st["wo"]


def test_p2_05_stage2_updated_bench_opens_wo_score(tmp_path):
    """P2-05 (G->G, F-2): Stage 2 with updated stage-2/bench/run.py relative to stage_init_sha opens WO-SCORE-1."""
    repo, state, cfg, _ = _seed_stage2_with_inherited_bench(tmp_path)
    # Builder updates stage-2/bench/run.py for stage 2
    bsha, tree2, _, acc_msg = _commit_builder_and_accept(
        repo, state, 2, "WO-01", 1, "s2_app_and_bench", bench_body="# stage 2 bench\nprint('s2')\n"
    )
    _write_bench_receipt(state, 2, tree2, -8.5)

    res = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-p2-05", acc_msg)
    assert res["outcome"] == "SEND", res
    assert res["to"] == "@core-builder", res
    assert "WORK_ORDER_ID: WO-SCORE-1" in res["message"]
    assert "ACTION_REQUIRED: BUILD" in res["message"]
    st = _head_state(repo, 2)
    assert st["current"] == "WO-SCORE-1"
    assert st["score"]["phase"] == "RUNNING"
    assert st["score"]["best_sha"] == bsha
    assert st["score"]["best_value"] == -8.5
