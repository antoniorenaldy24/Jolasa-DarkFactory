"""V1.3.7 Batch 4 Commit 4 (T18b): WO-SCORE optimization loop & polish score guard.

Contract: 27-b4-acceptance-spec.md §3 K18b.1-K18b.7 & §4 (8 items: 7 R->G, 1 G->G).
G->G item: test_t18b_08_no_score_objective_unchanged_no_wo_score.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))

from dfref import gitops  # noqa: E402
from dfref.atomic import read_json, write_json  # noqa: E402
from dfturn import plan, protocol  # noqa: E402


def _load_mod(name: str, rel_path: str):
    full = os.path.join(REPO_ROOT, rel_path)
    spec = importlib.util.spec_from_file_location(name, full)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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


def _turn_commit(repo: str, state: str, cfg: str, seat: str, *args: str, check: bool = True):
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("DF_"):
            env.pop(k, None)
    env.update(
        DF_REPO=repo,
        DF_STATE=state,
        DF_CONFIG=cfg,
        DF_SEAT=seat,
        DF_MANIFEST=os.path.join(state, "no-manifest"),
        PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib"),
    )
    p = subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "bin", "turn"), "commit", *args],
        text=True,
        capture_output=True,
        env=env,
        cwd=repo,
    )
    if check:
        assert p.returncode == 0, p.stderr + p.stdout
    return p


def _head_sha(repo: str) -> str:
    return subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def _tree_sha(repo: str, ref: str, rel: str) -> str:
    return subprocess.run(["git", "-C", repo, "rev-parse", f"{ref}:{rel}"], check=True, capture_output=True, text=True).stdout.strip()


def _head_state(repo: str, stage: int = 1) -> dict:
    raw = subprocess.run(["git", "-C", repo, "show", f"HEAD:plan/stage-{stage}/state.json"], check=True, capture_output=True, text=True).stdout
    return json.loads(raw)


def _write_bench_receipt(state: str, stage: int, stage_tree: str, status: str, value: float | None, seeds_sha: str | None = None, mat_sha: str | None = None):
    rec = {
        "schema": "df.bench/1",
        "stage": stage,
        "status": status,
        "reason": None if status == "PASS" else "test",
        "stage_tree": stage_tree,
        "bench_tree": None,
        "materials_sha256": mat_sha,
        "seeds_sha256": seeds_sha,
        "value": value,
        "baseline_value": None,
        "broken": 0 if status == "PASS" else 1,
        "late": 0,
        "seeds": 3,
        "started": 1.0,
        "duration_s": 0.1,
    }
    write_json(os.path.join(state, "receipts", f"{stage}-bench.json"), rec)


def _seed_stage1_ready_for_accept(repo: str, state: str, *, with_score_obj: bool = True, with_bench_script: bool = True, wo_id: str = "WO-01"):
    """Create stage 1 open at WO-01 with builder VERIFY commit + verifier ACCEPTED commit ready for lead auto-handle."""
    score_hdr = "SCORE_OBJECTIVE: maximise mean score\n" if with_score_obj else ""
    _write(repo, "plan/stage-1/dispatch.md", "# Stage 1\nBuild health.\n")
    _write(
        repo,
        "plan/stage-1/ledger.md",
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        f"{score_hdr}"
        'REQ-01 | NEW | GET /health returns ok | GET /health 200 | "health"\n',
    )
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Core | stage-1/app.py\n")
    st = {
        "schema": "df.plan/1.2",
        "stage": 1,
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
        "stage_init_sha": None,
        "craft_review": "PENDING",
        "wo_order": [wo_id],
        "wo": {wo_id: {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "restore": "last_accepted", "accepted_sha": None, "parent": None}},
    }
    _write(repo, "plan/stage-1/state.json", json.dumps(st, indent=2) + "\n")
    _write(repo, "verification/stage-1/test_req01.py", "def test_ok(): assert True\n")
    rev_st = {"schema": "df.review/1", "stage": 1, "cap": 6, "repairs_sent": 0, "tests_version": 1, "tests_sha256": "a" * 64, "rejected": [], "signatures": {}, "verdicts": []}
    _write(repo, "review/stage-1/state.json", json.dumps(rev_st, indent=2) + "\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed open stage"], check=True, env=_git_env(state))

    return _commit_builder_and_accept(repo, state, wo_id, 1, "app_v1", write_bench=with_bench_script)


def _commit_builder_and_accept(repo: str, state: str, wo: str, attempt: int, app_body: str, *, write_bench: bool = False, bench_body: str | None = None):
    _write(repo, "stage-1/app.py", app_body + "\n")
    if write_bench or bench_body is not None:
        _write(repo, "stage-1/bench/run.py", (bench_body if bench_body is not None else "print('v1')") + "\n")
    subprocess.run(["git", "-C", repo, "add", "-A", "--", "stage-1"], check=True)
    b_subj = f"S1/{wo}/A{attempt}/BUILD -> VERIFY in:B"
    subprocess.run(["git", "-C", repo, "commit", "-q", "--allow-empty", "-m", b_subj], check=True, env=_git_env(state, "core-builder", turn=True))
    builder_sha = _head_sha(repo)
    tree_sha = _tree_sha(repo, builder_sha, "stage-1")

    rc = {
        "stage": 1,
        "work_order": wo,
        "attempt": attempt,
        "key": f"S1/{wo}/A{attempt}/VERIFY",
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
    open(os.path.join(state, "receipts", f"1-{wo}-a{attempt}.json"), "wb").write(rc_bytes)
    _write(repo, f"review/stage-1/receipts/{wo}-a{attempt}.json", rc_bytes.decode("utf-8"))
    verdict_md = (
        f"---\nstage: 1\nwork_order: {wo}\nattempt: {attempt}\ncommit_sha: {builder_sha}\n"
        f"verdict: ACCEPT\nroute: ACCEPTED\nreason: NONE\ntests_sha256: {'a' * 64}\n---\nOK\n"
    )
    _write(repo, "review/VERDICT.md", verdict_md)
    _write(repo, f"review/stage-1/{wo}-a{attempt}.md", verdict_md)
    subprocess.run(["git", "-C", repo, "add", "-A", "--", "review"], check=True)
    v_subj = f"S1/{wo}/A{attempt}/VERIFY -> ACCEPTED in:B"
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", v_subj], check=True, env=_git_env(state, "gate-verifier", turn=True))
    v_sha = _head_sha(repo)
    msg = protocol.format_message("@lead-architect", 1, wo, attempt, v_sha, "review/VERDICT.md", "ACCEPTED", "NONE", ["Accepted"])
    return builder_sha, tree_sha, v_sha, msg


# ---------------------------------------------------------------------------
# T18b-01 .. T18b-08
# ---------------------------------------------------------------------------

def test_t18b_01_scoreloop_decide_936_rows():
    """T18b-01 (R->G): scoreloop.decide matches all 936 rows of score_loop_table.json."""
    from dfturn import scoreloop

    tbl = json.loads(open(os.path.join(REPO_ROOT, "tests", "fixtures", "b4", "score_loop_table.json"), encoding="utf-8").read())
    rows = tbl["rows"]
    assert len(rows) == 936
    for r in rows:
        got = scoreloop.decide(r["input"])
        assert got == r["expect"], f"{r['id']}: {got!r} != {r['expect']!r} for {r['input']!r}"


def test_t18b_02_trigger_opens_wo_score_1_initial_state_and_parse_wo_rejects(tmp_path):
    """T18b-02 (R->G): last functional WO ACCEPTED triggers WO-SCORE-1 with exact initial score state, SCORE MODE task, and parse_wo rejects WO-SCORE-*."""
    from dfturn import bench

    # parse_wo rejects WO-SCORE-* IDs
    wos, errs = plan.parse_wo("WO-SCORE-1 | REQ-01 | Cheat | stage-1/app.py\n")
    assert wos is None and errs
    wos2, errs2 = plan.parse_wo("WO-SCORE | REQ-01 | Cheat | stage-1/app.py\n")
    assert wos2 is None and errs2

    repo, state, cfg = _setup_repo(tmp_path, score_opt_cap=3)
    bsha, tree1, _, acc_msg = _seed_stage1_ready_for_accept(repo, state, with_score_obj=True, with_bench_script=True)
    _, seeds_sha = bench.ensure_seeds(state, 1, 3)
    _write_bench_receipt(state, 1, tree1, "PASS", 10.0, seeds_sha=seeds_sha)

    res = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-acc-1", acc_msg)
    assert res["outcome"] == "SEND", res
    assert res["to"] == "@core-builder"
    assert "WORK_ORDER_ID: WO-SCORE-1" in res["message"]
    assert "ACTION_REQUIRED: BUILD" in res["message"]

    st = _head_state(repo)
    assert st["current"] == "WO-SCORE-1"
    sc = st["score"]
    assert sc["phase"] == "RUNNING"
    assert sc["k"] == 1 and sc["cap"] == 3
    assert sc["best_sha"] == bsha
    assert sc["best_tree"] == tree1
    assert sc["best_value"] == 10.0
    assert sc["bench_tree"] == _tree_sha(repo, bsha, "stage-1/bench")
    assert sc["history"] == []

    # Verify EXACT K18b.7 SCORE MODE suffix in core-builder BUILD TASK
    b_res = _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b-sc1", res["message"])
    assert b_res["outcome"] == "WORK"
    exact_suffix = (
        "SCORE MODE (WO-SCORE-1 of 3): improve the bench value for SCORE_OBJECTIVE without breaking any target REQ; "
        "run bin/run bench -- bin/bench 1 before committing VERIFY; do not edit stage-1/bench/; "
        "if no further gain is realistic, commit --action BLOCKED --reason NO_PROGRESS."
    )
    assert exact_suffix in b_res["raw_output"]


def test_t18b_03_improved_then_regressed_rollback_and_history(tmp_path):
    """T18b-03 (R->G): IMPROVED then REGRESSED rolls back with exact subject/author, HEAD tree == best_tree, history accurate."""
    from dfturn import bench

    repo, state, cfg = _setup_repo(tmp_path, score_opt_cap=3)
    _, tree0, _, acc0 = _seed_stage1_ready_for_accept(repo, state)
    _, seeds_sha = bench.ensure_seeds(state, 1, 3)
    _write_bench_receipt(state, 1, tree0, "PASS", 10.0, seeds_sha=seeds_sha)

    # Open WO-SCORE-1
    r0 = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-0", acc0)
    assert "WO-SCORE-1" in r0["message"]

    # Iteration 1: IMPROVED (10.0 -> 15.0)
    b1, tree1, _, acc1 = _commit_builder_and_accept(repo, state, "WO-SCORE-1", 1, "app_v2_better")
    _write_bench_receipt(state, 1, tree1, "PASS", 15.0, seeds_sha=seeds_sha)
    r1 = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-1", acc1)
    assert r1["outcome"] == "SEND" and "WO-SCORE-2" in r1["message"]
    st1 = _head_state(repo)
    assert st1["score"]["best_sha"] == b1 and st1["score"]["best_tree"] == tree1 and st1["score"]["best_value"] == 15.0

    # Iteration 2: REGRESSED (15.0 -> 12.0) -> rollback commit by core-builder
    _, tree2, _, acc2 = _commit_builder_and_accept(repo, state, "WO-SCORE-2", 1, "app_v3_worse")
    _write_bench_receipt(state, 1, tree2, "PASS", 12.0, seeds_sha=seeds_sha)
    r2 = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-2", acc2)
    assert r2["outcome"] == "SEND" and "WO-SCORE-3" in r2["message"]

    # Verify exact rollback commit subject & author in git log
    log_lines = subprocess.run(
        ["git", "-C", repo, "log", "-n", "5", "--format=%an|%s"],
        check=True, capture_output=True, text=True,
    ).stdout.splitlines()
    assert "core-builder|S1/WO-SCORE-2.rb/A1/ROLLBACK -> ROLLBACK in:B" in log_lines, log_lines
    assert _tree_sha(repo, "HEAD", "stage-1") == tree1
    st2 = _head_state(repo)
    assert st2["score"]["best_sha"] == b1 and st2["score"]["best_tree"] == tree1 and st2["score"]["best_value"] == 15.0
    assert st2["score"]["history"] == [
        {"k": 1, "outcome": "IMPROVED", "value": 15.0},
        {"k": 2, "outcome": "REGRESSED", "value": 12.0},
    ]


def test_t18b_04_blocked_no_progress_gate_abort_rollback_to_craft_not_stage_blocked(tmp_path):
    """T18b-04 (R->G): BLOCKED NO_PROGRESS inside WO-SCORE -> GATE_ABORT, rollback, last_accepted_sha=best_sha, CRAFT_REVIEW, not STAGE_BLOCKED."""
    from dfturn import bench

    repo, state, cfg = _setup_repo(tmp_path, score_opt_cap=3)
    b0, tree0, _, acc0 = _seed_stage1_ready_for_accept(repo, state)
    _, seeds_sha = bench.ensure_seeds(state, 1, 3)
    _write_bench_receipt(state, 1, tree0, "PASS", 10.0, seeds_sha=seeds_sha)

    r0 = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-0", acc0)
    assert "WO-SCORE-1" in r0["message"]

    # Builder begins WO-SCORE-1, commits an experimental tree (so HEAD:stage-1 != best_tree), then signals BLOCKED NO_PROGRESS (no --note needed)
    b_begin = _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b1", r0["message"])
    assert b_begin["outcome"] == "WORK"
    _write(repo, "stage-1/app.py", "app_failed_experiment\n")
    subprocess.run(["git", "-C", repo, "add", "-A", "--", "stage-1"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "S1/WO-SCORE-1/A1/BUILD -> VERIFY in:B"], check=True, env=_git_env(state, "core-builder", turn=True))
    assert _tree_sha(repo, "HEAD", "stage-1") != tree0

    # Commit BLOCKED --reason NO_PROGRESS via bin/turn commit (exact K18b.7 command without --note)
    p_blk = _turn_commit(repo, state, cfg, "core-builder", "--action", "BLOCKED", "--reason", "NO_PROGRESS")
    blk_sha = _head_sha(repo)
    blk_msg = protocol.format_message("@lead-architect", 1, "WO-SCORE-1", 1, blk_sha, "none", "BLOCKED", "NO_PROGRESS", ["Done"])

    r_end = _preturn(repo, state, cfg, "lead-architect", "@core-builder", "m-blk", blk_msg)
    assert r_end["outcome"] == "SEND", r_end
    assert "ACTION_REQUIRED: CRAFT_REVIEW" in r_end["message"]
    assert "STAGE_BLOCKED" not in r_end["message"]

    st = _head_state(repo)
    assert st["status"] == "OPEN"
    assert st["current"] == "CRAFT"
    assert st["last_accepted_sha"] == b0
    assert st["score"]["phase"] == "DONE"
    assert st["score"]["history"] == [{"k": 1, "outcome": "GATE_ABORT", "value": None}]
    assert _tree_sha(repo, "HEAD", "stage-1") == tree0


def test_t18b_05_bench_changed_rolls_back_and_exits_loop(tmp_path):
    """T18b-05 (R->G): modifying stage-1/bench/** during WO-SCORE -> BENCH_CHANGED, rollback, exits loop to craft."""
    from dfturn import bench

    repo, state, cfg = _setup_repo(tmp_path, score_opt_cap=3)
    b0, tree0, _, acc0 = _seed_stage1_ready_for_accept(repo, state)
    bench0 = _tree_sha(repo, b0, "stage-1/bench")
    _, seeds_sha = bench.ensure_seeds(state, 1, 3)
    _write_bench_receipt(state, 1, tree0, "PASS", 10.0, seeds_sha=seeds_sha)

    r0 = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-0", acc0)
    assert "WO-SCORE-1" in r0["message"]

    # Builder tampers with stage-1/bench/run.py and reports fake huge score 999.0
    _, tree_cheat, _, acc1 = _commit_builder_and_accept(repo, state, "WO-SCORE-1", 1, "app_v1", bench_body="print('cheated')")
    _write_bench_receipt(state, 1, tree_cheat, "PASS", 999.0, seeds_sha=seeds_sha)

    r1 = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-cheat", acc1)
    assert r1["outcome"] == "SEND"
    assert "ACTION_REQUIRED: CRAFT_REVIEW" in r1["message"]
    st = _head_state(repo)
    assert st["score"]["phase"] == "DONE"
    assert st["score"]["best_sha"] == b0
    assert st["score"]["history"][0]["outcome"] == "BENCH_CHANGED"
    assert _tree_sha(repo, "HEAD", "stage-1") == tree0
    assert _tree_sha(repo, "HEAD", "stage-1/bench") == bench0


def test_t18b_06_cap_reached_zero_disables_tree_invariant_and_template(tmp_path):
    """T18b-06 (R->G): cap reached exits to craft with HEAD:stage-1==best_tree; score_opt_cap=0 disables loop; template=3."""
    from dfturn import bench

    dfcfg = _load_mod("dfcfg_t18b", "bin/lib/dfref/cfg.py")
    t17_cases = json.loads(open(os.path.join(REPO_ROOT, "tests", "fixtures", "b4", "t17_cases.json"), encoding="utf-8").read())
    rows = [v for v in t17_cases["config"] if v["key"] == "score_opt_cap"]
    assert rows
    for v in rows:
        assert dfcfg.cfg_int(v["config"], "score_opt_cap") == v["expect"]
    tpl = json.loads(open(os.path.join(REPO_ROOT, "host", "config.json"), encoding="utf-8").read())
    assert tpl["score_opt_cap"] == 3

    # 1. cap=0 -> skips loop completely
    r_off, s_off, c_off = _setup_repo(tmp_path / "cap0", score_opt_cap=0)
    _, _, _, acc0 = _seed_stage1_ready_for_accept(r_off, s_off)
    res_off = _preturn(r_off, s_off, c_off, "lead-architect", "@gate-verifier", "m-off", acc0)
    assert "ACTION_REQUIRED: CRAFT_REVIEW" in res_off["message"]
    assert "score" not in _head_state(r_off)

    # 2. cap=2 -> after 2 iterations (k=1 IMPROVED, k=2 REGRESSED), exits to craft with HEAD:stage-1 == best_tree
    r2, s2, c2 = _setup_repo(tmp_path / "cap2", score_opt_cap=2)
    _, tree0, _, acc_init = _seed_stage1_ready_for_accept(r2, s2)
    _, seeds_sha = bench.ensure_seeds(s2, 1, 3)
    _write_bench_receipt(s2, 1, tree0, "PASS", 10.0, seeds_sha=seeds_sha)

    res1 = _preturn(r2, s2, c2, "lead-architect", "@gate-verifier", "m-c1", acc_init)
    assert "WO-SCORE-1" in res1["message"]
    b1, tree1, _, acc1 = _commit_builder_and_accept(r2, s2, "WO-SCORE-1", 1, "app_best")
    _write_bench_receipt(s2, 1, tree1, "PASS", 20.0, seeds_sha=seeds_sha)
    res2 = _preturn(r2, s2, c2, "lead-architect", "@gate-verifier", "m-c2", acc1)
    assert "WO-SCORE-2" in res2["message"]
    _, tree2, _, acc2 = _commit_builder_and_accept(r2, s2, "WO-SCORE-2", 1, "app_worse")
    _write_bench_receipt(s2, 1, tree2, "PASS", 5.0, seeds_sha=seeds_sha)
    res_craft = _preturn(r2, s2, c2, "lead-architect", "@gate-verifier", "m-c3", acc2)
    assert "ACTION_REQUIRED: CRAFT_REVIEW" in res_craft["message"]
    st = _head_state(r2)
    assert st["score"]["phase"] == "DONE" and st["last_accepted_sha"] == b1
    assert _tree_sha(r2, "HEAD", "stage-1") == tree1


def test_t18b_07_polish_on_score_stage_pass_vs_regression_or_stale_abort(tmp_path):
    """T18b-07 (R->G): WO-POLISH on SCORE stage closes normally when fresh PASS >= best, and aborts/rolls back on lower or stale receipt."""
    from dfturn import bench

    def _run_to_polish_in_progress(sub_dir):
        repo, state, cfg = _setup_repo(sub_dir, score_opt_cap=1, craft_enabled=True)
        b0, tree0, _, acc0 = _seed_stage1_ready_for_accept(repo, state)
        _, seeds_sha = bench.ensure_seeds(state, 1, 3)
        _write_bench_receipt(state, 1, tree0, "PASS", 10.0, seeds_sha=seeds_sha)
        _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-0", acc0)
        b1, tree1, _, acc1 = _commit_builder_and_accept(repo, state, "WO-SCORE-1", 1, "app_score_best")
        _write_bench_receipt(state, 1, tree1, "PASS", 15.0, seeds_sha=seeds_sha)
        r_cr = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-1", acc1)
        assert "CRAFT_REVIEW" in r_cr["message"]
        # Craft requests CRAFT_POLISH
        _write(repo, "review/stage-1/craft-review.md", "VERDICT: POLISH\n- Improve formatting in stage-1/app.py:1\n")
        subprocess.run(["git", "-C", repo, "add", "-A", "--", "review/stage-1/craft-review.md"], check=True)
        subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "S1/CRAFT/A1/CRAFT_REVIEW -> CRAFT_POLISH in:B"], check=True, env=_git_env(state, "craft-reviewer", turn=True))
        cp_sha = _head_sha(repo)
        cp_msg = protocol.format_message("@lead-architect", 1, "CRAFT", 1, cp_sha, "review/stage-1/craft-review.md", "CRAFT_POLISH", "NONE", ["Polish"])
        r_pol = _preturn(repo, state, cfg, "lead-architect", "@craft-reviewer", "m-cp", cp_msg)
        assert "WO-POLISH" in r_pol["message"]
        return repo, state, cfg, b1, tree1, seeds_sha

    # Case 1: polish has fresh PASS >= 15.0 -> closes normally (keeps polished tree)
    r1, s1, c1, b1, tree1, seeds1 = _run_to_polish_in_progress(tmp_path / "pol_ok")
    _, pol_tree1, _, pol_acc1 = _commit_builder_and_accept(r1, s1, "WO-POLISH", 1, "app_polished_good")
    _write_bench_receipt(s1, 1, pol_tree1, "PASS", 16.0, seeds_sha=seeds1)
    res_ok = _preturn(r1, s1, c1, "lead-architect", "@gate-verifier", "m-pol-ok", pol_acc1)
    assert res_ok["outcome"] == "SEND"
    st_ok = _head_state(r1)
    assert st_ok["wo"]["WO-POLISH"]["status"] == "ACCEPTED"
    assert _tree_sha(r1, "HEAD", "stage-1") == pol_tree1

    # Case 2: polish has lower bench value (14.0 < 15.0) -> polish abort + rollback to best_tree
    r2, s2, c2, b2, tree2, seeds2 = _run_to_polish_in_progress(tmp_path / "pol_low")
    _, pol_tree2, _, pol_acc2 = _commit_builder_and_accept(r2, s2, "WO-POLISH", 1, "app_polished_slow")
    _write_bench_receipt(s2, 1, pol_tree2, "PASS", 14.0, seeds_sha=seeds2)
    res_low = _preturn(r2, s2, c2, "lead-architect", "@gate-verifier", "m-pol-low", pol_acc2)
    assert res_low["outcome"] == "SEND"
    st_low = _head_state(r2)
    assert st_low["wo"]["WO-POLISH"]["status"] == "SUPERSEDED"
    assert st_low["craft_review"] == "SKIPPED"
    assert _tree_sha(r2, "HEAD", "stage-1") == tree2

    # Case 3: polish has stale receipt (tree mismatch) -> polish abort + rollback to best_tree
    r3, s3, c3, b3, tree3, seeds3 = _run_to_polish_in_progress(tmp_path / "pol_stale")
    _, pol_tree3, _, pol_acc3 = _commit_builder_and_accept(r3, s3, "WO-POLISH", 1, "app_polished_unbenched")
    # Receipt still points at tree3, NOT pol_tree3 -> stale!
    res_stale = _preturn(r3, s3, c3, "lead-architect", "@gate-verifier", "m-pol-stale", pol_acc3)
    assert res_stale["outcome"] == "SEND"
    st_stale = _head_state(r3)
    assert st_stale["wo"]["WO-POLISH"]["status"] == "SUPERSEDED"
    assert _tree_sha(r3, "HEAD", "stage-1") == tree3


def test_t18b_08_no_score_objective_unchanged_no_wo_score(tmp_path):
    """T18b-08 (G->G): ledger without SCORE_OBJECTIVE goes straight from last WO to CRAFT_REVIEW with no WO-SCORE."""
    repo, state, cfg = _setup_repo(tmp_path, score_opt_cap=3)
    b0, tree0, _, acc0 = _seed_stage1_ready_for_accept(repo, state, with_score_obj=False, with_bench_script=True)

    res = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-plain", acc0)
    assert res["outcome"] == "SEND", res
    assert res["to"] == "@craft-reviewer"
    assert "ACTION_REQUIRED: CRAFT_REVIEW" in res["message"]
    assert "WO-SCORE" not in res["message"]
    st = _head_state(repo)
    assert st["current"] == "CRAFT"
    assert st["last_accepted_sha"] == b0
    assert "score" not in st
    assert _tree_sha(repo, "HEAD", "stage-1") == tree0
