"""V1.3.5 Real-Track Hardening tests (B1-B3, B5):
- B1: allow_build_net config/env wiring + static_scan spec-host allowlist.
- B2: step caps 60/90, WO max 6 REQs, HEALTH/INTERFACE carry-forward, WRITE_TESTS/BUILD rules.
- B3: gate_core 3g/450s & mutant 1536m/180s, bin/run 1200s/2500s, release-check 2400s + df-web-* cleanup + safe metrics.
- B5: df_restart atomic SIGKILL IPC protocol (df_req + gate_core._handle_restart_request).
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
sys.path.insert(0, os.path.join(ROOT, "verification", "lib"))

def _load_mod(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


guards = _load_mod("bin_guards_v135", os.path.join(ROOT, "bin", "lib", "dfref", "guards.py"))
from dfref.atomic import write_json  # noqa: E402
from dfturn import adapter as df_adapter  # noqa: E402
from dfturn import engine as df_engine  # noqa: E402
from dfturn import plan as df_plan  # noqa: E402
import gate_core  # noqa: E402


def _python_with_requests_and_pytest():
    for py in (sys.executable, "/usr/bin/python3", "python3"):
        p = subprocess.run([py, "-c", "import requests, pytest"], capture_output=True)
        if p.returncode == 0:
            return py
    pytest.skip("no python interpreter with both requests and pytest available")


def test_static_scan_extra_allow_hosts_allows_spec_host_and_blocks_cdn():
    files = {
        "stage-1/client.py": 'DEFAULT_URL = "https://sdk.nimbleway.com/v1"\n',
        "stage-1/index.html": '<script src="https://cdn.jsdelivr.net/npm/x.js"></script>\n',
    }
    hits_default = guards.static_scan(files)
    assert len(hits_default) == 2
    hits_spec = guards.static_scan(files, extra_allow_hosts={"sdk.nimbleway.com"})
    assert len(hits_spec) == 1
    assert hits_spec[0][0] == "stage-1/index.html"
    assert "cdn.jsdelivr.net" in hits_spec[0][1]


def test_wo_parser_allows_six_reqs_and_rejects_seven():
    wo6 = "WO-01 | REQ-01, REQ-02, REQ-03, REQ-04, REQ-05, REQ-06 | Core API | All 6 pass\n"
    rows, errs = df_plan.parse_wo(wo6)
    assert not errs and rows and len(rows[0]["reqs"]) == 6

    wo7 = "WO-01 | REQ-01, REQ-02, REQ-03, REQ-04, REQ-05, REQ-06, REQ-07 | Too big | Fails\n"
    rows7, errs7 = df_plan.parse_wo(wo7)
    assert rows7 is None and any("max 6" in e for e in errs7)


def test_adapter_default_step_caps_raised_to_60_and_90(monkeypatch, tmp_path):
    monkeypatch.delenv("DF_MAX_STEPS_PER_TURN", raising=False)
    monkeypatch.delenv("DF_MAX_SESSION_STEPS", raising=False)
    ad = df_adapter.DarkFactoryAdapter(
        seat="gate-verifier",
        repo=str(tmp_path),
        opencode_url="http://127.0.0.1:4098",
        provider_id="openrouter",
        model_id="deepseek/deepseek-v4.1-flash-1017",
    )
    assert ad._max_steps_per_turn == 60
    assert ad._max_session_steps == 90


def test_profile_lib_validates_allow_build_net_bool(tmp_path):
    pl = _load_mod("pl_v135", os.path.join(ROOT, "tools", "profile_lib.py"))
    cfg = json.load(open(os.path.join(ROOT, "host", "config.json"), encoding="utf-8"))
    assert cfg.get("allow_build_net") is True

    hdir = tmp_path / "host"
    hdir.mkdir()
    src = os.path.join(ROOT, "host", "opencode", "profiles", "c17a-ow")
    for fn in os.listdir(src):
        shutil.copyfile(os.path.join(src, fn), hdir / fn)
    bad_cfg = dict(cfg)
    bad_cfg["allow_build_net"] = "yes"
    (hdir / "config.json").write_text(json.dumps(bad_cfg), encoding="utf-8")
    errs = pl.validate_installed_host(str(hdir))
    assert any("allow_build_net" in e for e in errs), errs


def test_dispatch_inherits_prior_stage_health_and_interface(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    state_d = tmp_path / "state"
    os.makedirs(state_d / "inbox", exist_ok=True)
    os.makedirs(state_d / "turn", exist_ok=True)
    monkeypatch.setenv("DF_STATE", str(state_d))
    monkeypatch.setenv("DF_SEAT", "lead-architect")
    monkeypatch.setenv("DF_REPO", str(repo))
    monkeypatch.setenv("DF_MANIFEST", str(tmp_path / "no-manifest"))

    def _git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    _git("init", "-q")
    _git("config", "user.name", "lead-architect")
    _git("config", "user.email", "lead@factory.local")
    (repo / "plan" / "stage-1").mkdir(parents=True)
    (repo / "plan" / "stage-1" / "ledger.md").write_text(
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n'
        'REQ-01 | NEW | Health endpoint ok | GET /health 200 | "Serve /health"\n',
        encoding="utf-8",
    )
    (repo / "plan" / "stage-1" / "state.json").write_text(
        json.dumps({"stage": 1, "status": "DONE", "interface": "http", "health": "/health",
                    "wo_order": ["WO-01"], "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "ACCEPTED"}}}),
        encoding="utf-8",
    )
    _git("add", ".")
    _git("commit", "-q", "-m", "S1/CRAFT/A1/CRAFT_APPROVED -> STAGE_DONE in:B")

    (state_d / "inbox" / "dispatch-stage-2.md").write_text("Add /items endpoint.\n", encoding="utf-8")
    (repo / "plan" / "stage-2").mkdir(parents=True)
    (repo / "plan" / "stage-2" / "ledger.md").write_text(
        'INTERFACE: http\nHEALTH: unspecified\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n'
        'REQ-02 | NEW | Items endpoint ok | GET /items 200 | "Add /items"\n',
        encoding="utf-8",
    )
    (repo / "plan" / "stage-2" / "wo.md").write_text(
        "WO-01 | REQ-02 | Implement items | GET /items returns 200\n",
        encoding="utf-8",
    )
    write_json(str(state_d / "turn" / "lead-architect.json"), {
        "mode": "WORK",
        "seat": "lead-architect",
        "key": "S2/PLAN/A1/DISPATCH",
        "in_tag": "D11111111",
        "stage": 2,
        "wo": "PLAN",
        "attempt": 1,
        "case": "DISPATCH",
        "dispatch_author": "@human",
        "dispatch_tag": "D11111111",
    })
    monkeypatch.setattr(df_engine, "_commit_event", lambda *a, **kw: ("deadbeef" * 5, "@gate-verifier", "OK"))
    _, rc = df_engine.cmd_commit([])
    assert rc == 0
    s2_ledger = (repo / "plan" / "stage-2" / "ledger.md").read_text(encoding="utf-8")
    s2_state = json.loads((repo / "plan" / "stage-2" / "state.json").read_text(encoding="utf-8"))
    assert "HEALTH: /health" in s2_ledger
    assert "HEALTH: unspecified" not in s2_ledger
    assert s2_state["health"] == "/health"
    assert s2_state["interface"] == "http"


def test_build_and_write_tests_tasks_reflect_v135_rules(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "lead-architect"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "lead@factory.local"], check=True)
    (repo / "plan" / "stage-1").mkdir(parents=True)
    (repo / "plan" / "stage-1" / "ledger.md").write_text(
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n'
        'REQ-01 | NEW | Health endpoint ok | GET /health 200 | "Serve /health"\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    st = {
        "interface": "http",
        "health": "/health",
        "changed_reqs": [],
        "clarified_reqs": [],
        "retest_reqs": [],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "goal": "Build", "done_when": "Passes"}},
    }
    monkeypatch.setenv("DF_ALLOW_BUILD_NET", "1")
    task_net, _ = df_engine._build_task_block(str(repo), "BUILD", 1, st, "WO-01", 1, {})
    assert "outbound network IS enabled during `docker build`" in task_net
    assert "python:3.12-slim" in task_net

    monkeypatch.setenv("DF_ALLOW_BUILD_NET", "0")
    task_off, _ = df_engine._build_task_block(str(repo), "BUILD", 1, st, "WO-01", 1, {})
    assert "bin/vendor-fetch" in task_off

    task_wt, _ = df_engine._build_task_block(str(repo), "WRITE_TESTS", 1, st, "TESTS", 1, {})
    assert "df_restart(" in task_wt
    assert "1 file per WO" in task_wt
    assert "WO-boundary rule:" in task_wt
    assert "count() == 1" in task_wt


def test_df_restart_atomic_ipc_success_and_failure(tmp_path):
    py = _python_with_requests_and_pytest()
    ctrl = tmp_path / "ctrl"
    ctrl.mkdir()

    def _respond(ok=True, err=""):
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            for name in os.listdir(ctrl):
                if name.startswith("req-") and name.endswith(".json"):
                    req = json.loads((ctrl / name).read_text(encoding="utf-8"))
                    (ctrl / name).unlink()
                    ack = {"ok": ok, "id": req["id"]}
                    if err:
                        ack["error"] = err
                    (ctrl / f"ack-{req['id']}.json").write_text(json.dumps(ack), encoding="utf-8")
                    return
            time.sleep(0.05)

    test_file = tmp_path / "test_restart_ipc.py"
    test_file.write_text(
        "import pytest\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_ok(df_restart):\n"
        "    df_restart(timeout=5.0)\n",
        encoding="utf-8",
    )
    t = threading.Thread(target=_respond, kwargs={"ok": True}, daemon=True)
    t.start()
    p = subprocess.run(
        [py, "-m", "pytest", "-p", "df_req", "-q", str(test_file)],
        env={**os.environ, "PYTHONPATH": os.path.join(ROOT, "verification", "lib"), "DF_CONTROL_DIR": str(ctrl)},
        capture_output=True, text=True,
    )
    t.join(timeout=8.0)
    assert p.returncode == 0, p.stdout + p.stderr

    t2 = threading.Thread(target=_respond, kwargs={"ok": False, "err": "container crashed"}, daemon=True)
    t2.start()
    p2 = subprocess.run(
        [py, "-m", "pytest", "-p", "df_req", "-q", str(test_file)],
        env={**os.environ, "PYTHONPATH": os.path.join(ROOT, "verification", "lib"), "DF_CONTROL_DIR": str(ctrl)},
        capture_output=True, text=True,
    )
    t2.join(timeout=8.0)
    assert p2.returncode != 0 and "container crashed" in (p2.stdout + p2.stderr)


def test_gate_core_handle_restart_request_executes_sigkill_and_start(tmp_path):
    ctrl = tmp_path / "ctrl"
    ctrl.mkdir()
    (ctrl / "req-abc123.json").write_text(json.dumps({"id": "abc123", "signal": "SIGKILL"}), encoding="utf-8")

    calls = []
    def fake_run(cmd, **kw):
        calls.append(cmd)
        if cmd[:3] == ["docker", "inspect", "-f"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="false\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

    with mock.patch.object(gate_core.subprocess, "run", side_effect=fake_run), \
         mock.patch.object(gate_core, "_wait_proxy_ready", return_value=True):
        gate_core._handle_restart_request(str(ctrl), "req-abc123.json", "df-cand-1", "df-net-1", "r1", "http", "/health")

    ack = json.loads((ctrl / "ack-abc123.json").read_text(encoding="utf-8"))
    assert ack["ok"] is True
    assert ["docker", "kill", "-s", "SIGKILL", "df-cand-1"] in calls
    assert ["docker", "start", "df-cand-1"] in calls


def test_release_check_snapshots_web_resources_and_extracts_safe_metrics():
    rc_mod = _load_mod("rc_v135", os.path.join(ROOT, "bin", "release-check"))
    assert rc_mod.TIMEOUT_S >= 2400

    seen_args = []
    def fake_lines(args):
        seen_args.append(args)
        if args[0] == "network":
            return {"df-run-1", "df-web-net-2", "bridge"}
        return set()

    with mock.patch.object(rc_mod, "_docker_lines", side_effect=fake_lines):
        _, nets, _ = rc_mod._snapshot_docker()
    assert nets == {"df-run-1", "df-web-net-2"}
    assert any("name=^/df-web-" in " ".join(a) for a in seen_args)
    assert any("reference=df-*-mockweb*" in " ".join(a) for a in seen_args)

def test_spec_allow_hosts_carries_stage1_into_stage2_and_preflight_allows_it(tmp_path):
    """Blocking-1 regression: Stage 1 dispatch URL stays allowed on Stage 2 in BOTH
    gate_core._spec_allow_hosts and bin/preflight static_scan."""
    repo = tmp_path / "repo"
    repo.mkdir()
    def _git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    _git("init", "-q")
    _git("config", "user.name", "operator")
    _git("config", "user.email", "op@factory.local")
    (repo / "plan" / "stage-1").mkdir(parents=True)
    (repo / "plan" / "stage-1" / "dispatch.md").write_text(
        "Default upstream is https://sdk.nimbleway.com/v1.\n", encoding="utf-8"
    )
    (repo / "plan" / "stage-2").mkdir(parents=True)
    (repo / "plan" / "stage-2" / "dispatch.md").write_text(
        "Stage 2 adds caching (does not repeat stage-1 URL).\n", encoding="utf-8"
    )
    _git("add", ".")
    _git("commit", "-q", "-m", "init stages")

    hosts_s2 = df_plan.spec_allow_hosts(str(repo), 2)
    assert "sdk.nimbleway.com" in hosts_s2
    assert "sdk.nimbleway.com" in gate_core._spec_allow_hosts(str(repo), 2)

    # Verify bin/preflight static_scan passes spec host and fails right after at Dockerfile allowlist (not static_scan)
    (repo / "stage-2").mkdir()
    (repo / "stage-2" / "client.py").write_text('URL = "https://sdk.nimbleway.com/v1"\n', encoding="utf-8")
    (repo / "stage-2" / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    state_d = tmp_path / "state"
    state_d.mkdir()
    allow_empty = tmp_path / "empty-allowlist.txt"
    allow_empty.write_text("# empty allowlist to stop cleanly right after static_scan\n", encoding="utf-8")
    env_pf = {**os.environ, "DF_STATE": str(state_d), "DF_STAGE": "2", "DF_BASE_IMAGES_FILE": str(allow_empty)}
    p = subprocess.run(
        [sys.executable, os.path.join(ROOT, "bin", "preflight")],
        cwd=str(repo), env=env_pf, capture_output=True, text=True,
    )
    out_ok = p.stdout + p.stderr
    assert p.returncode == 1 and "Dockerfile base image allowlist check failed" in out_ok, out_ok
    assert "static_scan detected external host" not in out_ok, out_ok

    # Negative control: non-spec CDN MUST still be caught at static_scan before allowlist
    (repo / "stage-2" / "bad.js").write_text('const s = "https://cdn.jsdelivr.net/npm/x.js";\n', encoding="utf-8")
    p_bad = subprocess.run(
        [sys.executable, os.path.join(ROOT, "bin", "preflight")],
        cwd=str(repo), env=env_pf, capture_output=True, text=True,
    )
    out_bad = p_bad.stdout + p_bad.stderr
    assert p_bad.returncode == 1 and "static_scan detected external host" in out_bad and "cdn.jsdelivr.net" in out_bad, out_bad


def test_release_check_extract_safe_metrics_tlv_schema_and_no_probe_leak():
    """Blocking-2 regression: real TLV report.json with economy=0.0, stage-keyed web dict,
    other_kinds pass metrics, and poisoned probe/stage-2 entries."""
    rc_mod = _load_mod("rc_metrics_v135", os.path.join(ROOT, "bin", "release-check"))
    report = {
        "stages": {"1": "pass"},
        "checks": {
            "1": {"passed": 10, "collected": 10, "economy": 0.0, "leaks": 0, "fabrications": 1},
            "2": {"passed": 5, "collected": 5, "economy": 999.0},
        },
        "web": {
            "1": {"fabrications": 0, "economy": {"cost_usd": 0.12, "calls": 4}},
            "2": {"fabrications": 9, "economy": {"cost_usd": 99.0}},
        },
        "measures": {
            "1": {"economy": 145.5, "passed": 3, "collected": 3},
            "2": {"economy": 888.8},
        },
        "probe": {
            "suite": 2,
            "status": "fail",
            "checks": {"2": {"economy": 777.0, "leaks": 5}},
        },
    }
    m = rc_mod._extract_safe_metrics(report, 1)
    assert m["economy"] == 0.0
    assert m["fabrications"] == 1
    assert "leaks" not in m
    assert m["web"] == {"fabrications": 0, "economy": {"cost_usd": 0.12, "calls": 4}}
    assert m["passes"]["measures"] == {"economy": 145.5, "passed": 3, "collected": 3}
    raw = json.dumps(m)
    assert "999" not in raw and "888" not in raw and "777" not in raw and "99.0" not in raw


def test_gate_core_restart_edge_cases_malformed_still_running_and_teardown(tmp_path):
    """Minor-2 regression: malformed req unlinked, still-running after SIGKILL fails,
    deleted ctrl_dir on teardown does not raise."""
    ctrl = tmp_path / "ctrl"
    ctrl.mkdir()
    # 1. Malformed req JSON must be unlinked cleanly
    bad = ctrl / "req-bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    gate_core._handle_restart_request(str(ctrl), "req-bad.json", "c1", "n1", "r1", "http", "/health")
    assert not bad.exists()

    # 2. Container still running after SIGKILL -> ok=False error
    (ctrl / "req-stuck.json").write_text(json.dumps({"id": "stuck", "signal": "SIGKILL"}), encoding="utf-8")
    def fake_stuck(cmd, **kw):
        if cmd[:3] == ["docker", "inspect", "-f"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="true\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    # Fast-forward monotonic so test doesn't wait 10s
    t_vals = iter([0.0, 0.1, 11.0])
    with mock.patch.object(gate_core.subprocess, "run", side_effect=fake_stuck),          mock.patch.object(gate_core.time, "monotonic", side_effect=lambda: next(t_vals, 12.0)),          mock.patch.object(gate_core.time, "sleep"):
        gate_core._handle_restart_request(str(ctrl), "req-stuck.json", "c1", "n1", "r1", "http", "/health")
    ack = json.loads((ctrl / "ack-stuck.json").read_text(encoding="utf-8"))
    assert ack["ok"] is False and "still running" in ack["error"]

    # 3. Deleted ctrl_dir mid-restart must not raise uncaught OSError
    ctrl2 = tmp_path / "ctrl2"
    ctrl2.mkdir()
    (ctrl2 / "req-race.json").write_text(json.dumps({"id": "race"}), encoding="utf-8")
    def fake_del(cmd, **kw):
        if ctrl2.exists():
            shutil.rmtree(ctrl2, ignore_errors=True)
        return subprocess.CompletedProcess(cmd, 0, stdout="false\n", stderr="")
    with mock.patch.object(gate_core.subprocess, "run", side_effect=fake_del),          mock.patch.object(gate_core, "_wait_proxy_ready", return_value=True):
        gate_core._handle_restart_request(str(ctrl2), "req-race.json", "c1", "n1", "r1", "http", "/health")

def test_adapter_finish_length_circuit_breaker_and_incremental_write_rule(tmp_path):
    """Real-track TLV Dispatch catch: finish=length sets targeted breaker nudge on continuation,
    and WRITE_TESTS task instructs immediate one-file-per-step writing."""
    import asyncio
    ad = df_adapter.DarkFactoryAdapter(
        seat="gate-verifier",
        repo=str(tmp_path),
        opencode_url="http://127.0.0.1:4098",
        provider_id="openrouter",
        model_id="deepseek/deepseek-v4.1-flash-1017",
    )
    from band.integrations.opencode.events import OpencodeMessageInfo
    class DummyState:
        room_id = "room-1"
        session_id = "ses-1"
        turn = None
        def record_message(self, info, emit_usage=False):
            pass
    st = DummyState()
    # 1. Explicit finish=length on real OpencodeMessageInfo (stored in model_extra)
    asyncio.run(ad._handle_message_update(st, OpencodeMessageInfo.model_validate({"id": "m1", "role": "assistant", "finish": "length"})))
    assert "room-1" in ad._last_finish_length_rooms
    # Subsequent normal output clears it
    asyncio.run(ad._handle_message_update(st, OpencodeMessageInfo.model_validate({"id": "m2", "role": "assistant", "finish": "tool-calls", "tokens": {"output": 120, "reasoning": 50}})))
    assert "room-1" not in ad._last_finish_length_rooms
    # 2. Pure reasoning exhaustion (output=0, reasoning>=12000) without finish attr also triggers breaker
    asyncio.run(ad._handle_message_update(st, OpencodeMessageInfo.model_validate({"id": "m3", "role": "assistant", "tokens": {"output": 0, "reasoning": 16384}})))
    assert "room-1" in ad._last_finish_length_rooms

    # Verify incremental write rule present in WRITE_TESTS task
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "lead-architect"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "lead@factory.local"], check=True)
    (repo / "plan" / "stage-1").mkdir(parents=True)
    (repo / "plan" / "stage-1" / "ledger.md").write_text(
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | ok | get /health | "ok"\n', encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    wt, _ = df_engine._build_task_block(
        str(repo), "WRITE_TESTS", 1,
        {"interface": "http", "health": "/health", "changed_reqs": [], "clarified_reqs": [], "retest_reqs": []},
        "TESTS", 1, {},
    )
    assert "Incremental write rule:" in wt
