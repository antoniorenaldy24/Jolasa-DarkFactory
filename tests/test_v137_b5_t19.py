"""V1.3.7 Batch 5 Commit 1 (T19): B4 bench hardening (doc 29, K19.1-K19.6).

10 non-Docker items (8 R->G, 2 G->G: T19-01, T19-10); T19-D1 lives in test_v137_b5_docker.py.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))

from dfref import gitops  # noqa: E402
from dfref.atomic import read_json, write_json  # noqa: E402
from dfturn import bench, engine, protocol, scoreloop  # noqa: E402


def _load_mod(name: str, rel_path: str):
    full = os.path.join(REPO_ROOT, rel_path)
    spec = importlib.util.spec_from_file_location(name, full)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_bin_run(seat: str, repo: str, state: str, cfg: str):
    old = {k: os.environ.get(k) for k in ("DF_SEAT", "DF_REPO", "DF_STATE", "DF_CONFIG")}
    os.environ["DF_SEAT"] = seat
    os.environ["DF_REPO"] = repo
    os.environ["DF_STATE"] = state
    os.environ["DF_CONFIG"] = cfg
    try:
        loader = importlib.machinery.SourceFileLoader(
            f"df_bin_run_t19_{seat.replace('-', '_')}",
            os.path.join(REPO_ROOT, "bin", "run"),
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _write(base: str, rel: str, text: str) -> str:
    p = os.path.join(base, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


def _setup_stage1_repo(tmp_path, *, extra_headers: str = "", materials_field=None, write_bench_script: bool = True):
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo, exist_ok=True)
    os.makedirs(state, exist_ok=True)
    subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    subprocess.run(["git", "-C", repo, "config", "core.hooksPath", os.path.join(REPO_ROOT, ".githooks")], check=True)
    _write(repo, ".gitignore", "__pycache__/\n*.pyc\n")
    _write(repo, "plan/stage-1/dispatch.md", "Stage 1 spec\n")
    _write(
        repo,
        "plan/stage-1/ledger.md",
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        f"{extra_headers}"
        'REQ-01 | NEW | GET /health returns ok | GET /health 200 | "health"\n',
    )
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Core | stage-1/app.py\n")
    st = {
        "schema": "df.plan/1.2",
        "stage": 1,
        "status": "OPEN",
        "interface": "http",
        "health": "/health",
        "request_limit": None,
        "concurrency_limit": None,
        "sla_probe_paths": [],
        "ui_paths": ["/"],
        "current": "WO-01",
        "wo_order": ["WO-01"],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "restore": "last_accepted", "accepted_sha": None, "parent": None}},
        "baseline_reqs": [],
    }
    if materials_field is not None:
        st["materials"] = materials_field
    _write(repo, "plan/stage-1/state.json", json.dumps(st, indent=2) + "\n")
    _write(repo, "stage-1/Dockerfile", 'FROM python:3.12-alpine\nCOPY app.py /app.py\nCMD ["python3", "/app.py"]\n')
    _write(repo, "stage-1/app.py", "print('ok')\n")
    if write_bench_script:
        _write(repo, "stage-1/bench/run.py", "print('bench')\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed stage 1"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator"), DF_STATE=state, PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib")),
    )
    write_json(
        cfg,
        {
            "craft_review_enabled": True,
            "health_require_status_ok": False,
            "kickoff_roots": [],
            "allow_build_net": False,
            "bench_seeds": 3,
            "bench_timeout_s": 120,
        },
    )
    sha = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    return repo, state, cfg, sha


def _make_fake_docker(tmp_path):
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir(exist_ok=True)
    log_path = tmp_path / "docker_calls.jsonl"
    if log_path.exists():
        log_path.unlink()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "argv = sys.argv[1:]\n"
        'stdin_text = sys.stdin.read() if (argv[:1] == ["run"] and "-i" in argv) else ""\n'
        f"with open({str(log_path)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps({'argv': argv, 'stdin_len': len(stdin_text), 'has_probe': 'PROBE_HEALTH' in stdin_text}) + '\\n')\n"
        "if argv[:2] == ['image', 'inspect'] and '--format' in argv:\n"
        "    print('65532:65532')\n"
        "    sys.exit(0)\n"
        "if argv[:1] == ['run'] and 'python' in argv and '/bench/run.py' in argv:\n"
        "    out_host = None\n"
        "    seeds = []\n"
        "    for i, a in enumerate(argv):\n"
        "        if a == '-v' and i + 1 < len(argv) and ':/out' in argv[i + 1]:\n"
        "            out_host = argv[i + 1].split(':/out', 1)[0]\n"
        "        if a == '-e' and i + 1 < len(argv) and argv[i + 1].startswith('SEEDS='):\n"
        "            seeds = [int(x) for x in argv[i + 1].split('=', 1)[1].split(',')]\n"
        "    per = [{'seed': s, 'value': 10.0, 'broken': 0, 'late': 0} for s in seeds]\n"
        "    doc = {'value': 10.0, 'broken': 0, 'late': 0, 'seeds': len(seeds), 'per_seed': per}\n"
        "    if out_host:\n"
        "        open(os.path.join(out_host, 'score.json'), 'w', encoding='utf-8').write(json.dumps(doc))\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    os.chmod(fake_docker, 0o755)
    return fake_bin, log_path


def _run_bench(repo: str, state: str, cfg: str, fake_bin, allow_file: str, extra_env=None):
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("DF_"):
            env.pop(k, None)
    env.update(
        PATH=f"{fake_bin}:{env.get('PATH', '')}",
        DF_REPO=repo,
        DF_STATE=state,
        DF_CONFIG=cfg,
        DF_SEAT="core-builder",
        DF_BASE_IMAGES_FILE=allow_file,
        PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib"),
    )
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-B", os.path.join(REPO_ROOT, "bin", "bench"), "1"],
        capture_output=True,
        text=True,
        env=env,
        cwd=repo,
    )


def _read_calls(log_path) -> list[dict]:
    if not log_path.exists():
        return []
    return [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _preturn(repo: str, state: str, cfg: str, seat: str, sender: str, msg_id: str, body: str):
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
        [sys.executable, "-B", os.path.join(REPO_ROOT, "bin", "preturn-hook"), "--sender", sender, "--message-id", msg_id],
        input=body,
        text=True,
        capture_output=True,
        env=env,
        cwd=repo,
    )
    assert p.returncode == 0, p.stderr + p.stdout
    return json.loads(p.stdout)


# ---------------------------------------------------------------------------
# T19-01 .. T19-10
# ---------------------------------------------------------------------------

def test_t19_01_seed_bounds_and_ensure_seeds_validate(tmp_path):
    """T19-01 (G->G): SEED_MIN..SEED_MAX inside [1, COUNT_MAX]; ensure_seeds output validates in bench and b4 oracle."""
    oracle = _load_mod("bench_hardening_oracle", "tests/fixtures/b5/bench_hardening_oracle.py")
    b4_oracle = _load_mod("bench_output_oracle_t19", "tests/fixtures/b4/bench_output_oracle.py")

    assert bench.SEED_MIN == oracle.SEED_MIN == 100_000_000
    assert bench.SEED_MAX == oracle.SEED_MAX == 999_999_999
    assert bench.COUNT_MAX == oracle.COUNT_MAX == 10 ** 9
    assert 1 <= bench.SEED_MIN <= bench.SEED_MAX <= bench.COUNT_MAX

    state = str(tmp_path / "state")
    os.makedirs(state, exist_ok=True)
    seeds, sha = bench.ensure_seeds(state, 1, 5)
    assert len(seeds) == 5 and len(set(seeds)) == 5 and len(sha) == 64
    assert all(bench.SEED_MIN <= s <= bench.SEED_MAX for s in seeds)

    per = [{"seed": s, "value": 12.5, "broken": 0, "late": 0} for s in seeds]
    raw = json.dumps({"value": 12.5, "broken": 0, "late": 0, "seeds": len(seeds), "per_seed": per}).encode("utf-8")
    ok_b, res_b = bench.validate(raw, seeds, baseline=False)
    ok_o, res_o = b4_oracle.validate(raw, seeds, baseline=False)
    assert ok_b is True and ok_o is True and res_b == res_o


def test_t19_02_bench_symlinked_dir_refused_zero_docker_no_seeds(tmp_path):
    """T19-02 (R->G): stage-1/bench symlinked dir -> rc 1, INVALID_OUTPUT, bench symlink refused, 0 docker, no seed file."""
    oracle = _load_mod("bench_hardening_oracle", "tests/fixtures/b5/bench_hardening_oracle.py")
    repo, state, cfg, _ = _setup_stage1_repo(tmp_path / "run", write_bench_script=False)
    ext = tmp_path / "external_bench"
    _write(str(ext), "run.py", "print('ext')\n")
    os.symlink(str(ext), os.path.join(repo, "stage-1", "bench"))

    fake_bin, log_path = _make_fake_docker(tmp_path)
    allow_file = _write(str(tmp_path), "base-images.txt", "python:3.12-alpine\n")

    p = _run_bench(repo, state, cfg, fake_bin, allow_file)
    assert p.returncode == 1, p.stdout + p.stderr
    assert "BENCH: INVALID_OUTPUT" in p.stdout
    assert f"BENCH_REASON: {oracle.REFUSAL_REASON}" in p.stdout
    assert _read_calls(log_path) == []
    assert not os.path.exists(bench.seeds_path(state, 1))
    rec = read_json(os.path.join(state, "receipts", "1-bench.json"))
    assert rec and rec["status"] == "INVALID_OUTPUT" and rec["reason"] == oracle.REFUSAL_REASON


def test_t19_03_bench_nested_and_subdir_symlinks_refused_zero_docker(tmp_path):
    """T19-03 (R->G): bench/run.py symlink, nested file symlink, sub-directory symlink -> same refusal, 0 docker calls."""
    oracle = _load_mod("bench_hardening_oracle", "tests/fixtures/b5/bench_hardening_oracle.py")
    allow_file = _write(str(tmp_path), "base-images.txt", "python:3.12-alpine\n")
    ext_file = _write(str(tmp_path), "ext_run.py", "print('ext')\n")
    ext_dir = tmp_path / "ext_sub"
    _write(str(ext_dir), "data.txt", "x\n")

    for name in ("run_symlink", "nested_file_symlink", "subdir_symlink"):
        case_dir = tmp_path / name
        repo, state, cfg, _ = _setup_stage1_repo(case_dir, write_bench_script=(name != "run_symlink"))
        bdir = os.path.join(repo, "stage-1", "bench")
        os.makedirs(bdir, exist_ok=True)
        if name == "run_symlink":
            os.symlink(ext_file, os.path.join(bdir, "run.py"))
        elif name == "nested_file_symlink":
            os.makedirs(os.path.join(bdir, "lib"), exist_ok=True)
            os.symlink(ext_file, os.path.join(bdir, "lib", "helper.py"))
        else:
            os.symlink(str(ext_dir), os.path.join(bdir, "data"))

        fake_bin, log_path = _make_fake_docker(case_dir)
        p = _run_bench(repo, state, cfg, fake_bin, allow_file)
        assert p.returncode == 1, f"{name}: {p.stdout + p.stderr}"
        assert "BENCH: INVALID_OUTPUT" in p.stdout, name
        assert f"BENCH_REASON: {oracle.REFUSAL_REASON}" in p.stdout, name
        assert _read_calls(log_path) == [], f"{name}: docker called"
        assert not os.path.exists(bench.seeds_path(state, 1)), f"{name}: seed file created"


def test_t19_04_refusal_precedes_prereq1_and_prereq3(tmp_path):
    """T19-04 (R->G): refusal precedes prereq 1 (no run.py behind link) and prereq 3 (DF_BENCH_RUNNER_IMAGE empty)."""
    oracle = _load_mod("bench_hardening_oracle", "tests/fixtures/b5/bench_hardening_oracle.py")
    allow_file = _write(str(tmp_path), "base-images.txt", "python:3.12-alpine\n")

    # Case A: symlinked bench dir with NO run.py behind it, AND DF_BENCH_RUNNER_IMAGE=""
    repo_a, state_a, cfg_a, _ = _setup_stage1_repo(tmp_path / "case_a", write_bench_script=False)
    empty_ext = tmp_path / "empty_ext"
    empty_ext.mkdir()
    os.symlink(str(empty_ext), os.path.join(repo_a, "stage-1", "bench"))
    fake_bin_a, log_a = _make_fake_docker(tmp_path / "case_a")
    p_a = _run_bench(repo_a, state_a, cfg_a, fake_bin_a, allow_file, extra_env={"DF_BENCH_RUNNER_IMAGE": ""})
    assert p_a.returncode == 1, p_a.stdout + p_a.stderr
    assert "BENCH: INVALID_OUTPUT" in p_a.stdout
    assert f"BENCH_REASON: {oracle.REFUSAL_REASON}" in p_a.stdout
    assert _read_calls(log_a) == []
    assert not os.path.exists(bench.seeds_path(state_a, 1))
    rec_a = read_json(os.path.join(state_a, "receipts", "1-bench.json"))
    assert rec_a and rec_a["status"] == "INVALID_OUTPUT"

    # Case B: FIFO inside stage-1/bench with DF_BENCH_RUNNER_IMAGE="" and no run.py
    repo_b, state_b, cfg_b, _ = _setup_stage1_repo(tmp_path / "case_b", write_bench_script=False)
    bdir_b = os.path.join(repo_b, "stage-1", "bench")
    os.makedirs(bdir_b, exist_ok=True)
    os.mkfifo(os.path.join(bdir_b, "pipe_entry"))
    fake_bin_b, log_b = _make_fake_docker(tmp_path / "case_b")
    p_b = _run_bench(repo_b, state_b, cfg_b, fake_bin_b, allow_file, extra_env={"DF_BENCH_RUNNER_IMAGE": ""})
    assert p_b.returncode == 1, p_b.stdout + p_b.stderr
    assert "BENCH: INVALID_OUTPUT" in p_b.stdout
    assert f"BENCH_REASON: {oracle.REFUSAL_REASON}" in p_b.stdout
    assert _read_calls(log_b) == []
    assert not os.path.exists(bench.seeds_path(state_b, 1))
    rec_b = read_json(os.path.join(state_b, "receipts", "1-bench.json"))
    assert rec_b and rec_b["status"] == "INVALID_OUTPUT"


def test_t19_05_build_task_bench_line_exact_oracle_and_t17_parity(tmp_path):
    """T19-05 (R->G): BUILD TASK bench line == score_bench_line(1) (700 chars, Addendum 34-A); TASK minus materials+bench == T17 TASK."""
    oracle = _load_mod("bench_hardening_oracle", "tests/fixtures/b5/bench_hardening_oracle.py")
    r0, s0, c0, sha0 = _setup_stage1_repo(tmp_path / "none")
    m0 = protocol.format_message("@core-builder", 1, "WO-01", 1, sha0, "plan/stage-1/state.json", "BUILD", "NONE", ["Go"])
    out0 = _preturn(r0, s0, c0, "core-builder", "@lead-architect", "m-0", m0)["raw_output"]

    r1, s1, c1, sha1 = _setup_stage1_repo(
        tmp_path / "both",
        extra_headers="SCORE_OBJECTIVE: maximise mean score\nBASELINE_ENV: POLICY=start\n",
        materials_field={"files": 2, "sha256": "a" * 64},
    )
    m1 = protocol.format_message("@core-builder", 1, "WO-01", 1, sha1, "plan/stage-1/state.json", "BUILD", "NONE", ["Go"])
    out1 = _preturn(r1, s1, c1, "core-builder", "@lead-architect", "m-1", m1)["raw_output"]

    exp_line = oracle.score_bench_line(1)
    assert len(exp_line) == 700  # Addendum 34-A
    bench_lines = [l for l in out1.splitlines() if l.startswith("Score bench:")]
    mat_lines = [l for l in out1.splitlines() if "plan/stage-1/materials/" in l]
    assert bench_lines == [exp_line], f"got {bench_lines!r}"
    assert len(mat_lines) == 1
    assert "...[truncated;" not in out1
    stripped = "\n".join(l for l in out1.splitlines() if l not in (mat_lines[0], bench_lines[0]))
    assert stripped == out0


def test_t19_06_bin_run_bench_timeout_4800_and_b5_14(tmp_path):
    """T19-06 (R->G): bin/run allow_entry(['bin/bench','1'], None) == (4800, True) == BENCH_JOB_TIMEOUT_S; B5-14."""
    oracle = _load_mod("bench_hardening_oracle", "tests/fixtures/b5/bench_hardening_oracle.py")
    cases = json.loads(open(os.path.join(REPO_ROOT, "tests", "fixtures", "b5", "bin_run_b5_cases.json"), encoding="utf-8").read())
    b5_14 = [c for c in cases["cases"] if c["id"] == "B5-14"]
    assert len(b5_14) == 1

    state = str(tmp_path / "state")
    os.makedirs(state, exist_ok=True)
    cfg = os.path.join(REPO_ROOT, "host", "config.json")
    for seat in ("core-builder", "craft-reviewer"):
        mod = _load_bin_run(seat, REPO_ROOT, state, cfg)
        ae = mod.allow_entry(["bin/bench", "1"], None)
        assert ae is not None and ae[1:] == (oracle.BENCH_JOB_TIMEOUT_S, True), f"{seat}: {ae}"
        ae_pipe = mod.allow_entry(None, b5_14[0]["cmd"])
        assert ae_pipe is not None and ae_pipe[1:] == (4800, True)


def test_t19_07_corrupt_seed_file_error_rc4_no_traceback(tmp_path):
    """T19-07 (R->G): corrupt seed file -> rc 4, BENCH: ERROR, invalid seed file, receipt ERROR, no Traceback, only image inspect."""
    oracle = _load_mod("bench_hardening_oracle", "tests/fixtures/b5/bench_hardening_oracle.py")
    allow_file = _write(str(tmp_path), "base-images.txt", "python:3.12-alpine\n")

    corrupt_payloads = [
        ("bad_json", "{not valid json\n"),
        ("wrong_stage", json.dumps({"schema": "df.bench.seeds/1", "stage": 2, "seeds": [100000000, 200000000, 300000000]})),
        ("symlink_seed", None),
    ]
    for label, payload in corrupt_payloads:
        case_dir = tmp_path / label
        repo, state, cfg, _ = _setup_stage1_repo(case_dir)
        sp = bench.seeds_path(state, 1)
        os.makedirs(os.path.dirname(sp), exist_ok=True)
        if payload is None:
            target = _write(str(case_dir), "target_seed.json", json.dumps({"schema": "df.bench.seeds/1", "stage": 1, "seeds": [100000000, 200000000, 300000000]}))
            os.symlink(target, sp)
        else:
            open(sp, "w", encoding="utf-8").write(payload)

        fake_bin, log_path = _make_fake_docker(case_dir)
        p = _run_bench(repo, state, cfg, fake_bin, allow_file)
        assert p.returncode == 4, f"{label}: rc={p.returncode} out={p.stdout} err={p.stderr}"
        assert "BENCH: ERROR" in p.stdout, label
        assert f"BENCH_REASON: {oracle.SEED_ERROR_REASON}" in p.stdout, label
        assert "Traceback" not in p.stdout and "Traceback" not in p.stderr, label
        rec = read_json(os.path.join(state, "receipts", "1-bench.json"))
        assert rec and rec["status"] == "ERROR" and rec["reason"] == oracle.SEED_ERROR_REASON, label
        calls = _read_calls(log_path)
        assert len(calls) == 1 and calls[0]["argv"][:2] == ["image", "inspect"], f"{label}: {calls}"
        # Corrupt file must not be overwritten
        if payload is None:
            assert os.path.islink(sp)
        else:
            assert open(sp, encoding="utf-8").read() == payload


def test_t19_08_read_seeds_17_oracle_vectors(tmp_path):
    """T19-08 (R->G): bench.read_seeds(state, stage) is not None == bench_hardening_oracle SEED_VECTORS (17 vectors)."""
    oracle = _load_mod("bench_hardening_oracle", "tests/fixtures/b5/bench_hardening_oracle.py")
    assert len(oracle.SEED_VECTORS) == 17
    for vid, doc, stage, exp in oracle.SEED_VECTORS:
        st_dir = str(tmp_path / vid)
        sp = bench.seeds_path(st_dir, stage)
        os.makedirs(os.path.dirname(sp), exist_ok=True)
        with open(sp, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        got = bench.read_seeds(st_dir, stage) is not None
        assert got is exp, f"{vid}: read_seeds -> {got}, expected {exp} for {doc!r}"


def test_t19_09_bench_receipt_state_coercion_and_scoreloop_safety(tmp_path, monkeypatch):
    """T19-09 (R->G): _bench_receipt_state coerces invalid PASS values to INVALID_OUTPUT; scoreloop.decide never raises."""
    oracle = _load_mod("bench_hardening_oracle", "tests/fixtures/b5/bench_hardening_oracle.py")
    state = str(tmp_path / "state")
    os.makedirs(os.path.join(state, "receipts"), exist_ok=True)
    monkeypatch.setenv("DF_STATE", state)

    seeds, seeds_sha = bench.ensure_seeds(state, 1, 3)
    assert len(seeds) == 3
    tree = "a" * 40

    for vid, rec_in, (exp_st, exp_v) in oracle.RECEIPT_VECTORS:
        rec = {
            "schema": "df.bench/1",
            "stage": 1,
            "stage_tree": tree,
            "materials_sha256": None,
            "seeds_sha256": seeds_sha,
            **rec_in,
        }
        monkeypatch.setattr(bench, "load_master_receipt", lambda _sd, _st, _r=rec: _r)
        freshness, got_st, got_v = engine._bench_receipt_state(1, tree)
        assert freshness == "fresh", vid
        assert (got_st, got_v) == (exp_st, exp_v), f"{vid}: got {(got_st, got_v)!r}, expected {(exp_st, exp_v)!r}"
        # scoreloop.decide must never raise on any output of _bench_receipt_state
        for best in (None, 5.0):
            dec = scoreloop.decide(
                {
                    "event": "ACCEPTED",
                    "k": 1,
                    "cap": 3,
                    "bench_same": True,
                    "receipt": freshness,
                    "status": got_st,
                    "value": got_v,
                    "best_value": best,
                    "head_is_best": False,
                }
            )
            assert dec["next"] in ("CRAFT", "SCORE")


def test_t19_10_airgap_and_bench_probes_pass_dash_i_stdin(tmp_path):
    """T19-10 (G->G): airgap.sh phase-a and bin/bench both pass '-i' so a fake docker reading stdin only with -i receives the probe."""
    fake_bin, log_path = _make_fake_docker(tmp_path)
    airgap = os.path.join(REPO_ROOT, "bin", "lib", "airgap.sh")
    env_ag = dict(os.environ, PATH=f"{fake_bin}:{os.environ.get('PATH', '')}")
    r_ag = subprocess.run([airgap, "phase-a", "dummy-img", "http", "/health", "t19-10-rid", "5"], env=env_ag, capture_output=True, text=True)
    assert r_ag.returncode == 0, r_ag.stdout + r_ag.stderr
    ag_calls = _read_calls(log_path)
    ag_probes = [c for c in ag_calls if c["argv"][:1] == ["run"] and "PROBE_HEALTH=/health" in c["argv"]]
    assert len(ag_probes) == 1
    assert "-i" in ag_probes[0]["argv"] and ag_probes[0]["stdin_len"] > 0 and ag_probes[0]["has_probe"]

    # Also verify bin/bench readiness probe
    log_path.unlink()
    repo, state, cfg, _ = _setup_stage1_repo(tmp_path / "bench_run")
    allow_file = _write(str(tmp_path), "base-images.txt", "python:3.12-alpine\n")
    p = _run_bench(repo, state, cfg, fake_bin, allow_file)
    assert p.returncode == 0, p.stdout + p.stderr
    b_calls = _read_calls(log_path)
    b_probes = [c for c in b_calls if c["argv"][:1] == ["run"] and "PROBE_HEALTH=/health" in c["argv"]]
    assert len(b_probes) == 1
    assert "-i" in b_probes[0]["argv"] and b_probes[0]["stdin_len"] > 0 and b_probes[0]["has_probe"]
