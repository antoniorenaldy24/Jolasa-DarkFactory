"""V1.3.6 Batch 1 (T1): Single pytest_configure, strict-markers + COLUMNS=240,
monotonic gate timings, structured JUnit diagnostics, log retention, and strict
VERDICT.md frontmatter whitelist.

All 11 tests (T1-01 .. T1-11) are R->G (must FAIL on baa3532, PASS on T1 HEAD).
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfturn.plan import _verdict_safe_metrics, render_verdict_frontmatter  # noqa: E402


def _load_gate_core(tag: str = "t1"):
    spec = importlib.util.spec_from_file_location(
        f"df_gate_core_v136_{tag}", os.path.join(ROOT, "verification", "lib", "gate_core.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # Guard against ref/tests/conftest.py caching frozen ref/lib/dfref in sys.modules
    bin_guards_path = os.path.join(ROOT, "bin", "lib", "dfref", "guards.py")
    if os.path.abspath(getattr(mod.guards, "__file__", "")) != os.path.abspath(bin_guards_path):
        import importlib.machinery as _im
        _gload = _im.SourceFileLoader(f"bin_guards_{tag}", bin_guards_path)
        _gspec = importlib.util.spec_from_loader(f"bin_guards_{tag}", _gload)
        _gmod = importlib.util.module_from_spec(_gspec)
        _gload.exec_module(_gmod)
        mod.guards = _gmod
    return mod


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


# Generic JUnit XML modeled on real pytest 9.0.2 output (no `type` attr, relative frames).
JUNIT_KINDS_GENERIC = """<?xml version="1.0" encoding="utf-8"?>
<testsuites name="pytest tests">
<testsuite name="pytest" errors="1" failures="14" skipped="0" tests="15" time="0.051">
  <testcase classname="verification.stage-1.test_kinds" name="test_sig_missing" time="0.000">
    <failure message="TypeError: _h() missing 1 required positional argument: 'c'">verification/stage-1/test_kinds.py:15: in test_sig_missing
    _h(1, 2)
E   TypeError: _h() missing 1 required positional argument: 'c'</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_sig_too_many" time="0.001">
    <failure message="TypeError: _h() takes 3 positional arguments but 4 were given">verification/stage-1/test_kinds.py:19: in test_sig_too_many
    _h(1, 2, 3, 4)
E   TypeError: _h() takes 3 positional arguments but 4 were given</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_sig_unexpected_kw" time="0.000">
    <failure message="TypeError: _h() got an unexpected keyword argument 'kee'">verification/stage-1/test_kinds.py:23: in test_sig_unexpected_kw
    _h(1, 2, 3, kee=1)
E   TypeError: _h() got an unexpected keyword argument 'kee'</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_sig_nested" time="0.000">
    <failure message="TypeError: _h() missing 1 required positional argument: 'c'">verification/stage-1/test_kinds.py:27: in test_sig_nested
    _outer(1)
verification/stage-1/test_kinds.py:11: in _outer
    return _h(x, 2)
           ^^^^^^^^
E   TypeError: _h() missing 1 required positional argument: 'c'</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_sig_method" time="0.000">
    <failure message="TypeError: Box.put() missing 1 required positional argument: 'b'">verification/stage-1/test_kinds.py:31: in test_sig_method
    Box().put(1)
E   TypeError: Box.put() missing 1 required positional argument: 'b'</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_sig_library_kw" time="0.000">
    <failure message="TypeError: Session.request() got an unexpected keyword argument 'jsn'">verification/stage-1/test_kinds.py:35: in test_sig_library_kw
    requests.Session().get("http://127.0.0.1:9/x", jsn={"a": 1})
/usr/local/lib/python3.12/site-packages/requests/sessions.py:602: in get
    return self.request("GET", url, **kwargs)
/df-plugins/df_req.py:121: in _patched_session_request
    return _ORIG_SESSION_REQUEST(self, method, url, **kwargs)
E   TypeError: Session.request() got an unexpected keyword argument 'jsn'</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_name_error" time="0.000">
    <failure message="NameError: name 'undefined_helper' is not defined">verification/stage-1/test_kinds.py:39: in test_name_error
    undefined_helper(1)
E   NameError: name 'undefined_helper' is not defined</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_unbound" time="0.000">
    <failure message="UnboundLocalError: cannot access local variable 'v' where it is not associated with a value">verification/stage-1/test_kinds.py:45: in test_unbound
    return v
E   UnboundLocalError: cannot access local variable 'v' where it is not associated with a value</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_data_none_subscript" time="0.000">
    <failure message="TypeError: 'NoneType' object is not subscriptable">verification/stage-1/test_kinds.py:50: in test_data_none_subscript
    body["things"]
E   TypeError: 'NoneType' object is not subscriptable</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_data_list_attr" time="0.000">
    <failure message="AttributeError: 'list' object has no attribute 'get'">verification/stage-1/test_kinds.py:55: in test_data_list_attr
    body.get("x")
E   AttributeError: 'list' object has no attribute 'get'</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_attr_module" time="0.000">
    <failure message="AttributeError: module 'json' has no attribute 'foo'">verification/stage-1/test_kinds.py:59: in test_attr_module
    json.foo
E   AttributeError: module 'json' has no attribute 'foo'</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_attr_response" time="0.000">
    <failure message="AttributeError: 'Response' object has no attribute 'json_body'">verification/stage-1/test_kinds.py:63: in test_attr_response
    requests.Response().json_body
E   AttributeError: 'Response' object has no attribute 'json_body'</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_missing_fixture" time="0.000">
    <error message="failed on setup with &quot;file /work/verification/stage-1/test_kinds.py, line 65&#10;  @pytest.mark.req(&quot;REQ-01&quot;)&#10;  def test_missing_fixture(nonexistent_fixture):&#10;E       fixture 'nonexistent_fixture' not found&#10;&gt;       available fixtures: base_url, http&#10;/work/verification/stage-1/test_kinds.py:65&quot;">file /work/verification/stage-1/test_kinds.py, line 65
  @pytest.mark.req("REQ-01")
  def test_missing_fixture(nonexistent_fixture):
E       fixture 'nonexistent_fixture' not found
&gt;       available fixtures: base_url, http

/work/verification/stage-1/test_kinds.py:65</error>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_assert" time="0.000">
    <failure message="AssertionError: (500, 'text')&#10;assert 500 == 200">verification/stage-1/test_kinds.py:71: in test_assert
    assert 500 == 200, (500, "text")
E   AssertionError: (500, 'text')
E   assert 500 == 200</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_kinds" name="test_keyerror" time="0.000">
    <failure message="KeyError: 'thing_id'">verification/stage-1/test_kinds.py:75: in test_keyerror
    {}["thing_id"]
E   KeyError: 'thing_id'</failure>
  </testcase>
</testsuite>
</testsuites>
"""

JUNIT_COLLECT_MARKER = """<?xml version="1.0" encoding="utf-8"?>
<testsuites name="pytest tests">
<testsuite name="pytest" errors="1" failures="0" skipped="0" tests="1" time="0.061">
  <testcase classname="" name="verification.stage-1.test_marker" time="0.000">
    <error message="collection failure">'reqq' not found in `markers` configuration option</error>
  </testcase>
</testsuite>
</testsuites>
"""

JUNIT_COLLECT_IMPORT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites name="pytest tests">
<testsuite name="pytest" errors="1" failures="0" skipped="0" tests="1" time="0.058">
  <testcase classname="" name="verification.stage-1.test_import" time="0.000">
    <error message="collection failure">ImportError while importing test module '/work/verification/stage-1/test_import.py'.
Traceback:
verification/stage-1/test_import.py:1: in &lt;module&gt;
    import nonexistent_module_xyz
E   ModuleNotFoundError: No module named 'nonexistent_module_xyz'</error>
  </testcase>
</testsuite>
</testsuites>
"""


# T1-01 [U, R->G]
def test_t1_01_single_pytest_configure_registers_marker_and_patches_session():
    src = open(os.path.join(ROOT, "verification", "lib", "df_req.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    cfgs = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "pytest_configure"
    ]
    assert len(cfgs) == 1, f"expected exactly 1 pytest_configure, got {len(cfgs)}"
    body_src = ast.get_source_segment(src, cfgs[0]) or ""
    assert 'addinivalue_line("markers"' in body_src and "req" in body_src
    assert "_patched_session_request" in body_src


# T1-02 [D, R->G]
@pytest.mark.skipif(not _has_docker_runner(), reason="docker df-runner:v1 unavailable")
def test_t1_02_strict_markers_in_df_runner_has_zero_unknown_mark_warnings(tmp_path):
    vdir = tmp_path / "verification" / "stage-1"
    vdir.mkdir(parents=True)
    (vdir / "test_ok.py").write_text(
        'import pytest\n\n@pytest.mark.req("REQ-01")\ndef test_ok():\n    assert 1 == 1\n',
        encoding="utf-8",
    )
    plugin = os.path.join(ROOT, "verification", "lib", "df_req.py")
    r = subprocess.run(
        [
            "docker", "run", "--rm", "--network", "none",
            "-v", f"{tmp_path / 'verification'}:/work/verification:ro",
            "-v", f"{plugin}:/df-plugins/df_req.py:ro",
            "df-runner:v1",
            "/work/verification",
            "--import-mode=importlib",
            "--strict-markers",
            "-W", "error::pytest.PytestUnknownMarkWarning",
            "--df-req-scope=REQ-01",
            "-p", "no:cacheprovider",
            "-q",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    assert r.returncode == 0, f"rc={r.returncode}\n{out}"
    assert "PytestUnknownMarkWarning" not in out


# T1-03 [U, R->G]
def test_t1_03_pb_runner_cmd_has_strict_markers_columns_and_warning_error(tmp_path, monkeypatch):
    gc = _load_gate_core("t1_03")
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(gc.subprocess, "run", fake_run)
    monkeypatch.setattr(gc, "_wait_proxy_ready", lambda *a, **kw: True)
    monkeypatch.setattr(gc, "_capture_ui_audit", lambda *a, **kw: (None, {}))

    gc._run_suite_pair(
        run_id="t1-03",
        pair_tag="pb",
        cand_image="df-cand:abc",
        iface="http",
        health="/health",
        proxy_mode="pass",
        mutant_seed="seed",
        tests_dir=str(tmp_path),
        plugin_path=str(tmp_path / "df_req.py"),
        scope=["REQ-01"],
        changed=[],
        cpus="2",
        memory="3g",
        timeout_s=30,
    )
    runner_cmds = [c for c in seen_cmds if "/work/verification" in c]
    assert len(runner_cmds) == 1
    cmd = runner_cmds[0]
    img_idx = cmd.index(gc._runner_image())
    col_idx = cmd.index("COLUMNS=240")
    assert cmd[col_idx - 1] == "-e" and col_idx < img_idx
    assert "--strict-markers" in cmd[img_idx + 1 :]
    joined = " ".join(cmd[img_idx + 1 :])
    assert "-W error::pytest.PytestUnknownMarkWarning" in joined


# T1-04 [U, R->G]
def test_t1_04_gate_durations_use_monotonic_when_wall_clock_jumps_backward(tmp_path, monkeypatch):
    gc = _load_gate_core("t1_04")
    repo = tmp_path / "repo"
    state = tmp_path / "state"
    (repo / "plan" / "stage-1").mkdir(parents=True)
    (repo / "review" / "stage-1").mkdir(parents=True)
    (repo / "stage-1").mkdir(parents=True)
    (repo / "verification" / "stage-1").mkdir(parents=True)
    (state / "turn").mkdir(parents=True)
    (state / "mutants").mkdir(parents=True)

    (repo / "plan" / "stage-1" / "ledger.md").write_text(
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | ok | get /health | "ok"\n',
        encoding="utf-8",
    )
    (repo / "plan" / "stage-1" / "state.json").write_text(
        json.dumps({
            "schema": "df.plan/1.2",
            "stage": 1,
            "status": "OPEN",
            "interface": "http",
            "health": "/health",
            "baseline_reqs": [],
            "changed_reqs": [],
            "removed_reqs": [],
            "wo_order": ["WO-01"],
            "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "IN_PROGRESS"}},
        }),
        encoding="utf-8",
    )
    (repo / "review" / "stage-1" / "state.json").write_text(
        json.dumps({"schema": "df.review/1.2", "stage": 1, "cap": 6, "repairs_sent": 0, "rejected": [], "signatures": {}, "verdicts": []}),
        encoding="utf-8",
    )
    (repo / "stage-1" / "Dockerfile").write_text("FROM python:3.12-slim\n", encoding="utf-8")
    (repo / "verification" / "stage-1" / "test_a.py").write_text(
        'import pytest\n@pytest.mark.req("REQ-01")\ndef test_a():\n    assert True\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "operator"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "operator@factory.local"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "OPERATOR: seed"], check=True)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

    (state / "turn" / "gate-verifier.json").write_text(
        json.dumps({"case": "VERIFY", "stage": 1, "wo": "WO-01", "attempt": 1, "key": "S1/WO-01/A1/VERIFY", "in_commit_sha": sha}),
        encoding="utf-8",
    )
    allow = tmp_path / "base-images.txt"
    allow.write_text("python:3.12-slim\n", encoding="utf-8")

    monkeypatch.setenv("DF_REPO", str(repo))
    monkeypatch.setenv("DF_STATE", str(state))
    monkeypatch.setenv("DF_MANIFEST", str(tmp_path / "no-manifest"))
    monkeypatch.setenv("DF_BASE_IMAGES_FILE", str(allow))

    wall = [10000.0]

    def backwards_wall_time():
        wall[0] -= 100.0
        return wall[0]

    monkeypatch.setattr(gc.time, "time", backwards_wall_time)
    monkeypatch.setattr(gc, "_docker_image_exists", lambda tag: True)
    real_run = subprocess.run
    monkeypatch.setattr(
        gc.subprocess,
        "run",
        lambda cmd, **kw: (
            real_run(cmd, **kw)
            if cmd and cmd[0] in ("git", "tar")
            else SimpleNamespace(returncode=0, stdout="ok\n", stderr="")
        ),
    )
    monkeypatch.setattr(
        gc,
        "_run_suite_pair",
        lambda **kw: {
            "rc": 0 if kw.get("proxy_mode") == "pass" else 1,
            "output": "",
            "report": {"req_counts": {"REQ-01": 1}, "node_reqs": {"stage-1/test_a.py::test_a": ["REQ-01"]}},
            "stats": {"requests_seen": 1, "mutant_applied": 1, "by_test": {"stage-1/test_a.py::test_a": 1}},
            "tests_total": 1,
            "tests_failed": 0,
            "failing_ids": [],
            "first_class": "None",
            "failure_details": [],
            "organizer_checks_ok": True,
            "organizer_output": "",
            "ui_audit": None,
            "ui_previews": {},
        },
    )

    receipt, _, _, _ = gc._execute_gate_once("run-mono")
    assert receipt["verdict"] == "ACCEPT", receipt
    durs = receipt["metrics"]["durations_s"]
    assert {"diff_audit", "static_scan", "docker_build", "airgap_boot", "isolated_suite", "mutation_smoke"}.issubset(durs.keys()), durs
    for k, v in durs.items():
        assert isinstance(v, (int, float)) and v >= 0.0, f"{k} was negative: {v}"


# T1-05 [U, R->G]
def test_t1_05_parse_junit_details_structure_and_nested_frames(tmp_path):
    gc = _load_gate_core("t1_05")
    xml_p = tmp_path / "junit-kinds.xml"
    xml_p.write_text(JUNIT_KINDS_GENERIC, encoding="utf-8")
    details = gc._parse_junit_details(str(xml_p))
    assert len(details) == 15
    for e in details:
        assert set(e.keys()) >= {"nodeid", "kind", "exc_class", "message", "test_frames", "has_test_frame", "excerpt"}
        assert e["kind"] in ("failure", "setup_error", "collection_error")
        assert len(e["test_frames"]) >= 1
        assert e["has_test_frame"] is True
        assert len(e["excerpt"]) <= 320
        for fr in e["test_frames"]:
            assert fr.startswith("verification/stage-1/")
    nested = next(e for e in details if e["nodeid"].endswith("::test_sig_nested"))
    assert nested["test_frames"] == [
        "verification/stage-1/test_kinds.py:27",
        "verification/stage-1/test_kinds.py:11",
    ]


# T1-06 [U, R->G]
def test_t1_06_parse_junit_details_exact_exc_class_table(tmp_path):
    gc = _load_gate_core("t1_06")
    xml_p = tmp_path / "junit-kinds.xml"
    xml_p.write_text(JUNIT_KINDS_GENERIC, encoding="utf-8")
    details = {e["nodeid"].split("::")[-1]: e for e in gc._parse_junit_details(str(xml_p))}
    expected = {
        "test_sig_missing": ("failure", "TypeError"),
        "test_sig_too_many": ("failure", "TypeError"),
        "test_sig_unexpected_kw": ("failure", "TypeError"),
        "test_sig_nested": ("failure", "TypeError"),
        "test_sig_method": ("failure", "TypeError"),
        "test_sig_library_kw": ("failure", "TypeError"),
        "test_name_error": ("failure", "NameError"),
        "test_unbound": ("failure", "UnboundLocalError"),
        "test_data_none_subscript": ("failure", "TypeError"),
        "test_data_list_attr": ("failure", "AttributeError"),
        "test_attr_module": ("failure", "AttributeError"),
        "test_attr_response": ("failure", "AttributeError"),
        "test_missing_fixture": ("setup_error", "FixtureLookupError"),
        "test_assert": ("failure", "AssertionError"),
        "test_keyerror": ("failure", "KeyError"),
    }
    for name, (exp_kind, exp_cls) in expected.items():
        assert details[name]["kind"] == exp_kind, name
        assert details[name]["exc_class"] == exp_cls, name


# T1-07 [U, R->G]
def test_t1_07_parse_junit_details_collection_errors(tmp_path):
    gc = _load_gate_core("t1_07")
    pm = tmp_path / "marker.xml"
    pm.write_text(JUNIT_COLLECT_MARKER, encoding="utf-8")
    dm = gc._parse_junit_details(str(pm))
    assert len(dm) == 1
    assert dm[0]["kind"] == "collection_error"

    pi = tmp_path / "import.xml"
    pi.write_text(JUNIT_COLLECT_IMPORT, encoding="utf-8")
    di = gc._parse_junit_details(str(pi))
    assert len(di) == 1
    assert di[0]["kind"] == "collection_error"
    assert di[0]["exc_class"] == "ModuleNotFoundError"
    assert di[0]["test_frames"] == ["verification/stage-1/test_import.py:1"]


# T1-08 [U, R->G]
def test_t1_08_format_structured_failures_compact_and_no_warnings(tmp_path):
    gc = _load_gate_core("t1_08")
    xml_p = tmp_path / "junit-kinds.xml"
    xml_p.write_text(JUNIT_KINDS_GENERIC, encoding="utf-8")
    entries = gc._parse_junit_details(str(xml_p))
    out = gc._format_structured_failures(entries, max_chars=4500)
    assert len(out) <= 4500
    assert "TypeError: _h() missing 1 required positional argument: 'c'" in out
    assert "test_kinds.py:15" in out
    assert "warnings summary" not in out.lower()


# T1-09 [U, R->G]
def test_t1_09_retain_raw_logs_bounds_files_and_bytes_keeping_newest(tmp_path):
    gc = _load_gate_core("t1_09")
    log_dir = tmp_path / "gate_logs"
    log_dir.mkdir()
    chunk = b"x" * (1400 * 1024)  # ~1.37 MB * 45 ~= 61.5 MB (> 50 MB and > 40 files)
    newest_name = "log-44.log"
    for i in range(45):
        f = log_dir / f"log-{i:02d}.log"
        f.write_bytes(chunk)
        ts = 1700000000 + i * 10
        os.utime(f, (ts, ts))

    gc._retain_raw_logs(str(log_dir))
    remaining = sorted(log_dir.iterdir())
    total_bytes = sum(f.stat().st_size for f in remaining)
    assert len(remaining) <= 40
    assert total_bytes <= 50 * 1024 * 1024
    assert (log_dir / newest_name).is_file()


# T1-10 [U, R->G]
def test_t1_10_verdict_safe_metrics_is_strict_whitelist_no_blackbox_leak():
    raw_metrics = {
        "failing_ids": ["verification.stage-1.test_secret::test_x"],
        "failing_tests_by_req": {"REQ-01": ["verification/stage-1/test_secret.py::test_x"]},
        "structured_failures": [
            {
                "nodeid": "verification.stage-1.test_secret::test_x",
                "test_frames": ["verification/stage-1/test_secret.py:12"],
                "message": "AssertionError: boom",
            }
        ],
        "requests_by_failing_test": {"verification/stage-1/test_secret.py::test_x": 2},
        "mutant_details": {"M1": {"status": "killed", "rc": 1, "duration_s": 1.2}},
        "requests_seen": 7,
        "x_unknown": {"secret": "verification/stage-1/test_secret.py::test_y"},
    }
    safe = _verdict_safe_metrics(raw_metrics)
    for blocked in ("failing_ids", "failing_tests_by_req", "structured_failures", "requests_by_failing_test", "x_unknown"):
        assert blocked not in safe, f"{blocked} leaked into _verdict_safe_metrics"
    assert safe["requests_seen"] == 7
    assert safe["mutant_details"] == raw_metrics["mutant_details"]

    fm = render_verdict_frontmatter(
        {
            "stage": 1,
            "work_order": "WO-01",
            "attempt": 1,
            "commit_sha": "a" * 40,
            "verdict": "REJECT",
            "route": "REPAIR",
            "reason": "NONE",
            "tests_sha256": "b" * 64,
            "exit_codes": {"isolated_suite": 1},
            "metrics": raw_metrics,
        },
        "review/stage-1/receipts/WO-01-a1.json",
    )
    assert "verification/" not in fm
    assert "::" not in fm


# T1-11 [U, R->G]
def test_t1_11_structured_failures_capped_at_10_and_secret_redacted(tmp_path):
    gc = _load_gate_core("t1_11")
    fake_secret = "sk-or-" + "v1-" + ("a" * 64)
    cases = []
    for i in range(12):
        cases.append(
            f'<testcase classname="verification.stage-1.test_sec" name="test_{i}" time="0.001">'
            f'<failure message="AssertionError: leak {fake_secret}">verification/stage-1/test_sec.py:{i + 1}: in test_{i}\n'
            f'    assert False, "{fake_secret}"\n'
            f'E   AssertionError: leak {fake_secret}</failure></testcase>'
        )
    xml_p = tmp_path / "junit-sec.xml"
    xml_p.write_text(
        '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite tests="12">'
        + "".join(cases)
        + "</testsuite></testsuites>",
        encoding="utf-8",
    )
    details = gc._parse_junit_details(str(xml_p))
    assert len(details) == 12
    for entry in details:
        assert fake_secret not in entry["message"]
        assert fake_secret not in entry["excerpt"]
        assert "[REDACTED-" in entry["message"]
        assert "[REDACTED-" in entry["excerpt"]

    # Also verify receipt metrics["structured_failures"] cap <= 10 through _execute_gate_once
    repo = tmp_path / "repo"
    state = tmp_path / "state"
    (repo / "plan" / "stage-1").mkdir(parents=True)
    (repo / "review" / "stage-1").mkdir(parents=True)
    (repo / "stage-1").mkdir(parents=True)
    (repo / "verification" / "stage-1").mkdir(parents=True)
    (state / "turn").mkdir(parents=True)
    (state / "mutants").mkdir(parents=True)
    (repo / "plan" / "stage-1" / "ledger.md").write_text(
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | ok | get /health | "ok"\n',
        encoding="utf-8",
    )
    (repo / "plan" / "stage-1" / "state.json").write_text(
        json.dumps({
            "schema": "df.plan/1.2",
            "stage": 1,
            "status": "OPEN",
            "interface": "http",
            "health": "/health",
            "baseline_reqs": [],
            "changed_reqs": [],
            "removed_reqs": [],
            "wo_order": ["WO-01"],
            "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "IN_PROGRESS"}},
        }),
        encoding="utf-8",
    )
    (repo / "review" / "stage-1" / "state.json").write_text(
        json.dumps({"schema": "df.review/1.2", "stage": 1, "cap": 6, "repairs_sent": 0, "rejected": [], "signatures": {}, "verdicts": []}),
        encoding="utf-8",
    )
    (repo / "stage-1" / "Dockerfile").write_text("FROM python:3.12-slim\n", encoding="utf-8")
    (repo / "verification" / "stage-1" / "test_sec.py").write_text(
        'import pytest\n@pytest.mark.req("REQ-01")\ndef test_0():\n    assert False\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "operator"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "operator@factory.local"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "OPERATOR: seed"], check=True)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    (state / "turn" / "gate-verifier.json").write_text(
        json.dumps({"case": "VERIFY", "stage": 1, "wo": "WO-01", "attempt": 1, "key": "S1/WO-01/A1/VERIFY", "in_commit_sha": sha}),
        encoding="utf-8",
    )
    allow = tmp_path / "base-images.txt"
    allow.write_text("python:3.12-slim\n", encoding="utf-8")
    raw_unredacted = [
        {"nodeid": f"verification.stage-1.test_sec::test_{i}", "kind": "failure", "exc_class": "AssertionError",
         "message": f"AssertionError: {fake_secret}", "test_frames": [f"verification/stage-1/test_sec.py:{i+1}"],
         "has_test_frame": True, "excerpt": f"assert {fake_secret}"}
        for i in range(12)
    ]
    real_run = subprocess.run
    with mock.patch.dict(os.environ, {
        "DF_REPO": str(repo), "DF_STATE": str(state),
        "DF_MANIFEST": str(tmp_path / "no-manifest"), "DF_BASE_IMAGES_FILE": str(allow),
    }), mock.patch.object(gc, "_docker_image_exists", return_value=True), \
         mock.patch.object(gc.subprocess, "run", side_effect=lambda cmd, **kw: real_run(cmd, **kw) if cmd and cmd[0] in ("git", "tar") else SimpleNamespace(returncode=0, stdout="ok\n", stderr="")), \
         mock.patch.object(gc, "_run_suite_pair", return_value={
             "rc": 1, "output": "failed", "report": {"req_counts": {"REQ-01": 1}, "node_reqs": {}},
             "stats": {"requests_seen": 1, "mutant_applied": 0, "by_test": {}},
             "tests_total": 12, "tests_failed": 12, "failing_ids": [e["nodeid"] for e in raw_unredacted],
             "first_class": "AssertionError", "failure_details": raw_unredacted,
             "organizer_checks_ok": True, "organizer_output": "", "ui_audit": None, "ui_previews": {},
         }):
        receipt, _, _, _ = gc._execute_gate_once("run-sec")
    sf = receipt["metrics"]["structured_failures"]
    assert 1 <= len(sf) <= 10
    for item in sf:
        assert fake_secret not in item["message"]
        assert fake_secret not in item["excerpt"]
        assert "[REDACTED-" in item["message"]
