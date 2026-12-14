"""V1.3.6 Batch 1.1 Fix Pack (FIX-1..FIX-6 + F10): Red->Green regression tests against 3ec419d.

Covers all mandatory adversarial defects from 17-claude-b1-validation.md:
- FIX-1 (F1): strict failure exc_class extraction (real df-runner product-text JUnit probes)
- FIX-2 (F2): scope-aware check_local_call_arity v2 (5 valid pytest FP patterns + shadowing)
- FIX-3 (F3): preflight budget/config lock, PARTIAL validity check, bin/run DF_*= deny
- FIX-4 (F4): pytest /var/factory guard in bin/lib/dfref/paths.py & conftest.py isolation
- FIX-5 (F5): -td{i} TEST_DEFECT receipt/archive preservation, mutant archive, reinject reset
- FIX-6 (F7, F8): TESTS_READY IN_PROGRESS guard, block/replan pv cleanup, TEST_DEFECT retest_targets
- F10: _retain_raw_logs 200-file / 50 MB retention cap
"""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfref import gitops, outbox, route  # noqa: E402
from dfturn import engine, handoff, protocol  # noqa: E402
from dfturn.plan import render_stage_report, render_verdict_frontmatter  # noqa: E402
from test_v136_b1_t1 import _load_gate_core  # noqa: E402
from test_v136_b1_t2 import (  # noqa: E402
    _seat_env,
    _seed_stage_in_progress_wo02,
    _setup_full_engine_repo,
    _write,
    _write_preflight_receipt,
    _write_verify_turn_and_receipt,
)
from test_v136_b1_t3 import _setup_write_tests_repo  # noqa: E402


def _load_script(name: str, rel_path: str):
    full = os.path.join(ROOT, rel_path)
    loader = importlib.machinery.SourceFileLoader(name, full)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _load_bin_paths(name: str = "df_bin_paths_b11"):
    full = os.path.join(ROOT, "bin", "lib", "dfref", "paths.py")
    spec = importlib.util.spec_from_file_location(name, full)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Real df-runner pytest 9.0.2 JUnit probe 1 (7 product failures whose HTTP 500 JSON bodies contain Python exception names)
JUNIT_PRODUCT_TEXT_1 = """<?xml version="1.0" encoding="utf-8"?><testsuites name="pytest tests"><testsuite name="pytest" errors="0" failures="7" skipped="0" tests="7" time="0.039"><testcase classname="verification.stage-1.test_probe" name="test_body_dict_nameerror" time="0.003"><failure message="assert {'detail': 'N... not defined'} == {'items': []}&#10;  &#10;  Left contains 1 more item:&#10;  {'detail': &quot;NameError: name 'repo' is not defined&quot;}&#10;  Right contains 1 more item:&#10;  {'items': []}&#10;  Use -v to get more diff">verification/stage-1/test_probe.py:6: in test_body_dict_nameerror
    assert r.json() == {"items": []}
E   assert {'detail': 'N... not defined'} == {'items': []}
E     
E     Left contains 1 more item:
E     {'detail': "NameError: name 'repo' is not defined"}
E     Right contains 1 more item:
E     {'items': []}
E     Use -v to get more diff</failure></testcase><testcase classname="verification.stage-1.test_probe" name="test_body_field_nameerror" time="0.002"><failure message="AssertionError: assert 'NameError: n...s not defined' == 'ok'&#10;  &#10;  - ok&#10;  + NameError: name 'repo' is not defined">verification/stage-1/test_probe.py:11: in test_body_field_nameerror
    assert r.json()["detail"] == "ok"
E   AssertionError: assert 'NameError: n...s not defined' == 'ok'
E     
E     - ok
E     + NameError: name 'repo' is not defined</failure></testcase><testcase classname="verification.stage-1.test_probe" name="test_status_only" time="0.001"><failure message="assert 500 == 200&#10; +  where 500 = &lt;Response [500]&gt;.status_code">verification/stage-1/test_probe.py:16: in test_status_only
    assert r.status_code == 200
E   assert 500 == 200
E    +  where 500 = &lt;Response [500]&gt;.status_code</failure></testcase><testcase classname="verification.stage-1.test_probe" name="test_node_syntaxerror" time="0.001"><failure message="AssertionError: assert 'SyntaxError:...at position 1' == 'invalid_json'&#10;  &#10;  - invalid_json&#10;  + SyntaxError: Unexpected token b in JSON at position 1">verification/stage-1/test_probe.py:21: in test_node_syntaxerror
    assert r.json()["error"] == "invalid_json"
E   AssertionError: assert 'SyntaxError:...at position 1' == 'invalid_json'
E     
E     - invalid_json
E     + SyntaxError: Unexpected token b in JSON at position 1</failure></testcase><testcase classname="verification.stage-1.test_probe" name="test_modnotfound_body" time="0.002"><failure message="assert {'error': &quot;Mo...'sqlalchemy'&quot;} == {'ok': True}&#10;  &#10;  Left contains 1 more item:&#10;  {'error': &quot;ModuleNotFoundError: No module named 'sqlalchemy'&quot;}&#10;  Right contains 1 more item:&#10;  {'ok': True}&#10;  Use -v to get more diff">verification/stage-1/test_probe.py:26: in test_modnotfound_body
    assert r.json() == {"ok": True}
E   assert {'error': "Mo...'sqlalchemy'"} == {'ok': True}
E     
E     Left contains 1 more item:
E     {'error': "ModuleNotFoundError: No module named 'sqlalchemy'"}
E     Right contains 1 more item:
E     {'ok': True}
E     Use -v to get more diff</failure></testcase><testcase classname="verification.stage-1.test_probe" name="test_with_msg" time="0.001"><failure message="AssertionError: {&quot;detail&quot;: &quot;NameError: name 'repo' is not defined&quot;}&#10;assert False&#10; +  where False = &lt;Response [500]&gt;.ok">verification/stage-1/test_probe.py:31: in test_with_msg
    assert r.ok, r.text
E   AssertionError: {"detail": "NameError: name 'repo' is not defined"}
E   assert False
E    +  where False = &lt;Response [500]&gt;.ok</failure></testcase><testcase classname="verification.stage-1.test_probe" name="test_list_items" time="0.001"><failure message="AssertionError: assert 'IndentationError' == 'a'&#10;  &#10;  - a&#10;  + IndentationError">verification/stage-1/test_probe.py:36: in test_list_items
    assert r.json()["items"][0]["name"] == "a"
E   AssertionError: assert 'IndentationError' == 'a'
E     
E     - a
E     + IndentationError</failure></testcase></testsuite></testsuites>"""

# Real df-runner pytest 9.0.2 JUnit probe 2 (multiline text & list compare containing ImportError/NameError)
JUNIT_PRODUCT_TEXT_2 = """<?xml version="1.0" encoding="utf-8"?><testsuites name="pytest tests"><testsuite name="pytest" errors="0" failures="2" skipped="0" tests="2" time="0.026"><testcase classname="verification.stage-1.test_probe2" name="test_text_multiline" time="0.003"><failure message="AssertionError: assert 'Traceback (m...nline three\\n' == 'Traceback (m...ree changed\\n'&#10;  &#10;  Skipping 73 identical leading characters in diff, use -v to show&#10;  - line three changed&#10;  + line three">verification/stage-1/test_probe2.py:6: in test_text_multiline
    assert r.text == "Traceback (most recent call last):\\nNameError: name 'repo' is not defined\\nline three changed\\n"
E   AssertionError: assert 'Traceback (m...nline three\\n' == 'Traceback (m...ree changed\\n'
E     
E     Skipping 73 identical leading characters in diff, use -v to show
E     - line three changed
E     + line three</failure></testcase><testcase classname="verification.stage-1.test_probe2" name="test_list_compare" time="0.002"><failure message="assert [&quot;ImportError...'x' from 'y'&quot;] == ['ok']&#10;  &#10;  At index 0 diff: &quot;ImportError: cannot import name 'x' from 'y'&quot; != 'ok'&#10;  Use -v to get more diff">verification/stage-1/test_probe2.py:11: in test_list_compare
    assert r.json()["errors"] == ["ok"]
E   assert ["ImportError...'x' from 'y'"] == ['ok']
E     
E     At index 0 diff: "ImportError: cannot import name 'x' from 'y'" != 'ok'
E     Use -v to get more diff</failure></testcase></testsuite></testsuites>"""


# FIX-1 [U, R->G against 3ec419d]
def test_fix1_product_response_exception_names_never_trigger_test_defect(tmp_path):
    gc = _load_gate_core("fix1_prod")
    for idx, xml_body in enumerate((JUNIT_PRODUCT_TEXT_1, JUNIT_PRODUCT_TEXT_2), 1):
        xp = tmp_path / f"probe-{idx}.xml"
        xp.write_text(xml_body, encoding="utf-8")
        entries = gc._parse_junit_details(str(xp))
        assert entries
        for ent in entries:
            assert ent["exc_class"] == "AssertionError", ent
        res = gc.classify_test_defect(entries, rc=1)
        assert res["classification"] == "PRODUCT", res
        assert res["defects"] == [], res
        assert len(res["product_failures"]) == len(entries)

    # Also ensure failure assertion text mentioning "fixture 'x' not found" stays PRODUCT,
    # while real setup_error keeps FixtureLookupError -> DEFECT, and bare single-ident message works.
    xml_edge = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite tests="3" failures="2" errors="1">
  <testcase classname="verification.stage-1.test_e" name="test_body_fixture_phrase" time="0.01">
    <failure message="assert {'msg': &quot;fixture 'foo' not found&quot;} == {'ok': True}">verification/stage-1/test_e.py:4: in test_body_fixture_phrase
    assert r.json() == {"ok": True}
E   assert {'msg': "fixture 'foo' not found"} == {'ok': True}</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_e" name="test_bare_nameerror" time="0.01">
    <failure message="NameError">verification/stage-1/test_e.py:8: in test_bare_nameerror
    x()</failure>
  </testcase>
  <testcase classname="verification.stage-1.test_e" name="test_real_missing_fixture" time="0.01">
    <error message="failed on setup with &quot;fixture 'nope' not found&quot;">file verification/stage-1/test_e.py, line 12
E   fixture 'nope' not found</error>
  </testcase>
</testsuite></testsuites>"""
    ep = tmp_path / "edge.xml"
    ep.write_text(xml_edge, encoding="utf-8")
    ents = {e["nodeid"].split("::")[-1]: e for e in gc._parse_junit_details(str(ep))}
    assert ents["test_body_fixture_phrase"]["exc_class"] == "AssertionError"
    assert gc.classify_failure_entry(ents["test_body_fixture_phrase"])[0] == "PRODUCT"
    assert ents["test_bare_nameerror"]["exc_class"] == "NameError"
    assert gc.classify_failure_entry(ents["test_bare_nameerror"])[0] == "DEFECT"
    assert ents["test_real_missing_fixture"]["exc_class"] == "FixtureLookupError"
    assert gc.classify_failure_entry(ents["test_real_missing_fixture"])[0] == "DEFECT"


# FIX-2 [U, R->G against 3ec419d]
def test_fix2_arity_v2_accepts_all_five_valid_python_patterns():
    cases = {
        "factory_fixture": """import pytest

@pytest.fixture
def make_thing(http, base_url):
    def _make(name, qty=1):
        return http.post(base_url + "/things", json={"name": name, "qty": qty})
    return _make

@pytest.mark.req("REQ-01")
def test_a(make_thing):
    r = make_thing("a", qty=2)
    assert r.status_code == 201
""",
        "local_shadow_def": """import pytest

def _post(http, path, body):
    return http.post(path, json=body)

@pytest.mark.req("REQ-01")
def test_b(http, base_url):
    def _post(body):
        return http.post(base_url + "/x", json=body)
    r = _post({"a": 1})
    assert r.status_code == 201
""",
        "local_shadow_assign": """import pytest, functools

def _get(http, url, params):
    return http.get(url, params=params)

@pytest.mark.req("REQ-01")
def test_c(http, base_url):
    _get = functools.partial(http.get, base_url + "/x")
    r = _get()
    assert r.status_code == 200
""",
        "posonly_with_kwargs": """def _f(a, /, **kw):
    return a, kw

def test_d():
    assert _f(1, a=2) == (1, {"a": 2})
""",
        "param_shadow": """import pytest

def _check(r, code):
    assert r.status_code == code

@pytest.mark.req("REQ-01")
@pytest.mark.parametrize("_check", [lambda r: None])
def test_e(http, base_url, _check):
    _check(http.get(base_url + "/x"))
""",
        "comp_shadow": """def _fn(a, b, c):
    return a + b + c

def test_g():
    fns = [lambda x: x + 1]
    assert [_fn(1) for _fn in fns] == [2]
""",
    }
    for name, src in cases.items():
        errs = engine.check_local_call_arity(src, f"verification/stage-1/test_{name}.py")
        assert errs == [], f"{name} produced unexpected arity errors: {errs}"


# FIX-3(d) [U, R->G against 3ec419d]
def test_fix3_bin_run_denies_df_env_overrides_for_seats(tmp_path):
    repo, state, cfg, env = _setup_write_tests_repo(tmp_path)
    run_bin = os.path.join(repo, "bin", "run")
    proc_env = {**os.environ, **env}
    blocked_cmds = [
        ["tp1", "-c", "DF_PREFLIGHT_BUDGET_S=0.2 bin/test-preflight 1"],
        ["tp2", "--", "env", "DF_PREFLIGHT_BUDGET_S=0.2", "bin/test-preflight", "1"],
        ["c2", "-c", "DF_CONFIG=/tmp/x.json bin/turn commit"],
        ["c3", "--", "env", "DF_CONFIG=/tmp/x.json", "bin/turn", "commit"],
        ["c4", "-c", "export DF_CONFIG=/tmp/x.json; bin/turn commit"],
        ["c5", "--", "env", "-u", "DF_SEAT", "bin/test-preflight", "1"],
    ]
    for args in blocked_cmds:
        r = subprocess.run([run_bin, *args], capture_output=True, text=True, cwd=repo, env=proc_env)
        out = r.stdout + r.stderr
        assert r.returncode != 0, f"expected DENY for {args}, got rc=0: {out}"
        assert "DENIED" in out and "factory env is fixed" in out, f"unexpected output for {args}: {out}"


# FIX-3(a,b,c) [D, R->G against 3ec419d]
def test_fix3_low_budget_partial_receipt_is_truthful_and_refused_by_commit(tmp_path):
    pf_mod = _load_script("df_test_preflight_fix3", "bin/test-preflight")
    repo, state, cfg, env = _setup_write_tests_repo(tmp_path)
    vacuous_src = (
        'import pytest\n'
        '@pytest.mark.req("REQ-01")\n'
        'def test_vacuous(http, base_url):\n'
        '    r = http.get(base_url + "/things")\n'
        '    assert r.status_code in (200, 503)\n'
    )
    _write(repo, "verification/stage-1/test_vac.py", vacuous_src)

    # 1. Explicit budget_s=0.2 produces PARTIAL with truthful selected_count>=1, executed=0, budget_s=0.2,
    #    non-empty unchecked list, AND cmd_commit MUST REFUSE that PARTIAL receipt.
    with mock.patch.dict(os.environ, env):
        doc, rc = pf_mod.run_preflight(1, repo=repo, budget_s=0.2)
    assert doc["status"] == "PARTIAL", doc
    assert doc["budget_s"] == pytest.approx(0.2)
    assert doc["selected_count"] >= 1, doc
    assert doc["executed_a"] == 0 and doc["executed_b"] == 0, doc
    assert any("test_vacuous" in u for u in doc["unchecked"]), doc

    with mock.patch.dict(os.environ, env):
        with pytest.raises(engine.RefusedError) as exc_info:
            engine.cmd_commit([])
    assert "PARTIAL" in str(exc_info.value)

    # 2. Setting DF_PREFLIGHT_BUDGET_S=0.2 in env MUST BE IGNORED by run_preflight() (uses host config >=45s)
    #    so the vacuous test is caught and REFUSED instead of bypassing via PARTIAL.
    host_cfg_path = str(tmp_path / "host_cfg.json")
    with open(host_cfg_path, "w", encoding="utf-8") as f:
        json.dump({"preflight_budget_s": 55, "allow_skip_preflight": False}, f)
    with mock.patch.dict(os.environ, {**env, "DF_PREFLIGHT_BUDGET_S": "0.2"}):
        doc2, rc2 = pf_mod.run_preflight(1, repo=repo, config_path=host_cfg_path)
    assert rc2 == 1 and doc2["status"] == "REFUSE", doc2
    assert any("vacuous" in r for r in doc2["reasons"]), doc2


# FIX-3(c,e) [U, R->G against 3ec419d]
def test_fix3_seat_df_config_env_ignored_and_partial_guards_enforced(tmp_path):
    repo, state, cfg, env = _setup_write_tests_repo(tmp_path, allow_skip_preflight=False)
    ok_src = 'import pytest\n@pytest.mark.req("REQ-01")\ndef test_ok():\n    assert 1 == 1\n'
    _write(repo, "verification/stage-1/test_ok.py", ok_src)
    t_sha = protocol.hash_file_map(engine._read_worktree_files(repo, "verification/stage-1/"))
    pf_file = os.path.join(state, "preflight", "stage-1-tests.json")

    # Evil seat-supplied DF_CONFIG with allow_skip_preflight=True MUST be ignored when DF_SEAT is set
    evil_cfg = str(tmp_path / "evil_config.json")
    with open(evil_cfg, "w", encoding="utf-8") as f:
        json.dump({"allow_skip_preflight": True, "preflight_budget_s": 1}, f)
    safe_host_cfg = str(tmp_path / "safe_host.json")
    with open(safe_host_cfg, "w", encoding="utf-8") as f:
        json.dump({"allow_skip_preflight": False, "preflight_budget_s": 55}, f)

    with open(pf_file, "w", encoding="utf-8") as f:
        json.dump({"stage": 1, "status": "OK", "tests_sha": t_sha, "docker_skipped": True}, f)

    with mock.patch.object(engine, "HOST_CONFIG_PATH", safe_host_cfg):
        with mock.patch.dict(os.environ, {**env, "DF_CONFIG": evil_cfg}):
            assert engine._config().get("allow_skip_preflight") is False
            with pytest.raises(engine.RefusedError) as exc_skip:
                engine.cmd_commit([])
    assert "docker_skipped" in str(exc_skip.value)

    # Crafted PARTIAL receipts violating executed==0, budget<45, or selected_count==0 must be refused
    bad_partials = [
        {"stage": 1, "status": "PARTIAL", "tests_sha": t_sha, "docker_skipped": False, "budget_s": 55, "executed_a": 0, "executed_b": 0, "selected_count": 2},
        {"stage": 1, "status": "PARTIAL", "tests_sha": t_sha, "docker_skipped": False, "budget_s": 44.0, "executed_a": 1, "executed_b": 1, "selected_count": 2},
        {"stage": 1, "status": "PARTIAL", "tests_sha": t_sha, "docker_skipped": False, "budget_s": 55, "executed_a": 1, "executed_b": 1, "selected_count": 0},
    ]
    for bad in bad_partials:
        with open(pf_file, "w", encoding="utf-8") as f:
            json.dump(bad, f)
        with mock.patch.dict(os.environ, env):
            with pytest.raises(engine.RefusedError) as exc_p:
                engine.cmd_commit([])
        assert "PARTIAL" in str(exc_p.value), bad


# FIX-4(a,b) [U, R->G against 3ec419d]
def test_fix4_paths_state_dir_refuses_default_var_factory_under_pytest(monkeypatch):
    # conftest autouse fixture must already keep DF_STATE isolated off /var/factory
    assert os.path.normpath(os.environ.get("DF_STATE", "")) != "/var/factory"

    bin_paths = _load_bin_paths()
    monkeypatch.delenv("DF_STATE", raising=False)
    with pytest.raises(RuntimeError) as exc_unset:
        bin_paths.state_dir()
    assert "/var/factory" in str(exc_unset.value)

    monkeypatch.setenv("DF_STATE", "/var/factory")
    with pytest.raises(RuntimeError) as exc_explicit:
        bin_paths.state_dir()
    assert "/var/factory" in str(exc_explicit.value)


# FIX-5(a,b) [U, R->G against 3ec419d]
def test_fix5_reverify_preserves_td_receipt_archive_and_resets_mutants_and_reinjects(tmp_path):
    repo, state, cfg = _setup_full_engine_repo(tmp_path)
    _, _, cand_sha, tree_sha, t_sha = _seed_stage_in_progress_wo02(repo, state, cfg)

    verify_key = protocol.make_key(1, "WO-02", 1, "VERIFY")

    # 1. Initial VERIFY hits TEST_DEFECT and commits
    _write_verify_turn_and_receipt(repo, state, cand_sha, tree_sha, 1, "TEST_DEFECT", "sig-td-1", ["REQ-02"], t_sha)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "gate-verifier")):
        out_v, rc_v = engine.cmd_commit([])
    assert rc_v == 0, out_v
    hdr_esc = protocol.parse_header(out_v.split("MESSAGE:\n", 1)[1])
    assert hdr_esc["action"] == "ESCALATE" and hdr_esc["reason"] == "TEST_DEFECT"

    # -td1 archive and receipt MUST exist in HEAD and rev_st["verdicts"]
    td1_rc = json.loads(gitops.git(repo, "show", "HEAD:review/stage-1/receipts/WO-02-a1-td1.json").stdout)
    assert td1_rc["reason"] == "TEST_DEFECT"
    td1_md = gitops.git(repo, "show", "HEAD:review/stage-1/WO-02-a1-td1.md").stdout
    assert "reason: TEST_DEFECT" in td1_md
    rev_after_td = json.loads(gitops.git(repo, "show", "HEAD:review/stage-1/state.json").stdout)
    assert "review/stage-1/WO-02-a1-td1.md" in rev_after_td["verdicts"]

    # 2. Lead auto-routes ESCALATE(TEST_DEFECT) -> WRITE_TESTS TESTS.r1
    st_now = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "lead-architect")):
        _, _, msg_wt = engine._handle_auto_lead(repo, st_now, engine._head_events(repo), hdr_esc)

    # 3. Verifier fixes tests and commits TESTS_READY
    fixed_src = (
        'import pytest\n'
        'def _helper(a, b):\n    return a + b\n'
        '@pytest.mark.req("REQ-01")\ndef test_one(http, base_url):\n    assert _helper(1, 2) == 3\n'
        '@pytest.mark.req("REQ-02")\ndef test_two(http, base_url):\n    assert _helper(2, 2) == 4\n'
        '@pytest.mark.req("REQ-03")\ndef test_three(http, base_url):\n    assert True\n'
    )
    with open(os.path.join(state, "inbox", "gate-verifier.json"), "w", encoding="utf-8") as f:
        json.dump({"sender": "@lead-architect", "message_id": "m-wt-fix5", "body": msg_wt}, f)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "gate-verifier")):
        b_out, b_rc = engine.cmd_begin()
        assert b_rc == 0 and "OUTCOME: WORK" in b_out, b_out
        _write(repo, "verification/stage-1/test_all.py", fixed_src)
        t_sha2 = protocol.hash_file_map({"verification/stage-1/test_all.py": fixed_src.encode("utf-8")})
        _write_preflight_receipt(state, 1, t_sha2)
        c_out, c_rc = engine.cmd_commit([])
    assert c_rc == 0, c_out
    hdr_tr = protocol.parse_header(c_out.split("MESSAGE:\n", 1)[1])

    # Inject prior per-KEY mutant state (survivals=1) AND verifier reinject counter (=2) before re-VERIFY
    mut_file = os.path.join(state, "mutants", verify_key.replace("/", "_") + ".json")
    os.makedirs(os.path.dirname(mut_file), exist_ok=True)
    with open(mut_file, "w", encoding="utf-8") as f:
        json.dump({"survivals": 1, "last_tests_sha": t_sha}, f)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "gate-verifier")):
        outbox.bump("gate-verifier", "reinjects", verify_key)
        outbox.bump("gate-verifier", "reinjects", verify_key)
        assert outbox.count("gate-verifier", "reinjects", verify_key) == 2

    # 4. Lead processes TESTS_READY -> re-VERIFY on same KEY; must archive mutant file & reset reinjects to 0
    st_tr = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "lead-architect")):
        auto_rv = engine._handle_auto_lead(repo, st_tr, engine._head_events(repo), hdr_tr)
    assert auto_rv is not None
    _, _, msg_rv = auto_rv

    assert not os.path.exists(mut_file), "old mutant file must be moved aside on re-VERIFY"
    assert os.path.isfile(os.path.join(state, "mutants", verify_key.replace("/", "_") + ".td1.json"))
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "gate-verifier")):
        assert outbox.count("gate-verifier", "reinjects", verify_key) == 0
        # Fresh mutation decision on same KEY treats 1st survival as MUTANT_SURVIVED (not weak!)
        assert route.mutation_decision(
            verify_key, t_sha2, 3, {"M1": True, "M2": False, "M3": True}, path=mut_file
        ) == ("MUTANT_SURVIVED", "NONE", "NONE", "first")

    # 5. Complete re-VERIFY -> ACCEPT and verify BOTH -td1 (TEST_DEFECT) and -a1 (ACCEPT) survive in HEAD & report
    with open(os.path.join(state, "inbox", "gate-verifier.json"), "w", encoding="utf-8") as f:
        json.dump({"sender": "@lead-architect", "message_id": "m-rv-fix5", "body": msg_rv}, f)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "gate-verifier")):
        rv_out, rv_rc = engine.cmd_begin()
    assert rv_rc == 0 and "OUTCOME: WORK" in rv_out, rv_out

    acc_rc = {
        "schema": "df.receipt/1.2", "run_id": "r-accept-fix5", "key": verify_key, "stage": 1,
        "work_order": "WO-02", "attempt": 1, "commit_sha": cand_sha, "tree_sha": tree_sha,
        "tests_sha256": t_sha2, "tests_source": "HEAD", "scope": ["REQ-01", "REQ-02"],
        "scope_hash": "abc", "verdict": "ACCEPT", "route": "ACCEPTED", "reason": "NONE",
        "signature": None,
        "exit_codes": {"diff_audit": 0, "static_scan": 0, "docker_build": 0, "airgap_boot": 0, "isolated_suite": 0, "mutation_smoke": 0},
        "metrics": {"tests_total": 3, "tests_failed": 0, "failing_ids": [], "requests_seen": 5, "mutants": {"M1": "killed", "M2": "killed", "M3": "killed"}, "mutation": "ok", "durations_s": {}},
        "gate_sha256": None, "hmac": None,
    }
    with open(os.path.join(state, "receipts", "1-WO-02-a1.json"), "w", encoding="utf-8") as f:
        json.dump(acc_rc, f, indent=2, sort_keys=True)
    _write(repo, "review/VERDICT.md", render_verdict_frontmatter(acc_rc, "review/stage-1/receipts/WO-02-a1.json") + "\n## DEFECTS\n\nnone\n")
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "gate-verifier")):
        out_acc, rc_acc = engine.cmd_commit([])
    assert rc_acc == 0, out_acc

    # Both -td1 (TEST_DEFECT) and -a1 (ACCEPT) exist in HEAD
    td1_final = json.loads(gitops.git(repo, "show", "HEAD:review/stage-1/receipts/WO-02-a1-td1.json").stdout)
    a1_final = json.loads(gitops.git(repo, "show", "HEAD:review/stage-1/receipts/WO-02-a1.json").stdout)
    assert td1_final["verdict"] == "REJECT" and td1_final["reason"] == "TEST_DEFECT"
    assert a1_final["verdict"] == "ACCEPT" and a1_final["route"] == "ACCEPTED"

    st_final = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    receipts = engine._stage_receipts_from_head(repo, 1)
    report = render_stage_report(st_final, receipts)
    assert "WO-02 a1-td1: REJECT -> ESCALATE (TEST_DEFECT)" in report, report
    assert "WO-02 a1: ACCEPT -> ACCEPTED (NONE)" in report, report


# FIX-6 (F7, F8) [U, R->G against 3ec419d]
def test_fix6_stale_pending_verify_dropped_on_superseded_wo_block_replan_and_clean_handoff(tmp_path):
    repo, state, cfg = _setup_full_engine_repo(tmp_path)
    _, _, cand_sha, _, _ = _seed_stage_in_progress_wo02(repo, state, cfg)

    # 1. TESTS_READY when pv.wo is SUPERSEDED must drop pv and route BUILD to child PENDING WO (not VERIFY)
    st = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    st["wo"]["WO-02"]["status"] = "SUPERSEDED"
    st["wo"]["WO-02.r1a"] = {"reqs": ["REQ-02"], "status": "PENDING", "restore": "keep", "accepted_sha": None, "parent": "WO-02"}
    st["wo_order"].insert(2, "WO-02.r1a")
    st["test_defect_pending_verify"] = {"wo": "WO-02", "attempt": 1, "commit_sha": cand_sha}
    hdr_tr = {"stage": 1, "wo": "TESTS.r1", "attempt": 1, "action": "TESTS_READY", "reason": "NONE", "key": "S1/TESTS.r1/A1/TESTS_READY", "tag": "T1234567"}

    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "lead-architect")):
        res = engine._handle_auto_lead(repo, st, engine._head_events(repo), hdr_tr)
    assert res is not None
    _, to_b, msg_b = res
    hdr_b = protocol.parse_header(msg_b)
    assert to_b == "@core-builder"
    assert hdr_b["action"] == "BUILD"
    assert hdr_b["wo"] == "WO-02.r1a"
    st_after = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    assert "test_defect_pending_verify" not in st_after

    # 2. ESCALATE replan (--retest) clears test_defect_pending_verify
    st_rp = json.loads(json.dumps(st_after))
    st_rp["current"] = "WO-02.r1a"
    st_rp["wo"]["WO-02.r1a"]["status"] = "IN_PROGRESS"
    st_rp["test_defect_pending_verify"] = {"wo": "WO-02.r1a", "attempt": 1, "commit_sha": cand_sha}
    _write(repo, "plan/stage-1/state.json", json.dumps(st_rp, indent=2) + "\n")
    env_op_r = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "add", "plan/stage-1/state.json"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed replan fix6"], check=True, env=env_op_r)
    turn_esc = {
        "seat": "lead-architect",
        "key": "S1/WO-02.r1a/A1/ESCALATE",
        "mode": "WORK",
        "case": "ESCALATE",
        "stage": 1,
        "wo": "WO-02.r1a",
        "attempt": 1,
        "in_tag": "E",
        "in_commit_sha": gitops.git(repo, "rev-parse", "HEAD").stdout.strip(),
        "reason": "NO_PROGRESS",
    }
    with open(os.path.join(state, "turn", "lead-architect.json"), "w", encoding="utf-8") as f:
        json.dump(turn_esc, f)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "lead-architect")):
        out_rp, rc_rp = engine.cmd_commit(["--retest", "REQ-02"])
    assert rc_rp == 0, out_rp
    st_after_rp = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    assert "test_defect_pending_verify" not in st_after_rp

    # 3. _auto_block_stage clears test_defect_pending_verify
    st_blk_in = dict(st_after_rp, test_defect_pending_verify={"wo": "WO-02.r1a", "attempt": 1, "commit_sha": cand_sha})
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "lead-architect")):
        engine._auto_block_stage(repo, st_blk_in, "S1/WO-02.r1a/A1/ESCALATE", "E", "INFRA", ["blocked"])
    st_blk = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    assert "test_defect_pending_verify" not in st_blk

    # 3. handoff.build_handoff WRITE_TESTS with reason=TEST_DEFECT lists ONLY retest_reqs (not stale changed_reqs)
    st_ho = json.loads(json.dumps(st_after))
    st_ho["status"] = "OPEN"
    st_ho["retest_reqs"] = ["REQ-02"]
    st_ho["changed_reqs"] = ["REQ-01"]
    st_ho["clarified_reqs"] = ["REQ-03"]
    _write(repo, "plan/stage-1/state.json", json.dumps(st_ho, indent=2) + "\n")
    env_op = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "add", "plan/stage-1/state.json"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed handoff fix6"], check=True, env=env_op)
    sha_ho = gitops.git(repo, "rev-parse", "HEAD").stdout.strip()
    ho = handoff.build_handoff(repo, sha_ho, 1, "TESTS.r1", "WRITE_TESTS", reason="TEST_DEFECT")
    req_section = ho.split("Retest target REQs:", 1)[1].split("Work-order decomposition:", 1)[0]
    assert "REQ-02" in req_section
    assert "REQ-01" not in req_section and "REQ-03" not in req_section, req_section


# F10 [U, R->G against 3ec419d]
def test_f10_retain_raw_logs_default_cap_is_200_files(tmp_path):
    gc = _load_gate_core("f10_ret")
    d60 = tmp_path / "logs60"
    d60.mkdir()
    for i in range(60):
        f = d60 / f"g-{i:03d}.log"
        f.write_bytes(b"a" * 1024)
        os.utime(f, (1700000000 + i, 1700000000 + i))
    gc._retain_raw_logs(str(d60))
    assert len(list(d60.iterdir())) == 60

    d205 = tmp_path / "logs205"
    d205.mkdir()
    for i in range(205):
        f = d205 / f"g-{i:03d}.log"
        f.write_bytes(b"a" * 1024)
        os.utime(f, (1700000000 + i, 1700000000 + i))
    gc._retain_raw_logs(str(d205))
    rem = sorted(p.name for p in d205.iterdir())
    assert len(rem) == 200
    assert "g-204.log" in rem and "g-000.log" not in rem
