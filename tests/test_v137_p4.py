"""V1.3.7 P4/P4.1: Acceptance tests for K-P4-1..K-P4-10 (19 anti-mock tests, T-P4-01..T-P4-18 + T-P4-13c).

Contract: /home/wsl/df-audit-bridge/39-claude-p4-incident-and-e2e-audit.md §8-§9.
- R->G (16 tests): T-P4-01, T-P4-02, T-P4-04..T-P4-17.
- G->G (2 tests):  T-P4-03, T-P4-18.
- Zero mocks on subprocess, Docker, git, or container JSON outputs.
- All P4-new symbols are imported inside test functions so red-green collection at 44d1c7c is clean.
"""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN_LIB = os.path.join(REPO_ROOT, "bin", "lib")
VERIF_LIB = os.path.join(REPO_ROOT, "verification", "lib")
if BIN_LIB not in sys.path:
    sys.path.insert(0, BIN_LIB)
if VERIF_LIB not in sys.path:
    sys.path.insert(0, VERIF_LIB)

from dfref import gitops, inbox, outbox  # noqa: E402
from dfref.atomic import read_json, write_json  # noqa: E402
from dfturn import bench, engine, handoff, materials, protocol, specfile  # noqa: E402


# ---------------------------------------------------------------------------
# Shared real-repo / real-CLI helpers (zero mocks)
# ---------------------------------------------------------------------------
def _write(base: str, rel: str, text: str) -> str:
    p = os.path.join(base, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return p


def _has_image(tag: str) -> bool:
    return bool(
        shutil.which("docker")
        and subprocess.run(["docker", "image", "inspect", tag], capture_output=True).returncode == 0
    )


def _clean_env(
    repo: str,
    state: str,
    cfg: str,
    seat: str,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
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
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=BIN_LIB,
    )
    if extra:
        env.update(extra)
    return env


def _git_env(state: str, author: str = "operator", *, turn: bool = False) -> dict[str, str]:
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("DF_"):
            env.pop(k, None)
    env.update(
        **gitops.ident_env(author),
        DF_STATE=state,
        DF_MANIFEST=os.path.join(state, "no-manifest"),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=BIN_LIB,
    )
    if turn:
        env["DF_TURN"] = "1"
    return env


def _git(repo: str, state: str, *args: str, author: str = "operator", turn: bool = False) -> str:
    r = subprocess.run(
        ["git", "-C", repo, *args],
        check=True,
        capture_output=True,
        text=True,
        env=_git_env(state, author, turn=turn),
    )
    return r.stdout.strip()


def _head_sha(repo: str) -> str:
    return subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()


def _tree_sha(repo: str, ref: str, rel: str) -> str:
    return subprocess.check_output(["git", "-C", repo, "rev-parse", f"{ref}:{rel}"], text=True).strip()


def _head_state(repo: str, stage: int = 1) -> dict:
    raw = subprocess.check_output(
        ["git", "-C", repo, "show", f"HEAD:plan/stage-{stage}/state.json"], text=True
    )
    return json.loads(raw)


def _setup_full_repo(tmp_path, cfg_extra: dict | None = None) -> tuple[str, str, str]:
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo, exist_ok=True)
    for sub in (
        "inbox",
        "outbox",
        "confirmed",
        "counters",
        "turn",
        "receipts",
        "mutants",
        "jobs",
        "defer",
        "stash",
        "logs/gate",
        "logs/events",
        "preflight",
    ):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
    cfg_doc = {
        "turn_budget_s": 1200,
        "reinject_cap": {"lead-architect": 3, "core-builder": 2, "gate-verifier": 2, "craft-reviewer": 2},
        "defer_cap": 3,
        "craft_review_enabled": True,
        "allow_skip_preflight": False,
        "preflight_budget_s": 55,
        "max_reqs_per_wo": 12,
        "score_opt_cap": 3,
        "health_require_status_ok": False,
        "allow_build_net": False,
        "kickoff_roots": [],
    }
    if cfg_extra:
        cfg_doc.update(cfg_extra)
    write_json(cfg, cfg_doc)

    shutil.copytree(os.path.join(REPO_ROOT, "bin"), os.path.join(repo, "bin"))
    shutil.copytree(os.path.join(REPO_ROOT, ".githooks"), os.path.join(repo, ".githooks"))
    shutil.copytree(os.path.join(REPO_ROOT, "verification"), os.path.join(repo, "verification"))
    shutil.copy2(os.path.join(REPO_ROOT, ".gitignore"), os.path.join(repo, ".gitignore"))
    shutil.copy2(os.path.join(REPO_ROOT, "FACTORY.md"), os.path.join(repo, "FACTORY.md"))
    os.makedirs(os.path.join(repo, "plan"), exist_ok=True)
    os.makedirs(os.path.join(repo, "review"), exist_ok=True)

    subprocess.run(["git", "-C", repo, "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", repo, "config", "core.hooksPath", ".githooks"], check=True)
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    _git(repo, state, "commit", "-q", "-m", "OPERATOR: init p4 test repo")
    return repo, state, cfg


def _make_specs(tmp_path, count: int = 2) -> tuple[str, list[str]]:
    kroot = str(tmp_path / "kickoff")
    spec_dir = os.path.join(kroot, "demo", "spec")
    os.makedirs(spec_dir, exist_ok=True)
    paths: list[str] = []
    for i in range(1, count + 1):
        p = os.path.join(spec_dir, f"stage-{i}.md")
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(f"# Stage {i} Spec\n\nBuild HTTP service version {i}.\n")
        paths.append(p)
    return kroot, paths


def _seed_stage_done_with_queue(
    repo: str,
    state: str,
    cfg: str,
    kroot: str,
    specs: list[str],
    *,
    stage1_tests: str | None = None,
) -> dict:
    cfg_doc = read_json(cfg, {}) or {}
    cfg_doc["kickoff_roots"] = [kroot]
    write_json(cfg, cfg_doc)
    q2 = specfile.stat_spec(specs[1], [kroot])
    _write(repo, "plan/stage-1/dispatch.md", open(specs[0], encoding="utf-8").read())
    _write(
        repo,
        "plan/stage-1/ledger.md",
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        'REQ-01 | NEW | Health check | GET /health 200 | "health"\n',
    )
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Health | stage-1/app.py\n")
    _write(repo, "stage-1/app.py", "def main(): return 'v1'\n")
    _write(
        repo,
        "verification/stage-1/test_wo01.py",
        stage1_tests
        or "import pytest\n@pytest.mark.req('REQ-01')\ndef test_h(http, base_url):\n    assert http.get(base_url + '/health').status_code == 200\n",
    )
    st1 = {
        "schema": "df.plan/1.2",
        "stage": 1,
        "status": "DONE",
        "dispatch_author": "@human",
        "dispatch_tag": "D11111111",
        "interface": "http",
        "health": "/health",
        "request_limit": None,
        "concurrency_limit": None,
        "sla_probe_paths": [],
        "ui_paths": [],
        "current": "CRAFT",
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
        "craft_review": "APPROVED",
        "wo_order": ["WO-01"],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "ACCEPTED", "restore": "last_accepted", "accepted_sha": None, "parent": None}},
        "spec_queue": [{"stage": 2, **q2}],
    }
    _write(repo, "plan/stage-1/state.json", json.dumps(st1, indent=2) + "\n")
    _write(repo, "plan/stage-1/report.md", "# Stage 1 Report\nDone.\n")
    _write(
        repo,
        "review/stage-1/state.json",
        json.dumps({"schema": "df.review/1", "stage": 1, "cap": 6, "repairs_sent": 0, "tests_version": 1, "tests_sha256": "a" * 64, "rejected": [], "signatures": {}, "verdicts": []}, indent=2) + "\n",
    )
    _git(repo, state, "add", "-A")
    _git(repo, state, "commit", "-q", "-m", "OPERATOR: seed stage 1 done")
    return q2


def _preturn_cli(repo: str, state: str, cfg: str, seat: str, sender: str, mid: str, body: str) -> dict:
    p = subprocess.run(
        [sys.executable, os.path.join(repo, "bin", "preturn-hook"), "--sender", sender, "--message-id", mid],
        input=body,
        text=True,
        capture_output=True,
        cwd=repo,
        env=_clean_env(repo, state, cfg, seat, {"DF_HOOK": "1"}),
    )
    assert p.returncode == 0, p.stdout + p.stderr
    return json.loads(p.stdout)


def _turn_cli(repo: str, state: str, cfg: str, seat: str, *args: str, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, os.path.join(repo, "bin", "turn"), *args],
        text=True,
        capture_output=True,
        cwd=repo,
        env=_clean_env(repo, state, cfg, seat, extra),
    )


def _run_cli(repo: str, state: str, cfg: str, seat: str, *args: str, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, os.path.join(repo, "bin", "run"), *args],
        text=True,
        capture_output=True,
        cwd=repo,
        env=_clean_env(repo, state, cfg, seat, extra),
    )


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        raw = open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace").read()
        rp = raw.rfind(")")
        if rp != -1 and raw[rp + 2 :].split()[0] == "Z":
            return False
        return True
    except OSError:
        return False


def _kill_pgid_quiet(pgid: int | None) -> None:
    if not pgid:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(int(pgid), sig)
        except OSError:
            return
        time.sleep(0.05)


def _write_bench_receipt(
    state: str,
    stage: int,
    stage_tree: str,
    status: str,
    value: float | None,
    *,
    seeds_sha: str | None = None,
    mat_sha: str | None = None,
    per_tree: bool = False,
) -> None:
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
    if per_tree:
        p = os.path.join(state, "receipts", "bench", f"{stage}-{stage_tree}.json")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        write_json(p, rec)
    else:
        write_json(os.path.join(state, "receipts", f"{stage}-bench.json"), rec)


# ---------------------------------------------------------------------------
# T-P4-01 [U] R->G: Queue preturn cmd_begin + same-turn re-call -> WORK, identical TASK, +0 commits, preserved stage_opened_at
# ---------------------------------------------------------------------------
def test_p4_01_queue_preturn_recall_idempotent_work(tmp_path, monkeypatch):
    repo, state, cfg = _setup_full_repo(tmp_path)
    kroot, specs = _make_specs(tmp_path, 2)
    q2 = _seed_stage_done_with_queue(repo, state, cfg, kroot, specs)

    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_SEAT", "lead-architect")
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "no-manifest"))
    monkeypatch.setattr(engine, "HOST_CONFIG_PATH", cfg)

    wake = f"Queue: next stage-2 from SPEC_FILE stage-2.md ({q2['bytes']} B) — opening now"
    inbox.write_inbox("lead-architect", "lead-architect", "queue-stage-2", wake)

    out1, rc1 = engine.cmd_begin()
    assert rc1 == 0 and "OUTCOME: WORK" in out1 and "STAGE: 2" in out1, out1
    head1 = _head_sha(repo)
    turn1 = read_json(os.path.join(state, "turn", "lead-architect.json"), {})
    assert turn1.get("stage_opened_at") is not None

    time.sleep(0.05)
    out2, rc2 = engine.cmd_begin()
    assert rc2 == 0 and "OUTCOME: WORK" in out2, out2
    assert out2 == out1, f"TASK differed on re-call:\n---1---\n{out1}\n---2---\n{out2}"
    assert _head_sha(repo) == head1, "same-turn re-call must create 0 new commits"
    turn2 = read_json(os.path.join(state, "turn", "lead-architect.json"), {})
    assert turn2.get("stage_opened_at") == turn1.get("stage_opened_at")
    assert turn2.get("stage_init_sha") == turn1.get("stage_init_sha")


# ---------------------------------------------------------------------------
# T-P4-02 [U] R->G: Queue LLM driver calls real `bin/run begin -- bin/turn begin` after preturn -> OUTCOME: WORK
# ---------------------------------------------------------------------------
def test_p4_02_queue_llm_driver_bin_run_begin_after_preturn(tmp_path):
    repo, state, cfg = _setup_full_repo(tmp_path)
    kroot, specs = _make_specs(tmp_path, 2)
    q2 = _seed_stage_done_with_queue(repo, state, cfg, kroot, specs)

    wake = f"Queue: next stage-2 from SPEC_FILE stage-2.md ({q2['bytes']} B) — opening now"
    pre = _preturn_cli(repo, state, cfg, "lead-architect", "lead-architect", "queue-stage-2", wake)
    assert pre["outcome"] == "WORK" and pre["turn_key"] == "S2/PLAN/A1/DISPATCH", pre
    head_after_preturn = _head_sha(repo)

    # Real LLM-driver call via seat-launch -> bin/run -> bin/turn begin (no fake on_turn)
    p = subprocess.run(
        [
            os.path.join(REPO_ROOT, "host", "seat-launch"),
            "--seat", "lead-architect", "--",
            sys.executable, os.path.join(repo, "bin", "run"), "begin", "--", "bin/turn", "begin",
        ],
        text=True, capture_output=True, cwd=repo,
        env=_clean_env(repo, state, cfg, "lead-architect", {"DF_KICKOFF_ROOTS": kroot}),
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert "OUTCOME: WORK" in p.stdout and "STAGE: 2" in p.stdout, p.stdout
    assert "OUTCOME: NO_REPLY" not in p.stdout, p.stdout
    assert _head_sha(repo) == head_after_preturn


# ---------------------------------------------------------------------------
# T-P4-03 [U] G->G: Duplicate queue-stage-2 AFTER stage 2 DISPATCH committed (stage 2 in HEAD) -> NO_REPLY
# ---------------------------------------------------------------------------
def test_p4_03_queue_duplicate_after_dispatch_commit_no_reply(tmp_path):
    repo, state, cfg = _setup_full_repo(tmp_path)
    kroot, specs = _make_specs(tmp_path, 2)
    q2 = _seed_stage_done_with_queue(repo, state, cfg, kroot, specs)

    # Stage 2 already committed in HEAD (DISPATCH completed)
    st2 = {
        "schema": "df.plan/1.2",
        "stage": 2,
        "status": "OPEN",
        "dispatch_author": "@human",
        "dispatch_tag": "D22222222",
        "interface": "http",
        "health": "/health",
        "current": "TESTS",
        "wo_order": ["WO-01"],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "PENDING", "restore": "last_accepted", "accepted_sha": None, "parent": None}},
    }
    _write(repo, "plan/stage-2/state.json", json.dumps(st2, indent=2) + "\n")
    _git(repo, state, "add", "plan/stage-2/state.json")
    _git(repo, state, "commit", "-q", "-m", "OPERATOR: seed stage 2 open")

    wake = f"Queue: next stage-2 from SPEC_FILE stage-2.md ({q2['bytes']} B) — opening now"
    pre = _preturn_cli(repo, state, cfg, "lead-architect", "lead-architect", "queue-stage-2", wake)
    assert pre["outcome"] == "NO_REPLY" and "already opened" in pre.get("why", ""), pre


# ---------------------------------------------------------------------------
# T-P4-04 [U] R->G: Recovery from deadlocked state (turn/outbox NO_REPLY, stage 2 not in HEAD, plan/stage-2 untracked) -> WORK 2x
# ---------------------------------------------------------------------------
def test_p4_04_queue_recovery_from_deadlocked_state(tmp_path):
    repo, state, cfg = _setup_full_repo(tmp_path)
    kroot, specs = _make_specs(tmp_path, 2)
    q2 = _seed_stage_done_with_queue(repo, state, cfg, kroot, specs)

    # Simulate exact live deadlock state: real stage-init commit on stage-2/, untracked plan/stage-2/, turn+outbox NO_REPLY
    p_init = subprocess.run(
        [sys.executable, os.path.join(repo, "bin", "stage-init"), "2"],
        cwd=repo, env=_clean_env(repo, state, cfg, "lead-architect"), capture_output=True, text=True,
    )
    assert p_init.returncode == 0, p_init.stdout + p_init.stderr
    init_sha = _head_sha(repo)
    _write(repo, "plan/stage-2/dispatch.md", open(specs[1], encoding="utf-8").read())

    wake = f"Queue: next stage-2 from SPEC_FILE stage-2.md ({q2['bytes']} B) — opening now"
    write_json(
        os.path.join(state, "turn", "lead-architect.json"),
        {
            "key": "S2/PLAN/A1/DISPATCH",
            "mode": "NO_REPLY",
            "queue_opened": True,
            "stage": 2,
            "stage_init_sha": init_sha,
            "stage_opened_at": 1700000000.0,
            "message_id": "queue-stage-2",
        },
    )
    write_json(
        os.path.join(state, "outbox", "lead-architect.json"),
        {"key": "S2/PLAN/A1/DISPATCH", "status": "NO_REPLY"},
    )

    # Call 1 (preturn recovery) -> WORK, HEAD unchanged
    pre = _preturn_cli(repo, state, cfg, "lead-architect", "lead-architect", "queue-stage-2", wake)
    assert pre["outcome"] == "WORK" and pre["turn_key"] == "S2/PLAN/A1/DISPATCH", pre
    assert _head_sha(repo) == init_sha

    # Call 2 (LLM re-call via seat-launch -> bin/run) -> WORK, HEAD unchanged
    p = subprocess.run(
        [
            os.path.join(REPO_ROOT, "host", "seat-launch"),
            "--seat", "lead-architect", "--",
            sys.executable, os.path.join(repo, "bin", "run"), "begin", "--", "bin/turn", "begin",
        ],
        text=True, capture_output=True, cwd=repo,
        env=_clean_env(repo, state, cfg, "lead-architect", {"DF_KICKOFF_ROOTS": kroot}),
    )
    assert p.returncode == 0 and "OUTCOME: WORK" in p.stdout and "STAGE: 2" in p.stdout, p.stdout + p.stderr
    assert _head_sha(repo) == init_sha


# ---------------------------------------------------------------------------
# T-P4-05 [U] R->G: Diff audit allows craft craft-review.md + release-check.json; rejects other review/ paths
# ---------------------------------------------------------------------------
def test_p4_05_diff_audit_craft_release_check_allowlist(tmp_path):
    import gate_core

    repo, state, _ = _setup_full_repo(tmp_path)
    _write(repo, "stage-1/app.py", "x = 1\n")
    _git(repo, state, "add", "stage-1/app.py")
    _git(repo, state, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "S1/WO-01/A1/BUILD -> VERIFY in:B", author="core-builder", turn=True)
    base_sha = _head_sha(repo)

    # Craft commit with craft-review.md + release-check.json
    _write(repo, "review/stage-1/craft-review.md", "VERDICT: POLISH\n- Clean up helper\n")
    _write(repo, "review/stage-1/release-check.json", '{"status":"PASS"}\n')
    _git(repo, state, "add", "review/stage-1/craft-review.md", "review/stage-1/release-check.json")
    _git(repo, state, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "S1/CRAFT/A1/CRAFT_REVIEW -> CRAFT_POLISH in:B", author="craft-reviewer", turn=True)

    # Builder polish commit
    _write(repo, "stage-1/app.py", "x = 2\n")
    _git(repo, state, "add", "stage-1/app.py")
    _git(repo, state, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "S1/WO-POLISH/A1/BUILD -> VERIFY in:B", author="core-builder", turn=True)
    good_head = _head_sha(repo)

    errs_ok = gate_core._check_commit_range_paths(repo, 1, base_sha, good_head)
    assert errs_ok == [], f"expected no diff-audit errors, got: {errs_ok}"

    # Negative case: craft commits another path under review/ -> MUST still fail
    _write(repo, "review/stage-1/extra-notes.json", '{"bad":true}\n')
    _git(repo, state, "add", "review/stage-1/extra-notes.json")
    _git(repo, state, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "S1/CRAFT/A1/CRAFT_REVIEW -> CRAFT_POLISH in:B", author="craft-reviewer", turn=True)
    bad_head = _head_sha(repo)

    errs_bad = gate_core._check_commit_range_paths(repo, 1, base_sha, bad_head)
    assert any("review/stage-1/extra-notes.json" in e for e in errs_bad), errs_bad


# ---------------------------------------------------------------------------
# T-P4-06 [U] R->G: TASK BUILD/REPAIR on >=70 REQ / >=40 keep-green fixture keeps POLISH/SCORE/Latest verdict untruncated
# ---------------------------------------------------------------------------
def test_p4_06_task_build_layout_mode_blocks_not_truncated(tmp_path, monkeypatch):
    repo, state, cfg = _setup_full_repo(tmp_path)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_SEAT", "core-builder")
    monkeypatch.setattr(engine, "HOST_CONFIG_PATH", cfg)

    req_rows = [
        f'REQ-{i:02d} | {"BASELINE" if i <= 45 else "NEW"} | Endpoint /v2/r{i:02d} validates input bounds and writes state cleanly | GET /v2/r{i:02d} returns 200 with deterministic numeric fields | "spec sec {i}"'
        for i in range(1, 73)
    ]
    ledger_txt = (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: 1.0\n"
        "CONCURRENCY_LIMIT: 10\n"
        "SLA_PROBE_PATHS: /v2/r01\n"
        "SCORE_OBJECTIVE: maximise stage score\n"
        + "\n".join(req_rows)
        + "\n"
    )
    _write(repo, "plan/stage-2/ledger.md", ledger_txt)
    _write(repo, "review/stage-2/craft-review.md", "VERDICT: POLISH\n- Polish handler in stage-2/app.py:12\n")
    _git(repo, state, "add", "plan/stage-2/ledger.md", "review/stage-2/craft-review.md")
    _git(repo, state, "commit", "-q", "-m", "OPERATOR: seed large stage 2 ledger")

    base_st = {
        "schema": "df.plan/1.2",
        "stage": 2,
        "status": "OPEN",
        "interface": "http",
        "health": "/health",
        "baseline_reqs": [f"REQ-{i:02d}" for i in range(1, 46)],
        "removed_reqs": [],
        "score": {"phase": "RUNNING", "k": 1, "cap": 3, "best_value": -30029700.0},
        "wo": {
            "WO-POLISH": {"reqs": [f"REQ-{i:02d}" for i in range(46, 73)], "status": "IN_PROGRESS"},
            "WO-SCORE-1": {"reqs": [f"REQ-{i:02d}" for i in range(46, 73)], "status": "IN_PROGRESS"},
            "WO-01": {"reqs": [f"REQ-{i:02d}" for i in range(46, 73)], "status": "IN_PROGRESS"},
        },
    }

    # 1. WO-POLISH on scored stage
    t_pol, cmd_pol = engine._build_task_block(repo, "BUILD", 2, base_st, "WO-POLISH", 1, {})
    assert len(t_pol) > 6000, f"fixture must exceed 6000 chars to exercise truncation, got {len(t_pol)}"
    w_pol = engine._format_work("BUILD", 2, "WO-POLISH", 1, t_pol, cmd_pol)
    assert "POLISH MODE" in w_pol, w_pol
    assert "bin/bench 2" in w_pol and "best=" in w_pol, w_pol
    assert "handoff message" in w_pol, w_pol

    # 2. WO-SCORE-1 on scored stage
    t_sc, cmd_sc = engine._build_task_block(repo, "BUILD", 2, base_st, "WO-SCORE-1", 1, {})
    w_sc = engine._format_work("BUILD", 2, "WO-SCORE-1", 1, t_sc, cmd_sc)
    assert "SCORE MODE (WO-SCORE-1 of 3)" in w_sc, w_sc
    assert "Current best=" in w_sc, w_sc

    # 3. REPAIR
    t_rep, cmd_rep = engine._build_task_block(repo, "REPAIR", 2, base_st, "WO-01", 2, {})
    w_rep = engine._format_work("REPAIR", 2, "WO-01", 2, t_rep, cmd_rep)
    assert "Latest verdict: review/VERDICT.md" in w_rep, w_rep


# ---------------------------------------------------------------------------
# T-P4-07 [U] R->G: `bin/turn commit --action VERIFY` on WO-POLISH scored stage refuses without fresh bench receipt, accepts with fresh
# ---------------------------------------------------------------------------
def test_p4_07_polish_verify_commit_refuses_without_fresh_bench_receipt(tmp_path):
    repo, state, cfg = _setup_full_repo(tmp_path)
    _write(repo, "plan/stage-1/dispatch.md", "# Stage 1\nBuild service.\n")
    _write(
        repo,
        "plan/stage-1/ledger.md",
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        "SCORE_OBJECTIVE: maximise score\n"
        'REQ-01 | NEW | Health | GET /health 200 | "h"\n',
    )
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Core | stage-1/app.py\n")
    _write(repo, "stage-1/app.py", "v = 1\n")
    _write(repo, "stage-1/bench/run.py", "print('bench')\n")
    _write(repo, "review/stage-1/craft-review.md", "VERDICT: POLISH\n- Tidy stage-1/app.py:1\n")
    _git(repo, state, "add", "-A")
    _git(repo, state, "commit", "-q", "-m", "OPERATOR: seed base")
    old_tree = _tree_sha(repo, "HEAD", "stage-1")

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
        "ui_paths": [],
        "current": "WO-POLISH",
        "n_wo_initial": 1,
        "icap": 5,
        "interventions": 0,
        "baseline_reqs": [],
        "changed_reqs": [],
        "removed_reqs": [],
        "clarified_reqs": [],
        "retest_reqs": [],
        "last_accepted_sha": _head_sha(repo),
        "stage_init_sha": None,
        "craft_review": "POLISH_IN_PROGRESS",
        "score": {"phase": "DONE", "k": 1, "cap": 3, "best_value": 15.0, "best_tree": old_tree, "best_sha": _head_sha(repo)},
        "wo_order": ["WO-01", "WO-POLISH"],
        "wo": {
            "WO-01": {"reqs": ["REQ-01"], "status": "ACCEPTED", "restore": "last_accepted", "accepted_sha": _head_sha(repo), "parent": None},
            "WO-POLISH": {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "restore": "keep", "accepted_sha": None, "parent": None},
        },
    }
    _write(repo, "plan/stage-1/state.json", json.dumps(st, indent=2) + "\n")
    _git(repo, state, "add", "plan/stage-1/state.json")
    _git(repo, state, "commit", "-q", "-m", "OPERATOR: seed WO-POLISH open")
    lead_sha = _head_sha(repo)

    msg_build = protocol.format_message(
        "@core-builder", 1, "WO-POLISH", 1, lead_sha, "plan/stage-1/state.json", "BUILD", "NONE", ["Polish"]
    )
    pre = _preturn_cli(repo, state, cfg, "core-builder", "@lead-architect", "m-pol-b", msg_build)
    assert pre["outcome"] == "WORK", pre

    # Builder edits stage-1/app.py and passes preflight, but does NOT run bench (only stale receipt for old_tree)
    _write(repo, "stage-1/app.py", "v = 2  # polished\n")
    _, seeds_sha = bench.ensure_seeds(state, 1, 3)
    _write_bench_receipt(state, 1, old_tree, "PASS", 15.0, seeds_sha=seeds_sha, per_tree=True)

    old_df_state = os.environ.get("DF_STATE")
    os.environ["DF_STATE"] = state
    try:
        new_tree = gitops.tree_of_worktree(repo, "stage-1")
    finally:
        if old_df_state is None:
            os.environ.pop("DF_STATE", None)
        else:
            os.environ["DF_STATE"] = old_df_state
    assert new_tree and new_tree != old_tree
    _write(state, f"preflight/{new_tree}.ok", "ok\n")

    head_before = _head_sha(repo)
    p_ref = _turn_cli(repo, state, cfg, "core-builder", "commit", "--action", "VERIFY")
    assert p_ref.returncode != 0, p_ref.stdout + p_ref.stderr
    assert "REFUSE" in (p_ref.stdout + p_ref.stderr) and "bin/bench 1" in (p_ref.stdout + p_ref.stderr), p_ref.stdout + p_ref.stderr
    assert _head_sha(repo) == head_before, "refused commit must produce 0 commits"

    # Now provide fresh per-tree bench receipt for new_tree -> commit succeeds
    _write_bench_receipt(state, 1, new_tree, "PASS", 16.0, seeds_sha=seeds_sha, per_tree=True)
    p_ok = _turn_cli(repo, state, cfg, "core-builder", "commit", "--action", "VERIFY")
    assert p_ok.returncode == 0, p_ok.stdout + p_ok.stderr
    assert _head_sha(repo) != head_before


# ---------------------------------------------------------------------------
# T-P4-08 [U] R->G: Corrective polish (pre-polish release-check FAIL) accepts fresh PASS value < best & updates best; cosmetic aborts
# ---------------------------------------------------------------------------
def test_p4_08_corrective_vs_cosmetic_polish_score_guard(tmp_path):
    from test_v137_b4_t18b import (
        _commit_builder_and_accept,
        _preturn as b4_preturn,
        _seed_stage1_ready_for_accept,
        _setup_repo as b4_setup_repo,
    )

    def _advance_to_polish(sub_dir, rel_status: str, overshoot: bool):
        repo, state, cfg = b4_setup_repo(sub_dir, score_opt_cap=1, craft_enabled=True)
        _, tree0, _, acc0 = _seed_stage1_ready_for_accept(repo, state)
        _, seeds_sha = bench.ensure_seeds(state, 1, 3)
        _write_bench_receipt(state, 1, tree0, "PASS", 10.0, seeds_sha=seeds_sha)
        b4_preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-0", acc0)
        b1, tree1, _, acc1 = _commit_builder_and_accept(repo, state, "WO-SCORE-1", 1, "app_score_best")
        _write_bench_receipt(state, 1, tree1, "PASS", 15.0, seeds_sha=seeds_sha)
        r_cr = b4_preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-1", acc1)
        assert "CRAFT_REVIEW" in r_cr["message"]

        # Craft records release-check receipt + CRAFT_POLISH
        rel_doc = {
            "schema": "df.release_check/1",
            "stage": 1,
            "status": rel_status,
            "overshoot": overshoot,
            "stage_tree": tree1,
        }
        rel_raw = json.dumps(rel_doc, indent=2) + "\n"
        _write(state, "receipts/1-release-check.json", rel_raw)
        _write(repo, "review/stage-1/release-check.json", rel_raw)
        _write(repo, "review/stage-1/craft-review.md", "VERDICT: POLISH\n- Fix behaviour in stage-1/app.py:1\n")
        _git(repo, state, "add", "-A", "--", "review/stage-1/craft-review.md", "review/stage-1/release-check.json")
        _git(repo, state, "commit", "-q", "-m", "S1/CRAFT/A1/CRAFT_REVIEW -> CRAFT_POLISH in:B", author="craft-reviewer", turn=True)
        cp_sha = _head_sha(repo)
        cp_msg = protocol.format_message("@lead-architect", 1, "CRAFT", 1, cp_sha, "review/stage-1/craft-review.md", "CRAFT_POLISH", "NONE", ["Polish"])
        r_pol = b4_preturn(repo, state, cfg, "lead-architect", "@craft-reviewer", "m-cp", cp_msg)
        assert "WO-POLISH" in r_pol["message"], r_pol
        return repo, state, cfg, b1, tree1, seeds_sha

    # Case 1: Corrective polish (release-check FAIL) with fresh PASS value=12.0 < best=15.0 -> ACCEPTED & best updated
    r_corr, s_corr, c_corr, _, tree_best1, seeds1 = _advance_to_polish(tmp_path / "corrective", "FAIL", False)
    pol_b1, pol_tree1, _, pol_acc1 = _commit_builder_and_accept(r_corr, s_corr, "WO-POLISH", 1, "app_fixed_correctness")
    _write_bench_receipt(s_corr, 1, pol_tree1, "PASS", 12.0, seeds_sha=seeds1)
    res_corr = b4_preturn(r_corr, s_corr, c_corr, "lead-architect", "@gate-verifier", "m-pol-corr", pol_acc1)
    assert res_corr["outcome"] == "SEND", res_corr
    st_corr = _head_state(r_corr)
    assert st_corr["wo"]["WO-POLISH"]["status"] == "ACCEPTED", st_corr
    assert _tree_sha(r_corr, "HEAD", "stage-1") == pol_tree1
    assert st_corr["score"]["best_value"] == 12.0 and st_corr["score"]["best_tree"] == pol_tree1

    # Case 2: Cosmetic polish (release-check PASS, overshoot=False) with fresh PASS value=12.0 < best=15.0 -> ABORT & rollback
    r_cos, s_cos, c_cos, _, tree_best2, seeds2 = _advance_to_polish(tmp_path / "cosmetic", "PASS", False)
    _, pol_tree2, _, pol_acc2 = _commit_builder_and_accept(r_cos, s_cos, "WO-POLISH", 1, "app_cosmetic_slow")
    _write_bench_receipt(s_cos, 1, pol_tree2, "PASS", 12.0, seeds_sha=seeds2)
    res_cos = b4_preturn(r_cos, s_cos, c_cos, "lead-architect", "@gate-verifier", "m-pol-cos", pol_acc2)
    assert res_cos["outcome"] == "SEND", res_cos
    st_cos = _head_state(r_cos)
    assert st_cos["wo"]["WO-POLISH"]["status"] == "SUPERSEDED", st_cos
    assert _tree_sha(r_cos, "HEAD", "stage-1") == tree_best2


# ---------------------------------------------------------------------------
# Mini live Docker bench fixture helper (for T-P4-09 & T-P4-10)
# ---------------------------------------------------------------------------
def _seed_mini_docker_bench(tmp_path, *, baseline_env_hdr: str = "BASELINE_ENV: MODE=start\n"):
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    allow_file = str(tmp_path / "base-images.txt")
    os.makedirs(repo, exist_ok=True)
    os.makedirs(state, exist_ok=True)
    _write(str(tmp_path), "base-images.txt", "python:3.12-alpine\n")
    write_json(cfg, {"health_require_status_ok": True, "allow_build_net": False, "bench_seeds": 3, "bench_timeout_s": 120})

    subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    _write(repo, ".gitignore", "__pycache__/\n*.pyc\n")
    _write(
        repo,
        "plan/stage-1/ledger.md",
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        "SCORE_OBJECTIVE: maximise live score\n"
        f"{baseline_env_hdr}"
        'REQ-01 | NEW | Health | GET /health 200 | "health"\n',
    )
    mat_text = "bonus=5\n"
    _write(repo, "plan/stage-1/materials/ref.txt", mat_text)
    m_sha = hashlib.sha256(mat_text.encode("utf-8")).hexdigest()
    m_dig = materials.digest({"ref.txt": m_sha})
    materials.write_meta(state, {"schema": "df.materials/1", "dir": "/k", "stages": {"1": {"files": {"ref.txt": m_sha}, "sha256": m_dig}}})
    st = {
        "schema": "df.plan/1.2",
        "stage": 1,
        "status": "OPEN",
        "interface": "http",
        "health": "/health",
        "current": "WO-01",
        "wo_order": ["WO-01"],
        "wo": {},
        "materials": {"files": 1, "sha256": m_dig},
    }
    _write(repo, "plan/stage-1/state.json", json.dumps(st, indent=2) + "\n")

    srv_py = (
        "import http.server, json, os\n"
        "SCORE_MAIN = 25\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def do_GET(self):\n"
        "        if self.path == '/health':\n"
        "            b = json.dumps({'status': 'ok'}).encode()\n"
        "        else:\n"
        "            sc = 10 if os.environ.get('MODE') == 'start' else SCORE_MAIN\n"
        "            b = json.dumps({'score': sc}).encode()\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'application/json')\n"
        "        self.send_header('Content-Length', str(len(b)))\n"
        "        self.end_headers()\n"
        "        self.wfile.write(b)\n"
        "http.server.HTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8080'))), H).serve_forever()\n"
    )
    run_py = (
        "import json, os, httpx\n"
        'seeds = [int(x) for x in os.environ["SEEDS"].split(",")]\n'
        'mat = open(os.path.join(os.environ["MATERIALS_DIR"], "ref.txt"), encoding="utf-8").read().strip()\n'
        'bonus = int(mat.split("=")[1])\n'
        'c_val = httpx.get(os.environ["TARGET_BASE_URL"] + "/eval", timeout=5.0).json()["score"] + bonus\n'
        'b_url = os.environ.get("BASELINE_BASE_URL")\n'
        "b_val = httpx.get(b_url + '/eval', timeout=5.0).json()['score'] if b_url else None\n"
        "per = []\n"
        "for sd in seeds:\n"
        '    row = {"seed": sd, "value": float(c_val), "broken": 0, "late": 0}\n'
        "    if b_val is not None:\n"
        '        row["baseline_value"] = float(b_val)\n'
        "    per.append(row)\n"
        'doc = {"value": float(c_val), "broken": 0, "late": 0, "seeds": len(seeds), "per_seed": per}\n'
        "if b_val is not None:\n"
        '    doc["baseline_value"] = float(b_val)\n'
        'open(os.path.join(os.environ["OUT"], "score.json"), "w", encoding="utf-8").write(json.dumps(doc))\n'
        'open(os.path.join(os.environ["OUT"], "diagnostics.txt"), "w", encoding="utf-8").write(f"BASE_RAN={1 if b_url else 0}\\n")\n'
    )
    _write(repo, "stage-1/srv.py", srv_py)
    _write(repo, "stage-1/Dockerfile", 'FROM python:3.12-alpine\nCOPY srv.py /srv.py\nUSER 65532:65532\nCMD ["python3", "/srv.py"]\n')
    _write(repo, "stage-1/bench/run.py", run_py)
    _git(repo, state, "add", "-A")
    _git(repo, state, "commit", "-q", "-m", "OPERATOR: seed mini bench")
    return repo, state, cfg, allow_file


def _run_bench_subproc(repo: str, state: str, cfg: str, allow_file: str) -> subprocess.CompletedProcess:
    env = _clean_env(repo, state, cfg, "core-builder", {"DF_BASE_IMAGES_FILE": allow_file})
    return subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "bin", "bench"), "1"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=150,
    )


def _docker_ps_ids() -> set[str]:
    r = subprocess.run(["docker", "ps", "-aq"], capture_output=True, text=True, check=True)
    return {ln.strip() for ln in r.stdout.splitlines() if ln.strip()}


# ---------------------------------------------------------------------------
# T-P4-09 [D] R->G: bin/bench 2x -> (cached), 0 containers, < 2s, identical summary; mutate stage/bench/seeds -> real run (+ K-P4-5b baseline cache)
# ---------------------------------------------------------------------------
def test_p4_09_docker_bench_cache_hit_invalidation_and_baseline_cache(tmp_path):
    if not (_has_image("df-harness-runner") and _has_image("python:3.12-alpine")):
        pytest.skip("bench Docker images not available")
    repo, state, cfg, allow_file = _seed_mini_docker_bench(tmp_path)
    built_tags: set[str] = set()

    def _track_tag():
        old = os.environ.get("DF_STATE")
        os.environ["DF_STATE"] = state
        try:
            t = gitops.tree_of_worktree(repo, "stage-1")
        finally:
            if old is None:
                os.environ.pop("DF_STATE", None)
            else:
                os.environ["DF_STATE"] = old
        if t:
            built_tags.add(f"df-cand-c:{t[:16]}")
        return t

    try:
        # Run 1: real Docker run
        t1 = _track_tag()
        r1 = _run_bench_subproc(repo, state, cfg, allow_file)
        assert r1.returncode == 0, r1.stdout + r1.stderr
        assert "BENCH: PASS value=30 baseline=10 delta=20 broken=0 late=0 seeds=3" in r1.stdout
        assert "(cached)" not in r1.stdout
        assert "BASE_RAN=1" in r1.stdout

        # Run 2: identical inputs -> cached, < 2s, 0 new containers, identical summary
        ps_before = _docker_ps_ids()
        ts0 = time.monotonic()
        r2 = _run_bench_subproc(repo, state, cfg, allow_file)
        wall2 = time.monotonic() - ts0
        ps_after = _docker_ps_ids()
        assert r2.returncode == 0, r2.stdout + r2.stderr
        assert "BENCH: PASS value=30 baseline=10 delta=20 broken=0 late=0 seeds=3 (cached)" in r2.stdout, r2.stdout
        assert wall2 < 2.0, f"cached bench took {wall2:.2f}s"
        assert ps_after == ps_before, f"cached bench created containers: {ps_after - ps_before}"
        assert os.path.isfile(os.path.join(state, "receipts", "bench", f"1-{t1}.json"))

        # Invalidation 1: mutate stage-1/srv.py (stage_tree changes, bench_tree same) -> real run + K-P4-5b baseline cache skips baseline container
        srv_p = os.path.join(repo, "stage-1", "srv.py")
        srv_old = open(srv_p, encoding="utf-8").read()
        open(srv_p, "w", encoding="utf-8").write(srv_old.replace("SCORE_MAIN = 25", "SCORE_MAIN = 40"))
        _track_tag()
        r3 = _run_bench_subproc(repo, state, cfg, allow_file)
        assert r3.returncode == 0, r3.stdout + r3.stderr
        assert "(cached)" not in r3.stdout
        assert "BENCH: PASS value=45 baseline=10 delta=35 broken=0 late=0 seeds=3" in r3.stdout, r3.stdout
        assert "BASE_RAN=0" in r3.stdout, f"expected K-P4-5b baseline cache to skip baseline container: {r3.stdout}"

        # Invalidation 2: mutate 1 byte in stage-1/bench/run.py (bench_tree changes) -> real run & baseline re-measured
        br_p = os.path.join(repo, "stage-1", "bench", "run.py")
        open(br_p, "a", encoding="utf-8").write("# tweak\n")
        _track_tag()
        r4 = _run_bench_subproc(repo, state, cfg, allow_file)
        assert r4.returncode == 0, r4.stdout + r4.stderr
        assert "(cached)" not in r4.stdout
        assert "BASE_RAN=1" in r4.stdout, f"bench_tree change must invalidate baseline cache: {r4.stdout}"

        # Invalidation 3: mutate seeds -> real run
        seeds_p = bench.seeds_path(state, 1)
        new_seeds_doc = {"schema": "df.bench.seeds/1", "stage": 1, "seeds": [111111111, 222222222, 333333333]}
        fd = os.open(seeds_p, os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (json.dumps(new_seeds_doc, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        r5 = _run_bench_subproc(repo, state, cfg, allow_file)
        assert r5.returncode == 0, r5.stdout + r5.stderr
        assert "(cached)" not in r5.stdout
        assert "BASE_RAN=1" in r5.stdout
    finally:
        for tag in built_tags:
            subprocess.run(["docker", "rmi", "-f", tag], capture_output=True)


# ---------------------------------------------------------------------------
# T-P4-10 [D] R->G: Bench cache refuses symlink in bench/, bad schema receipt, and ERROR/TIMEOUT status
# ---------------------------------------------------------------------------
def test_p4_10_docker_bench_cache_refuses_symlink_bad_schema_error_timeout(tmp_path):
    if not (_has_image("df-harness-runner") and _has_image("python:3.12-alpine")):
        pytest.skip("bench Docker images not available")
    repo, state, cfg, allow_file = _seed_mini_docker_bench(tmp_path)
    old = os.environ.get("DF_STATE")
    os.environ["DF_STATE"] = state
    try:
        tree1 = gitops.tree_of_worktree(repo, "stage-1")
    finally:
        if old is None:
            os.environ.pop("DF_STATE", None)
        else:
            os.environ["DF_STATE"] = old
    cand_tag = f"df-cand-c:{tree1[:16]}"
    tree_rec_p = os.path.join(state, "receipts", "bench", f"1-{tree1}.json")
    master_rec_p = os.path.join(state, "receipts", "1-bench.json")

    try:
        # Seed valid cache via real run 1
        r1 = _run_bench_subproc(repo, state, cfg, allow_file)
        assert r1.returncode == 0, r1.stdout + r1.stderr
        assert os.path.isfile(tree_rec_p), "per-tree receipt must exist (K-P4-5a)"

        # Confirm clean cache hit works first
        r_hit = _run_bench_subproc(repo, state, cfg, allow_file)
        assert r_hit.returncode == 0 and "(cached)" in r_hit.stdout, r_hit.stdout

        # 1. Symlink in stage-1/bench/ -> refused even when valid cache exists
        link_p = os.path.join(repo, "stage-1", "bench", "sneaky.txt")
        os.symlink("/etc/hostname", link_p)
        try:
            r_sym = _run_bench_subproc(repo, state, cfg, allow_file)
            assert r_sym.returncode == 1 and "INVALID_OUTPUT" in r_sym.stdout and "symlink" in r_sym.stdout, r_sym.stdout
            assert "(cached)" not in r_sym.stdout
        finally:
            os.unlink(link_p)

        # 2. Wrong schema in both per-tree and master receipts -> cache refused, real run executes
        for rp in (tree_rec_p, master_rec_p):
            doc = read_json(rp, {})
            doc["schema"] = "df.bench/99"
            write_json(rp, doc)
        r_sch = _run_bench_subproc(repo, state, cfg, allow_file)
        assert r_sch.returncode == 0 and "(cached)" not in r_sch.stdout, r_sch.stdout

        # 3. ERROR and TIMEOUT receipts -> cache refused, real run executes
        for bad_status in ("ERROR", "TIMEOUT"):
            for rp in (tree_rec_p, master_rec_p):
                doc = read_json(rp, {})
                doc["status"] = bad_status
                write_json(rp, doc)
            r_st = _run_bench_subproc(repo, state, cfg, allow_file)
            assert r_st.returncode == 0 and "(cached)" not in r_st.stdout, (bad_status, r_st.stdout)
    finally:
        subprocess.run(["docker", "rmi", "-f", cand_tag], capture_output=True)


# ---------------------------------------------------------------------------
# T-P4-11 [U] R->G: Per-tree receipt immune to late orphan overwriting master receipt
# ---------------------------------------------------------------------------
def test_p4_11_per_tree_receipt_immune_to_orphan_master_overwrite(tmp_path, monkeypatch):
    repo, state, cfg = _setup_full_repo(tmp_path)
    _write(repo, "stage-1/app.py", "v = 'A'\n")
    _git(repo, state, "add", "stage-1/app.py")
    _git(repo, state, "commit", "-q", "-m", "OPERATOR: seed tree A")
    tree_a = _tree_sha(repo, "HEAD", "stage-1")
    tree_b = "b" * 40

    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setattr(engine, "HOST_CONFIG_PATH", cfg)

    _, seeds_sha = bench.ensure_seeds(state, 1, 3)
    # Write per-tree receipt for tree_a
    _write_bench_receipt(state, 1, tree_a, "PASS", 22.5, seeds_sha=seeds_sha, per_tree=True)
    # Late orphan overwrites master receipt with different tree_b
    _write_bench_receipt(state, 1, tree_b, "PASS", 5.0, seeds_sha=seeds_sha, per_tree=False)

    fstate, bstatus, bval = engine._bench_receipt_state(1, tree_a)
    assert (fstate, bstatus, bval) == ("fresh", "PASS", 22.5), (fstate, bstatus, bval)
    hline = bench.handoff_line(repo, state, 1)
    assert hline is not None and "PASS value=22.5" in hline, hline


# ---------------------------------------------------------------------------
# T-P4-12 [U] R->G: bin/run real allowlisted long job: 25 RUNNING re-attaches -> no NO-PROGRESS banner; 20 distinct calls -> banner appears
# ---------------------------------------------------------------------------
def test_p4_12_bin_run_reattach_no_progress_accounting(tmp_path):
    repo, state, cfg = _setup_full_repo(tmp_path)
    # Replace scratch repo's bin/preflight with a real sleeping script (allowlisted job for core-builder)
    pf_path = os.path.join(repo, "bin", "preflight")
    _write(repo, "bin/preflight", "#!/usr/bin/env python3\nimport time\ntime.sleep(25)\n")
    os.chmod(pf_path, 0o755)
    write_json(os.path.join(state, "turn", "core-builder.json"), {"key": "S1/WO-01/A1/BUILD", "mode": "WORK", "began": time.time()})

    extra = {"DF_JOB_POLL_S": "0.12", "DF_TURN_BUDGET_S": "1200"}
    pgids_to_clean: list[int] = []
    try:
        for i in range(25):
            p = _run_cli(repo, state, cfg, "core-builder", "pre", "--", "bin/preflight", extra=extra)
            assert p.returncode == 75 and "RUNNING job=" in p.stdout, (i, p.returncode, p.stdout, p.stderr)
            assert "NO_PROGRESS" not in p.stdout and "WARNING:" not in p.stdout, (i, p.stdout)
            if i == 0:
                cur = read_json(os.path.join(state, "jobs", "current-core-builder.json"), {})
                if cur and cur.get("jid"):
                    m = read_json(os.path.join(state, "jobs", cur["jid"], "meta.json"), {}) or {}
                    c = read_json(os.path.join(state, "jobs", cur["jid"], "child.json"), {}) or {}
                    for g in (c.get("pgid"), m.get("pgid")):
                        if g:
                            pgids_to_clean.append(int(g))
    finally:
        for g in pgids_to_clean:
            _kill_pgid_quiet(g)

    # Reset counter cleanly, then run 20 distinct non-job calls -> NO-PROGRESS banner MUST appear
    cnt_p = os.path.join(state, "counters", "core-builder.json")
    if os.path.exists(cnt_p):
        os.unlink(cnt_p)
    saw_banner = False
    for i in range(20):
        p = _run_cli(repo, state, cfg, "core-builder", f"lab{i}", "--", "echo", f"step-{i}")
        assert p.returncode == 0, p.stdout + p.stderr
        if "NO_PROGRESS" in p.stdout or "WARNING:" in p.stdout:
            saw_banner = True
    assert saw_banner, "20 distinct calls without workspace progress must trigger NO-PROGRESS warning banner"


# ---------------------------------------------------------------------------
# T-P4-13 [U] R->G: DEFER preserves `began` on same-turn begin re-call; DEFER triggers when left_turn <= POLL + 60
# ---------------------------------------------------------------------------
def test_p4_13_defer_preserves_began_and_triggers_at_poll_plus_60(tmp_path):
    repo, state, cfg = _setup_full_repo(tmp_path)

    # Part A: same-turn re-call to bin/turn begin on a regular WORK turn does NOT shift `began`
    pre = _preturn_cli(repo, state, cfg, "lead-architect", "@human", "m-human-1", "Build an HTTP service.")
    assert pre["outcome"] == "WORK", pre
    turn_p = os.path.join(state, "turn", "lead-architect.json")
    tdoc = read_json(turn_p, {})
    backdated = time.time() - 120.0
    tdoc["began"] = backdated
    write_json(turn_p, tdoc)

    p_beg = _turn_cli(repo, state, cfg, "lead-architect", "begin")
    assert p_beg.returncode == 0 and "OUTCOME: WORK" in p_beg.stdout, p_beg.stdout + p_beg.stderr
    tdoc2 = read_json(turn_p, {})
    assert abs(float(tdoc2["began"]) - backdated) < 1e-6, f"began shifted: {backdated} -> {tdoc2['began']}"

    # Part B: DEFER triggers when 0 < left_turn <= POLL + 60
    # budget=200, POLL=1.0, began=now-85 -> left_turn = 200 - 60 - 85 = 55 (0 < 55 <= 61)
    pf_path = os.path.join(repo, "bin", "preflight")
    _write(repo, "bin/preflight", "#!/usr/bin/env python3\nimport time\ntime.sleep(20)\n")
    os.chmod(pf_path, 0o755)
    write_json(
        os.path.join(state, "turn", "core-builder.json"),
        {"key": "S1/WO-01/A1/BUILD", "mode": "WORK", "began": time.time() - 85.0},
    )
    pgids_to_clean: list[int] = []
    try:
        p_def = _run_cli(
            repo,
            state,
            cfg,
            "core-builder",
            "pre",
            "--",
            "bin/preflight",
            extra={"DF_TURN_BUDGET_S": "200", "DF_JOB_POLL_S": "1.0"},
        )
        cur = read_json(os.path.join(state, "jobs", "current-core-builder.json"), {})
        if cur and cur.get("jid"):
            m = read_json(os.path.join(state, "jobs", cur["jid"], "meta.json"), {}) or {}
            c = read_json(os.path.join(state, "jobs", cur["jid"], "child.json"), {}) or {}
            for g in (c.get("pgid"), m.get("pgid")):
                if g:
                    pgids_to_clean.append(int(g))
        assert p_def.returncode == 0 and "DEFERRED job=" in p_def.stdout, (p_def.returncode, p_def.stdout, p_def.stderr)
    finally:
        for g in pgids_to_clean:
            _kill_pgid_quiet(g)



# ---------------------------------------------------------------------------
# T-P4-13c [U] R @ 4deab04 -> G @ P4.1: Preturn reinject with same message_id resets began; first job runs (RUNNING, not DEFERRED)
# ---------------------------------------------------------------------------
def test_p4_13c_preturn_reinject_same_message_id_resets_began_and_job_runs(tmp_path):
    repo, state, cfg = _setup_full_repo(tmp_path)
    _write(repo, "plan/stage-1/dispatch.md", "# Stage 1\n")
    _write(
        repo,
        "plan/stage-1/ledger.md",
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | H | GET /health 200 | "h"\n',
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
        "ui_paths": [],
        "current": "WO-01",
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
        "wo_order": ["WO-01"],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "restore": "last_accepted", "accepted_sha": None, "parent": None}},
    }
    _write(repo, "plan/stage-1/state.json", json.dumps(st, indent=2) + "\n")
    _write(repo, "stage-1/app.py", "v = 1\n")
    _git(repo, state, "add", "-A")
    _git(repo, state, "commit", "-q", "-m", "OPERATOR: seed stage 1 open for reinject")
    lead_sha = _head_sha(repo)

    msg_b = protocol.format_message("@core-builder", 1, "WO-01", 1, lead_sha, "plan/stage-1/state.json", "BUILD", "NONE", ["Build"])
    pre1 = _preturn_cli(repo, state, cfg, "core-builder", "@lead-architect", "m-reinj-same", msg_b)
    assert pre1["outcome"] == "WORK", pre1

    # Simulate an OpenCode turn aging 1,100 s before timeout/crash -> reinject with SAME message_id
    turn_p = os.path.join(state, "turn", "core-builder.json")
    tdoc = read_json(turn_p, {})
    stale_began = time.time() - 1100.0
    tdoc["began"] = stale_began
    tdoc.pop("deferred", None)
    write_json(turn_p, tdoc)

    t_before = time.time()
    pre2 = _preturn_cli(repo, state, cfg, "core-builder", "@lead-architect", "m-reinj-same", msg_b)
    assert pre2["outcome"] == "WORK", pre2
    tdoc2 = read_json(turn_p, {})
    fresh_began = float(tdoc2["began"])
    assert fresh_began >= t_before - 1.0 and fresh_began > stale_began + 1000.0, (stale_began, fresh_began)

    # Same-turn LLM re-call after reinject MUST still keep the reinject's fresh began stable
    p_recall = subprocess.run(
        [
            os.path.join(REPO_ROOT, "host", "seat-launch"),
            "--seat", "core-builder", "--",
            sys.executable, os.path.join(repo, "bin", "run"), "begin", "--", "bin/turn", "begin",
        ],
        text=True, capture_output=True, cwd=repo,
        env=_clean_env(repo, state, cfg, "core-builder"),
    )
    assert p_recall.returncode == 0 and "OUTCOME: WORK" in p_recall.stdout, p_recall.stdout + p_recall.stderr
    tdoc3 = read_json(turn_p, {})
    assert abs(float(tdoc3["began"]) - fresh_began) < 1e-6, (fresh_began, tdoc3["began"])

    # First job call in the reinjected turn MUST return RUNNING (exit 75), NOT DEFERRED
    pf_path = os.path.join(repo, "bin", "preflight")
    _write(repo, "bin/preflight", "#!/usr/bin/env python3\nimport time\ntime.sleep(20)\n")
    os.chmod(pf_path, 0o755)
    pgids_to_clean: list[int] = []
    try:
        p_job = _run_cli(
            repo,
            state,
            cfg,
            "core-builder",
            "pre",
            "--",
            "bin/preflight",
            extra={"DF_TURN_BUDGET_S": "1200", "DF_JOB_POLL_S": "0.35"},
        )
        cur = read_json(os.path.join(state, "jobs", "current-core-builder.json"), {})
        if cur and cur.get("jid"):
            m = read_json(os.path.join(state, "jobs", cur["jid"], "meta.json"), {}) or {}
            c = read_json(os.path.join(state, "jobs", cur["jid"], "child.json"), {}) or {}
            for g in (c.get("pgid"), m.get("pgid")):
                if g:
                    pgids_to_clean.append(int(g))
        assert p_job.returncode == 75 and "RUNNING job=" in p_job.stdout, (p_job.returncode, p_job.stdout, p_job.stderr)
        assert "DEFERRED" not in p_job.stdout, p_job.stdout
    finally:
        for g in pgids_to_clean:
            _kill_pgid_quiet(g)

# ---------------------------------------------------------------------------
# T-P4-14 [U] R->G: Early-defer bench after 1st poll while defers < cap-1; at defers == cap-1 returns RUNNING
# ---------------------------------------------------------------------------
def test_p4_14_early_defer_bench_and_last_slot_cap_behavior(tmp_path):
    repo, state, cfg = _setup_full_repo(tmp_path, cfg_extra={"defer_cap": 3})
    bench_path = os.path.join(repo, "bin", "bench")
    _write(repo, "bin/bench", "#!/usr/bin/env python3\nimport time\ntime.sleep(25)\n")
    os.chmod(bench_path, 0o755)
    write_json(
        os.path.join(state, "turn", "core-builder.json"),
        {"key": "S1/WO-SCORE-1/A1/BUILD", "mode": "WORK", "began": time.time()},
    )
    extra = {"DF_JOB_POLL_S": "0.35", "DF_TURN_BUDGET_S": "1200"}
    pgids_to_clean: list[int] = []
    try:
        # Poll 1 (defers=0 < 2) -> DEFERRED
        p1 = _run_cli(repo, state, cfg, "core-builder", "b", "--", "bin/bench", "1", extra=extra)
        cur = read_json(os.path.join(state, "jobs", "current-core-builder.json"), {})
        if cur and cur.get("jid"):
            m = read_json(os.path.join(state, "jobs", cur["jid"], "meta.json"), {}) or {}
            c = read_json(os.path.join(state, "jobs", cur["jid"], "child.json"), {}) or {}
            for g in (c.get("pgid"), m.get("pgid")):
                if g:
                    pgids_to_clean.append(int(g))
        assert p1.returncode == 0 and "DEFERRED job=" in p1.stdout, (p1.returncode, p1.stdout, p1.stderr)

        # Poll 2 (defers=1 < 2) -> DEFERRED
        p2 = _run_cli(repo, state, cfg, "core-builder", "b", "--", "bin/bench", "1", extra=extra)
        assert p2.returncode == 0 and "DEFERRED job=" in p2.stdout, (p2.returncode, p2.stdout, p2.stderr)

        # Poll 3 (defers=2 == cap-1) -> old behavior: RUNNING (exit 75), NOT DEFERRED
        p3 = _run_cli(repo, state, cfg, "core-builder", "b", "--", "bin/bench", "1", extra=extra)
        assert p3.returncode == 75 and "RUNNING job=" in p3.stdout, (p3.returncode, p3.stdout, p3.stderr)
    finally:
        for g in pgids_to_clean:
            _kill_pgid_quiet(g)


# ---------------------------------------------------------------------------
# T-P4-15 [U] R->G: `bin/turn commit` kills running seat job (pgid dead, meta lost), no late receipt written
# ---------------------------------------------------------------------------
def test_p4_15_turn_commit_kills_running_seat_job_no_late_receipt(tmp_path):
    repo, state, cfg = _setup_full_repo(tmp_path, cfg_extra={"defer_cap": 1})
    _write(repo, "plan/stage-1/dispatch.md", "# Stage 1\n")
    _write(
        repo,
        "plan/stage-1/ledger.md",
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | H | GET /health 200 | "h"\n',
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
        "ui_paths": [],
        "current": "WO-01",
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
        "wo_order": ["WO-01"],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "restore": "last_accepted", "accepted_sha": None, "parent": None}},
    }
    _write(repo, "plan/stage-1/state.json", json.dumps(st, indent=2) + "\n")
    _write(repo, "stage-1/app.py", "v = 1\n")
    _git(repo, state, "add", "-A")
    _git(repo, state, "commit", "-q", "-m", "OPERATOR: seed stage 1 open")
    lead_sha = _head_sha(repo)

    # Real scratch bin/bench that spawns a child sleep and writes receipts/1-bench.json after 1.8s unless killed/lost
    _write(
        repo,
        "bin/bench",
        "#!/usr/bin/env python3\n"
        "import json, os, subprocess, time\n"
        "child = subprocess.Popen(['sleep', '30'])\n"
        "time.sleep(1.8)\n"
        "st = os.environ['DF_STATE']\n"
        "mp = os.environ.get('DF_JOB_META', '')\n"
        "if mp and os.path.isfile(mp):\n"
        "    if json.load(open(mp)).get('lost'):\n"
        "        raise SystemExit(137)\n"
        "os.makedirs(os.path.join(st, 'receipts'), exist_ok=True)\n"
        "open(os.path.join(st, 'receipts', '1-bench.json'), 'w').write('{\"late\":true}\\n')\n",
    )
    os.chmod(os.path.join(repo, "bin", "bench"), 0o755)

    msg_b = protocol.format_message("@core-builder", 1, "WO-01", 1, lead_sha, "plan/stage-1/state.json", "BUILD", "NONE", ["Build"])
    pre = _preturn_cli(repo, state, cfg, "core-builder", "@lead-architect", "m-b1", msg_b)
    assert pre["outcome"] == "WORK", pre

    # Prepare builder edit + preflight stamp
    _write(repo, "stage-1/app.py", "v = 2\n")
    old = os.environ.get("DF_STATE")
    os.environ["DF_STATE"] = state
    try:
        wt_tree = gitops.tree_of_worktree(repo, "stage-1")
    finally:
        if old is None:
            os.environ.pop("DF_STATE", None)
        else:
            os.environ["DF_STATE"] = old
    _write(state, f"preflight/{wt_tree}.ok", "ok\n")

    # Start real long job via bin/run (defer_cap=1 -> returns RUNNING at 0.3s)
    p_run = _run_cli(
        repo,
        state,
        cfg,
        "core-builder",
        "b",
        "--",
        "bin/bench",
        "1",
        extra={"DF_JOB_POLL_S": "0.3", "DF_TURN_BUDGET_S": "1200"},
    )
    assert p_run.returncode == 75 and "RUNNING job=" in p_run.stdout, p_run.stdout + p_run.stderr
    cur = read_json(os.path.join(state, "jobs", "current-core-builder.json"), {})
    jid = cur["jid"]
    meta_p = os.path.join(state, "jobs", jid, "meta.json")
    child_p = os.path.join(state, "jobs", jid, "child.json")
    meta0 = read_json(meta_p, {})
    child0 = read_json(child_p, {})
    pgid_runner = int(meta0["pgid"])
    pgid_child = int(child0["pgid"])
    assert not meta0.get("done") and _pid_alive(pgid_child)

    try:
        # Commit while job is running -> MUST kill job pgid, mark meta done+lost, prevent late receipt
        p_com = _turn_cli(repo, state, cfg, "core-builder", "commit", "--action", "VERIFY")
        assert p_com.returncode == 0, p_com.stdout + p_com.stderr

        meta1 = read_json(meta_p, {})
        assert meta1.get("done") is True and meta1.get("lost") is True, meta1
        deadline = time.monotonic() + 2.5
        while (_pid_alive(pgid_child) or _pid_alive(pgid_runner)) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _pid_alive(pgid_child), f"child pgid {pgid_child} survived commit"
        assert not _pid_alive(pgid_runner), f"runner pgid {pgid_runner} survived commit"

        time.sleep(2.1)
        assert not os.path.exists(os.path.join(state, "receipts", "1-bench.json")), "killed job wrote late receipt"
    finally:
        _kill_pgid_quiet(pgid_child)
        _kill_pgid_quiet(pgid_runner)


# ---------------------------------------------------------------------------
# T-P4-16 [D] R->G: Real bin/test-preflight refuses list-of-dict & full-dict literal equality vs response data; allows projection
# ---------------------------------------------------------------------------
def test_p4_16_docker_preflight_whole_record_equality_lint(tmp_path):
    if not _has_image("df-runner:v1"):
        pytest.skip("df-runner:v1 image not available")
    from test_v137_p3 import _make_preflight_repo

    def _run_tp(sub_name: str, src: str) -> subprocess.CompletedProcess:
        repo, state, cfg = _make_preflight_repo(tmp_path / sub_name, stage=1, s1_test_src=src)
        return subprocess.run(
            [sys.executable, os.path.join(repo, "bin", "test-preflight"), "1"],
            cwd=repo,
            env=_clean_env(repo, state, cfg, "gate-verifier"),
            capture_output=True,
            text=True,
            timeout=120,
        )

    # 1. List containing dict literal vs response data -> REFUSE
    bad_list = (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "@pytest.mark.sla\n"
        "def test_list_whole_record(http, base_url, concurrent):\n"
        "    r = http.get(base_url + '/records')\n"
        "    assert r.json()['rows'] == [{'name': 'alpha', 'ver': '1.0.0'}]\n"
        "    concurrent(2, lambda i: http.get(base_url + '/records'), total=4).assert_sla()\n"
    )
    r_bad1 = _run_tp("bad_list", bad_list)
    assert r_bad1.returncode != 0 and "REFUSE" in r_bad1.stdout, r_bad1.stdout + r_bad1.stderr
    assert "whole-object" in r_bad1.stdout.lower() and "project" in r_bad1.stdout.lower(), r_bad1.stdout

    # 2. Full dict literal vs response data -> REFUSE
    bad_dict = (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "@pytest.mark.sla\n"
        "def test_dict_whole_record(http, base_url, concurrent):\n"
        "    r = http.get(base_url + '/records')\n"
        "    assert r.json()['entry'] == {'id': 'e1', 'kind': 'a'}\n"
        "    concurrent(2, lambda i: http.get(base_url + '/records'), total=4).assert_sla()\n"
    )
    r_bad2 = _run_tp("bad_dict", bad_dict)
    assert r_bad2.returncode != 0 and "REFUSE" in r_bad2.stdout, r_bad2.stdout + r_bad2.stderr
    assert "whole-object" in r_bad2.stdout.lower() and "project" in r_bad2.stdout.lower(), r_bad2.stdout

    # 3. Comprehension projection -> OK
    good_proj = (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "@pytest.mark.sla\n"
        "def test_projection_ok(http, base_url, concurrent):\n"
        "    r = http.get(base_url + '/records')\n"
        "    rows = r.json().get('rows') or []\n"
        "    assert [(x['name'], x['ver']) for x in rows] == [('alpha', '1.0.0')]\n"
        "    entry = r.json().get('entry') or {}\n"
        "    assert {k: entry.get(k) for k in ('id', 'kind')} == {'id': 'e1', 'kind': 'a'}\n"
        "    concurrent(2, lambda i: http.get(base_url + '/records'), total=4).assert_sla()\n"
    )
    r_ok = _run_tp("good_proj", good_proj)
    assert r_ok.returncode == 0 and "TEST_PREFLIGHT: OK" in r_ok.stdout, r_ok.stdout + r_ok.stderr


# ---------------------------------------------------------------------------
# T-P4-17 [U] R->G: Stage 2 DISPATCH prefix & STAGE_DONE handoff list fragile Stage 1 REQs
# ---------------------------------------------------------------------------
def test_p4_17_stage2_dispatch_lists_fragile_prior_stage_reqs(tmp_path):
    repo, state, cfg = _setup_full_repo(tmp_path)
    kroot, specs = _make_specs(tmp_path, 2)
    s1_tests = (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_r01_dict(http, base_url):\n"
        "    r = http.get(base_url + '/a')\n"
        "    assert r.json()['entry'] == {'id': 'a1', 'kind': 'k1'}\n\n"
        "@pytest.mark.req('REQ-02')\n"
        "def test_r02_clean(http, base_url):\n"
        "    r = http.get(base_url + '/b')\n"
        "    assert [(x['id'], x['ver']) for x in r.json()['rows']] == [('b1', '1.0')]\n\n"
        "@pytest.mark.req('REQ-21')\n"
        "def test_r21_list(http, base_url):\n"
        "    r = http.get(base_url + '/c')\n"
        "    assert r.json()['rows'] == [{'id': 'c1', 'ver': '1.0'}]\n"
    )
    q2 = _seed_stage_done_with_queue(repo, state, cfg, kroot, specs, stage1_tests=s1_tests)
    s1_done_sha = _head_sha(repo)

    # 1. STAGE_DONE handoff lists fragile REQs REQ-01, REQ-21 (and NOT REQ-02)
    hblock = handoff.build_handoff(repo, s1_done_sha, 1, "CRAFT", "STAGE_DONE", "NONE")
    assert "REQ-01" in hblock and "REQ-21" in hblock and "CHANGED" in hblock, hblock
    frag_lines = [ln for ln in hblock.splitlines() if "whole-object" in ln.lower()]
    assert frag_lines and "REQ-02" not in frag_lines[0], frag_lines

    # 2. Stage 2 DISPATCH TASK prefix lists fragile REQs REQ-01, REQ-21 (and NOT REQ-02)
    wake = f"Queue: next stage-2 from SPEC_FILE stage-2.md ({q2['bytes']} B) — opening now"
    _preturn_cli(repo, state, cfg, "lead-architect", "lead-architect", "queue-stage-2", wake)
    p_beg = _turn_cli(repo, state, cfg, "lead-architect", "begin")
    assert p_beg.returncode == 0 and "OUTCOME: WORK" in p_beg.stdout, p_beg.stdout + p_beg.stderr
    task_frag = [ln for ln in p_beg.stdout.splitlines() if "whole-object" in ln.lower()]
    assert task_frag, p_beg.stdout
    assert "REQ-01" in task_frag[0] and "REQ-21" in task_frag[0] and "CHANGED" in task_frag[0], task_frag
    assert "REQ-02" not in task_frag[0], task_frag


# ---------------------------------------------------------------------------
# T-P4-18 [D] G->G: E2E Docker gate deselects prior-stage test for CHANGED REQ while BASELINE still runs
# ---------------------------------------------------------------------------
def test_p4_18_docker_gate_changed_req_deselected_baseline_runs(tmp_path):
    if not (_has_image("df-runner:v1") and _has_image("python:3.12-alpine")):
        pytest.skip("gate Docker images not available")
    from test_gate_docker import _confirm, _commit, _extract_msg, _preturn as gd_preturn, _run_gate, _setup_repo as gd_setup_repo, _stamp_preflight, _stamp_test_preflight

    repo, state, cfg = gd_setup_repo(tmp_path)
    built_tags: set[str] = set()
    try:
        # Seed Stage 1 DONE with REQ-01 (old shape) and REQ-02 (unchanged baseline)
        _write(repo, "plan/stage-1/dispatch.md", "# Stage 1\n")
        _write(
            repo,
            "plan/stage-1/ledger.md",
            "INTERFACE: http\n"
            "HEALTH: /health\n"
            "REQUEST_LIMIT: none\n"
            "CONCURRENCY_LIMIT: none\n"
            'REQ-01 | NEW | Record v1 | GET /rec returns exact v1 keys | "r1"\n'
            'REQ-02 | NEW | Base flag | GET /base returns ok=1 | "r2"\n',
        )
        _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01,REQ-02 | Core | stage-1/app.py\n")
        st1 = {
            "schema": "df.plan/1.2",
            "stage": 1,
            "status": "DONE",
            "dispatch_author": "@human",
            "dispatch_tag": "D1",
            "interface": "http",
            "health": "/health",
            "request_limit": None,
            "concurrency_limit": None,
            "sla_probe_paths": [],
            "ui_paths": [],
            "current": "CRAFT",
            "baseline_reqs": [],
            "changed_reqs": [],
            "removed_reqs": [],
            "wo_order": ["WO-01"],
            "wo": {"WO-01": {"reqs": ["REQ-01", "REQ-02"], "status": "ACCEPTED", "restore": "last_accepted", "accepted_sha": None, "parent": None}},
        }
        _write(repo, "plan/stage-1/state.json", json.dumps(st1, indent=2) + "\n")
        _write(
            repo,
            "stage-1/app.py",
            "import json\nfrom http.server import BaseHTTPRequestHandler, HTTPServer\n"
            "class H(BaseHTTPRequestHandler):\n"
            "    def log_message(self, *a): return\n"
            "    def do_GET(self):\n"
            "        b = json.dumps({'status': 'ok', 'val': 10, 'ok': 1}).encode()\n"
            "        self.send_response(200); self.send_header('Content-Type', 'application/json'); "
            "self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)\n"
            "HTTPServer(('0.0.0.0', 8080), H).serve_forever()\n",
        )
        _write(repo, "stage-1/Dockerfile", 'FROM python:3.12-alpine\nCOPY app.py /app.py\nCMD ["python3", "/app.py"]\n')
        _write(
            repo,
            "verification/stage-1/test_s1.py",
            "import pytest\n\n"
            "@pytest.mark.req('REQ-01')\n"
            "def test_s1_req01_old_shape(http, base_url):\n"
            "    r = http.get(base_url + '/rec')\n"
            "    assert r.status_code == 200 and 'v2_extra' not in r.json()\n\n"
            "@pytest.mark.req('REQ-02')\n"
            "def test_s1_req02_baseline(http, base_url):\n"
            "    r = http.get(base_url + '/base')\n"
            "    assert r.status_code == 200 and r.json().get('ok') == 1\n",
        )
        _git(repo, state, "add", "-A")
        _git(repo, state, "commit", "-q", "-m", "OPERATOR: seed stage 1 done")

        # Open Stage 2 where REQ-01 is CHANGED (adds v2_extra), REQ-02 is BASELINE, REQ-03 is NEW
        gd_preturn(repo, state, cfg, "lead-architect", "@human", "m-s2", "Stage 2 adds v2_extra to /rec and adds /extra")
        _write(
            repo,
            "plan/stage-2/ledger.md",
            "INTERFACE: http\n"
            "HEALTH: /health\n"
            "REQUEST_LIMIT: none\n"
            "CONCURRENCY_LIMIT: none\n"
            'REQ-01 | CHANGED | Record v2 | GET /rec returns v2_extra=2 | "r1v2"\n'
            'REQ-02 | BASELINE | Base flag | GET /base returns ok=1 | "r2"\n'
            'REQ-03 | NEW | Extra | GET /extra returns tag=s2 | "r3"\n',
        )
        _write(repo, "plan/stage-2/wo.md", "WO-01 | REQ-01,REQ-03 | Stage 2 endpoints | stage-2/app.py\n")
        rc, out = _commit(repo, state, cfg, "lead-architect")
        assert rc == 0, out
        msg_wt = _extract_msg(out)
        _confirm(repo, state, cfg, "lead-architect", protocol.parse_header(msg_wt)["commit_sha"])

        # Verifier writes Stage 2 tests for REQ-01 (v2 shape) and REQ-03
        gd_preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt2", msg_wt)
        _write(
            repo,
            "verification/stage-2/test_s2.py",
            "import pytest\n\n"
            "@pytest.mark.req('REQ-01')\n"
            "def test_s2_req01_new_shape(http, base_url):\n"
            "    r = http.get(base_url + '/rec')\n"
            "    assert r.status_code == 200 and r.json().get('v2_extra') == 2\n\n"
            "@pytest.mark.req('REQ-03')\n"
            "def test_s2_req03_new(http, base_url):\n"
            "    r = http.get(base_url + '/extra')\n"
            "    assert r.status_code == 200 and r.json().get('tag') == 's2'\n",
        )
        _stamp_test_preflight(repo, state, 2)
        rc, out = _commit(repo, state, cfg, "gate-verifier")
        assert rc == 0, out
        msg_tr = _extract_msg(out)
        _confirm(repo, state, cfg, "gate-verifier", protocol.parse_header(msg_tr)["commit_sha"])

        # Lead auto-issues BUILD WO-01
        res_b = gd_preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-tr2", msg_tr)
        assert res_b["outcome"] == "SEND", res_b
        _confirm(repo, state, cfg, "lead-architect", res_b["commit"])

        # Builder writes Stage 2 service implementing v2_extra (which breaks Stage 1's old test_s1_req01_old_shape if run!)
        app_py = (
            "import json\n"
            "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
            "class H(BaseHTTPRequestHandler):\n"
            "    def log_message(self, *a): return\n"
            "    def do_GET(self):\n"
            "        if self.path == '/health':\n"
            "            body = json.dumps({'status': 'ok'}).encode()\n"
            "        elif self.path == '/rec':\n"
            "            body = json.dumps({'val': 10, 'v2_extra': 2}).encode()\n"
            "        elif self.path == '/base':\n"
            "            body = json.dumps({'ok': 1}).encode()\n"
            "        elif self.path == '/extra':\n"
            "            body = json.dumps({'tag': 's2'}).encode()\n"
            "        else:\n"
            "            self.send_response(404); self.end_headers(); return\n"
            "        self.send_response(200)\n"
            "        self.send_header('Content-Type', 'application/json')\n"
            "        self.send_header('Content-Length', str(len(body)))\n"
            "        self.end_headers()\n"
            "        self.wfile.write(body)\n"
            "HTTPServer(('0.0.0.0', 8080), H).serve_forever()\n"
        )
        gd_preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b2", res_b["message"])
        _write(repo, "stage-2/app.py", app_py)
        _write(repo, "stage-2/Dockerfile", 'FROM python:3.12-alpine\nCOPY app.py /app.py\nCMD ["python3", "/app.py"]\n')
        tree1 = _tree_sha(repo, "HEAD", "stage-1")
        built_tags.add(f"df-prev:{tree1[:12]}")
        built_tags.add(f"df-cand:{tree1[:16]}")
        tree2 = _stamp_preflight(repo, state, 2)
        built_tags.add(f"df-cand:{tree2[:16]}")
        rc, out = _commit(repo, state, cfg, "core-builder", "--action", "VERIFY")
        assert rc == 0, out
        msg_v = _extract_msg(out)
        _confirm(repo, state, cfg, "core-builder", protocol.parse_header(msg_v)["commit_sha"])

        # Verifier runs real Docker gate
        res_v = gd_preturn(repo, state, cfg, "gate-verifier", "@core-builder", "m-v2", msg_v)
        assert res_v["outcome"] == "WORK", res_v
        rc_g, out_g, receipt = _run_gate(repo, state, cfg)
        assert rc_g == 0, out_g
        assert receipt["verdict"] == "ACCEPT", (receipt, out_g)
        assert receipt["exit_codes"]["isolated_suite"] == 0, out_g
        # Verify exact execution: 3 tests ran (s1 BASELINE REQ-02 + s2 REQ-01 + s2 REQ-03) and 1 deselected (s1 CHANGED REQ-01)
        log_dir = os.path.join(state, "logs", "gate")
        gate_logs = [open(os.path.join(log_dir, fn), encoding="utf-8", errors="replace").read() for fn in os.listdir(log_dir)]
        joined_logs = "\n".join(gate_logs)
        assert "[isolated_suite PASS] total=3" in joined_logs, joined_logs
        assert receipt["metrics"].get("tests_total") == 3 or "[isolated_suite PASS] total=3" in joined_logs, receipt
    finally:
        for tag in built_tags:
            subprocess.run(["docker", "rmi", "-f", tag], capture_output=True)
