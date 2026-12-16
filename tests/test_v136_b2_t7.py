"""V1.3.6 Batch 2 — T7 unit acceptance tests (9 R->G + 1 G->G T7-15; 7 Docker tests in test_v136_b2_docker.py).

Strict compliance with /home/wsl/df-audit-bridge/19-b2-acceptance-spec.md (A2-7.1 .. A2-7.9).
All new-symbol imports stay inside test functions so collection succeeds cleanly on 405eefe (G-05).
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN_LIB = os.path.join(ROOT, "bin", "lib")
VERIF_LIB = os.path.join(ROOT, "verification", "lib")
for _p in (BIN_LIB, VERIF_LIB):
    if _p not in sys.path:
        sys.path.insert(0, _p)

FIX_SLA = os.path.join(ROOT, "tests", "fixtures", "b2", "sla")


def _load_mod(name: str, path: str):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _git(repo: str, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True, env=env)


def _setup_t7_repo(tmp_path):
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo, exist_ok=True)
    for sub in ("inbox", "outbox", "confirmed", "counters", "turn", "receipts", "mutants", "jobs", "defer", "stash", "preflight", "logs/events"):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
    shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(repo, "bin"))
    shutil.copytree(os.path.join(ROOT, "mandates"), os.path.join(repo, "mandates"))
    shutil.copytree(os.path.join(ROOT, "verification"), os.path.join(repo, "verification"))
    shutil.copytree(os.path.join(ROOT, ".githooks"), os.path.join(repo, ".githooks"))
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump(
            {
                "turn_budget_s": 1200,
                "craft_review_enabled": False,
                "reinject_cap": {"lead-architect": 3, "core-builder": 3, "gate-verifier": 3, "craft-reviewer": 3},
                "defer_cap": 3,
                "allow_build_net": True,
                "allow_skip_preflight": False,
                "preflight_budget_s": 55,
            },
            f,
        )
    _git(repo, "init", "-q")
    _git(repo, "config", "core.hooksPath", ".githooks")
    _git(repo, "config", "user.name", "operator")
    _git(repo, "config", "user.email", "operator@factory.local")
    with open(os.path.join(repo, "README.md"), "w", encoding="utf-8") as f:
        f.write("seed\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "OPERATOR: seed")
    return repo, state, cfg


# ---------------------------------------------------------------------------
# T7-01 [U] R->G: parse_ledger 4 new SLA/UI headers + strict validation
# ---------------------------------------------------------------------------
def test_t7_01_parse_ledger_sla_headers_and_validation():
    from dfturn.plan import parse_ledger

    req_line = 'REQ-01 | NEW | List records | GET /records 200 | "GET /records returns list"\n'

    # Valid numeric + SLA_PROBE_PATHS + UI_PATHS
    good = (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: 1.0\n"
        "CONCURRENCY_LIMIT: 50\n"
        "SLA_PROBE_PATHS: /records, /records/7\n"
        "UI_PATHS: /, /panel\n"
        + req_line
    )
    parsed, errs = parse_ledger(good)
    assert errs == [] and parsed is not None, errs
    assert parsed["request_limit"] == 1.0
    assert parsed["concurrency_limit"] == 50
    assert parsed["sla_probe_paths"] == ["/records", "/records/7"]
    assert parsed["ui_paths"] == ["/", "/panel"]

    # Valid none + default UI_PATHS
    good_none = "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n" + req_line
    p2, e2 = parse_ledger(good_none)
    assert e2 == [] and p2 is not None, e2
    assert p2["request_limit"] is None and p2["concurrency_limit"] is None
    assert p2["ui_paths"] == ["/"]

    # Missing REQUEST_LIMIT or CONCURRENCY_LIMIT -> error naming exact header syntax
    for missing_hdr, text in (
        ("REQUEST_LIMIT", "INTERFACE: http\nHEALTH: /health\nCONCURRENCY_LIMIT: none\n" + req_line),
        ("CONCURRENCY_LIMIT", "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\n" + req_line),
    ):
        res, errs = parse_ledger(text)
        assert res is None and any(missing_hdr in e for e in errs), (missing_hdr, errs)

    # Invalid REQUEST_LIMIT values: 0, -1, 1s, 601
    for bad_rl in ("0", "-1", "1s", "601"):
        res, errs = parse_ledger(
            f"INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: {bad_rl}\nCONCURRENCY_LIMIT: none\nSLA_PROBE_PATHS: /records\n" + req_line
        )
        assert res is None and any("REQUEST_LIMIT:" in e for e in errs), (bad_rl, errs)

    # Invalid CONCURRENCY_LIMIT values: 0, 257, 1.5
    for bad_cl in ("0", "257", "1.5"):
        res, errs = parse_ledger(
            f"INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: {bad_cl}\n" + req_line
        )
        assert res is None and any("CONCURRENCY_LIMIT:" in e for e in errs), (bad_cl, errs)

    # Duplicate header rejected
    res, errs = parse_ledger(
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n" + req_line
    )
    assert res is None and any("duplicate" in e.lower() and "REQUEST_LIMIT" in e for e in errs), errs

    # SLA_PROBE_PATHS missing when http + numeric REQUEST_LIMIT
    res, errs = parse_ledger(
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: 1.0\nCONCURRENCY_LIMIT: 50\n" + req_line
    )
    assert res is None and any("SLA_PROBE_PATHS:" in e for e in errs), errs

    # SLA_PROBE_PATHS == HEALTH rejected
    res, errs = parse_ledger(
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: 1.0\nCONCURRENCY_LIMIT: 50\nSLA_PROBE_PATHS: /health\n" + req_line
    )
    assert res is None and any("HEALTH" in e and "SLA_PROBE_PATHS" in e for e in errs), errs

    # UI_PATHS > 4 rejected
    res, errs = parse_ledger(
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nUI_PATHS: /, /a, /b, /c, /d\n" + req_line
    )
    assert res is None and any("UI_PATHS:" in e for e in errs), errs


# ---------------------------------------------------------------------------
# T7-02 [U] R->G: DISPATCH commit refuses missing REQUEST_LIMIT; valid persists 4 fields in state.json
# ---------------------------------------------------------------------------
def test_t7_02_dispatch_requires_request_limit_and_persists_state(tmp_path, monkeypatch):
    from dfturn import engine

    repo, state, cfg = _setup_t7_repo(tmp_path)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_SEAT", "lead-architect")

    # Begin DISPATCH via preturn-hook
    p = subprocess.run(
        [os.path.join(repo, "bin", "preturn-hook"), "--sender", "@human", "--message-id", "m-d1"],
        input="Build records API with 1s SLA and 50 concurrency on /records",
        text=True,
        capture_output=True,
        cwd=repo,
        env=dict(os.environ),
    )
    assert p.returncode == 0, p.stdout + p.stderr

    os.makedirs(os.path.join(repo, "plan", "stage-1"), exist_ok=True)
    with open(os.path.join(repo, "plan", "stage-1", "wo.md"), "w", encoding="utf-8") as f:
        f.write("WO-01 | REQ-01 | Records API | GET /records returns 200\n")

    # 1. Missing REQUEST_LIMIT -> RefusedError mentioning REQUEST_LIMIT
    with open(os.path.join(repo, "plan", "stage-1", "ledger.md"), "w", encoding="utf-8") as f:
        f.write('INTERFACE: http\nHEALTH: /health\nREQ-01 | NEW | List records | GET /records 200 | "Build records API"\n')
    with pytest.raises(engine.RefusedError) as ei:
        engine.cmd_commit([])
    assert "REQUEST_LIMIT" in str(ei.value), str(ei.value)

    # 2. Valid ledger -> commits & stores 4 fields in plan/stage-1/state.json
    with open(os.path.join(repo, "plan", "stage-1", "ledger.md"), "w", encoding="utf-8") as f:
        f.write(
            "INTERFACE: http\n"
            "HEALTH: /health\n"
            "REQUEST_LIMIT: 1.0\n"
            "CONCURRENCY_LIMIT: 50\n"
            "SLA_PROBE_PATHS: /records, /records/7\n"
            "UI_PATHS: /, /panel\n"
            'REQ-01 | NEW | List records | GET /records 200 | "Build records API"\n'
        )
    _, rc = engine.cmd_commit([])
    assert rc == 0
    st = json.load(open(os.path.join(repo, "plan", "stage-1", "state.json"), encoding="utf-8"))
    assert st["request_limit"] == 1.0
    assert st["concurrency_limit"] == 50
    assert st["sla_probe_paths"] == ["/records", "/records/7"]
    assert st["ui_paths"] == ["/", "/panel"]


# ---------------------------------------------------------------------------
# T7-03 [U] R->G: RUN.md REQUEST_LIMIT=99/CONCURRENCY_LIMIT=1 ignored; gate SLA resolver uses lead ledger/state
# ---------------------------------------------------------------------------
def test_t7_03_sla_resolver_ignores_candidate_run_md(tmp_path):
    from dfturn.plan import resolve_sla

    run_md = tmp_path / "RUN.md"
    run_md.write_text("INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: 99\nCONCURRENCY_LIMIT: 1\n", encoding="utf-8")
    ledger = (
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: 1.0\nCONCURRENCY_LIMIT: 50\n"
        "SLA_PROBE_PATHS: /records\nREQ-01 | NEW | ok | ok | \"ok\"\n"
    )
    sla = resolve_sla({}, ledger)
    assert sla["request_limit"] == 1.0
    assert sla["concurrency_limit"] == 50
    assert sla["sla_probe_paths"] == ["/records"]
    assert sla["source"] == "ledger"

    # Legacy state without request_limit -> none with source='legacy'
    leg = resolve_sla({"stage": 1, "interface": "http", "health": "/health"}, None)
    assert leg["request_limit"] is None
    assert leg["concurrency_limit"] is None
    assert leg["source"] == "legacy"

    # Confirm gate_core.py never reads RUN.md for SLA keys
    gc_src = open(os.path.join(ROOT, "verification", "lib", "gate_core.py"), encoding="utf-8").read()
    assert "resolve_sla(" in gc_src


# ---------------------------------------------------------------------------
# T7-04 [U] R->G: runner & preflight env DF_REQUEST_LIMIT and DF_SLA_LIMIT parity (A3-14)
# ---------------------------------------------------------------------------
def test_t7_04_runner_and_preflight_env_timeout_parity():
    import gate_core

    tp = _load_mod("tp_t7_04", os.path.join(ROOT, "bin", "test-preflight"))
    assert hasattr(tp, "preflight_runner_env"), "bin/test-preflight must export preflight_runner_env"

    def _env_from_cmd(cmd: list[str]) -> dict[str, str]:
        out = {}
        for i, tok in enumerate(cmd):
            if tok == "-e" and i + 1 < len(cmd) and "=" in cmd[i + 1]:
                k, v = cmd[i + 1].split("=", 1)
                out[k] = v
        return out

    sla_num = {"request_limit": 1.5, "concurrency_limit": 50, "sla_probe_paths": ["/records"], "ui_paths": ["/"]}
    sla_none = {"request_limit": None, "concurrency_limit": None, "sla_probe_paths": [], "ui_paths": ["/"]}

    common = dict(
        run_id="r1", net_name="n1", tests_dir="/t", plugin_path="/p",
        out_dir="/o", ctrl_dir="/c", scope=["REQ-01"], changed=[],
    )

    pb_num = _env_from_cmd(gate_core._build_runner_cmd(**common, proxy_mode="pass", pair_tag="pb", sla_cfg=sla_num))
    pb_none = _env_from_cmd(gate_core._build_runner_cmd(**common, proxy_mode="pass", pair_tag="pb", sla_cfg=sla_none))
    m1_num = _env_from_cmd(gate_core._build_runner_cmd(**common, proxy_mode="M1", pair_tag="m1", sla_cfg=sla_num))

    assert pb_num["DF_REQUEST_LIMIT"] == "1.5"
    assert pb_num["DF_SLA_LIMIT"] == "1.5"
    assert pb_none["DF_REQUEST_LIMIT"] == "10.0"
    assert pb_none["DF_SLA_LIMIT"] == ""
    assert m1_num["DF_REQUEST_LIMIT"] == "10.0"
    assert m1_num["DF_SLA_LIMIT"] == ""

    # Preflight env MUST equal gate pb env for the exact same state (A3-14)
    pf_num = tp.preflight_runner_env(sla_num, None)
    pf_none = tp.preflight_runner_env(sla_none, None)
    assert pf_num == {"DF_REQUEST_LIMIT": "1.5", "DF_SLA_LIMIT": "1.5"}
    assert pf_none == {"DF_REQUEST_LIMIT": "10.0", "DF_SLA_LIMIT": ""}


# ---------------------------------------------------------------------------
# T7-05 [U] R->G: df_req sla & upgrade markers, concurrent stats = sla_oracle, assert_sla 2-run, previous_base_url
# ---------------------------------------------------------------------------
def test_t7_05_df_req_markers_concurrent_stats_and_previous_base_url(tmp_path):
    tdir = tmp_path / "stage-2"
    tdir.mkdir()
    test_file = tdir / "test_t7_05_inner.py"
    test_file.write_text(
        f"""
import sys, pytest
sys.path.insert(0, {FIX_SLA!r})
import sla_oracle

@pytest.mark.req("REQ-01")
@pytest.mark.sla
def test_concurrent_stats_and_two_run(concurrent, request_limit):
    assert request_limit == 1.0
    samples = [0.05] * 49 + [0.4]
    got = concurrent.stats(samples, errors=0, limit=1.0)
    want = sla_oracle.run_stats({{"latencies_s": samples, "errors": 0}}, 1.0)
    assert got == want

    # Run 1 violates, run 2 clean -> passes with flaky_first=True
    res_flaky = concurrent.from_samples(
        [0.05] * 49 + [1.2], errors=0, limit=1.0,
        rerun_samples=lambda: ([0.05] * 50, 0),
    )
    res_flaky.assert_sla()
    assert res_flaky.flaky_first is True

    # Both runs violate -> pytest.fail
    res_fail = concurrent.from_samples(
        [0.05] * 49 + [1.2], errors=0, limit=1.0,
        rerun_samples=lambda: ([0.05] * 49 + [1.3], 0),
    )
    with pytest.raises(pytest.fail.Exception):
        res_fail.assert_sla()

    # Live concurrent(n, fn) catches exceptions without throwing
    calls = {{"n": 0}}
    def _fn(idx):
        calls["n"] += 1
        if idx == 0:
            raise RuntimeError("boom")
        return None
    live = concurrent(4, _fn, total=8, limit=1.0)
    assert live["errors"] == 1 and live["n"] == 7 and calls["n"] == 8

@pytest.mark.req("REQ-01")
def test_upgrade_auto_marker(previous_base_url):
    assert previous_base_url == "http://prev:8080"
""",
        encoding="utf-8",
    )

    stub_dir = tmp_path / "stubs"
    stub_dir.mkdir()
    (stub_dir / "requests.py").write_text(
        "class Session:\n"
        "    def __init__(self):\n"
        "        self.headers = {}\n"
        "    def request(self, method, url, **kwargs):\n"
        "        return None\n"
        "    def close(self):\n"
        "        pass\n",
        encoding="utf-8",
    )
    env = dict(
        os.environ,
        PYTHONPATH=f"{VERIF_LIB}{os.pathsep}{stub_dir}",
        DF_SLA_LIMIT="1.0",
        DF_PREVIOUS_BASE_URL="http://prev:8080/",
    )
    # 1. Both tests pass under --strict-markers -W error::pytest.PytestUnknownMarkWarning
    p = subprocess.run(
        [
            sys.executable, "-m", "pytest", str(test_file),
            "--strict-markers", "-W", "error::pytest.PytestUnknownMarkWarning",
            "-p", "df_req", "-q",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert p.returncode == 0 and "2 passed" in p.stdout, p.stdout + p.stderr

    # 2. -m "not sla and not upgrade" deselects BOTH (including auto-marked previous_base_url test!)
    p2 = subprocess.run(
        [
            sys.executable, "-m", "pytest", str(test_file),
            "--strict-markers", "-W", "error::pytest.PytestUnknownMarkWarning",
            "-p", "df_req", "-m", "not sla and not upgrade", "--collect-only", "-q",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert "2 deselected" in (p2.stdout + p2.stderr), p2.stdout + p2.stderr


# ---------------------------------------------------------------------------
# T7-06 [U] R->G: mutant runner passes -m "not sla and not upgrade"; pb does NOT
# ---------------------------------------------------------------------------
def test_t7_06_mutant_runner_excludes_sla_and_upgrade_pb_does_not():
    import gate_core

    common = dict(
        run_id="r1", net_name="n1", tests_dir="/t", plugin_path="/p",
        out_dir="/o", ctrl_dir="/c", scope=["REQ-01"], changed=[],
    )
    pb_cmd = gate_core._build_runner_cmd(**common, proxy_mode="pass", pair_tag="pb")
    assert "-m" not in pb_cmd, pb_cmd
    for m in ("M1", "M2", "M3"):
        m_cmd = gate_core._build_runner_cmd(**common, proxy_mode=m, pair_tag=m.lower())
        assert "-m" in m_cmd, m_cmd
        idx = m_cmd.index("-m")
        assert m_cmd[idx + 1] == "not sla and not upgrade", m_cmd


# ---------------------------------------------------------------------------
# T7-07 [U] R->G: preflight REFUSE on missing @pytest.mark.sla (A2-7.9) & stage 1 previous_base_url (A2-7.8)
# ---------------------------------------------------------------------------
def test_t7_07_preflight_refuses_missing_sla_and_stage1_previous_base_url(tmp_path, monkeypatch):
    repo, state, cfg = _setup_t7_repo(tmp_path)
    os.makedirs(os.path.join(repo, "plan", "stage-1"), exist_ok=True)
    os.makedirs(os.path.join(repo, "verification", "stage-1"), exist_ok=True)
    with open(os.path.join(repo, "plan", "stage-1", "ledger.md"), "w", encoding="utf-8") as f:
        f.write(
            "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: 1.0\nCONCURRENCY_LIMIT: 50\n"
            'SLA_PROBE_PATHS: /records\nREQ-01 | NEW | ok | ok | "ok"\n'
        )
    with open(os.path.join(repo, "plan", "stage-1", "state.json"), "w", encoding="utf-8") as f:
        json.dump(
            {
                "stage": 1,
                "status": "OPEN",
                "interface": "http",
                "health": "/health",
                "request_limit": 1.0,
                "concurrency_limit": 50,
                "sla_probe_paths": ["/records"],
                "ui_paths": ["/"],
                "baseline_reqs": [],
                "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "PENDING"}},
            },
            f,
        )
    # Test 1: stage 1 uses previous_base_url -> REFUSE
    tpath = os.path.join(repo, "verification", "stage-1", "test_s1.py")
    with open(tpath, "w", encoding="utf-8") as f:
        f.write(
            "import pytest\n\n"
            "@pytest.mark.req('REQ-01')\n"
            "def test_bad_prev(previous_base_url, http):\n"
            "    assert http.get(previous_base_url + '/health').status_code == 200\n"
        )
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "OPERATOR: s1")

    monkeypatch.delenv("DF_SEAT", raising=False)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    tp = _load_mod("tp_t7_07", os.path.join(ROOT, "bin", "test-preflight"))

    doc1, rc1 = tp.run_preflight(1, repo=repo, config_path=cfg)
    assert rc1 == 1 and doc1["status"] == "REFUSE", doc1
    assert any("previous_base_url is only available from stage 2" in r for r in doc1["reasons"]), doc1

    # Test 2: HTTP + numeric REQUEST_LIMIT without any @pytest.mark.sla test -> REFUSE with exact A2-7.9 text
    with open(tpath, "w", encoding="utf-8") as f:
        f.write(
            "import pytest\n\n"
            "@pytest.mark.req('REQ-01')\n"
            "def test_no_sla(http, base_url):\n"
            "    r = http.get(base_url + '/records')\n"
            "    assert r.status_code == 200 and r.json().get('count', 0) >= 1\n"
        )
    doc2, rc2 = tp.run_preflight(1, repo=repo, config_path=cfg)
    assert rc2 == 1 and doc2["status"] == "REFUSE", doc2
    want = (
        "REQUEST_LIMIT declared: add at least one @pytest.mark.sla test that seeds state to the size "
        "the spec states and drives concurrent reads and writes through the concurrent fixture "
        "(active, unskipped; in this stage's tests or an earlier stage's tests in force)"
    )
    assert want in doc2["reasons"], doc2["reasons"]
    assert any("active, unskipped" in r for r in doc2["reasons"]), doc2["reasons"]


# ---------------------------------------------------------------------------
# T7-08 [U] R->G: gate sla_decide parity 11/11 with sla_oracle.CASES
# ---------------------------------------------------------------------------
def test_t7_08_sla_decide_parity_11_cases():
    import gate_core

    oracle = _load_mod("sla_oracle_t7_08", os.path.join(FIX_SLA, "sla_oracle.py"))
    assert len(oracle.CASES) == 11
    for cid, limit, runs, want in oracle.CASES:
        got = gate_core.sla_decide(runs, limit)["status"]
        exp = "NEED_RUN_2" if want == "FAIL_RUN1_ONLY" else want
        assert got == exp, f"{cid}: got {got}, want {exp}"


# ---------------------------------------------------------------------------
# T7-13 [U] R->G: UI_PATHS code audit, schema, preview names, allowlists & rejection of ui-preview-9.jpg
# ---------------------------------------------------------------------------
def test_t7_13_ui_paths_code_audit_schema_and_preview_allowlists(tmp_path):
    import gate_core
    from dfturn import engine

    # 1. Zero hardcoded http://sut:8080/ in gate_core.py
    gc_src = open(os.path.join(ROOT, "verification", "lib", "gate_core.py"), encoding="utf-8").read()
    assert "http://sut:8080/" not in gc_src
    assert "DF_UI_PATHS" in gc_src

    # 2. Preview names by index 0..3
    assert gate_core._ui_preview_names_for_index(0) == ("ui-preview.jpg", "ui-preview-mobile.jpg")
    assert gate_core._ui_preview_names_for_index(1) == ("ui-preview-1.jpg", "ui-preview-1-mobile.jpg")
    assert gate_core._ui_preview_names_for_index(2) == ("ui-preview-2.jpg", "ui-preview-2-mobile.jpg")
    assert gate_core._ui_preview_names_for_index(3) == ("ui-preview-3.jpg", "ui-preview-3-mobile.jpg")

    # 3. Legacy '/' shape parity via _summarize_ui_audit_pages
    legacy_page = {
        "status": 200, "is_html": True, "interactive_controls": 4,
        "mobile_overflow_px": 0, "console_errors": [], "page_errors": [],
        "external_requests": [], "has_csp": True, "has_nosniff": True, "unlabeled_inputs": 0,
    }
    nested_single = {
        "pages": [dict(path="/", **legacy_page)],
        "summary": {
            "status": 200, "is_html": True, "interactive_controls": 4,
            "mobile_overflow_px": 0, "console_errors": 0, "page_errors": 0,
            "external_requests": 0, "has_csp": True, "has_nosniff": True, "unlabeled_inputs": 0,
        },
    }
    assert gate_core._summarize_ui_audit_pages(nested_single) == gate_core._summarize_ui_audit_pages(legacy_page)

    # 4. Allowlists accept idx 0..3 and REJECT ui-preview-9.jpg across _stage_previews, bin/run, and hookcheck
    run_mod = _load_mod("bin_run_t7_13", os.path.join(ROOT, "bin", "run"))
    hc_mod = _load_mod("dfref._hc_t7_13", os.path.join(ROOT, "bin", "lib", "dfref", "hookcheck.py"))

    good_names = [
        "ui-preview.jpg", "ui-preview-mobile.jpg",
        "ui-preview-1.jpg", "ui-preview-1-mobile.jpg",
        "ui-preview-2.jpg", "ui-preview-2-mobile.jpg",
        "ui-preview-3.jpg", "ui-preview-3-mobile.jpg",
    ]
    bad_names = ["ui-preview-0.jpg", "ui-preview-4.jpg", "ui-preview-9.jpg", "ui-preview-9-mobile.jpg"]

    for nm in good_names:
        assert run_mod.BUILDER_REVIEW_ALLOW_RX.fullmatch(f"review/stage-1/{nm}"), nm
        assert hc_mod.UI_PREVIEW_NAME_RX.fullmatch(nm), nm
        assert engine.UI_PREVIEW_NAME_RX.fullmatch(nm), nm
    for nm in bad_names:
        assert not run_mod.BUILDER_REVIEW_ALLOW_RX.fullmatch(f"review/stage-1/{nm}"), nm
        assert not hc_mod.UI_PREVIEW_NAME_RX.fullmatch(nm), nm
        assert not engine.UI_PREVIEW_NAME_RX.fullmatch(nm), nm

    # Check _stage_previews on a real temp repo
    repo, _, _ = _setup_t7_repo(tmp_path)
    rdir = os.path.join(repo, "review", "stage-1")
    os.makedirs(rdir, exist_ok=True)
    for nm in ("ui-preview.jpg", "ui-preview-1.jpg", "ui-preview-1-mobile.jpg", "ui-preview-9.jpg"):
        open(os.path.join(rdir, nm), "wb").write(b"jpg")
    found = engine._stage_previews(repo, 1)
    assert "review/stage-1/ui-preview.jpg" in found
    assert "review/stage-1/ui-preview-1.jpg" in found
    assert "review/stage-1/ui-preview-1-mobile.jpg" in found
    assert "review/stage-1/ui-preview-9.jpg" not in found


# ---------------------------------------------------------------------------
# T7-15 [U] G->G: ReadTimeout from pb timeout classified as PRODUCT / product_failure (regression lock)
# ---------------------------------------------------------------------------
def test_t7_15_read_timeout_classified_as_product_failure():
    import gate_core

    res = gate_core.classify_test_defect(
        [
            {
                "nodeid": "stage-1/test_api.py::test_slow_endpoint",
                "type": "requests.exceptions.ReadTimeout",
                "message": "HTTPConnectionPool(host='sut', port=8080): Read timed out. (read timeout=1.0)",
                "excerpt": "requests.exceptions.ReadTimeout: Read timed out. (read timeout=1.0)",
                "test_frames": ["stage-1/test_api.py:12"],
            }
        ],
        rc=1,
        test_sources={"verification/stage-1/test_api.py": "def test_slow_endpoint(http, base_url):\n    http.get(base_url + '/records')\n"},
        tests_total=1,
    )
    assert res["classification"] == "PRODUCT"
    assert len(res["product_failures"]) == 1
    assert res["reason"] == "product_failure"
    assert res["product_failures"][0]["defect_reason"] == "product_failure"
