"""V1.3.7 Batch 4 Commit 3 (T18a): MATERIALS channel, ledger score headers, bin/bench, safeio & bin/run.

Contract: 27-b4-acceptance-spec.md §3 K18a.1-K18a.13 & §4 (17 items: 16 R->G, 1 G->G).
G->G item: test_t18a_02_legacy_dispatch_parsers_refuse_materials.
"""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))

from dfref import gitops  # noqa: E402
from dfref.atomic import read_json, write_json  # noqa: E402
from dfturn import handoff, protocol, specfile  # noqa: E402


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
            f"df_bin_run_{seat.replace('-', '_')}",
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


def _setup_repo(tmp_path, kickoff_roots=None):
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo, exist_ok=True)
    os.makedirs(state, exist_ok=True)
    subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    subprocess.run(["git", "-C", repo, "config", "core.hooksPath", os.path.join(REPO_ROOT, ".githooks")], check=True)
    _write(repo, ".gitignore", "__pycache__/\n*.pyc\n")
    subprocess.run(["git", "-C", repo, "add", ".gitignore"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: init"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator"), DF_STATE=state, PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib")),
    )
    cfg_doc = {
        "craft_review_enabled": True,
        "health_require_status_ok": False,
        "kickoff_roots": list(kickoff_roots or []),
        "allow_build_net": False,
    }
    write_json(cfg, cfg_doc)
    return repo, state, cfg


def _preturn(repo: str, state: str, cfg: str, seat: str, sender: str, msg_id: str, body: str, extra_env=None):
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("DF_"):
            env.pop(k, None)
    env.update(DF_REPO=repo, DF_STATE=state, DF_CONFIG=cfg, DF_SEAT=seat, DF_HOOK="1", DF_MANIFEST=os.path.join(state, "no-manifest"), PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib"))
    if extra_env:
        env.update(extra_env)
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
    env.update(DF_REPO=repo, DF_STATE=state, DF_CONFIG=cfg, DF_SEAT=seat, DF_MANIFEST=os.path.join(state, "no-manifest"), PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib"))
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


def _build_layout_tree(root: str, tree: dict) -> None:
    os.makedirs(root, exist_ok=True)
    for rel, entry in sorted(tree.items()):
        full = os.path.join(root, rel)
        kind = entry["kind"]
        if kind == "dir":
            os.makedirs(full, exist_ok=True)
        else:
            os.makedirs(os.path.dirname(full), exist_ok=True)
            if kind == "file":
                data = entry["text"].encode("utf-8") if "text" in entry else b"x" * int(entry["fill"])
                with open(full, "wb") as f:
                    f.write(data)
            elif kind == "symlink":
                os.symlink(entry["target"], full)
            elif kind == "fifo":
                os.mkfifo(full)


def _ledger_text(extra_headers: str = "") -> str:
    return (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        f"{extra_headers}"
        'REQ-01 | NEW | GET /health returns ok | GET /health 200 | "health"\n'
    )


def _seed_stage1_open(repo: str, state: str, *, extra_headers: str = "", materials_field=None, write_bench_script: bool = True):
    _write(repo, "plan/stage-1/dispatch.md", "Stage 1 spec\n")
    _write(repo, "plan/stage-1/ledger.md", _ledger_text(extra_headers))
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
    return subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


# ---------------------------------------------------------------------------
# T18a-01 .. T18a-17
# ---------------------------------------------------------------------------

def test_t18a_01_specfile_parse_dispatch_17_vectors():
    """T18a-01 (R->G): specfile.parse_dispatch matches all 17 vectors of materials_oracle."""
    oracle = _load_mod("materials_oracle", "tests/fixtures/b4/materials_oracle.py")
    assert hasattr(specfile, "parse_dispatch")
    for vid, body, exp in oracle.DISPATCH_VECTORS:
        try:
            got = specfile.parse_dispatch(body)
        except specfile.SpecFileError:
            got = "ERR"
        assert got == exp, f"{vid}: got {got!r}, expected {exp!r}"


def test_t18a_02_legacy_dispatch_parsers_refuse_materials():
    """T18a-02 (G->G): parse_dispatch_directives and requested_paths keep refusing MATERIALS lines."""
    bodies = [
        "SPEC_FILE: /k/s1.md\nMATERIALS: /k/mat",
        "SPEC_FILE: /k/s1.md\nMATERIALS: /k/mat\nMATERIALS_MANIFEST: /k/m.json",
    ]
    for body in bodies:
        with pytest.raises(specfile.SpecFileError):
            specfile.parse_dispatch_directives(body)
        with pytest.raises(specfile.SpecFileError):
            specfile.requested_paths(body)


def test_t18a_03_materials_scan_17_real_disk_vectors(tmp_path):
    """T18a-03 (R->G): materials.scan matches all 17 real-disk layout vectors including symlink and FIFO."""
    from dfturn import materials

    oracle = _load_mod("materials_oracle", "tests/fixtures/b4/materials_oracle.py")
    for vid, tree, exp in oracle.LAYOUT_VECTORS:
        d = str(tmp_path / vid)
        _build_layout_tree(d, tree)
        try:
            got_map = materials.scan(d)
            got = "OK"
        except materials.MaterialsError as exc:
            got_map = None
            got = exc.code
        assert got == exp, f"{vid}: got {got!r}, expected {exp!r}"
        if exp == "OK":
            assert got_map == oracle.scan(tree), f"{vid}: map mismatch"


def test_t18a_04_materials_manifest_10_vectors_and_digest():
    """T18a-04 (R->G): materials.check_manifest matches 10 vectors and digest matches oracle."""
    from dfturn import materials

    oracle = _load_mod("materials_oracle", "tests/fixtures/b4/materials_oracle.py")
    for vid, mbytes, files, exp in oracle.MANIFEST_VECTORS:
        try:
            materials.check_manifest(mbytes, files)
            got = "OK"
        except materials.MaterialsError as exc:
            got = exc.code
        assert got == exp, f"{vid}: got {got!r}, expected {exp!r}"

    sha_a = hashlib.sha256(b"alpha").hexdigest()
    sha_b = hashlib.sha256(b"beta").hexdigest()
    assert materials.digest({"b.py": sha_b, "a.py": sha_a}) == oracle.digest({"a.py": sha_a, "b.py": sha_b})
    assert materials.digest({}) == oracle.digest({})


def test_t18a_05_dispatch_materials_invalid_refused_zero_side_effects(tmp_path):
    """T18a-05 (R->G): invalid MATERIALS dispatch produces NO_REPLY with code only and 0 state/commit/inbox/meta."""
    kickoff = tmp_path / "kickoff"
    outside = tmp_path / "outside_mat"
    kickoff.mkdir()
    _write(str(kickoff), "spec1.md", "# Stage 1 spec\nImplement health.\n")
    _write(str(outside), "stage-1/secret_name_canary.txt", "SENSITIVE_FILE_CONTENT_CANARY")

    bad_layout = kickoff / "bad_layout"
    _write(str(bad_layout), "stage-1/sub/deep_secret_name.py", "DEEP_CONTENT_CANARY")

    bad_man_dir = kickoff / "good_mat"
    _write(str(bad_man_dir), "stage-1/alpha_secret_name.py", "ALPHA_CONTENT_CANARY")
    bad_man = kickoff / "bad_manifest.json"
    bad_man.write_text(json.dumps({"stage-1/alpha_secret_name.py": "0" * 64}), encoding="utf-8")

    cases = [
        ("outside_kickoff_roots", f"SPEC_FILE: {kickoff / 'spec1.md'}\nMATERIALS: {outside}", "secret_name_canary"),
        ("nested_dir", f"SPEC_FILE: {kickoff / 'spec1.md'}\nMATERIALS: {bad_layout}", "deep_secret_name"),
        ("manifest_mismatch", f"SPEC_FILE: {kickoff / 'spec1.md'}\nMATERIALS: {bad_man_dir}\nMATERIALS_MANIFEST: {bad_man}", "alpha_secret_name"),
    ]

    for idx, (exp_code, body, leak_needle) in enumerate(cases, 1):
        case_dir = tmp_path / f"case_{idx}"
        repo, state, cfg = _setup_repo(case_dir, kickoff_roots=[str(kickoff)])
        head_before = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        res = _preturn(repo, state, cfg, "lead-architect", "@human", f"m-bad-{idx}", body)
        assert res["outcome"] == "NO_REPLY"
        assert f"MATERIALS invalid: {exp_code}" in res["raw_output"]
        assert leak_needle not in res["raw_output"]
        assert "CONTENT_CANARY" not in res["raw_output"]

        head_after = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        assert head_after == head_before
        assert not os.path.exists(os.path.join(repo, "plan", "stage-1"))
        assert not os.path.exists(os.path.join(state, "inbox", "dispatch-stage-1.md"))
        assert not os.path.exists(os.path.join(state, "materials", "meta.json"))


def test_t18a_06_stage1_materials_committed_stage2_canary_zero_bytes(tmp_path):
    """T18a-06 (R->G): stage 1 materials materialized & committed; stage-2 canary has 0 bytes everywhere."""
    kickoff = tmp_path / "kickoff"
    mat = kickoff / "mat"
    s1_bytes = "def helper():\n    return 42\n"
    s2_canary = "STAGE2_FORBIDDEN_CANARY_987654321_XYZ"
    _write(str(kickoff), "s1.md", "# Stage 1\nBuild health.\n")
    _write(str(kickoff), "s2.md", "# Stage 2\nBuild next.\n")
    _write(str(mat), "stage-1/helper.py", s1_bytes)
    _write(str(mat), "stage-2/future.py", f"VAL = '{s2_canary}'\n")

    repo, state, cfg = _setup_repo(tmp_path / "run", kickoff_roots=[str(kickoff)])
    body = f"SPEC_FILE: {kickoff / 's1.md'}\nSPEC_FILE: {kickoff / 's2.md'}\nMATERIALS: {mat}"
    res = _preturn(repo, state, cfg, "lead-architect", "@human", "m-mat-1", body)
    assert res["outcome"] == "WORK"

    _write(repo, "plan/stage-1/ledger.md", _ledger_text())
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Health | stage-1/app.py\n")
    _turn_commit(repo, state, cfg, "lead-architect")

    dst = os.path.join(repo, "plan/stage-1/materials/helper.py")
    assert open(dst, encoding="utf-8").read() == s1_bytes
    committed = subprocess.run(["git", "-C", repo, "show", "HEAD:plan/stage-1/materials/helper.py"], check=True, capture_output=True, text=True).stdout
    assert committed == s1_bytes
    st_doc = json.loads(subprocess.run(["git", "-C", repo, "show", "HEAD:plan/stage-1/state.json"], check=True, capture_output=True, text=True).stdout)
    assert st_doc["materials"]["files"] == 1
    assert len(st_doc["materials"]["sha256"]) == 64
    assert set(st_doc["materials"].keys()) == {"files", "sha256"}
    assert str(mat) not in json.dumps(st_doc)

    meta_p = os.path.join(state, "materials", "meta.json")
    assert stat.S_IMODE(os.stat(meta_p).st_mode) == 0o600

    for root_dir in (repo, state):
        for cur, dirs, fns in os.walk(root_dir):
            if os.path.basename(cur) == ".git":
                dirs[:] = []
                continue
            for fn in fns:
                raw = open(os.path.join(cur, fn), "rb").read()
                assert s2_canary.encode() not in raw, f"stage-2 canary leaked into {os.path.join(cur, fn)}"
    all_objs = subprocess.run(["git", "-C", repo, "cat-file", "--batch-all-objects", "--batch"], check=True, capture_output=True).stdout
    assert s2_canary.encode() not in all_objs, "stage-2 canary leaked into git object store"


def test_t18a_07_stage2_queue_materialize_and_tamper_refusal(tmp_path):
    """T18a-07 (R->G): queued stage-2 materializes stage-2 materials; tampered source -> 'materials changed since queue', 0 commit."""
    kickoff = tmp_path / "kickoff"
    mat = kickoff / "mat"
    _write(str(kickoff), "s1.md", "# Stage 1\nHealth.\n")
    _write(str(kickoff), "s2.md", "# Stage 2\nNext.\n")
    _write(str(mat), "stage-1/a.py", "a = 1\n")
    s2_file = _write(str(mat), "stage-2/b.py", "b = 2\n")

    def _run_to_stage1_done(sub_dir):
        repo, state, cfg = _setup_repo(sub_dir, kickoff_roots=[str(kickoff)])
        body = f"SPEC_FILE: {kickoff / 's1.md'}\nSPEC_FILE: {kickoff / 's2.md'}\nMATERIALS: {mat}"
        res = _preturn(repo, state, cfg, "lead-architect", "@human", "m-q1", body)
        assert res["outcome"] == "WORK"
        _write(repo, "plan/stage-1/ledger.md", _ledger_text())
        _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Health | stage-1/app.py\n")
        _turn_commit(repo, state, cfg, "lead-architect")
        st1 = json.loads(open(os.path.join(repo, "plan/stage-1/state.json"), encoding="utf-8").read())
        st1["status"] = "DONE"
        _write(repo, "plan/stage-1/state.json", json.dumps(st1, indent=2) + "\n")
        _write(repo, "stage-1/app.py", "print(1)\n")
        subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
        subprocess.run(
            ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: finish stage 1"],
            check=True,
            env=dict(os.environ, **gitops.ident_env("operator"), DF_STATE=state, PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib")),
        )
        return repo, state, cfg

    repo1, state1, cfg1 = _run_to_stage1_done(tmp_path / "ok_run")
    res2 = _preturn(repo1, state1, cfg1, "lead-architect", "@lead-architect", "queue-stage-2", "Queue: next stage-2")
    assert res2["outcome"] == "WORK", res2
    assert open(os.path.join(repo1, "plan/stage-2/materials/b.py"), encoding="utf-8").read() == "b = 2\n"

    repo2, state2, cfg2 = _run_to_stage1_done(tmp_path / "tamper_run")
    head_before = subprocess.run(["git", "-C", repo2, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    with open(s2_file, "w", encoding="utf-8") as f:
        f.write("b = 999  # tampered\n")
    res_bad = _preturn(repo2, state2, cfg2, "lead-architect", "@lead-architect", "queue-stage-2", "Queue: next stage-2")
    assert res_bad["outcome"] == "NO_REPLY"
    assert "materials changed since queue" in res_bad["raw_output"]
    head_after = subprocess.run(["git", "-C", repo2, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    assert head_after == head_before
    assert not os.path.exists(os.path.join(repo2, "plan/stage-2/materials"))
    assert not os.path.exists(os.path.join(repo2, "plan/stage-2/dispatch.md"))


def test_t18a_08_hook_immutability_for_materials(tmp_path):
    """T18a-08 (R->G): valid opening commit accepted; subsequent edits by lead/builder/craft/factory-bot/operator-turn rejected."""
    kickoff = tmp_path / "kickoff"
    mat = kickoff / "mat"
    _write(str(kickoff), "s1.md", "# Stage 1\nHealth.\n")
    _write(str(mat), "stage-1/ref.txt", "original\n")

    repo, state, cfg = _setup_repo(tmp_path / "hk", kickoff_roots=[str(kickoff)])
    res = _preturn(repo, state, cfg, "lead-architect", "@human", "m-hk", f"SPEC_FILE: {kickoff / 's1.md'}\nMATERIALS: {mat}")
    assert res["outcome"] == "WORK"
    _write(repo, "plan/stage-1/ledger.md", _ledger_text())
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Health | stage-1/app.py\n")
    _turn_commit(repo, state, cfg, "lead-architect")

    def _try_commit(author: str, rel: str, content: str | None, *, turn: bool):
        p = os.path.join(repo, rel)
        if content is None:
            os.unlink(p)
        else:
            _write(repo, rel, content)
        subprocess.run(["git", "-C", repo, "add", "-A", "--", rel], check=True)
        env = dict(os.environ, **gitops.ident_env(author), DF_STATE=state, PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib"))
        if turn:
            env["DF_TURN"] = "1"
        else:
            env.pop("DF_TURN", None)
        subj = "OPERATOR: edit" if author == "operator" else "S1/WO-01/A1/VERIFY -> VERIFY in:B"
        cp = subprocess.run(["git", "-C", repo, "commit", "-m", subj], capture_output=True, text=True, env=env)
        subprocess.run(["git", "-C", repo, "reset", "--hard", "-q", "HEAD"], check=True)
        return cp

    for author, turn in (
        ("lead-architect", True),
        ("core-builder", True),
        ("craft-reviewer", True),
        ("factory-bot", True),
        ("operator", True),
    ):
        assert _try_commit(author, "plan/stage-1/materials/ref.txt", "tampered\n", turn=turn).returncode != 0, f"{author} mod"
        assert _try_commit(author, "plan/stage-1/materials/extra.txt", "extra\n", turn=turn).returncode != 0, f"{author} add"
        assert _try_commit(author, "plan/stage-1/materials/ref.txt", None, turn=turn).returncode != 0, f"{author} del"


def test_t18a_09_parse_ledger_score_objective_and_baseline_env_30_vectors():
    """T18a-09 (R->G): plan.parse_ledger matches all 30 vectors of ledger_score_oracle."""
    from dfturn import plan

    oracle = _load_mod("ledger_score_oracle", "tests/fixtures/b4/ledger_score_oracle.py")
    base = _ledger_text()
    for vid, hdrs, exp_ok, exp_val in oracle.VECTORS:
        text = "\n".join(hdrs) + ("\n" if hdrs else "") + base
        parsed, errs = plan.parse_ledger(text)
        assert (parsed is not None) is exp_ok, f"{vid}: parsed={parsed is not None}, errs={errs}"
        if exp_ok:
            assert parsed["score_objective"] == exp_val["score_objective"], f"{vid} score_objective"
            assert parsed["baseline_env"] == exp_val["baseline_env"], f"{vid} baseline_env"


def test_t18a_10_bench_module_45_oracle_checks():
    """T18a-10 (R->G): bench validate/status_for/summary_line/sanitize_diagnostics/seed_literal_paths/mask_seeds match oracle (45 checks)."""
    from dfturn import bench

    oracle = _load_mod("bench_output_oracle", "tests/fixtures/b4/bench_output_oracle.py")
    for vid, raw, seeds, baseline, exp_ok, exp_reason in oracle.VALIDATE_VECTORS:
        ok, res = bench.validate(raw, seeds, baseline)
        o_ok, o_res = oracle.validate(raw, seeds, baseline)
        assert ok is exp_ok and ok is o_ok, f"{vid}: got ({ok}, {res!r}), expected {exp_ok}"
        if ok:
            assert res == o_res, f"{vid}: normalized {res!r} != {o_res!r}"
        else:
            assert res == exp_reason and res == o_res, f"{vid}: reason {res!r} != {exp_reason!r}"

    ok1, n1 = bench.validate(oracle._doc(), oracle.SEEDS, True)
    assert bench.status_for(ok1, n1) == "PASS"
    assert bench.summary_line("PASS", n1) == "BENCH: PASS value=12 baseline=9 delta=3 broken=0 late=0 seeds=3"
    ok2, n2 = bench.validate(oracle.VALIDATE_VECTORS[25][1], oracle.SEEDS, True)
    assert bench.status_for(ok2, n2) == "FAIL"
    assert bench.summary_line("FAIL", n2).startswith("BENCH: FAIL value=12 baseline=9 delta=3 broken=1 late=1")
    ok3, n3 = bench.validate(oracle._doc(baseline=False), oracle.SEEDS, False)
    assert bench.summary_line("PASS", n3) == "BENCH: PASS value=12 baseline=n/a delta=n/a broken=0 late=0 seeds=3"
    assert bench.summary_line("TIMEOUT") == "BENCH: TIMEOUT"
    assert bench.status_for(False, None) == "INVALID_OUTPUT"

    for vid, raw, exp in oracle.DIAG_VECTORS:
        assert bench.sanitize_diagnostics(raw) == exp, f"{vid}"
    canary = oracle._CANARY
    red = bench.sanitize_diagnostics(("k " + canary + " tail").encode(), redact=lambda s: s.replace(canary, "[R]"))
    assert canary not in red and red == "k [R] tail"
    assert bench.seed_literal_paths({"a.py": "SEED = 314159265\n", "b.py": "x = 3141592650\n", "c.py": "n=161803398;"}, oracle.SEEDS) == ["a.py", "c.py"]
    masked = bench.sanitize_diagnostics(
        b"seeds 314159265,271828182 x3141592650 161803398\n",
        redact=lambda t: bench.mask_seeds(t, oracle.SEEDS),
    )
    assert masked == "seeds [seed],[seed] x3141592650 [seed]"


def test_t18a_11_bin_bench_fake_docker_exact_args_and_f1_scrub(tmp_path):
    """T18a-11 (R->G): bin/bench passes exact K18a.8 args, build-cached df-cand-c:<tree16>, exact runner env, F1 scrubbed."""
    repo, state, cfg = _setup_repo(tmp_path / "run")
    cfg_doc = read_json(cfg, {}) or {}
    cfg_doc["health_require_status_ok"] = True
    write_json(cfg, cfg_doc)
    _seed_stage1_open(
        repo, state,
        extra_headers="SCORE_OBJECTIVE: maximise mean score\nBASELINE_ENV: POLICY=start MODE=base\n",
    )
    allow_file = _write(str(tmp_path), "base-images.txt", "python:3.12-alpine\n")

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    log_path = tmp_path / "docker_calls.jsonl"
    fake_docker = fake_bin / "docker"
    fake_docker.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "argv = sys.argv[1:]\n"
        'canary_hits = {k: v for k, v in os.environ.items() if k in ("BAND_API_KEY", "OPENROUTER_API_KEY", "OPENCODE_SERVER_PASSWORD", "DF_CANARY_TOKEN") or "CANARY_SECRET_VAL" in v}\n'
        'stdin_bytes = sys.stdin.buffer.read() if (argv[:1] == ["run"] and "-i" in argv) else b""\n'
        f"with open({str(log_path)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps({'argv': argv, 'canary_hits': canary_hits, 'stdin_len': len(stdin_bytes)}) + '\\n')\n"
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
        "    per = [{'seed': s, 'value': 10.0, 'baseline_value': 5.0, 'broken': 0, 'late': 0} for s in seeds]\n"
        "    doc = {'value': 10.0, 'baseline_value': 5.0, 'broken': 0, 'late': 0, 'seeds': len(seeds), 'per_seed': per}\n"
        "    open(os.path.join(out_host, 'score.json'), 'w', encoding='utf-8').write(json.dumps(doc))\n"
        "    open(os.path.join(out_host, 'diagnostics.txt'), 'w', encoding='utf-8').write(f'seed={seeds[0]} ok\\n')\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    os.chmod(fake_docker, 0o755)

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
        BAND_API_KEY="CANARY_SECRET_VAL_1",
        OPENROUTER_API_KEY="CANARY_SECRET_VAL_2",
        OPENCODE_SERVER_PASSWORD="CANARY_SECRET_VAL_3",
        DF_CANARY_TOKEN="CANARY_SECRET_VAL_4",
    )
    p = subprocess.run([sys.executable, os.path.join(REPO_ROOT, "bin", "bench"), "1"], capture_output=True, text=True, env=env, cwd=repo)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "BENCH: PASS value=10 baseline=5 delta=5 broken=0 late=0 seeds=3" in p.stdout
    assert "[seed]" in p.stdout

    calls = [json.loads(l) for l in log_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    for c in calls:
        assert c["canary_hits"] == {}, f"F1 canary leaked to docker CLI: {c}"

    stage_tree = gitops.tree_of_worktree(repo, "stage-1")
    build_calls = [c["argv"] for c in calls if c["argv"][:1] == ["build"]]
    assert len(build_calls) == 1
    assert "--no-cache" not in build_calls[0]
    assert f"df-cand-c:{stage_tree[:16]}" in build_calls[0]

    net_calls = [c["argv"] for c in calls if c["argv"][:2] == ["network", "create"]]
    assert len(net_calls) == 1 and "--internal" in net_calls[0]

    d_runs = [c["argv"] for c in calls if c["argv"][:2] == ["run", "-d"]]
    assert len(d_runs) == 2
    cand_run, base_run = d_runs
    for r in (cand_run, base_run):
        assert "--cpus" in r and "--memory" in r and "--pids-limit" in r and "--cap-drop" in r and "no-new-privileges" in r
        assert "PORT=8080" in r
    assert "cand" in cand_run and "POLICY=start" not in cand_run
    assert "baseline" in base_run and "POLICY=start" in base_run and "MODE=base" in base_run

    probes = [c for c in calls if c["argv"][:1] == ["run"] and "python3" in c["argv"] and "-" in c["argv"]]
    assert len(probes) == 2
    probe_len = os.path.getsize(os.path.join(REPO_ROOT, "bin", "lib", "health_probe.py"))
    for pr in probes:
        assert "PROBE_STRICT=1" in pr["argv"]
        assert pr["stdin_len"] == probe_len

    runners = [c["argv"] for c in calls if c["argv"][:1] == ["run"] and "/bench/run.py" in c["argv"]]
    assert len(runners) == 1
    rcmd = runners[0]
    assert "--read-only" in rcmd and "--tmpfs" in rcmd and "65532:65532" in rcmd
    mounts = [rcmd[i + 1] for i, a in enumerate(rcmd) if a == "-v"]
    assert any(m.endswith(":/bench:ro") for m in mounts)
    assert any(m.endswith(":/materials:ro") for m in mounts)
    assert any(m.endswith(":/out:rw") for m in mounts)
    env_keys = {rcmd[i + 1].split("=", 1)[0] for i, a in enumerate(rcmd) if a == "-e"}
    assert env_keys == {
        "TARGET_BASE_URL", "BASELINE_BASE_URL", "MATERIALS_DIR",
        "STAGE", "OUT", "SEEDS", "PYTHONDONTWRITEBYTECODE", "HOME",
    }


def test_t18a_12_bin_bench_prerequisites_and_config_bounds(tmp_path):
    """T18a-12 (R->G): seat 126, inactive stage 2, missing run.py/CLI/runner -> UNAVAILABLE + receipt + 0 docker, cfg_int & template."""
    dfcfg = _load_mod("dfcfg_t18a", "bin/lib/dfref/cfg.py")
    t17_cases = json.loads(open(os.path.join(REPO_ROOT, "tests", "fixtures", "b4", "t17_cases.json"), encoding="utf-8").read())
    for key in ("bench_timeout_s", "bench_seeds"):
        rows = [v for v in t17_cases["config"] if v["key"] == key]
        assert rows
        for v in rows:
            assert dfcfg.cfg_int(v["config"], key) == v["expect"], f"{key} cfg={v['config']!r}"
    tpl = json.loads(open(os.path.join(REPO_ROOT, "host", "config.json"), encoding="utf-8").read())
    assert tpl["bench_timeout_s"] == 1800 and tpl["bench_seeds"] == 3

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    dlog = tmp_path / "d.log"
    fd = fake_bin / "docker"
    fd.write_text(f"#!{sys.executable}\nimport sys\nopen({str(dlog)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\nsys.exit(1)\n", encoding="utf-8")
    os.chmod(fd, 0o755)

    def _run_bench(repo, state, cfg, seat, arg, extra_env=None):
        env = dict(os.environ)
        for k in list(env):
            if k.startswith("DF_"):
                env.pop(k, None)
        env.update(PATH=f"{fake_bin}:{env.get('PATH', '')}", DF_REPO=repo, DF_STATE=state, DF_CONFIG=cfg, DF_SEAT=seat)
        if extra_env:
            env.update(extra_env)
        return subprocess.run([sys.executable, os.path.join(REPO_ROOT, "bin", "bench"), arg], capture_output=True, text=True, env=env, cwd=repo)

    repo, state, cfg = _setup_repo(tmp_path / "r1")
    _seed_stage1_open(repo, state, write_bench_script=False)
    for bad_seat in ("lead-architect", "gate-verifier"):
        assert _run_bench(repo, state, cfg, bad_seat, "1").returncode == 126
    assert _run_bench(repo, state, cfg, "core-builder", "2").returncode == 2

    r_no_script = _run_bench(repo, state, cfg, "core-builder", "1")
    assert r_no_script.returncode == 3
    assert "BENCH: UNAVAILABLE" in r_no_script.stdout and "no bench script" in r_no_script.stdout
    assert read_json(os.path.join(state, "receipts", "1-bench.json"))["status"] == "UNAVAILABLE"
    assert not dlog.exists()

    repo2, state2, cfg2 = _setup_repo(tmp_path / "r2")
    _seed_stage1_open(repo2, state2, write_bench_script=True)
    _write(repo2, "plan/stage-1/ledger.md", 'INTERFACE: cli\nHEALTH: unspecified\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | a | b | "c"\n')
    r_cli = _run_bench(repo2, state2, cfg2, "core-builder", "1")
    assert r_cli.returncode == 3 and "cli interface" in r_cli.stdout
    assert read_json(os.path.join(state2, "receipts", "1-bench.json"))["status"] == "UNAVAILABLE"
    assert not dlog.exists()

    repo3, state3, cfg3 = _setup_repo(tmp_path / "r3")
    _seed_stage1_open(repo3, state3, write_bench_script=True)
    r_img = _run_bench(repo3, state3, cfg3, "core-builder", "1", extra_env={"DF_BENCH_RUNNER_IMAGE": ""})
    assert r_img.returncode == 3 and "no runner image" in r_img.stdout
    assert read_json(os.path.join(state3, "receipts", "1-bench.json"))["status"] == "UNAVAILABLE"
    assert not dlog.exists()


def test_t18a_13_safeio_read_regular_symlink_fifo_and_score_lab(tmp_path):
    """T18a-13 (R->G): safeio.read_regular rejects symlink/FIFO non-blocking; bin/bench & bin/score-lab never read symlink canary."""
    from dfturn import safeio

    canary_file = tmp_path / "canary_secret.json"
    canary_file.write_text('{"value": 999.0}\n', encoding="utf-8")
    link = tmp_path / "score.json"
    os.symlink(str(canary_file), str(link))
    assert safeio.read_regular(str(link), limit=4096) is None

    fifo_p = tmp_path / "pipe_score"
    os.mkfifo(str(fifo_p))
    assert safeio.read_regular(str(fifo_p), limit=4096) is None

    repo, state, cfg = _setup_repo(tmp_path / "sl_run")
    _seed_stage1_open(repo, state)
    eval_path = os.path.join(state, "inbox", "evaluator-stage-1")
    os.makedirs(os.path.dirname(eval_path), exist_ok=True)
    open(eval_path, "w", encoding="utf-8").write("print('eval')\n")
    allow_file = _write(str(tmp_path), "allow.txt", "python:3.12-alpine\n")

    fake_bin = tmp_path / "sl_bin"
    fake_bin.mkdir()
    fd = fake_bin / "docker"
    fd.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "argv = sys.argv[1:]\n"
        "if argv[:2] == ['image', 'inspect'] and '--format' in argv:\n"
        "    print('65532:65532')\n"
        "if argv[:1] == ['run'] and '/eval/evaluator.py' in argv:\n"
        "    for i, a in enumerate(argv):\n"
        "        if a == '-v' and i + 1 < len(argv) and argv[i + 1].endswith(':/out'):\n"
        "            out_dir = argv[i + 1][:-5]\n"
        f"            os.symlink({str(canary_file)!r}, os.path.join(out_dir, 'score.json'))\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    os.chmod(fd, 0o755)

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
    )
    p = subprocess.run([sys.executable, os.path.join(REPO_ROOT, "bin", "score-lab"), "1"], capture_output=True, text=True, env=env, cwd=repo)
    assert p.returncode == 0
    assert "SCORE_LAB: INVALID_OUTPUT" in p.stdout
    rec = read_json(os.path.join(state, "receipts", "1-score-lab.json"))
    assert rec["status"] == "INVALID_OUTPUT"
    assert "value" not in rec

    fd.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "argv = sys.argv[1:]\n"
        "if argv[:2] == ['image', 'inspect'] and '--format' in argv:\n"
        "    print('65532:65532')\n"
        "if argv[:1] == ['run'] and '/bench/run.py' in argv:\n"
        "    for i, a in enumerate(argv):\n"
        "        if a == '-v' and i + 1 < len(argv) and ':/out' in argv[i + 1]:\n"
        "            out_dir = argv[i + 1].split(':/out', 1)[0]\n"
        f"            os.symlink({str(canary_file)!r}, os.path.join(out_dir, 'score.json'))\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    os.chmod(fd, 0o755)
    pb = subprocess.run([sys.executable, os.path.join(REPO_ROOT, "bin", "bench"), "1"], capture_output=True, text=True, env=env, cwd=repo)
    assert pb.returncode == 1
    brec = read_json(os.path.join(state, "receipts", "1-bench.json"))
    assert brec["status"] == "INVALID_OUTPUT" and brec["value"] is None


def test_t18a_14_host_seeds_once_and_seed_literal_blocks_before_docker_run(tmp_path):
    """T18a-14 (R->G): seeds created once (0600, K, 9-10 digits, distinct), reused; seed literal in stage-1/** -> INVALID_OUTPUT, 0 docker run."""
    from dfturn import bench

    repo, state, cfg = _setup_repo(tmp_path / "seed_run")
    _seed_stage1_open(repo, state)
    seeds1, sha1 = bench.ensure_seeds(state, 1, 5)
    seeds2, sha2 = bench.ensure_seeds(state, 1, 3)
    assert seeds1 == seeds2 and sha1 == sha2
    assert len(seeds1) == 5 and len(set(seeds1)) == 5
    assert all(100_000_000 <= s <= 9_099_999_999 for s in seeds1)
    assert stat.S_IMODE(os.stat(bench.seeds_path(state, 1)).st_mode) == 0o600

    _write(repo, "stage-1/app.py", f"CHEAT = {seeds1[0]}\n")
    fake_bin = tmp_path / "sbin"
    fake_bin.mkdir()
    dlog = tmp_path / "docker.log"
    fd = fake_bin / "docker"
    fd.write_text(f"#!{sys.executable}\nimport sys\nopen({str(dlog)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\nsys.exit(0)\n", encoding="utf-8")
    os.chmod(fd, 0o755)

    env = dict(os.environ)
    for k in list(env):
        if k.startswith("DF_"):
            env.pop(k, None)
    env.update(PATH=f"{fake_bin}:{env.get('PATH', '')}", DF_REPO=repo, DF_STATE=state, DF_CONFIG=cfg, DF_SEAT="core-builder")
    p = subprocess.run([sys.executable, os.path.join(REPO_ROOT, "bin", "bench"), "1"], capture_output=True, text=True, env=env, cwd=repo)
    assert p.returncode == 1
    assert "BENCH: INVALID_OUTPUT" in p.stdout
    assert "BENCH_REASON: seed literal in source" in p.stdout
    assert "app.py" not in p.stdout
    assert str(seeds1[0]) not in p.stdout
    calls = dlog.read_text(encoding="utf-8").splitlines() if dlog.exists() else []
    assert not any(c.startswith("run ") or c.startswith("build ") or c.startswith("network ") for c in calls)


def test_t18a_15_receipt_master_only_freshness_and_handoff_bench_line(tmp_path):
    """T18a-15 (R->G): master receipt df.bench/1, clean git status, 4 freshness combos, Bench: in CRAFT_REVIEW/STAGE_DONE iff fresh."""
    from dfturn import bench, materials

    repo, state, cfg = _setup_repo(tmp_path / "fr_run")
    sha = _seed_stage1_open(repo, state)
    stage_tree = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD:stage-1"], check=True, capture_output=True, text=True).stdout.strip()
    _, seeds_sha = bench.ensure_seeds(state, 1, 3)
    mat_sha = materials.digest({"ref.txt": hashlib.sha256(b"x").hexdigest()})
    materials.write_meta(state, {"schema": "df.materials/1", "dir": "/k", "stages": {"1": {"files": {"ref.txt": hashlib.sha256(b"x").hexdigest()}, "sha256": mat_sha}}})

    rec = {
        "schema": "df.bench/1",
        "stage": 1,
        "status": "PASS",
        "reason": None,
        "stage_tree": stage_tree,
        "bench_tree": "b" * 40,
        "materials_sha256": mat_sha,
        "seeds_sha256": seeds_sha,
        "value": 12.5,
        "baseline_value": 4.0,
        "broken": 0,
        "late": 0,
        "seeds": 3,
        "started": 1.0,
        "duration_s": 0.5,
    }
    write_json(os.path.join(state, "receipts", "1-bench.json"), rec)

    assert bench.is_receipt_fresh(rec, stage_tree=stage_tree, materials_sha256=mat_sha, seeds_sha256=seeds_sha) is True
    assert bench.is_receipt_fresh(rec, stage_tree="0" * 40, materials_sha256=mat_sha, seeds_sha256=seeds_sha) is False
    assert bench.is_receipt_fresh(rec, stage_tree=stage_tree, materials_sha256="1" * 64, seeds_sha256=seeds_sha) is False
    assert bench.is_receipt_fresh(rec, stage_tree=stage_tree, materials_sha256=mat_sha, seeds_sha256="2" * 64) is False

    assert subprocess.run(["git", "-C", repo, "status", "--porcelain"], check=True, capture_output=True, text=True).stdout.strip() == ""

    old_state = os.environ.get("DF_STATE")
    os.environ["DF_STATE"] = state
    try:
        h_craft = handoff.build_handoff(repo, sha, 1, "CRAFT", "CRAFT_REVIEW", "NONE")
        h_done = handoff.build_handoff(repo, sha, 1, "DONE", "STAGE_DONE", "NONE")
        assert "Bench: PASS value=12.5 baseline=4 delta=8.5 broken=0 late=0 seeds=3" in h_craft
        assert "Bench: PASS value=12.5 baseline=4 delta=8.5 broken=0 late=0 seeds=3" in h_done

        write_json(os.path.join(state, "receipts", "1-bench.json"), dict(rec, stage_tree="f" * 40))
        h_craft_stale = handoff.build_handoff(repo, sha, 1, "CRAFT", "CRAFT_REVIEW", "NONE")
        h_done_stale = handoff.build_handoff(repo, sha, 1, "DONE", "STAGE_DONE", "NONE")
        assert "Bench:" not in h_craft_stale
        assert "Bench:" not in h_done_stale
    finally:
        if old_state is None:
            os.environ.pop("DF_STATE", None)
        else:
            os.environ["DF_STATE"] = old_state


def test_t18a_16_bin_run_21_b4_cases_and_job_mode(tmp_path):
    """T18a-16 (R->G): bin/run matches all 21 cases in bin_run_b4_cases.json and B4-01/02 are job mode timeout >= 2400."""
    doc = json.loads(open(os.path.join(REPO_ROOT, "tests", "fixtures", "b4", "bin_run_b4_cases.json"), encoding="utf-8").read())
    state = str(tmp_path / "state")
    os.makedirs(state, exist_ok=True)
    cfg = os.path.join(REPO_ROOT, "host", "config.json")
    for c in doc["cases"]:
        mod = _load_bin_run(c["seat"], REPO_ROOT, state, cfg)
        ae = mod.allow_entry(None, c["cmd"])
        if ae:
            got = "ALLOW"
            if c["id"] in ("B4-01", "B4-02"):
                assert ae[1] >= 2400 and ae[2] is True, f"{c['id']}: bad allow_entry {ae}"
        else:
            got = "DENY" if mod.check_deny(None, c["cmd"]) else "ALLOW"
        assert got == c["expected_b4"], f"{c['id']} ({c['seat']}): {c['cmd']!r} -> {got}, expected {c['expected_b4']}"


def test_t18a_17_build_task_materials_and_bench_lines(tmp_path):
    """T18a-17 (R->G): BUILD TASK adds materials line iff materials, bench line iff SCORE_OBJECTIVE, identical to T17 without both, not truncated with both."""
    r0, s0, c0 = _setup_repo(tmp_path / "none")
    sha0 = _seed_stage1_open(r0, s0)
    m0 = protocol.format_message("@core-builder", 1, "WO-01", 1, sha0, "plan/stage-1/state.json", "BUILD", "NONE", ["Go"])
    out0 = _preturn(r0, s0, c0, "core-builder", "@lead-architect", "m-0", m0)["raw_output"]
    assert "plan/stage-1/materials/" not in out0
    assert "stage-1/bench/run.py" not in out0

    r1, s1, c1 = _setup_repo(tmp_path / "both")
    sha1 = _seed_stage1_open(
        r1, s1,
        extra_headers="SCORE_OBJECTIVE: maximise mean throughput\nBASELINE_ENV: POLICY=start\n",
        materials_field={"files": 2, "sha256": "a" * 64},
    )
    m1 = protocol.format_message("@core-builder", 1, "WO-01", 1, sha1, "plan/stage-1/state.json", "BUILD", "NONE", ["Go"])
    out1 = _preturn(r1, s1, c1, "core-builder", "@lead-architect", "m-1", m1)["raw_output"]
    assert "...[truncated;" not in out1
    mat_lines = [l for l in out1.splitlines() if "plan/stage-1/materials/" in l]
    bench_lines = [l for l in out1.splitlines() if "stage-1/bench/run.py" in l]
    assert len(mat_lines) == 1 and len(mat_lines[0]) <= 200
    assert len(bench_lines) == 1 and len(bench_lines[0]) <= 720  # Addendum 34-A
    for tok in ("TARGET_BASE_URL", "BASELINE_BASE_URL", "MATERIALS_DIR", "SEEDS", "OUT", "score.json", "bin/run bench -- bin/bench 1"):
        assert tok in bench_lines[0], f"missing {tok!r} in {bench_lines[0]!r}"
    assert out1.index("plan/stage-1/materials/") < out1.index("Keep green REQs:")
    assert out1.index("stage-1/bench/run.py") < out1.index("Keep green REQs:")
    stripped = "\n".join(l for l in out1.splitlines() if l not in (mat_lines[0], bench_lines[0]))
    assert stripped == out0
