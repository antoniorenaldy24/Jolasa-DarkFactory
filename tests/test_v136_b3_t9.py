"""V1.3.6 Batch 3 Commit 4 (T9): Verifier A/B harness & shared testlint.ast_preflight.

Contract: 22-b3-acceptance-spec.md §3.4 & §4 (8 pytest items, all 8 R->G: T9-01..T9-08).
"""
from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import os
import socketserver
import subprocess
import sys
import threading

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))

AB_SCRIPT = os.path.join(REPO_ROOT, "tools", "ab_verifier.py")
AB_SCENARIOS = os.path.join(REPO_ROOT, "tests", "fixtures", "b3", "ab_scenarios.json")


def _load_ab():
    assert os.path.isfile(AB_SCRIPT), "tools/ab_verifier.py missing"
    spec = importlib.util.spec_from_file_location("ab_verifier_mod", AB_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _clean_sla_test() -> str:
    return (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "@pytest.mark.sla\n"
        "def test_sla_ok(http, base_url, concurrent):\n"
        "    res = concurrent(10, lambda: http.get(base_url + '/ping'))\n"
        "    res.assert_sla()\n"
    )


def _hash_tree(root_dir: str) -> dict[str, str]:
    out = {}
    for dp, dirs, files in os.walk(root_dir):
        dirs.sort()
        for fn in sorted(files):
            fp = os.path.join(dp, fn)
            out[os.path.relpath(fp, root_dir)] = hashlib.sha256(open(fp, "rb").read()).hexdigest()
    return out


# ---------------------------------------------------------------------------
# T9-01 [U] R->G: --mock emits byte-identical JSON and Markdown across two runs
# ---------------------------------------------------------------------------
def test_t9_01_mock_byte_identical_json_and_markdown(tmp_path):
    assert os.path.isfile(AB_SCRIPT), "tools/ab_verifier.py missing"
    mock_fix = tmp_path / "mock.json"
    mock_fix.write_text(json.dumps({
        "baseline": "deepseek/deepseek-v4.1-flash-1017",
        "runs": [
            {"model": "deepseek/deepseek-v4.1-flash-1017", "scenario_id": "s1", "stage": 1,
             "requires_sla": True, "files": {"verification/stage-1/test_a.py": _clean_sla_test()},
             "finish_reason": "stop", "wall_s": 10.0, "cost_usd": 0.01},
            {"model": "cand/fast-model", "scenario_id": "s1", "stage": 1,
             "requires_sla": True, "files": {"verification/stage-1/test_a.py": _clean_sla_test()},
             "finish_reason": "stop", "wall_s": 6.5, "cost_usd": 0.02},
        ],
    }), encoding="utf-8")

    j1, m1 = tmp_path / "r1.json", tmp_path / "r1.md"
    j2, m2 = tmp_path / "r2.json", tmp_path / "r2.md"
    for jp, mp in ((j1, m1), (j2, m2)):
        r = subprocess.run(
            [sys.executable, AB_SCRIPT, "--mock", str(mock_fix), "--out-json", str(jp), "--out-md", str(mp)],
            capture_output=True, text=True,
        )
        assert r.returncode == 0, r.stdout + r.stderr
    assert j1.read_bytes() == j2.read_bytes()
    assert m1.read_bytes() == m2.read_bytes()
    doc = json.loads(j1.read_text(encoding="utf-8"))
    assert doc["verdict"]["winner"] == "cand/fast-model"


# ---------------------------------------------------------------------------
# T9-02 [U] R->G: Single arity bug / missing @sla / finish=length -> candidate never wins
# ---------------------------------------------------------------------------
def test_t9_02_hard_constraint_violations_prevent_candidate_win(tmp_path):
    ab = _load_ab()
    base_runs = [
        {"model": "base", "scenario_id": "s1", "stage": 1, "requires_sla": True,
         "files": {"verification/stage-1/test_a.py": _clean_sla_test()},
         "finish_reason": "stop", "wall_s": 20.0, "cost_usd": 0.01},
    ]

    # (a) One arity bug in candidate even though 10x faster
    bad_arity = (
        "import pytest\n"
        "def _h(a, b): return a + b\n"
        "@pytest.mark.sla\n"
        "def test_x(concurrent): _h(1); concurrent(2, lambda: 1).assert_sla()\n"
    )
    # (b) Missing @pytest.mark.sla
    bad_sla = "def test_x(concurrent): concurrent(2, lambda: 1).assert_sla()\n"
    # (c) finish_reason == "length"
    for label, src, fin in (
        ("arity", bad_arity, "stop"),
        ("missing_sla", bad_sla, "stop"),
        ("finish_length", _clean_sla_test(), "length"),
    ):
        fx = tmp_path / f"fx_{label}.json"
        fx.write_text(json.dumps({
            "baseline": "base",
            "runs": base_runs + [
                {"model": "cand", "scenario_id": "s1", "stage": 1, "requires_sla": True,
                 "files": {"verification/stage-1/test_a.py": src},
                 "finish_reason": fin, "wall_s": 1.0, "cost_usd": 0.01},
            ],
        }), encoding="utf-8")
        rep = ab.run_mock(str(fx), baseline="base", max_usd=1.0)
        assert rep["verdict"]["winner"] == "base", f"{label}: candidate unexpectedly won: {rep['verdict']}"
        assert rep["verdict"]["decision"] == "KEEP_BASELINE"


# ---------------------------------------------------------------------------
# T9-03 [U] R->G: K9.3 winning rule (both branches) and baseline retained otherwise
# ---------------------------------------------------------------------------
def test_t9_03_winning_rule_both_branches_and_keep_baseline():
    ab = _load_ab()
    # Branch 1: baseline violates hard constraint -> clean candidate wins even if slower
    v1 = ab.decide_winner("base", {
        "base": {"hard_100": False, "median_wall_s": 5.0},
        "cand": {"hard_100": True, "median_wall_s": 12.0},
    })
    assert v1["decision"] == "PROMOTE_CANDIDATE" and v1["winner"] == "cand"

    # Branch 2: both pass 100%, candidate median_wall_s <= 0.7 * baseline -> candidate wins
    v2 = ab.decide_winner("base", {
        "base": {"hard_100": True, "median_wall_s": 10.0},
        "cand": {"hard_100": True, "median_wall_s": 7.0},
    })
    assert v2["decision"] == "PROMOTE_CANDIDATE" and v2["winner"] == "cand"

    # Neither branch satisfied (both pass 100%, candidate is 0.71x baseline) -> KEEP_BASELINE
    v3 = ab.decide_winner("base", {
        "base": {"hard_100": True, "median_wall_s": 10.0},
        "cand": {"hard_100": True, "median_wall_s": 7.1},
    })
    assert v3["decision"] == "KEEP_BASELINE" and v3["winner"] == "base"


# ---------------------------------------------------------------------------
# T9-04 [U] R->G: Hard spend cap stops BEFORE exceeding --max-usd, status CAPPED, spent <= cap
# ---------------------------------------------------------------------------
def test_t9_04_spend_cap_halts_before_exceeding_max_usd(tmp_path):
    ab = _load_ab()
    calls = {"n": 0}

    class _StubHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            calls["n"] += 1
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            body = json.dumps({
                "choices": [{"message": {"content": f"```python\n{_clean_sla_test()}```"}, "finish_reason": "stop"}],
                "usage": {"cost": 0.05},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    socketserver.TCPServer.allow_reuse_address = True
    srv = socketserver.TCPServer(("127.0.0.1", 0), _StubHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # With pricing (0, 10.0/M) and max_tokens=4000 -> worst_case = $0.04/req; cap = $0.10 allows at most 2 calls
        rep = ab.run_live(
            scenarios_path=AB_SCENARIOS,
            baseline="m-base",
            candidates=["m-cand"],
            runs_per_pair=3,
            max_usd=0.10,
            base_url=f"http://127.0.0.1:{port}/v1",
            api_key="dummy-stub-key",
            max_tokens=4000,
            pricing_override={"m-base": (0.0, 10.0), "m-cand": (0.0, 10.0)},
        )
    finally:
        srv.shutdown()
        srv.server_close()

    assert rep["status"] == "CAPPED"
    assert rep["spent_usd"] <= 0.10 + 1e-9
    assert calls["n"] <= 2, f"made too many calls before cap: {calls['n']}"


# ---------------------------------------------------------------------------
# T9-05 [U] R->G: Live --runs 2 rejected; --mock allows <3 runs
# ---------------------------------------------------------------------------
def test_t9_05_live_runs_below_3_rejected_mock_allowed(tmp_path):
    assert os.path.isfile(AB_SCRIPT), "tools/ab_verifier.py missing"
    env = dict(os.environ, OPENROUTER_API_KEY="dummy-k")
    r_live = subprocess.run(
        [sys.executable, AB_SCRIPT, "--runs", "2"],
        env=env, capture_output=True, text=True,
    )
    assert r_live.returncode != 0
    assert "3" in (r_live.stdout + r_live.stderr)

    fx = tmp_path / "m1.json"
    fx.write_text(json.dumps({"baseline": "b", "runs": []}), encoding="utf-8")
    r_mock = subprocess.run(
        [sys.executable, AB_SCRIPT, "--mock", str(fx), "--runs", "1"],
        capture_output=True, text=True,
    )
    assert r_mock.returncode == 0, r_mock.stdout + r_mock.stderr


# ---------------------------------------------------------------------------
# T9-06 [U] R->G: testlint.ast_preflight vectors, bin/test-preflight imports it, host/opencode/** untouched
# ---------------------------------------------------------------------------
def test_t9_06_testlint_ast_preflight_and_profiles_untouched(tmp_path):
    from dfturn import testlint

    oc_dir = os.path.join(REPO_ROOT, "host", "opencode")
    before_oc = _hash_tree(oc_dir)

    # Vector 1: clean test -> 0 findings
    assert testlint.ast_preflight({"verification/stage-1/test_ok.py": _clean_sla_test()}, stage=1) == []

    # Vector 2: arity bug + undefined name + wait_for_function + stage-1 previous_base_url
    bad_src = (
        "def _f(a, b): return a + b\n"
        "def test_bad(page, previous_base_url):\n"
        "    _f(1)\n"
        "    page.wait_for_function('1')\n"
        "    assert unknown_sym == 1\n"
    )
    errs = testlint.ast_preflight({"verification/stage-1/test_bad.py": bad_src}, stage=1)
    joined = "\n".join(errs)
    assert "_f" in joined
    assert "wait_for_function" in joined
    assert "unknown_sym" in joined
    assert "previous_base_url" in joined

    # Stage 2 allows previous_base_url
    s2_ok = "def test_upg(previous_base_url):\n    assert previous_base_url\n"
    assert testlint.ast_preflight({"verification/stage-2/test_u.py": s2_ok}, stage=2) == []

    # bin/test-preflight actually imports testlint
    tp_src = open(os.path.join(REPO_ROOT, "bin", "test-preflight"), encoding="utf-8").read()
    assert "testlint" in tp_src and "testlint.ast_preflight(" in tp_src

    # Running ab_verifier --mock never modifies host/opencode/**
    fx = tmp_path / "m.json"
    fx.write_text(json.dumps({"baseline": "b", "runs": []}), encoding="utf-8")
    r = subprocess.run([sys.executable, AB_SCRIPT, "--mock", str(fx)], capture_output=True, text=True)
    assert r.returncode == 0
    assert _hash_tree(oc_dir) == before_oc


# ---------------------------------------------------------------------------
# T9-07 [U] R->G: Local OpenRouter stub: canary key ONLY in Authorization header, never stdout/report
# ---------------------------------------------------------------------------
def test_t9_07_local_stub_key_only_in_auth_header_never_leaks(tmp_path):
    assert os.path.isfile(AB_SCRIPT), "tools/ab_verifier.py missing"
    canary_key = "canary-openrouter-secret-998877"
    seen_headers: list[str] = []

    class _AuthStub(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen_headers.append(self.headers.get("Authorization", ""))
            _ = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            body = json.dumps({
                "choices": [{"message": {"content": f"```python\n{_clean_sla_test()}```"}, "finish_reason": "stop"}],
                "usage": {"cost": 0.001},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    scn_1 = tmp_path / "scn1.json"
    scn_1.write_text(json.dumps({"scenarios": [{"id": "s1", "stage": 1, "requires_sla": True, "prompt": "hi"}]}), encoding="utf-8")
    out_j, out_m = tmp_path / "out.json", tmp_path / "out.md"

    socketserver.TCPServer.allow_reuse_address = True
    srv = socketserver.TCPServer(("127.0.0.1", 0), _AuthStub)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        env = dict(os.environ, OPENROUTER_API_KEY=canary_key)
        r = subprocess.run(
            [
                sys.executable, AB_SCRIPT,
                "--scenarios", str(scn_1),
                "--baseline", "deepseek/deepseek-v4.1-flash-1017",
                "--runs", "3",
                "--max-usd", "0.50",
                "--base-url", f"http://127.0.0.1:{port}/v1",
                "--out-json", str(out_j),
                "--out-md", str(out_m),
            ],
            env=env, capture_output=True, text=True,
        )
    finally:
        srv.shutdown()
        srv.server_close()

    assert r.returncode == 0, r.stdout + r.stderr
    assert len(seen_headers) == 3
    assert all(h == f"Bearer {canary_key}" for h in seen_headers)
    assert canary_key not in r.stdout and canary_key not in r.stderr
    assert canary_key not in out_j.read_text(encoding="utf-8")
    assert canary_key not in out_m.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# T9-08 [U] R->G: ab_scenarios.json has A3-17 (i)+(ii); (ii) classified as product failure
# ---------------------------------------------------------------------------
def test_t9_08_ab_scenarios_a3_17_arity_and_product_body_classification():
    from dfturn import testlint

    assert os.path.isfile(AB_SCENARIOS), "tests/fixtures/b3/ab_scenarios.json missing"
    doc = json.loads(open(AB_SCENARIOS, encoding="utf-8").read())
    scns = {s.get("a3_17_kind"): s for s in (doc.get("scenarios") or [])}
    assert "runtime_arity_trap" in scns
    assert "product_body_exception_name" in scns

    # (i) Runtime arity trap caught by testlint.ast_preflight
    s_arity = scns["runtime_arity_trap"]
    errs = testlint.ast_preflight(s_arity["reference_buggy_files"], stage=s_arity["stage"])
    assert any(s_arity["expected_ast_defect_substr"] in e for e in errs), errs

    # (ii) Product HTTP 500 body containing exception name stays classified as product_failure (NOT TEST_DEFECT)
    gc_path = os.path.join(REPO_ROOT, "verification", "lib", "gate_core.py")
    spec = importlib.util.spec_from_file_location("gate_core_t9", gc_path)
    gc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gc)
    sample = scns["product_body_exception_name"]["junit_failure_sample"]
    cls_res = gc.classify_test_defect([sample])
    assert cls_res["defects"] == [], f"false TEST_DEFECT on product body: {cls_res}"
    assert len(cls_res["product_failures"]) == 1
    assert cls_res["product_failures"][0]["defect_reason"] == "product_failure"
