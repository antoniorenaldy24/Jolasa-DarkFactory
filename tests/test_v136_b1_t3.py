"""V1.3.6 Batch 1 (T3): AST local-helper call arity, bin/test-preflight attachable job,
WRITE_TESTS receipt enforcement, docker_skipped host-config gate, VERIFY arity guard,
2-stub differential vacuity check (503 {} vs 200 {}), and timeout PARTIAL handling.

Red-Green contract:
- T3-02 is declared G->G (guard: zero false positives on valid Python constructs).
- All other 10 committed tests (T3-01, T3-04..T3-12) are R->G (FAIL on baa3532, PASS on T3 HEAD).
  (T3-03 is Layer V validator-owned sandbox/corpus parity.)
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfref import gitops, outbox  # noqa: E402
from dfturn import engine, handoff, protocol  # noqa: E402


def _has_docker_runner() -> bool:
    try:
        r = subprocess.run(
            ["docker", "image", "inspect", "df-runner:v1"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return r.returncode == 0
    except OSError:
        return False


def _load_script(name: str, rel_path: str):
    full = os.path.join(ROOT, rel_path)
    loader = importlib.machinery.SourceFileLoader(name, full)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _write(repo: str, rel: str, text: str) -> None:
    full = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _setup_write_tests_repo(tmp_path, *, allow_skip_preflight: bool = False):
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo)
    for sub in ("inbox", "outbox", "confirmed", "counters", "turn", "receipts", "mutants", "jobs", "defer", "stash", "logs/gate", "preflight"):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({
            "turn_budget_s": 1200,
            "craft_review_enabled": False,
            "allow_skip_preflight": allow_skip_preflight,
            "reinject_cap": {"lead-architect": 3, "core-builder": 2, "gate-verifier": 2},
            "defer_cap": 3,
        }, f)
    shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(repo, "bin"))
    shutil.copytree(os.path.join(ROOT, ".githooks"), os.path.join(repo, ".githooks"))
    shutil.copytree(os.path.join(ROOT, "verification"), os.path.join(repo, "verification"))
    shutil.copy2(os.path.join(ROOT, ".gitignore"), os.path.join(repo, ".gitignore"))
    shutil.copy2(os.path.join(ROOT, "FACTORY.md"), os.path.join(repo, "FACTORY.md"))

    _write(
        repo,
        "plan/stage-1/ledger.md",
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | things endpoint | GET /things | "things"\n',
    )
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | things | green\n")
    st = {
        "schema": "df.plan/1.2",
        "stage": 1,
        "status": "OPEN",
        "interface": "http",
        "health": "/health",
        "baseline_reqs": [],
        "changed_reqs": [],
        "removed_reqs": [],
        "retest_reqs": [],
        "clarified_reqs": [],
        "wo_order": ["WO-01"],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "PENDING", "restore": "last_accepted", "accepted_sha": None}},
        "current": "TESTS",
        "interventions": 0,
        "icap": 5,
    }
    _write(repo, "plan/stage-1/state.json", json.dumps(st, indent=2) + "\n")
    os.makedirs(os.path.join(repo, "review"), exist_ok=True)
    subprocess.run(["git", "-C", repo, "init", "-b", "main", "-q"], check=True)
    subprocess.run(["git", "-C", repo, "config", "core.hooksPath", ".githooks"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.name", "operator"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.email", "operator@factory.local"], check=True)
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    env_op = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed t3"], check=True, env=env_op)
    head_sha = gitops.git(repo, "rev-parse", "HEAD").stdout.strip()

    key = protocol.make_key(1, "TESTS", 1, "WRITE_TESTS")
    turn_doc = {
        "seat": "gate-verifier",
        "key": key,
        "mode": "WORK",
        "case": "WRITE_TESTS",
        "stage": 1,
        "wo": "TESTS",
        "attempt": 1,
        "in_tag": "B",
        "in_commit_sha": head_sha,
        "reason": "NONE",
        "message_id": "m-wt-t3",
    }
    with open(os.path.join(state, "turn", "gate-verifier.json"), "w", encoding="utf-8") as f:
        json.dump(turn_doc, f)
    env = {
        "DF_REPO": repo,
        "DF_STATE": state,
        "DF_CONFIG": cfg,
        "DF_MANIFEST": os.path.join(state, "no-manifest"),
        "DF_SEAT": "gate-verifier",
    }
    return repo, state, cfg, env


# T3-01 [U, R->G]
def test_t3_01_ast_arity_catches_exact_7_patterns():
    src = """import pytest

def _posonly(p, /, q, *, kw_req, kw_opt=1):
    return (p, q, kw_req, kw_opt)

def _act(a, b, *, flag):
    return (a, b, flag)

def _nested_wrapper(x):
    return _act(x, flag=True)

@pytest.mark.req("REQ-01")
def test_all_seven():
    _act(1, flag=True)
    _act(1, 2, 3, flag=True)
    _act(1, 2, flag=True, bogus=9)
    _act(1, 2, a=9, flag=True)
    _act(1, 2)
    _posonly(p=1, q=2, kw_req=3)
    _nested_wrapper(1)
"""
    rel = "verification/stage-1/test_arity.py"
    errs = engine._check_verifier_test_ast({rel: src}, interface="http")
    arity_errs = [e for e in errs if f"{rel}:" in e and ": call to " in e]
    assert len(arity_errs) == 7, f"expected 7 arity errors, got {len(arity_errs)}: {arity_errs}"
    for e in arity_errs:
        assert "() " in e


# T3-02 [U, G->G guard]
def test_t3_02_ast_arity_zero_false_positives_guard():
    src = """import functools, json, pytest

def _dup(a):
    return a

def _dup(a, b):
    return a + b

def _rebound(a, b):
    return a + b

_rebound = functools.partial(_rebound, 1)

def _custom_deco(fn):
    return lambda *a, **kw: fn(1, 2)

@_custom_deco
def _decorated(a, b):
    return a + b

def _varargs(*args, **kwargs):
    return (args, kwargs)

def _defaults(a, b=2, *, c=3):
    return (a, b, c)

class MyThing:
    def __init__(self, a, b=1):
        self.a = a
    def method(self, x):
        return x

@pytest.mark.req("REQ-01")
def test_valid_constructs():
    _dup(1, 2)
    _rebound(2)
    json.dumps({"a": 1})
    _decorated()
    vals = (1, 2)
    kw = {"c": 4}
    _defaults(*vals, **kw)
    _varargs(1, 2, 3, x=9)
    _defaults(1)
    _defaults(1, 2, c=5)
    t = MyThing(1)
    t.method(2)
    assert t.a == 1
"""
    errs = engine._check_verifier_test_ast({"verification/stage-1/test_ok.py": src}, interface="http")
    assert errs == [], errs

    # B1.1 FIX-2: 5 scope/decorator/posonly-kwargs patterns that must yield 0 errors
    fp_cases = {
        "verification/stage-1/test_fp_fixture.py": (
            'import pytest\n'
            '@pytest.fixture\ndef make_thing(http, base_url):\n'
            '    def _make(name, qty=1):\n        return http.post(base_url + "/things", json={"name": name, "qty": qty})\n'
            '    return _make\n'
            '@pytest.mark.req("REQ-01")\ndef test_a(make_thing):\n    assert make_thing("a", qty=2).status_code == 201\n'
        ),
        "verification/stage-1/test_fp_shadow_def.py": (
            'import pytest\n'
            'def _post(http, path, body):\n    return http.post(path, json=body)\n'
            '@pytest.mark.req("REQ-01")\ndef test_b(http, base_url):\n'
            '    def _post(body):\n        return http.post(base_url + "/x", json=body)\n'
            '    assert _post({"a": 1}).status_code == 201\n'
        ),
        "verification/stage-1/test_fp_shadow_assign.py": (
            'import pytest, functools\n'
            'def _get(http, url, params):\n    return http.get(url, params=params)\n'
            '@pytest.mark.req("REQ-01")\ndef test_c(http, base_url):\n'
            '    _get = functools.partial(http.get, base_url + "/x")\n'
            '    assert _get().status_code == 200\n'
        ),
        "verification/stage-1/test_fp_posonly_kw.py": (
            'import pytest\n'
            'def _f(a, /, **kw):\n    return a, kw\n'
            '@pytest.mark.req("REQ-01")\ndef test_d():\n    assert _f(1, a=2) == (1, {"a": 2})\n'
        ),
        "verification/stage-1/test_fp_param_shadow.py": (
            'import pytest\n'
            'def _check(r, code):\n    assert r.status_code == code\n'
            '@pytest.mark.req("REQ-01")\n@pytest.mark.parametrize("_check", [lambda r: None])\n'
            'def test_e(http, base_url, _check):\n    _check(http.get(base_url + "/x"))\n'
        ),
    }
    fp_errs = engine._check_verifier_test_ast(fp_cases, interface="http")
    assert fp_errs == [], fp_errs


# T3-04 [U, R->G]
def test_t3_04_write_tests_commit_refuses_arity_error_before_any_writes(tmp_path):
    repo, state, cfg, env = _setup_write_tests_repo(tmp_path)
    bad_src = (
        'import pytest\n'
        'def _act(a, b):\n    return a + b\n'
        '@pytest.mark.req("REQ-01")\ndef test_bad():\n    assert _act(1) == 2\n'
    )
    _write(repo, "verification/stage-1/test_bad.py", bad_src)
    state_before = open(os.path.join(repo, "plan/stage-1/state.json"), encoding="utf-8").read()
    index_before = gitops.git(repo, "diff", "--cached", "--name-only").stdout
    with mock.patch.dict(os.environ, env):
        outbox_before = outbox.get_slot("gate-verifier") if hasattr(outbox, "get_slot") else None
        with pytest.raises(engine.RefusedError) as exc_info:
            engine.cmd_commit([])
    assert "call to _act()" in str(exc_info.value)
    assert open(os.path.join(repo, "plan/stage-1/state.json"), encoding="utf-8").read() == state_before
    assert gitops.git(repo, "diff", "--cached", "--name-only").stdout == index_before
    if hasattr(outbox, "get_slot"):
        with mock.patch.dict(os.environ, env):
            assert outbox.get_slot("gate-verifier") == outbox_before


# T3-05 [U, R->G]
def test_t3_05_verify_commit_refuses_arity_bug_after_mutant_survived(tmp_path):
    repo, state, cfg, env = _setup_write_tests_repo(tmp_path)
    # Seed valid committed test + review/stage-1/state.json + MUTANT_SURVIVED state
    good_src = (
        'import pytest\n'
        'def _act(a, b):\n    return a + b\n'
        '@pytest.mark.req("REQ-01")\ndef test_ok():\n    assert _act(1, 2) == 3\n'
    )
    _write(repo, "verification/stage-1/test_ok.py", good_src)
    _write(repo, "stage-1/app.py", "X = 1\n")
    _write(
        repo,
        "review/stage-1/state.json",
        json.dumps({"schema": "df.review/1.2", "stage": 1, "cap": 6, "repairs_sent": 0, "tests_version": 1, "tests_sha256": "x", "rejected": [], "signatures": {}, "verdicts": []}),
    )
    env_op = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed verify"], check=True, env=env_op)
    cand_sha = gitops.git(repo, "rev-parse", "HEAD").stdout.strip()

    # Now verifier strengthens test after MUTANT_SURVIVED, introducing an arity bug in a new test!
    bad_wt = good_src + '\n@pytest.mark.req("REQ-01")\ndef test_extra():\n    assert _act(1) == 2\n'
    _write(repo, "verification/stage-1/test_ok.py", bad_wt)
    wt_sha = protocol.hash_file_map({"verification/stage-1/test_ok.py": bad_wt.encode("utf-8")})

    key = protocol.make_key(1, "WO-01", 1, "VERIFY")
    with open(os.path.join(state, "turn", "gate-verifier.json"), "w", encoding="utf-8") as f:
        json.dump({"seat": "gate-verifier", "key": key, "mode": "WORK", "case": "VERIFY", "stage": 1, "wo": "WO-01", "attempt": 1, "in_tag": "B", "in_commit_sha": cand_sha, "reason": "NONE"}, f)
    with open(os.path.join(state, "mutants", key.replace("/", "_") + ".json"), "w", encoding="utf-8") as f:
        json.dump({"survivals": 1, "tests": ["old"]}, f)
    with open(os.path.join(state, "receipts", "1-WO-01-a1.json"), "w", encoding="utf-8") as f:
        json.dump({
            "schema": "df.receipt/1.2", "run_id": "r1", "key": key, "stage": 1, "work_order": "WO-01", "attempt": 1,
            "commit_sha": cand_sha, "tree_sha": "t", "tests_sha256": wt_sha, "tests_source": "worktree-after-mutant",
            "scope": ["REQ-01"], "scope_hash": "s", "verdict": "ACCEPT", "route": "ACCEPTED", "reason": "NONE",
            "signature": None, "exit_codes": {"isolated_suite": 0}, "metrics": {"tests_total": 2, "tests_failed": 0},
        }, f)

    with mock.patch.dict(os.environ, env):
        with pytest.raises(engine.RefusedError) as exc_info:
            engine.cmd_commit([])
    assert "test bug during VERIFY" in str(exc_info.value)
    assert "call to _act()" in str(exc_info.value)


# T3-06 [U, R->G]
def test_t3_06_bin_run_allow_has_test_preflight_job_and_commit_never_calls_docker(tmp_path):
    run_mod = _load_script("df_bin_run_t3_06", "bin/run")
    tp_entries = [e for e in run_mod.ALLOW if e[0] == ["bin/test-preflight"]]
    assert len(tp_entries) == 1
    _, seats, tmo, is_job = tp_entries[0]
    assert "gate-verifier" in seats
    assert tmo >= 180
    assert is_job is True

    commit_entries = [e for e in run_mod.ALLOW if e[0] == ["bin/turn", "commit"]]
    assert len(commit_entries) == 1 and commit_entries[0][2] == 120

    # Verify WRITE_TESTS commit makes ZERO subprocess calls starting with "docker"
    repo, state, cfg, env = _setup_write_tests_repo(tmp_path)
    ok_src = 'import pytest\n@pytest.mark.req("REQ-01")\ndef test_ok():\n    assert 1 == 1\n'
    _write(repo, "verification/stage-1/test_ok.py", ok_src)
    t_sha = protocol.hash_file_map({"verification/stage-1/test_ok.py": ok_src.encode("utf-8")})
    with open(os.path.join(state, "preflight", "stage-1-tests.json"), "w", encoding="utf-8") as f:
        json.dump({"stage": 1, "status": "OK", "tests_sha": t_sha, "docker_skipped": False}, f)

    real_run = subprocess.run
    seen_cmds: list[list[str]] = []

    def spy_run(cmd, *a, **kw):
        seen_cmds.append(list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)])
        return real_run(cmd, *a, **kw)

    with mock.patch.dict(os.environ, env), mock.patch.object(subprocess, "run", side_effect=spy_run):
        out, rc = engine.cmd_commit([])
    assert rc == 0, out
    assert not any(c and c[0] == "docker" for c in seen_cmds), f"docker called during commit: {seen_cmds}"


# T3-07 [U, R->G]
def test_t3_07_write_tests_commit_enforces_matching_preflight_receipt(tmp_path):
    repo, state, cfg, env = _setup_write_tests_repo(tmp_path)
    ok_src = 'import pytest\n@pytest.mark.req("REQ-01")\ndef test_ok():\n    assert 1 == 1\n'
    _write(repo, "verification/stage-1/test_ok.py", ok_src)
    t_sha = protocol.hash_file_map({"verification/stage-1/test_ok.py": ok_src.encode("utf-8")})
    pf_file = os.path.join(state, "preflight", "stage-1-tests.json")

    # 1. Missing receipt -> refused with exact command
    with mock.patch.dict(os.environ, env):
        with pytest.raises(engine.RefusedError) as e1:
            engine.cmd_commit([])
    assert "bin/run tp -- bin/test-preflight 1" in str(e1.value)

    # 2. Mismatched tests_sha -> refused with exact command
    with open(pf_file, "w", encoding="utf-8") as f:
        json.dump({"stage": 1, "status": "OK", "tests_sha": "0" * 64, "docker_skipped": False}, f)
    with mock.patch.dict(os.environ, env):
        with pytest.raises(engine.RefusedError) as e2:
            engine.cmd_commit([])
    assert "bin/run tp -- bin/test-preflight 1" in str(e2.value)

    # 3. Matching tests_sha -> commit succeeds
    with open(pf_file, "w", encoding="utf-8") as f:
        json.dump({"stage": 1, "status": "OK", "tests_sha": t_sha, "docker_skipped": False}, f)
    with mock.patch.dict(os.environ, env):
        out, rc = engine.cmd_commit([])
    assert rc == 0 and "OUTCOME: SEND" in out


# T3-08 [U, R->G]
def test_t3_08_docker_skipped_refused_by_default_and_ast_still_runs_in_skip_mode(tmp_path):
    # Repo host/config.json defaults allow_skip_preflight to false
    host_cfg = json.loads(open(os.path.join(ROOT, "host", "config.json"), encoding="utf-8").read())
    assert host_cfg.get("allow_skip_preflight") is False

    # 1. AST still runs when DF_SKIP_DOCKER_PREFLIGHT=1
    repo, state, cfg, env = _setup_write_tests_repo(tmp_path, allow_skip_preflight=False)
    bad_src = (
        'import pytest\n'
        'def _act(a, b):\n    return a + b\n'
        '@pytest.mark.req("REQ-01")\ndef test_bad():\n    assert _act(1) == 2\n'
    )
    _write(repo, "verification/stage-1/test_ok.py", bad_src)
    pf_mod = _load_script("df_test_preflight_t3_08", "bin/test-preflight")
    with mock.patch.dict(os.environ, {**env, "DF_SKIP_DOCKER_PREFLIGHT": "1"}):
        doc_bad, code_bad = pf_mod.run_preflight(1, repo=repo)
    assert code_bad == 1 and doc_bad["status"] == "REFUSE"
    assert any("call to _act()" in r for r in doc_bad["reasons"])

    # 2. Valid test with DF_SKIP_DOCKER_PREFLIGHT=1 writes docker_skipped=True -> REFUSED when allow_skip_preflight=False
    ok_src = 'import pytest\n@pytest.mark.req("REQ-01")\ndef test_ok():\n    assert 1 == 1\n'
    _write(repo, "verification/stage-1/test_ok.py", ok_src)
    with mock.patch.dict(os.environ, {**env, "DF_SKIP_DOCKER_PREFLIGHT": "1"}):
        doc_ok, code_ok = pf_mod.run_preflight(1, repo=repo)
    assert code_ok == 0 and doc_ok["docker_skipped"] is True

    with mock.patch.dict(os.environ, env):
        with pytest.raises(engine.RefusedError) as exc_info:
            engine.cmd_commit([])
    assert "docker_skipped" in str(exc_info.value)

    # 3. With host config allow_skip_preflight=True -> commit proceeds
    cfg_doc = json.loads(open(cfg, encoding="utf-8").read())
    cfg_doc["allow_skip_preflight"] = True
    open(cfg, "w", encoding="utf-8").write(json.dumps(cfg_doc))
    with mock.patch.dict(os.environ, env), mock.patch.object(engine, "HOST_CONFIG_PATH", cfg):
        out, rc = engine.cmd_commit([])
    assert rc == 0, out


# T3-09 [U, R->G]
def test_t3_09_write_tests_task_and_handoff_include_preflight_cmd_in_first_2000_chars(tmp_path):
    repo, state, cfg, env = _setup_write_tests_repo(tmp_path)
    sha = gitops.git(repo, "rev-parse", "HEAD").stdout.strip()
    st = json.loads(open(os.path.join(repo, "plan/stage-1/state.json"), encoding="utf-8").read())

    task, _ = engine._build_task_block(repo, "WRITE_TESTS", 1, st, "TESTS", 1, {})
    assert "bin/run tp -- bin/test-preflight 1" in task[:2000]

    ho = handoff.build_handoff(repo, sha, 1, "TESTS", "WRITE_TESTS", "NONE")
    assert "bin/run tp -- bin/test-preflight 1" in ho[:2000]


# T3-10 [D, R->G]
@pytest.mark.skipif(not _has_docker_runner(), reason="docker df-runner:v1 unavailable")
def test_t3_10_preflight_docker_vacuity_advisory_defect_marker_restart_and_page(tmp_path):
    pf_mod = _load_script("df_test_preflight_t3_10", "bin/test-preflight")

    def _run_case(name: str, test_src: str):
        repo, state, cfg, env = _setup_write_tests_repo(tmp_path / name)
        _write(repo, "verification/stage-1/test_case.py", test_src)
        with mock.patch.dict(os.environ, env):
            return pf_mod.run_preflight(1, repo=repo)

    # (a) assert r.status_code in (200, 503) -> REFUSE (vacuous)
    doc_a, rc_a = _run_case(
        "case_a",
        'import pytest\n@pytest.mark.req("REQ-01")\ndef test_vac(http, base_url):\n    r = http.get(base_url + "/things")\n    assert r.status_code in (200, 503)\n',
    )
    assert rc_a == 1 and doc_a["status"] == "REFUSE"
    assert any("vacuous" in r.lower() for r in doc_a["reasons"]), doc_a

    # (b) assert r.status_code == 200 -> OK
    doc_b, rc_b = _run_case(
        "case_b",
        'import pytest\n@pytest.mark.req("REQ-01")\ndef test_200(http, base_url):\n    r = http.get(base_url + "/things")\n    assert r.status_code == 200\n',
    )
    assert rc_b == 0 and doc_b["status"] == "OK", doc_b

    # (c) assert r.status_code == 503 -> OK
    doc_c, rc_c = _run_case(
        "case_c",
        'import pytest\n@pytest.mark.req("REQ-01")\ndef test_503(http, base_url):\n    r = http.get(base_url + "/things")\n    assert r.status_code == 503\n',
    )
    assert rc_c == 0 and doc_c["status"] == "OK", doc_c

    # (d) sum(x["n"] for x in r.json().get("things")) -> advisory, NOT refuse
    doc_d, rc_d = _run_case(
        "case_d",
        'import pytest\n@pytest.mark.req("REQ-01")\ndef test_adv(http, base_url):\n    r = http.get(base_url + "/things")\n    total = sum(x["n"] for x in r.json().get("things"))\n    assert total >= 0\n',
    )
    assert rc_d == 0 and doc_d["status"] == "OK", doc_d
    assert doc_d["advisories"], f"expected advisory for data-driven TypeError, got {doc_d}"

    # (e) runtime signature TypeError -> REFUSE
    doc_e, rc_e = _run_case(
        "case_e",
        'import pytest\n@pytest.mark.req("REQ-01")\ndef test_sig(http, base_url):\n    r = http.get(base_url + "/things", jsn={"a": 1})\n    assert r.status_code == 200\n',
    )
    assert rc_e == 1 and doc_e["status"] == "REFUSE", doc_e

    # (f) unknown marker -> REFUSE
    doc_f, rc_f = _run_case(
        "case_f",
        'import pytest\n@pytest.mark.reqq("REQ-01")\ndef test_bad_mark(http, base_url):\n    assert http.get(base_url + "/things").status_code == 200\n',
    )
    assert rc_f == 1 and doc_f["status"] == "REFUSE", doc_f

    # (g) df_restart skips cleanly (no DF_CONTROL_DIR) AND (h) page test not executed
    doc_gh, rc_gh = _run_case(
        "case_gh",
        'import pytest\n'
        '@pytest.mark.req("REQ-01")\n'
        'def test_restart(df_restart, http, base_url):\n'
        '    df_restart()\n'
        '    assert http.get(base_url + "/things").status_code == 200\n'
        '@pytest.mark.req("REQ-01")\n'
        'def test_ui_page(page, base_url):\n'
        '    raise RuntimeError("page test must not run in test-preflight")\n',
    )
    assert rc_gh == 0 and doc_gh["status"] == "OK", doc_gh
    assert any("test_ui_page" in s for s in doc_gh["skipped_page"]), doc_gh


# T3-11 [D, R->G]
@pytest.mark.skipif(not _has_docker_runner(), reason="docker df-runner:v1 unavailable")
def test_t3_11_preflight_stubs_return_503_and_200_json_for_all_methods_and_paths(tmp_path):
    pf_mod = _load_script("df_test_preflight_t3_11", "bin/test-preflight")
    # Run the exact container stub class inside df-runner:v1 against all methods and paths
    probe = pf_mod._CONTAINER_DRIVER_SRC.split("def main():", 1)[0] + """
import requests
sa, pa = _start_stub(503)
sb, pb = _start_stub(200)
try:
    for code, port in ((503, pa), (200, pb)):
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"):
            for path in ("/health", "/things", "/nested/path?a=1"):
                r = requests.request(method, f"http://127.0.0.1:{port}{path}", json={"k": 1} if method in ("POST", "PUT", "PATCH") else None, timeout=3)
                assert r.status_code == code, (method, path, r.status_code)
                assert "application/json" in (r.headers.get("Content-Type") or "").lower(), (method, path, r.headers)
                if method != "HEAD":
                    assert r.text == "{}", (method, path, r.text)
    print("ALL_STUBS_OK")
finally:
    sa.shutdown(); sb.shutdown()
    sa.server_close(); sb.server_close()
"""
    script_p = tmp_path / "probe_stubs.py"
    script_p.write_text(probe, encoding="utf-8")
    r = subprocess.run(
        [
            "docker", "run", "--rm", "--network", "none",
            "-v", f"{script_p}:/probe.py:ro",
            "--entrypoint", "python3",
            "df-runner:v1", "/probe.py",
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0 and "ALL_STUBS_OK" in r.stdout, r.stdout + "\n" + r.stderr


# T3-12 [D, R->G]
@pytest.mark.skipif(not _has_docker_runner(), reason="docker df-runner:v1 unavailable")
def test_t3_12_preflight_timeout_yields_partial_with_unchecked_and_commit_allowed(tmp_path):
    pf_mod = _load_script("df_test_preflight_t3_12", "bin/test-preflight")
    repo, state, cfg, env = _setup_write_tests_repo(tmp_path)
    slow_src = (
        'import time, pytest\n'
        '@pytest.mark.req("REQ-01")\n'
        'def test_poll_90s(http, base_url):\n'
        '    deadline = time.monotonic() + 90.0\n'
        '    last = 0\n'
        '    while time.monotonic() < deadline:\n'
        '        r = http.get(base_url + "/things")\n'
        '        last = r.status_code\n'
        '        if last == 201:\n'
        '            break\n'
        '        time.sleep(0.5)\n'
        '    assert last == 201\n'
    )
    _write(repo, "verification/stage-1/test_slow.py", slow_src)

    t0 = time.monotonic()
    with mock.patch.dict(os.environ, env):
        doc, rc = pf_mod.run_preflight(1, repo=repo)
    wall = time.monotonic() - t0
    assert wall <= 75.0, f"preflight took {wall:.1f}s (> 75s wall limit)"
    assert rc == 0 and doc["status"] == "PARTIAL", doc
    assert any("test_poll_90s" in u for u in doc["unchecked"]), doc

    # Commit MUST be allowed with PARTIAL receipt (advisory)
    with mock.patch.dict(os.environ, env):
        out, commit_rc = engine.cmd_commit([])
    assert commit_rc == 0 and "OUTCOME: SEND" in out, out
