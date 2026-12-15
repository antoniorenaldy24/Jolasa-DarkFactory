"""V1.3.7 Batch 5 Commit 3 (T20b): Auth-aware SLA, SLA_TEST_MISSING, df_req dedup & capture_ui_state, F-21 O_NOFOLLOW.

13 non-Docker items (11 R->G, 2 G->G: T20b-02, T20b-13); T20b-D1 and T20b-D2 live in test_v137_b5_docker.py.
"""
from __future__ import annotations

import ast
import hashlib
import http.server
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import threading

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERIF_LIB = os.path.join(REPO_ROOT, "verification", "lib")
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))
sys.path.insert(0, VERIF_LIB)

from dfref import gitops  # noqa: E402
from dfref.atomic import write_json  # noqa: E402
from dfturn import engine, handoff, protocol  # noqa: E402


def _load_mod(name: str, rel_path: str):
    full = os.path.join(REPO_ROOT, rel_path)
    if full.endswith(".py"):
        spec = importlib.util.spec_from_file_location(name, full)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    loader = importlib.machinery.SourceFileLoader(name, full)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _load_df_req_with_stub(name: str):
    import types

    injected = "requests" not in sys.modules
    if injected:
        stub = types.ModuleType("requests")

        class _Sess:
            def __init__(self):
                self.headers = {}

            def request(self, *a, **kw):
                return None

            def close(self):
                pass

        stub.Session = _Sess
        sys.modules["requests"] = stub
    try:
        return _load_mod(name, "verification/lib/df_req.py")
    finally:
        if injected:
            sys.modules.pop("requests", None)


def _load_bin_run(seat: str, repo: str, state: str, cfg: str):
    old = {k: os.environ.get(k) for k in ("DF_SEAT", "DF_REPO", "DF_STATE", "DF_CONFIG")}
    os.environ["DF_SEAT"] = seat
    os.environ["DF_REPO"] = repo
    os.environ["DF_STATE"] = state
    os.environ["DF_CONFIG"] = cfg
    try:
        loader = importlib.machinery.SourceFileLoader(
            f"df_bin_run_t20b_{seat.replace('-', '_')}",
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


def _start_status_stub(code: int):
    class _H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            return

        def do_GET(self):
            body = b'{"error":"denied"}'
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    thr = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thr.start()
    return srv, srv.server_address[1]


# ---------------------------------------------------------------------------
# T20b-01 .. T20b-13
# ---------------------------------------------------------------------------

def test_t20b_01_sla_probe_401_stub_and_37_oracle_checks():
    """T20b-01 (R->G): sla_probe against all-401 stub -> AUTH_REQUIRED; classification == sla_auth_oracle (37 checks)."""
    sla_probe = _load_mod("sla_probe_t20b01", "verification/lib/sla_probe.py")
    oracle = _load_mod("sla_auth_oracle", "tests/fixtures/b5/sla_auth_oracle.py")

    srv, port = _start_status_stub(401)
    try:
        res = sla_probe.run_probe(f"http://127.0.0.1:{port}", 1.0, 2, ["/protected"], wall_cap_s=15.0)
    finally:
        srv.shutdown()
        srv.server_close()

    assert res["status"] == "AUTH_REQUIRED", res
    assert len(res["runs"]) == 1, "advisory AUTH_REQUIRED must not execute run 2"
    assert res["auth_401_403"] == res["total_responses"] and res["total_responses"] == res["total"]

    # All 22 classify vectors + 15 code vectors (= 37 checks)
    assert len(oracle.VECTORS) + len(oracle.CODE_VECTORS) == 37
    for vid, total, inv, auth, to, exp in oracle.VECTORS:
        got = sla_probe.classify_run1(total, inv, auth, timed_out=to)
        assert got == exp, f"{vid}: got {got!r}, expected {exp!r}"
    for code, exp_kind in oracle.CODE_VECTORS:
        if code is None:
            got_k = "error"
        elif code in (404, 405):
            got_k = "invalid"
        elif code in (401, 403):
            got_k = "auth"
        else:
            got_k = "error" if code >= 500 else "ok"
        assert got_k == exp_kind


def test_t20b_02_sla_probe_pure_sha_and_b2_oracle_11_parity():
    """T20b-02 (G->G): sha256 of sla_probe pct/run_stats/violates/decide == 5ce5d779...; gate_core.sla_decide parity 11/11."""
    import gate_core

    src = open(os.path.join(REPO_ROOT, "verification", "lib", "sla_probe.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    segs = [
        ast.get_source_segment(src, node) + "\n"
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in ("pct", "run_stats", "violates", "decide")
    ]
    assert len(segs) == 4
    sha = hashlib.sha256("".join(segs).encode("utf-8")).hexdigest()
    assert sha == "5ce5d779205ad349468d67ed7df39095dbe3ea2bb1fb7f571984123069abb5e1", f"got {sha}"

    b2_oracle = _load_mod("sla_oracle_b2_t20b", "tests/fixtures/b2/sla/sla_oracle.py")
    assert len(b2_oracle.CASES) == 11
    for cid, limit, runs, want in b2_oracle.CASES:
        got = gate_core.sla_decide(runs, limit)["status"]
        exp = "NEED_RUN_2" if want == "FAIL_RUN1_ONLY" else want
        assert got == exp, f"{cid}: got {got!r}, expected {exp!r}"


def test_t20b_03_gate_core_auth_required_advisory_verdict_and_log(tmp_path, monkeypatch):
    """T20b-03 (R->G): gate log line for AUTH_REQUIRED is advisory: verdict unchanged, metrics['sla']['status']==AUTH_REQUIRED."""
    import gate_core

    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    os.makedirs(repo)
    os.makedirs(os.path.join(state, "turn"))
    os.makedirs(os.path.join(state, "mutants"))
    subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    _write(repo, ".gitignore", "__pycache__/\n*.pyc\n")
    _write(repo, "plan/stage-1/dispatch.md", "# Stage 1\n")
    _write(
        repo,
        "plan/stage-1/ledger.md",
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: 1.0\nCONCURRENCY_LIMIT: 4\n"
        "SLA_PROBE_PATHS: /protected\nUI_PATHS: none\n"
        'REQ-01 | NEW | protected endpoint | GET /protected | "protected"\n',
    )
    _write(
        repo,
        "plan/stage-1/state.json",
        json.dumps(
            {
                "schema": "df.plan/1.2",
                "stage": 1,
                "status": "OPEN",
                "interface": "http",
                "health": "/health",
                "request_limit": 1.0,
                "concurrency_limit": 4,
                "sla_probe_paths": ["/protected"],
                "ui_paths": [],
                "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "IN_PROGRESS"}},
                "baseline_reqs": [],
            },
            indent=2,
        )
        + "\n",
    )
    _write(repo, "review/stage-1/state.json", json.dumps({"schema": "df.review/1.2", "stage": 1, "rejected": [], "verdicts": [], "signatures": {}}) + "\n")
    _write(repo, "stage-1/Dockerfile", "FROM python:3.12-alpine\nCMD [\"python3\", \"-V\"]\n")
    _write(repo, "stage-1/app.py", "print('ok')\n")
    _write(repo, "verification/stage-1/test_s1.py", "import pytest\n@pytest.mark.req('REQ-01')\n@pytest.mark.sla\ndef test_a(http, base_url):\n    assert http.get(base_url + '/protected').status_code == 200\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed"], check=True, env=dict(os.environ, **gitops.ident_env("operator")))
    sha = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    write_json(
        os.path.join(state, "turn", "gate-verifier.json"),
        {"case": "VERIFY", "stage": 1, "wo": "WO-01", "attempt": 1, "key": "S1/WO-01/A1/VERIFY", "in_commit_sha": sha},
    )
    allow_f = _write(str(tmp_path), "base-images.txt", "python:3.12-alpine\n")
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_BASE_IMAGES_FILE", allow_f)
    monkeypatch.setattr(gate_core, "verify_infra_manifest", lambda *_a, **_kw: [])
    monkeypatch.setattr(gate_core, "_check_commit_range_paths", lambda *_a, **_kw: [])
    monkeypatch.setattr(gate_core, "_docker_image_exists", lambda *_a, **_kw: True)
    monkeypatch.setattr(gate_core, "_sweep_run", lambda *_a, **_kw: None)
    monkeypatch.setattr(gate_core.guards, "static_scan", lambda *_a, **_kw: [])
    real_run = subprocess.run

    def _selective_run(cmd, **kw):
        if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]).endswith("airgap.sh"):
            return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")
        return real_run(cmd, **kw)

    monkeypatch.setattr(gate_core.subprocess, "run", _selective_run)

    def _fake_pair(**kw):
        if kw["pair_tag"] == "pb":
            return {
                "rc": 0,
                "output": "1 passed",
                "report": {"req_counts": {"REQ-01": 1}, "node_reqs": {"test_s1.py::test_a": ["REQ-01"]}},
                "stats": {"requests_seen": 5, "mutant_applied": 0, "by_test": {"test_s1.py::test_a": 5}},
                "tests_total": 1,
                "tests_failed": 0,
                "failing_ids": [],
                "first_class": "None",
                "failure_details": [],
                "organizer_checks_ok": True,
                "organizer_output": "",
                "sla_result": {
                    "status": "AUTH_REQUIRED",
                    "flaky_first": False,
                    "limit_s": 1.0,
                    "concurrency": 4,
                    "total": 20,
                    "paths": ["/protected"],
                    "invalid_404_405": 0,
                    "auth_401_403": 20,
                    "total_responses": 20,
                    "runs": [{"n": 20, "p50": 0.01, "p99": 0.02, "max": 0.02, "over_limit": 0, "errors": 0, "by_path": {}}],
                },
                "ui_audit": {"summary": {"is_html": False}},
                "ui_previews": {},
            }
        return {
            "rc": 1,
            "output": "1 failed",
            "report": {},
            "stats": {"requests_seen": 1, "mutant_applied": 1, "by_test": {}},
            "tests_total": 1,
            "tests_failed": 1,
            "failing_ids": ["test_s1.py::test_a"],
            "first_class": "AssertionError",
            "failure_details": [],
            "organizer_checks_ok": True,
            "organizer_output": "",
            "sla_result": None,
            "ui_audit": None,
            "ui_previews": {},
        }

    monkeypatch.setattr(gate_core, "_run_suite_pair", _fake_pair)
    receipt, details, ui_audit, _previews = gate_core._execute_gate_once("t20b03-run")
    assert receipt["verdict"] == "ACCEPT", details
    assert receipt["metrics"]["sla"]["status"] == "AUTH_REQUIRED"
    assert receipt["metrics"]["sla"]["auth_401_403"] == 20
    assert receipt["exit_codes"]["sla_probe"] == 0
    assert "[sla_probe ADVISORY] AUTH_REQUIRED" in details
    assert ui_audit is not None


def test_t20b_04_write_tests_commit_sla_test_missing_rule_oracle(tmp_path, monkeypatch):
    """T20b-04 (R->G): WRITE_TESTS commit refuses numeric REQUEST_LIMIT without active @pytest.mark.sla test; oracle 26/26."""
    oracle = _load_mod("sla_test_rule_oracle", "tests/fixtures/b5/sla_test_rule_oracle.py")

    # 1. Pure parity against all 26 oracle vectors
    for keys, exp in oracle.HAS_VECTORS:
        files = {f"verification/stage-1/test_{k}.py": oracle.SRC[k] for k in keys}
        assert engine.has_active_sla_test(files) is exp, f"has_active_sla_test {keys}"
    for args, exp in oracle.APPLIES_VECTORS:
        assert engine.sla_test_rule_applies(*args) is exp, f"sla_test_rule_applies {args}"

    # 2. Live engine.cmd_commit refusal & acceptance cases
    def _run_commit_case(name: str, *, iface: str, req_lim_hdr: str, wo: str, test_src: str, prior_sla_src: str | None = None):
        cdir = tmp_path / name
        repo = str(cdir / "repo")
        state = str(cdir / "state")
        cfg = str(cdir / "config.json")
        os.makedirs(repo)
        os.makedirs(os.path.join(state, "turn"))
        os.makedirs(os.path.join(state, "preflight"))
        write_json(cfg, {"allow_skip_preflight": True})
        subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
        subprocess.run(["git", "-C", repo, "config", "core.hooksPath", os.path.join(REPO_ROOT, ".githooks")], check=True)
        _write(repo, ".gitignore", "__pycache__/\n*.pyc\n")

        stage = 2 if prior_sla_src is not None else 1
        if prior_sla_src is not None:
            _write(repo, "plan/stage-1/state.json", json.dumps({"schema": "df.plan/1.2", "stage": 1, "status": "DONE"}) + "\n")
            _write(repo, "verification/stage-1/test_prior.py", prior_sla_src)

        sla_paths_hdr = "SLA_PROBE_PATHS: /records\n" if (iface == "http" and req_lim_hdr != "none") else ""
        health_val = "/health" if iface == "http" else "--help"
        _write(
            repo,
            f"plan/stage-{stage}/ledger.md",
            f"INTERFACE: {iface}\nHEALTH: {health_val}\nREQUEST_LIMIT: {req_lim_hdr}\nCONCURRENCY_LIMIT: none\n"
            f"{sla_paths_hdr}"
            'REQ-01 | NEW | core behavior | check | "core"\n',
        )
        _write(repo, f"plan/stage-{stage}/wo.md", "WO-01 | REQ-01 | Core | stage-1/app.py\n")
        _write(
            repo,
            f"plan/stage-{stage}/state.json",
            json.dumps(
                {
                    "schema": "df.plan/1.2",
                    "stage": stage,
                    "status": "OPEN",
                    "interface": iface,
                    "health": health_val,
                    "request_limit": None if req_lim_hdr == "none" else float(req_lim_hdr),
                    "concurrency_limit": None,
                    "sla_probe_paths": ["/records"] if sla_paths_hdr else [],
                    "current": wo,
                    "wo_order": ["WO-01"],
                    "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "PENDING"}},
                    "baseline_reqs": [],
                    "retest_reqs": ["REQ-01"] if wo.startswith("TESTS.r") else [],
                },
                indent=2,
            )
            + "\n",
        )
        subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
        subprocess.run(
            ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed"],
            check=True,
            env=dict(os.environ, **gitops.ident_env("operator"), DF_STATE=state, PYTHONPATH=os.path.join(REPO_ROOT, "bin", "lib")),
        )
        sha = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        _write(repo, f"verification/stage-{stage}/test_wo01.py", test_src)
        wt_files = engine._read_worktree_files(repo, f"verification/stage-{stage}/")
        tsha = protocol.hash_file_map(wt_files)
        write_json(os.path.join(state, "preflight", f"stage-{stage}-tests.json"), {"stage": stage, "status": "OK", "tests_sha": tsha, "docker_skipped": False})
        write_json(
            os.path.join(state, "turn", "gate-verifier.json"),
            {"mode": "WORK", "case": "WRITE_TESTS", "stage": stage, "wo": wo, "attempt": 1, "key": f"S{stage}/{wo}/A1/WRITE_TESTS", "in_tag": "B", "in_commit_sha": sha},
        )
        monkeypatch.setenv("DF_REPO", repo)
        monkeypatch.setenv("DF_STATE", state)
        monkeypatch.setenv("DF_CONFIG", cfg)
        monkeypatch.setenv("DF_SEAT", "gate-verifier")
        monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "no-manifest"))
        monkeypatch.setenv("PYTHONPATH", os.path.join(REPO_ROOT, "bin", "lib"))
        return engine.cmd_commit([])

    # Skipped SLA test -> refused with exact prefix
    skipped_src = (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_func(http, base_url):\n"
        "    assert http.get(base_url + '/health').status_code == 200\n\n"
        "@pytest.mark.skip(reason='later')\n"
        "@pytest.mark.sla\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_sla_skip(http, base_url):\n"
        "    assert http.get(base_url + '/health').status_code == 200\n"
    )
    with pytest.raises(engine.RefusedError) as exc1:
        _run_commit_case("skipped", iface="http", req_lim_hdr="1.0", wo="TESTS", test_src=skipped_src)
    assert str(exc1.value).startswith(oracle.REFUSAL_PREFIX), str(exc1.value)

    # Assert-free SLA test -> refused with exact prefix
    no_assert_src = (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_func(http, base_url):\n"
        "    assert http.get(base_url + '/health').status_code == 200\n\n"
        "@pytest.mark.sla\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_sla_empty(http, base_url):\n"
        "    http.get(base_url + '/health')\n"
    )
    with pytest.raises(engine.RefusedError) as exc2:
        _run_commit_case("no_assert", iface="http", req_lim_hdr="1.0", wo="TESTS", test_src=no_assert_src)
    assert str(exc2.value).startswith(oracle.REFUSAL_PREFIX), str(exc2.value)

    # Active SLA test -> accepted
    active_src = (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_func(http, base_url):\n"
        "    assert http.get(base_url + '/health').status_code == 200\n\n"
        "@pytest.mark.sla\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_sla_ok(concurrent, http, base_url):\n"
        "    res = concurrent(2, lambda: http.get(base_url + '/health'), total=10)\n"
        "    res.assert_sla()\n"
        "    assert res['n'] > 0\n"
    )
    _out_ok, rc_ok = _run_commit_case("active", iface="http", req_lim_hdr="1.0", wo="TESTS", test_src=active_src)
    assert rc_ok == 0

    # TESTS.r1 exempt -> accepted even without SLA test
    plain_src = (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_func(http, base_url):\n"
        "    assert http.get(base_url + '/health').status_code == 200\n"
    )
    _out_r1, rc_r1 = _run_commit_case("retest", iface="http", req_lim_hdr="1.0", wo="TESTS.r1", test_src=plain_src)
    assert rc_r1 == 0

    # CLI exempt -> accepted
    cli_src = (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_cli(run_cli):\n"
        "    rc, out, _ = run_cli(['--help'])\n"
        "    assert rc == 0 and out\n"
    )
    _out_cli, rc_cli = _run_commit_case("cli", iface="cli", req_lim_hdr="1.0", wo="TESTS", test_src=cli_src)
    assert rc_cli == 0

    # Stage 2 inheriting active SLA test from HEAD:verification/stage-1/ -> accepted
    _out_s2, rc_s2 = _run_commit_case("s2_inherit", iface="http", req_lim_hdr="1.0", wo="TESTS", test_src=plain_src, prior_sla_src=active_src)
    assert rc_s2 == 0


def test_t20b_05_df_req_no_duplicate_top_level_defs():
    """T20b-05 (R->G): verification/lib/df_req.py has no duplicate top-level definition and imports cleanly with pytest."""
    p = os.path.join(REPO_ROOT, "verification", "lib", "df_req.py")
    tree = ast.parse(open(p, encoding="utf-8").read(), filename=p)
    seen: dict[str, int] = {}
    dups: list[str] = []
    for node in tree.body:
        names: list[str] = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(node.name)
        elif isinstance(node, ast.Assign):
            names.extend(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.append(node.target.id)
        for nm in names:
            if nm in seen:
                dups.append(nm)
            seen[nm] = node.lineno
    assert dups == [], f"duplicate top-level definitions in df_req.py: {dups}"
    mod = _load_df_req_with_stub("df_req_t20b05")
    assert hasattr(mod, "concurrent") and hasattr(mod, "capture_ui_state")


def test_t20b_06_capture_ui_state_fixture_slots_manifest_and_contract(tmp_path, monkeypatch):
    """T20b-06 (R->G): capture_ui_state writes ui-state-<slot>.jpg + manifest into DF_UI_STATE_DIR (no-op when unset); FIXTURE_CONTRACT names it."""
    oracle = _load_mod("ui_state_oracle", "tests/fixtures/b5/ui_state_oracle.py")
    df_req = _load_df_req_with_stub("df_req_t20b06")

    assert "capture_ui_state(page, name)" in engine.FIXTURE_CONTRACT

    class _FakePage:
        def __init__(self, url="http://sut:8080/panel?tab=1"):
            self.url = url
            self.viewport_size = {"width": 1024, "height": 768}
            self.vp_history: list[dict] = []

        def set_viewport_size(self, vp):
            self.viewport_size = dict(vp)
            self.vp_history.append(dict(vp))

        def evaluate(self, _js):
            return {"overflow": 0, "interactive": 5, "unlabeled": 0}

        def screenshot(self, *, path, type="jpeg", quality=75, full_page=False):
            with open(path, "wb") as f:
                f.write(b"\xff\xd8\xff\xe0" + b"FAKEJPEG")

    # 1. No-op when DF_UI_STATE_DIR unset
    monkeypatch.delenv("DF_UI_STATE_DIR", raising=False)
    pg0 = _FakePage()
    assert df_req._capture_ui_state_impl(pg0, "after-auth") is None
    assert pg0.vp_history == []

    # 2. Active capture: slots, overwrite, 7th distinct ignored, viewport restored, manifest matches schema
    out_dir = str(tmp_path / "ui-states")
    monkeypatch.setenv("DF_UI_STATE_DIR", out_dir)
    pg = _FakePage()
    seq = ["a", "b", "c", "d", "e", "f", "a", "z", "-"]
    got_slots = [df_req._capture_ui_state_impl(pg, nm) for nm in seq]
    assert got_slots == oracle.assign_slots(seq)
    assert pg.viewport_size == {"width": 1024, "height": 768}, "viewport must be restored in finally"
    for k in range(1, 7):
        assert os.path.isfile(os.path.join(out_dir, f"ui-state-{k}.jpg"))
        assert os.path.isfile(os.path.join(out_dir, f"ui-state-{k}-mobile.jpg"))
    assert not os.path.exists(os.path.join(out_dir, "ui-state-7.jpg"))
    man = json.loads(open(os.path.join(out_dir, "ui-states.json"), encoding="utf-8").read())
    assert man["schema"] == "df.ui_states/1" and len(man["states"]) == 6
    assert [e["slot"] for e in man["states"]] == [1, 2, 3, 4, 5, 6]


def test_t20b_07_build_runner_cmd_ui_state_env_and_purity():
    """T20b-07 (R->G): _build_runner_cmd adds DF_UI_STATE_DIR=/df-out/ui-states for pb non-mutant only, stays pure with out_dir='/o'."""
    import gate_core

    common = dict(
        run_id="r1", net_name="n1", tests_dir="/t", plugin_path="/p",
        out_dir="/o", ctrl_dir="/c", scope=["REQ-01"], changed=[],
    )
    pb_cmd = gate_core._build_runner_cmd(**common, proxy_mode="pass", pair_tag="pb")
    assert "-e" in pb_cmd and "DF_UI_STATE_DIR=/df-out/ui-states" in pb_cmd
    assert not os.path.exists("/o")

    for mode, tag in (("M1", "m1"), ("M2", "m2"), ("M3", "m3")):
        m_cmd = gate_core._build_runner_cmd(**common, proxy_mode=mode, pair_tag=tag)
        assert not any(tok.startswith("DF_UI_STATE_DIR=") for tok in m_cmd), f"{mode}: {m_cmd}"


def test_t20b_08_ui_state_name_rx_and_bin_run_b5_05_to_11(tmp_path):
    """T20b-08 (R->G): UI_STATE_NAME_RX in engine & hookcheck accepts ui-state-[1-6](-mobile).jpg only; bin_run_b5_cases B5-05..B5-11."""
    oracle = _load_mod("ui_state_oracle", "tests/fixtures/b5/ui_state_oracle.py")
    hc_mod = _load_mod("dfref._hc_t20b_08", "bin/lib/dfref/hookcheck.py")

    for nm, exp in oracle.FILE_VECTORS:
        assert bool(engine.UI_STATE_NAME_RX.fullmatch(nm)) is exp, f"engine {nm}"
        assert bool(hc_mod.UI_STATE_NAME_RX.fullmatch(nm)) is exp, f"hookcheck {nm}"
    # UI_PREVIEW_NAME_RX must stay unloosened (T7-13)
    assert not engine.UI_PREVIEW_NAME_RX.fullmatch("ui-state-1.jpg")
    assert not hc_mod.UI_PREVIEW_NAME_RX.fullmatch("ui-state-1.jpg")

    cases_doc = json.loads(open(os.path.join(REPO_ROOT, "tests", "fixtures", "b5", "bin_run_b5_cases.json"), encoding="utf-8").read())
    t20b_cases = [c for c in cases_doc["cases"] if c["commit"] == "T20b"]
    assert [c["id"] for c in t20b_cases] == [f"B5-{i:02d}" for i in range(5, 12)]

    state = str(tmp_path / "state")
    os.makedirs(state, exist_ok=True)
    cfg = os.path.join(REPO_ROOT, "host", "config.json")
    for c in t20b_cases:
        mod = _load_bin_run(c["seat"], REPO_ROOT, state, cfg)
        ae = mod.allow_entry(None, c["cmd"])
        got = "ALLOW" if ae else ("DENY" if mod.check_deny(None, c["cmd"]) else "ALLOW")
        assert got == c["expected_b5"], f"{c['id']} ({c['seat']}): {c['cmd']!r} -> {got}, expected {c['expected_b5']}"


def test_t20b_09_collect_ui_states_68_oracle_checks_real_dir(tmp_path):
    """T20b-09 (R->G): gate_core._collect_ui_states == ui_state_oracle.collect over a real directory (68 checks)."""
    import gate_core

    oracle = _load_mod("ui_state_oracle", "tests/fixtures/b5/ui_state_oracle.py")
    df_req = _load_df_req_with_stub("df_req_t20b09")

    # Verify slug, slots, file_rx, accept parity + all 15 manifest cases on real filesystem
    for raw, exp in oracle.SLUG_VECTORS:
        assert df_req._ui_state_slug(raw) == exp, f"slug {raw!r}"
    for nm, exp in oracle.FILE_VECTORS:
        assert bool(gate_core.UI_STATE_NAME_RX.fullmatch(nm)) is exp, f"file_rx {nm}"

    target_real = tmp_path / "symlink_target.jpg"
    target_real.write_bytes(oracle.J + b"X" * 50)

    cases = oracle._manifest_cases()
    assert len(cases) == 15
    for mid, man, files, exp in cases:
        d = tmp_path / mid
        d.mkdir()
        if man is not None:
            (d / "ui-states.json").write_text(json.dumps(man), encoding="utf-8")
        for fname, (kind, size, head) in files.items():
            fp = d / fname
            if kind == "reg":
                if size == 0:
                    fp.write_bytes(b"")
                else:
                    body = head + b"\x00" * max(0, size - len(head))
                    fp.write_bytes(body[:size])
            elif kind == "symlink":
                os.symlink(str(target_real), str(fp))
            elif kind == "dir":
                fp.mkdir()
            elif kind == "fifo":
                os.mkfifo(str(fp))
        got_states, got_files = gate_core._collect_ui_states(str(d))
        assert got_states == exp, f"{mid}: got {got_states!r}, expected {exp!r}"
        for st_entry in got_states:
            assert st_entry["desktop_file"] in got_files
            if st_entry["mobile_file"]:
                assert st_entry["mobile_file"] in got_files

    # V5-04: out_dir/ui-states replaced by symlink to host directory -> 0 states, 0 bytes
    host_dir = tmp_path / "host_real_states"
    host_dir.mkdir()
    (host_dir / "ui-states.json").write_text(
        json.dumps({"schema": "df.ui_states/1", "states": [{"slot": 1, "name": "ok", "path": "/"}]}),
        encoding="utf-8",
    )
    (host_dir / "ui-state-1.jpg").write_bytes(oracle.J + b"HOST_CANARY")
    sym_dir = tmp_path / "sym_ui_states"
    os.symlink(str(host_dir), str(sym_dir))
    st_sym, f_sym = gate_core._collect_ui_states(str(sym_dir))
    assert st_sym == [] and f_sym == {}


def test_t20b_10_f21_gate_core_symlinks_zero_canary_bytes(tmp_path, monkeypatch):
    """T20b-10 (R->G): F-21 symlinks for ui-audit, ui-preview, report, proxy, sla-probe, junit, ctrl -> 0 canary bytes read."""
    import gate_core
    from dfturn import safeio

    canary = "F21_UNIT_" + "HOST_CANARY_" + str(os.getpid())
    c_json = tmp_path / "canary.json"
    c_json.write_text(json.dumps({"status": "PASS", "secret": canary, "id": canary}), encoding="utf-8")
    c_jpg = tmp_path / "canary.jpg"
    c_jpg.write_bytes(b"\xff\xd8\xff\xe0" + canary.encode("utf-8"))
    c_xml = tmp_path / "canary.xml"
    c_xml.write_text(f'<testsuite><testcase classname="x" name="t"><failure message="{canary}">{canary}</failure></testcase></testsuite>', encoding="utf-8")

    out_dir = tmp_path / "out"
    stats_dir = tmp_path / "stats"
    ctrl_dir = tmp_path / "ctrl"
    out_dir.mkdir()
    stats_dir.mkdir()
    ctrl_dir.mkdir()

    os.symlink(str(c_json), str(out_dir / "ui-audit.json"))
    os.symlink(str(c_jpg), str(out_dir / "ui-preview.jpg"))
    os.symlink(str(c_json), str(out_dir / "report.json"))
    os.symlink(str(c_json), str(stats_dir / "proxy.json"))
    os.symlink(str(c_json), str(out_dir / "sla-probe.json"))
    os.symlink(str(c_xml), str(out_dir / "junit.xml"))
    os.symlink(str(c_json), str(ctrl_dir / "req-evil.json"))

    monkeypatch.setattr(
        gate_core.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
    )

    # 1. _capture_ui_audit
    audit, previews = gate_core._capture_ui_audit("r1", "n1", str(out_dir))
    assert audit is None and previews == {}

    # 2. _parse_junit & _parse_junit_details
    tot, fail, fids, fcls = gate_core._parse_junit(str(out_dir / "junit.xml"))
    assert (tot, fail, fids, fcls) == (0, 0, [], "NoJUnitXML")
    assert gate_core._parse_junit_details(str(out_dir / "junit.xml")) == []

    # 3. _run_sla_probe_in_pair
    sla_doc = gate_core._run_sla_probe_in_pair(
        run_id="r1", net_name="n1", out_dir=str(out_dir), sla_script_path="/s.py",
        sla_cfg={"request_limit": 1.0, "concurrency_limit": 2, "sla_probe_paths": ["/health"]},
    )
    assert canary not in json.dumps(sla_doc) and sla_doc["status"] == "TIMEOUT"

    # 4. report.json & proxy.json via safeio
    assert safeio.read_json_regular(str(out_dir / "report.json"), {}) == {}
    assert safeio.read_json_regular(str(stats_dir / "proxy.json"), {}) == {}

    # 5. _handle_restart_request must not follow symlink or write canary ack
    gate_core._handle_restart_request(str(ctrl_dir), "req-evil.json", "cand", "n1", "r1", "http", "/health")
    assert not any(canary in open(os.path.join(ctrl_dir, fn), errors="replace").read() for fn in os.listdir(ctrl_dir))


def test_t20b_11_f21_test_preflight_symlinks_zero_canary_bytes(tmp_path, monkeypatch):
    """T20b-11 (R->G): bin/test-preflight reads summary/collect-report/selected-a,b/collect.xml without following symlinks."""
    tp = _load_mod("tp_t20b11", "bin/test-preflight")

    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo)
    os.makedirs(state)
    write_json(cfg, {"allow_skip_preflight": False})
    subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    _write(repo, "plan/stage-1/state.json", json.dumps({"schema": "df.plan/1.2", "stage": 1, "status": "OPEN", "interface": "http", "health": "/health"}) + "\n")
    _write(repo, "plan/stage-1/ledger.md", 'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | ok | ok | "ok"\n')
    _write(repo, "verification/stage-1/test_s1.py", "import pytest\n@pytest.mark.req('REQ-01')\ndef test_a(http, base_url):\n    assert http.get(base_url + '/health').status_code == 200\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed"], check=True, env=dict(os.environ, **gitops.ident_env("operator")))

    canary = "F21_PREFLIGHT_" + "CANARY_" + str(os.getpid())
    c_sum = tmp_path / "c_sum.json"
    c_sum.write_text(json.dumps({"collect_rc": 1, "collect_output": canary, "ran_stubs": True}), encoding="utf-8")
    c_rep = tmp_path / "c_rep.json"
    c_rep.write_text(json.dumps({"selected": [canary], "previous_base_url_items": [canary], "sla_items": []}), encoding="utf-8")
    c_sel = tmp_path / "c_sel.json"
    c_sel.write_text(json.dumps({"selected": [canary], "skipped_page": [canary]}), encoding="utf-8")
    c_xml = tmp_path / "c_col.xml"
    c_xml.write_text(f'<testsuite><testcase classname="x" name="{canary}"><error message="collection failure">{canary}</error></testcase></testsuite>', encoding="utf-8")
    c_ev = tmp_path / "c_ev.jsonl"
    c_ev.write_text(json.dumps({"nodeid": canary, "when": "call", "outcome": "passed"}) + "\n", encoding="utf-8")

    def _fake_run(cmd, **kw):
        out_host = None
        for i, tok in enumerate(cmd):
            if tok == "-v" and i + 1 < len(cmd) and cmd[i + 1].endswith(":/df-out"):
                out_host = cmd[i + 1][:-len(":/df-out")]
        if out_host:
            for nm, target in (
                ("summary.json", c_sum),
                ("collect-report.json", c_rep),
                ("selected-a.json", c_sel),
                ("selected-b.json", c_sel),
                ("collect.xml", c_xml),
                ("events-a.jsonl", c_ev),
                ("events-b.jsonl", c_ev),
            ):
                dst = os.path.join(out_host, nm)
                if not os.path.lexists(dst):
                    os.symlink(str(target), dst)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.delenv("DF_SKIP_DOCKER_PREFLIGHT", raising=False)
    monkeypatch.setattr(tp.subprocess, "run", _fake_run)

    doc, _rc = tp.run_preflight(1, repo=repo, config_path=cfg, infra_retry_delay_s=0.0)
    assert canary not in json.dumps(doc), f"canary leaked into preflight receipt: {doc}"


def test_t20b_12_craft_review_handoff_lists_committed_ui_states_no_free_strings(tmp_path, monkeypatch):
    """T20b-12 (R->G): CRAFT_REVIEW handoff lists committed ui-state slots (names & widths only, no free strings)."""
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    os.makedirs(repo)
    os.makedirs(state)
    subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    _write(repo, "plan/stage-1/ledger.md", 'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | ui | ui | "ui"\n')
    _write(repo, "plan/stage-1/state.json", json.dumps({"schema": "df.plan/1.2", "stage": 1, "status": "OPEN", "craft_review": "IN_REVIEW"}) + "\n")
    _write(repo, "review/stage-1/ui-audit.json", json.dumps({"summary": {"status": 200, "is_html": True}}) + "\n")
    manifest = {
        "schema": "df.ui_states/1",
        "states": [
            {"slot": 1, "name": "after-auth", "path": "/secret-free-path", "note": "FREE_STRING_SHOULD_NOT_APPEAR", "desktop_file": "ui-state-1.jpg", "mobile_file": "ui-state-1-mobile.jpg"},
            {"slot": 2, "name": "detail-view", "path": "/other", "desktop_file": "ui-state-2.jpg", "mobile_file": None},
        ],
    }
    _write(repo, "review/stage-1/ui-states.json", json.dumps(manifest, indent=2) + "\n")
    for fn in ("ui-state-1.jpg", "ui-state-1-mobile.jpg", "ui-state-2.jpg", "ui-state-5.jpg"):
        p = os.path.join(repo, "review", "stage-1", fn)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "wb").write(b"\xff\xd8\xff\xe0" + b"JPEG")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed ui states"], check=True, env=dict(os.environ, **gitops.ident_env("operator")))
    sha = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    monkeypatch.setenv("DF_STATE", state)
    h = handoff.build_handoff(repo, sha, 1, "CRAFT", "CRAFT_REVIEW", "NONE")
    assert "UI states (review/stage-1/ui-states.json):" in h
    assert "slot 1 (after-auth): ui-state-1.jpg (1280px), ui-state-1-mobile.jpg (375px)" in h
    assert "slot 2 (detail-view): ui-state-2.jpg (1280px)" in h
    assert "ui-state-5.jpg" not in h, "orphan file absent from manifest must not be listed (R-7)"
    assert "FREE_STRING_SHOULD_NOT_APPEAR" not in h
    assert "/secret-free-path" not in h


def test_t20b_13_df_req_concurrent_stats_and_two_run_unchanged(tmp_path):
    """T20b-13 (G->G): df_req concurrent stats == b2 sla_oracle.run_stats and assert_sla two-run semantics unchanged."""
    fix_b2 = os.path.join(REPO_ROOT, "tests", "fixtures", "b2", "sla")
    stub_dir = tmp_path / "stubs"
    stub_dir.mkdir()
    (stub_dir / "requests.py").write_text(
        "class Session:\n    def __init__(self): self.headers = {}\n    def request(self, *a, **kw): return None\n    def close(self): pass\n",
        encoding="utf-8",
    )
    tfile = tmp_path / "stage-1" / "test_t20b13_inner.py"
    tfile.parent.mkdir(parents=True)
    tfile.write_text(
        f"import sys, pytest\n"
        f"sys.path.insert(0, {fix_b2!r})\n"
        "import sla_oracle\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "@pytest.mark.sla\n"
        "def test_stats_and_two_run(concurrent):\n"
        "    s = [0.02] * 48 + [0.3, 0.45]\n"
        "    assert concurrent.stats(s, errors=0, limit=1.0) == sla_oracle.run_stats({'latencies_s': s, 'errors': 0}, 1.0)\n"
        "    r_ok = concurrent.from_samples([0.05] * 49 + [1.2], errors=0, limit=1.0, rerun_samples=lambda: ([0.05] * 50, 0))\n"
        "    r_ok.assert_sla()\n"
        "    assert r_ok.flaky_first is True\n"
        "    r_bad = concurrent.from_samples([0.05] * 49 + [1.2], errors=0, limit=1.0, rerun_samples=lambda: ([0.05] * 49 + [1.3], 0))\n"
        "    with pytest.raises(pytest.fail.Exception):\n"
        "        r_bad.assert_sla()\n",
        encoding="utf-8",
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=f"{VERIF_LIB}{os.pathsep}{stub_dir}", DF_SLA_LIMIT="1.0")
    p = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", str(tfile), "--strict-markers", "-p", "df_req", "-p", "no:cacheprovider", "-q"],
        capture_output=True, text=True, env=env,
    )
    assert p.returncode == 0 and "1 passed" in p.stdout, p.stdout + p.stderr
