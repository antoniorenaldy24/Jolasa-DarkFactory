"""V1.3.6 Batch 1 (T2): TEST_DEFECT classifier, protocol, black-box traffic metrics,
ESCALATE -> WRITE_TESTS -> re-VERIFY flow (same WO & candidate_sha, attempt unchanged),
non-TEST_DEFECT signature accounting, cap=2 escalation, and TREE failing-tests fallback.

Red-Green contract:
- T2-04 is declared G->G (guard: pure PRODUCT failures keep REPAIR/NONE behavior).
- All other 12 tests (T2-01..T2-03, T2-05..T2-13) are R->G (FAIL on baa3532, PASS on T2 HEAD).
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfref import gitops, hookcheck, route  # noqa: E402
from dfturn import engine, handoff, protocol  # noqa: E402
from dfturn.plan import render_verdict_frontmatter  # noqa: E402

from test_v136_b1_t1 import (  # noqa: E402
    JUNIT_COLLECT_IMPORT,
    JUNIT_COLLECT_MARKER,
    JUNIT_KINDS_GENERIC,
)


def _load_gate_core(tag: str = "t2"):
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


TEST_KINDS_GENERIC_SRC = """import json, pytest, requests

def _h(a, b, c, *, opt=None):
    return a

class Box:
    def put(self, a, b):
        return a

def _outer(x):
    return _h(x, 2)

@pytest.mark.req("REQ-01")
def test_sig_missing():
    _h(1, 2)

@pytest.mark.req("REQ-01")
def test_sig_too_many():
    _h(1, 2, 3, 4)

@pytest.mark.req("REQ-01")
def test_sig_unexpected_kw():
    _h(1, 2, 3, kee=1)

@pytest.mark.req("REQ-01")
def test_sig_nested():
    _outer(1)

@pytest.mark.req("REQ-01")
def test_sig_method():
    Box().put(1)

@pytest.mark.req("REQ-01")
def test_sig_library_kw():
    requests.Session().get("http://127.0.0.1:9/x", jsn={"a": 1})

@pytest.mark.req("REQ-01")
def test_name_error():
    undefined_helper(1)

@pytest.mark.req("REQ-01")
def test_unbound():
    if False:
        v = 1
    return v

@pytest.mark.req("REQ-01")
def test_data_none_subscript():
    body = None
    body["things"]

@pytest.mark.req("REQ-01")
def test_data_list_attr():
    body = []
    body.get("x")

@pytest.mark.req("REQ-01")
def test_attr_module():
    json.foo

@pytest.mark.req("REQ-01")
def test_attr_response():
    requests.Response().json_body

@pytest.mark.req("REQ-01")
def test_missing_fixture(nonexistent_fixture):
    pass

@pytest.mark.req("REQ-01")
def test_assert():
    assert 500 == 200, (500, "text")

@pytest.mark.req("REQ-01")
def test_keyerror():
    {}["thing_id"]
"""

JUNIT_PRODUCT_ONLY = """<?xml version="1.0" encoding="utf-8"?>
<testsuites name="pytest tests">
<testsuite name="pytest" errors="0" failures="5" skipped="0" tests="5" time="0.020">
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


def _write(repo: str, rel: str, text: str) -> None:
    full = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _setup_gate_repo(tmp_path, *, test_src: str | None = None, rev_st: dict | None = None):
    repo = tmp_path / "repo"
    state = tmp_path / "state"
    (repo / "plan" / "stage-1").mkdir(parents=True)
    (repo / "review" / "stage-1" / "receipts").mkdir(parents=True)
    (repo / "stage-1").mkdir(parents=True)
    (repo / "verification" / "stage-1").mkdir(parents=True)
    for sub in ("turn", "mutants", "receipts", "logs/gate", "inbox", "outbox", "confirmed", "counters", "jobs", "defer", "stash", "preflight"):
        (state / sub).mkdir(parents=True, exist_ok=True)

    (repo / "plan" / "stage-1" / "ledger.md").write_text(
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n'
        'REQ-01 | NEW | base endpoint | GET /things | "base"\n'
        'REQ-02 | NEW | second endpoint | POST /things | "second"\n',
        encoding="utf-8",
    )
    (repo / "plan" / "stage-1" / "wo.md").write_text(
        "WO-01 | REQ-01 | base | green\nWO-02 | REQ-02 | second | green\n",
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
            "wo_order": ["WO-01", "WO-02"],
            "wo": {
                "WO-01": {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "accepted_sha": None},
                "WO-02": {"reqs": ["REQ-02"], "status": "PENDING", "accepted_sha": None},
            },
            "current": "WO-01",
            "interventions": 0,
            "icap": 5,
        }),
        encoding="utf-8",
    )
    r_state = rev_st or {
        "schema": "df.review/1.2", "stage": 1, "cap": 6, "repairs_sent": 0,
        "tests_version": 1, "tests_sha256": "", "rejected": [], "signatures": {}, "verdicts": [],
    }
    (repo / "review" / "stage-1" / "state.json").write_text(json.dumps(r_state), encoding="utf-8")
    (repo / "stage-1" / "Dockerfile").write_text("FROM python:3.12-slim\n", encoding="utf-8")
    (repo / "verification" / "stage-1" / "test_kinds.py").write_text(
        test_src or TEST_KINDS_GENERIC_SRC, encoding="utf-8"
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
    return repo, state, allow, sha


def _setup_full_engine_repo(tmp_path):
    """Full factory repo with hooks & bin/ for state-machine tests T2-08..T2-11."""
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
            "allow_skip_preflight": True,
            "reinject_cap": {"lead-architect": 3, "core-builder": 2, "gate-verifier": 2},
            "defer_cap": 3,
        }, f)
    shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(repo, "bin"))
    shutil.copytree(os.path.join(ROOT, ".githooks"), os.path.join(repo, ".githooks"))
    shutil.copytree(os.path.join(ROOT, "verification"), os.path.join(repo, "verification"))
    shutil.copy2(os.path.join(ROOT, ".gitignore"), os.path.join(repo, ".gitignore"))
    shutil.copy2(os.path.join(ROOT, "FACTORY.md"), os.path.join(repo, "FACTORY.md"))
    os.makedirs(os.path.join(repo, "plan"), exist_ok=True)
    os.makedirs(os.path.join(repo, "review"), exist_ok=True)
    subprocess.run(["git", "-C", repo, "init", "-b", "main", "-q"], check=True)
    subprocess.run(["git", "-C", repo, "config", "core.hooksPath", ".githooks"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.name", "operator"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.email", "operator@factory.local"], check=True)
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    env_op = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: init t2"], check=True, env=env_op)
    return repo, state, cfg


def _seat_env(repo: str, state: str, cfg: str, seat: str) -> dict:
    return {
        "DF_REPO": repo,
        "DF_STATE": state,
        "DF_CONFIG": cfg,
        "DF_MANIFEST": os.path.join(state, "no-manifest"),
        "DF_SEAT": seat,
    }


def _seed_stage_in_progress_wo02(repo: str, state: str, cfg: str):
    """Create a committed history with Stage 1 open, WO-01 ACCEPTED (REQ-01),
    WO-02 IN_PROGRESS (REQ-02) with builder commit VERIFY a1, and WO-03 PENDING (REQ-03)."""
    _write(
        repo,
        "plan/stage-1/ledger.md",
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n'
        'REQ-01 | NEW | endpoint one | GET /one | "one"\n'
        'REQ-02 | NEW | endpoint two | POST /two | "two"\n'
        'REQ-03 | NEW | endpoint three | GET /three | "three"\n',
    )
    _write(
        repo,
        "plan/stage-1/wo.md",
        "WO-01 | REQ-01 | one | green\nWO-02 | REQ-02 | two | green\nWO-03 | REQ-03 | three | green\n",
    )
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
        "wo_order": ["WO-01", "WO-02", "WO-03"],
        "wo": {
            "WO-01": {"reqs": ["REQ-01"], "status": "ACCEPTED", "restore": "last_accepted", "accepted_sha": None, "parent": None},
            "WO-02": {"reqs": ["REQ-02"], "status": "IN_PROGRESS", "restore": "last_accepted", "accepted_sha": None, "parent": None},
            "WO-03": {"reqs": ["REQ-03"], "status": "PENDING", "restore": "last_accepted", "accepted_sha": None, "parent": None},
        },
        "current": "WO-02",
        "interventions": 0,
        "icap": 5,
        "last_accepted_sha": None,
        "stage_init_sha": None,
    }
    test_src = (
        'import pytest\n'
        'def _helper(a, b):\n    return a + b\n'
        '@pytest.mark.req("REQ-01")\ndef test_one(http, base_url):\n    assert _helper(1, 1) == 2\n'
        '@pytest.mark.req("REQ-02")\ndef test_two(http, base_url):\n    assert _helper(1, 1) == 2\n'
        '@pytest.mark.req("REQ-03")\ndef test_three(http, base_url):\n    assert True\n'
    )
    _write(repo, "verification/stage-1/test_all.py", test_src)
    t_sha = protocol.hash_file_map({"verification/stage-1/test_all.py": test_src.encode("utf-8")})
    rev_st = {
        "schema": "df.review/1.2", "stage": 1, "cap": 6, "repairs_sent": 0,
        "tests_version": 1, "tests_sha256": t_sha, "rejected": [], "signatures": {}, "verdicts": [],
    }
    _write(repo, "plan/stage-1/state.json", json.dumps(st, indent=2) + "\n")
    _write(repo, "review/stage-1/state.json", json.dumps(rev_st, indent=2) + "\n")
    _write(repo, "stage-1/Dockerfile", "FROM python:3.12-slim\n")
    _write(repo, "stage-1/app.py", "APP = 1\n")

    env_op = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed stage"], check=True, env=env_op)

    _write(repo, "stage-1/app.py", "APP = 2\n")
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "core-builder")):
        cand_sha = gitops.commit(
            repo=repo,
            author="core-builder",
            subject=protocol.format_commit_subject("S1/WO-02/A1/BUILD", "VERIFY", "B"),
            paths=["stage-1/"],
            body=protocol.format_commit_body(
                to="@gate-verifier", stage=1, wo="WO-02", attempt=1,
                artifacts="stage-1/", action="VERIFY", reason="NONE",
                summary_lines=["Candidate ready for WO-02 a1"],
            ),
            turn=True,
        )
    tree_sha = gitops.git(repo, "rev-parse", f"{cand_sha}:stage-1").stdout.strip()
    return st, rev_st, cand_sha, tree_sha, t_sha


def _write_verify_turn_and_receipt(repo: str, state: str, cand_sha: str, tree_sha: str,
                                   attempt: int, reason: str, sig: str, defect_reqs: list[str],
                                   tests_sha: str):
    key = protocol.make_key(1, "WO-02", attempt, "VERIFY")
    turn_doc = {
        "seat": "gate-verifier", "key": key, "mode": "WORK", "case": "VERIFY",
        "stage": 1, "wo": "WO-02", "attempt": attempt, "in_tag": "B",
        "in_commit_sha": cand_sha, "reason": "NONE", "message_id": f"m-v-{attempt}-{sig[:6]}",
    }
    with open(os.path.join(state, "turn", "gate-verifier.json"), "w", encoding="utf-8") as f:
        json.dump(turn_doc, f)
    rc_doc = {
        "schema": "df.receipt/1.2", "run_id": f"r-{attempt}-{reason}", "key": key,
        "stage": 1, "work_order": "WO-02", "attempt": attempt,
        "commit_sha": cand_sha, "tree_sha": tree_sha, "tests_sha256": tests_sha,
        "tests_source": "HEAD", "scope": ["REQ-01", "REQ-02"], "scope_hash": "abc",
        "verdict": "REJECT", "route": "ESCALATE" if reason == "TEST_DEFECT" else "REPAIR",
        "reason": reason, "signature": sig,
        "exit_codes": {"diff_audit": 0, "static_scan": 0, "docker_build": 0, "airgap_boot": 0, "isolated_suite": 1, "mutation_smoke": None},
        "metrics": {
            "tests_total": 2, "tests_failed": 2,
            "failing_ids": ["stage-1.test_all::test_one", "stage-1.test_all::test_two"],
            "failing_reqs": defect_reqs,
            "failing_tests_by_req": {r: [f"stage-1/test_all.py::test_{r.lower()}"] for r in defect_reqs},
            "test_defect_reqs": defect_reqs if reason == "TEST_DEFECT" else [],
            "test_defects": [
                {"nodeid": "stage-1.test_all::test_one", "kind": "failure", "exc_class": "TypeError",
                 "message": "TypeError: _helper() missing 1 required positional argument: 'b'",
                 "test_frames": ["verification/stage-1/test_all.py:5"], "defect_reason": "signature_error"},
            ] if reason == "TEST_DEFECT" else [],
            "product_failures": [],
            "requests_seen": 2, "requests_by_failing_test": {}, "mutants": {}, "mutation": "ok", "durations_s": {},
        },
        "gate_sha256": None, "hmac": None,
    }
    rc_path = os.path.join(state, "receipts", f"1-WO-02-a{attempt}.json")
    with open(rc_path, "w", encoding="utf-8") as f:
        json.dump(rc_doc, f, indent=2, sort_keys=True)
    fm = render_verdict_frontmatter(rc_doc, f"review/stage-1/receipts/WO-02-a{attempt}.json")
    _write(repo, "review/VERDICT.md", fm + "\n## DEFECTS\n\n- Test suite defect detected.\n")
    return rc_doc


def _write_preflight_receipt(state: str, stage: int, tests_sha: str) -> None:
    p = os.path.join(state, "preflight", f"stage-{stage}-tests.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"stage": stage, "status": "OK", "tests_sha": tests_sha, "docker_skipped": False}, f)


def _run_gate_with_junit(tmp_path, gc, xml_text: str, *, rc: int = 1, stats: dict | None = None,
                         node_reqs: dict | None = None, req_counts: dict | None = None,
                         test_src: str | None = None, rev_st: dict | None = None):
    repo, state, allow, sha = _setup_gate_repo(tmp_path, test_src=test_src, rev_st=rev_st)
    xml_p = tmp_path / "junit.xml"
    xml_p.write_text(xml_text, encoding="utf-8")
    total, failed, fids, first_cls = gc._parse_junit(str(xml_p))
    details = gc._parse_junit_details(str(xml_p))
    real_run = subprocess.run
    with mock.patch.dict(os.environ, {
        "DF_REPO": str(repo), "DF_STATE": str(state),
        "DF_MANIFEST": str(tmp_path / "no-manifest"), "DF_BASE_IMAGES_FILE": str(allow),
    }), mock.patch.object(gc, "_docker_image_exists", return_value=True), \
         mock.patch.object(gc.subprocess, "run", side_effect=lambda cmd, **kw: real_run(cmd, **kw) if cmd and cmd[0] in ("git", "tar") else SimpleNamespace(returncode=0, stdout="ok\n", stderr="")), \
         mock.patch.object(gc, "_run_suite_pair", return_value={
             "rc": rc, "output": "pytest output",
             "report": {"req_counts": req_counts if req_counts is not None else {"REQ-01": 1}, "node_reqs": node_reqs or {}},
             "stats": stats or {"requests_seen": 1, "mutant_applied": 0, "by_test": {}},
             "tests_total": total, "tests_failed": failed, "failing_ids": fids,
             "first_class": first_cls, "failure_details": details,
             "organizer_checks_ok": True, "organizer_output": "", "ui_audit": None, "ui_previews": {},
         }):
        receipt, log_text, _, _ = gc._execute_gate_once("run-t2")
    return receipt, log_text, repo, state, sha


# T2-01 [U, R->G]
def test_t2_01_valid_reasons_and_hookcheck_accept_test_defect(tmp_path):
    assert "TEST_DEFECT" in protocol.VALID_REASONS
    msg = protocol.format_message(
        to="@lead-architect",
        stage=1,
        wo="WO-01",
        attempt=1,
        commit_sha="a" * 40,
        artifacts="review/VERDICT.md",
        action="ESCALATE",
        reason="TEST_DEFECT",
        summary_lines=["Test defect in verifier suite"],
    )
    hdr = protocol.parse_header(msg)
    assert hdr is not None
    assert hdr["action"] == "ESCALATE" and hdr["reason"] == "TEST_DEFECT"

    commit_msg_file = tmp_path / "COMMIT_EDITMSG"
    commit_msg_file.write_text(
        protocol.format_commit_subject("S1/WO-01/A1/VERIFY", "ESCALATE", "B")
        + "\n\n"
        + protocol.format_commit_body(
            to="@lead-architect", stage=1, wo="WO-01", attempt=1,
            artifacts="review/VERDICT.md", action="ESCALATE", reason="TEST_DEFECT",
            summary_lines=["Test defect"],
        ) + "\n",
        encoding="utf-8",
    )
    with mock.patch.object(hookcheck, "_author", return_value="gate-verifier"):
        assert hookcheck.check_commit_msg(str(commit_msg_file)) == []


# T2-02 [U, R->G]
def test_t2_02_classify_test_defect_exact_10_defect_5_product_on_junit_kinds(tmp_path):
    gc = _load_gate_core("t2_02")
    xml_p = tmp_path / "junit-kinds.xml"
    xml_p.write_text(JUNIT_KINDS_GENERIC, encoding="utf-8")
    entries = gc._parse_junit_details(str(xml_p))
    res = gc.classify_test_defect(
        entries, rc=1, test_sources={"verification/stage-1/test_kinds.py": TEST_KINDS_GENERIC_SRC}
    )
    assert res["classification"] == "TEST_DEFECT"
    assert len(res["defects"]) == 10
    assert len(res["product_failures"]) == 5

    expected = {
        "test_sig_missing": "DEFECT",
        "test_sig_too_many": "DEFECT",
        "test_sig_unexpected_kw": "DEFECT",
        "test_sig_nested": "DEFECT",
        "test_sig_method": "DEFECT",
        "test_sig_library_kw": "DEFECT",
        "test_name_error": "DEFECT",
        "test_unbound": "PRODUCT",
        "test_data_none_subscript": "PRODUCT",
        "test_data_list_attr": "PRODUCT",
        "test_attr_module": "DEFECT",
        "test_attr_response": "DEFECT",
        "test_missing_fixture": "DEFECT",
        "test_assert": "PRODUCT",
        "test_keyerror": "PRODUCT",
    }
    by_short = {k.split("::")[-1]: v for k, v in res["by_nodeid"].items()}
    assert by_short == expected


# T2-03 [U, R->G]
def test_t2_03_mixed_run_routes_escalate_test_defect_and_handoff_lists_10_and_5(tmp_path):
    gc = _load_gate_core("t2_03")
    receipt, _, _, _, _ = _run_gate_with_junit(tmp_path, gc, JUNIT_KINDS_GENERIC, rc=1)
    assert receipt["verdict"] == "REJECT"
    assert receipt["route"] == "ESCALATE"
    assert receipt["reason"] == "TEST_DEFECT"
    m = receipt["metrics"]
    assert len(m["test_defects"]) == 10
    assert len(m["product_failures"]) == 5

    ho_lines = handoff.format_test_defect_handoff(m["test_defects"], m["product_failures"])
    ho_text = "\n".join(ho_lines)
    assert "Test defects to fix (10):" in ho_text
    assert "Product failures (note only" in ho_text
    for d in m["test_defects"]:
        assert d["test_frames"][-1] in ho_text
        assert d["message"].splitlines()[0][:40] in ho_text
    for pf in m["product_failures"]:
        assert f"{pf['exc_class']} on {pf['nodeid']}" in ho_text


# T2-04 [U, G->G guard]
def test_t2_04_product_only_failures_keep_repair_none_routing_guard(tmp_path):
    gc = _load_gate_core("t2_04")
    # Guard test (G->G): works on both baa3532 and HEAD.
    repo, state, allow, _ = _setup_gate_repo(tmp_path)
    xml_p = tmp_path / "junit.xml"
    xml_p.write_text(JUNIT_PRODUCT_ONLY, encoding="utf-8")
    total, failed, fids, first_cls = gc._parse_junit(str(xml_p))
    details = gc._parse_junit_details(str(xml_p)) if hasattr(gc, "_parse_junit_details") else []
    real_run = subprocess.run
    with mock.patch.dict(os.environ, {
        "DF_REPO": str(repo), "DF_STATE": str(state),
        "DF_MANIFEST": str(tmp_path / "no-manifest"), "DF_BASE_IMAGES_FILE": str(allow),
    }), mock.patch.object(gc, "_docker_image_exists", return_value=True), \
         mock.patch.object(gc.subprocess, "run", side_effect=lambda cmd, **kw: real_run(cmd, **kw) if cmd and cmd[0] in ("git", "tar") else SimpleNamespace(returncode=0, stdout="ok\n", stderr="")), \
         mock.patch.object(gc, "_run_suite_pair", return_value={
             "rc": 1, "output": "pytest output",
             "report": {"req_counts": {"REQ-01": 1}, "node_reqs": {}},
             "stats": {"requests_seen": 1, "mutant_applied": 0, "by_test": {}},
             "tests_total": total, "tests_failed": failed, "failing_ids": fids,
             "first_class": first_cls, "failure_details": details,
             "organizer_checks_ok": True, "organizer_output": "", "ui_audit": None, "ui_previews": {},
         }):
        receipt, _, _, _ = gc._execute_gate_once("run-t2-guard")
    assert receipt["verdict"] == "REJECT"
    assert receipt["route"] == "REPAIR"
    assert receipt["reason"] == "NONE"


# T2-05 [U, R->G]
def test_t2_05_rc_classification_marker_import_usage_empty_and_rc3_infra(tmp_path):
    gc = _load_gate_core("t2_05")
    r_a, _, _, _, _ = _run_gate_with_junit(tmp_path / "a", gc, JUNIT_COLLECT_MARKER, rc=2, req_counts={})
    assert (r_a["verdict"], r_a["route"], r_a["reason"]) == ("REJECT", "ESCALATE", "TEST_DEFECT")
    r_b, _, _, _, _ = _run_gate_with_junit(tmp_path / "b", gc, JUNIT_COLLECT_IMPORT, rc=2, req_counts={})
    assert (r_b["verdict"], r_b["route"], r_b["reason"]) == ("REJECT", "ESCALATE", "TEST_DEFECT")
    empty_xml = '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite tests="0"/></testsuites>'
    r_c, _, _, _, _ = _run_gate_with_junit(tmp_path / "c", gc, empty_xml, rc=4, req_counts={})
    assert (r_c["verdict"], r_c["route"], r_c["reason"]) == ("REJECT", "ESCALATE", "TEST_DEFECT")
    r_d, _, _, _, _ = _run_gate_with_junit(tmp_path / "d", gc, empty_xml, rc=5, req_counts={})
    assert (r_d["verdict"], r_d["route"], r_d["reason"]) == ("REJECT", "ESCALATE", "TEST_DEFECT")
    r_e, _, _, _, _ = _run_gate_with_junit(tmp_path / "e", gc, empty_xml, rc=3, req_counts={})
    assert (r_e["verdict"], r_e["route"], r_e["reason"]) == ("INFRA", "ESCALATE", "INFRA")


# T2-06 [U, R->G]
def test_t2_06_defect_classification_independent_of_http_traffic(tmp_path):
    gc = _load_gate_core("t2_06")
    generic_src = (
        'import pytest\n'
        'def _seed(http, base_url):\n    http.post(base_url + "/_test/reset")\n'
        'def _act(http, base_url, cid, ev, tid, at):\n    return http.post(base_url + "/things")\n'
        '@pytest.mark.req("REQ-01")\n'
        'def test_act_missing_arg(http, base_url):\n'
        '    _seed(http, base_url)\n'
        '    _act(http, base_url, "c1", "ev", "t1")\n'
    )
    generic_xml = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite tests="1" failures="1">
  <testcase classname="verification.stage-1.test_kinds" name="test_act_missing_arg" time="0.05">
    <failure message="TypeError: _act() missing 1 required positional argument: 'at'">verification/stage-1/test_kinds.py:8: in test_act_missing_arg
    _act(http, base_url, "c1", "ev", "t1")
E   TypeError: _act() missing 1 required positional argument: 'at'</failure>
  </testcase>
</testsuite></testsuites>"""
    nid = "verification.stage-1.test_kinds::test_act_missing_arg"
    receipt, _, _, _, _ = _run_gate_with_junit(
        tmp_path,
        gc,
        generic_xml,
        rc=1,
        stats={"requests_seen": 2, "mutant_applied": 0, "by_test": {nid: 2}},
        test_src=generic_src,
    )
    assert receipt["route"] == "ESCALATE"
    assert receipt["reason"] == "TEST_DEFECT"
    assert receipt["metrics"]["requests_by_failing_test"][nid] == 2


# T2-07 [U, R->G]
def test_t2_07_signature_typeerror_with_kwargs_unpacking_is_product(tmp_path):
    gc = _load_gate_core("t2_07")
    src_unpack = (
        'import pytest\n'
        'def _mk(a, b):\n    return a + b\n'
        '@pytest.mark.req("REQ-01")\n'
        'def test_unpack(http, base_url):\n'
        '    r = http.get(base_url + "/things")\n'
        '    _mk(**r.json())\n'
    )
    xml_unpack = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite tests="1" failures="1">
  <testcase classname="verification.stage-1.test_unpack" name="test_unpack" time="0.01">
    <failure message="TypeError: _mk() missing 1 required positional argument: 'b'">verification/stage-1/test_unpack.py:7: in test_unpack
    _mk(**r.json())
E   TypeError: _mk() missing 1 required positional argument: 'b'</failure>
  </testcase>
</testsuite></testsuites>"""
    xml_p = tmp_path / "unpack.xml"
    xml_p.write_text(xml_unpack, encoding="utf-8")
    entries = gc._parse_junit_details(str(xml_p))
    res = gc.classify_test_defect(
        entries, rc=1, test_sources={"verification/stage-1/test_unpack.py": src_unpack}
    )
    assert res["classification"] == "PRODUCT"
    assert res["by_nodeid"]["verification.stage-1.test_unpack::test_unpack"] == "PRODUCT"


# T2-08 [U, R->G]
def test_t2_08_auto_lead_routes_test_defect_to_write_tests_preserving_wo_and_shared_reqs(tmp_path):
    repo, state, cfg = _setup_full_engine_repo(tmp_path)
    _, _, cand_sha, tree_sha, t_sha = _seed_stage_in_progress_wo02(repo, state, cfg)

    _write_verify_turn_and_receipt(repo, state, cand_sha, tree_sha, 1, "TEST_DEFECT", "sig-td-1", ["REQ-01", "REQ-02"], t_sha)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "gate-verifier")):
        out_v, rc_v = engine.cmd_commit([])
    assert rc_v == 0, out_v
    hdr_esc = protocol.parse_header(out_v.split("MESSAGE:\n", 1)[1])
    assert hdr_esc["action"] == "ESCALATE" and hdr_esc["reason"] == "TEST_DEFECT"

    st_now = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "lead-architect")):
        auto = engine._handle_auto_lead(repo, st_now, engine._head_events(repo), hdr_esc)
    assert auto is not None
    _, to_wt, msg_wt = auto
    hdr_wt = protocol.parse_header(msg_wt)
    assert to_wt == "@gate-verifier"
    assert hdr_wt["action"] == "WRITE_TESTS"
    assert hdr_wt["wo"] == "TESTS.r1"
    assert hdr_wt["reason"] == "TEST_DEFECT"

    st_after = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    assert st_after["wo"]["WO-02"]["status"] == "IN_PROGRESS"
    assert list(st_after["wo"].keys()) == ["WO-01", "WO-02", "WO-03"]
    assert all(w["status"] != "SUPERSEDED" for w in st_after["wo"].values())
    assert st_after["interventions"] == 0
    assert st_after["test_defect_retests"]["WO-02"] == 1
    assert set(st_after["retest_reqs"]) == {"REQ-01", "REQ-02"}


# T2-09 [U, R->G]
def test_t2_09_tests_ready_after_test_defect_returns_to_verify_same_wo_attempt_and_sha(tmp_path):
    repo, state, cfg = _setup_full_engine_repo(tmp_path)
    _, _, cand_sha, tree_sha, t_sha = _seed_stage_in_progress_wo02(repo, state, cfg)

    _write_verify_turn_and_receipt(repo, state, cand_sha, tree_sha, 1, "TEST_DEFECT", "sig-td-1", ["REQ-02"], t_sha)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "gate-verifier")):
        out_v, rc_v = engine.cmd_commit([])
    assert rc_v == 0, out_v
    hdr_esc = protocol.parse_header(out_v.split("MESSAGE:\n", 1)[1])

    st_now = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "lead-architect")):
        _, _, msg_wt = engine._handle_auto_lead(repo, st_now, engine._head_events(repo), hdr_esc)

    fixed_src = (
        'import pytest\n'
        'def _helper(a, b):\n    return a + b\n'
        '@pytest.mark.req("REQ-01")\ndef test_one(http, base_url):\n    assert _helper(1, 2) == 3\n'
        '@pytest.mark.req("REQ-02")\ndef test_two(http, base_url):\n    assert _helper(2, 2) == 4\n'
        '@pytest.mark.req("REQ-03")\ndef test_three(http, base_url):\n    assert True\n'
    )
    with open(os.path.join(state, "inbox", "gate-verifier.json"), "w", encoding="utf-8") as f:
        json.dump({"sender": "@lead-architect", "message_id": "m-wt", "body": msg_wt}, f)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "gate-verifier")):
        b_out, b_rc = engine.cmd_begin()
        assert b_rc == 0 and "OUTCOME: WORK" in b_out, b_out
        _write(repo, "verification/stage-1/test_all.py", fixed_src)
        t_sha2 = protocol.hash_file_map({"verification/stage-1/test_all.py": fixed_src.encode("utf-8")})
        _write_preflight_receipt(state, 1, t_sha2)
        c_out, c_rc = engine.cmd_commit([])
    assert c_rc == 0, c_out
    hdr_tr = protocol.parse_header(c_out.split("MESSAGE:\n", 1)[1])
    assert hdr_tr["action"] == "TESTS_READY"

    st_tr = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "lead-architect")):
        auto_rv = engine._handle_auto_lead(repo, st_tr, engine._head_events(repo), hdr_tr)
    assert auto_rv is not None
    _, to_rv, msg_rv = auto_rv
    hdr_rv = protocol.parse_header(msg_rv)
    assert to_rv == "@gate-verifier"
    assert hdr_rv["action"] == "VERIFY"
    assert hdr_rv["wo"] == "WO-02"
    assert hdr_rv["attempt"] == 1
    assert hdr_rv["commit_sha"] == cand_sha

    with open(os.path.join(state, "inbox", "gate-verifier.json"), "w", encoding="utf-8") as f:
        json.dump({"sender": "@lead-architect", "message_id": "m-rv", "body": msg_rv}, f)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "gate-verifier")):
        rv_out, rv_rc = engine.cmd_begin()
    assert rv_rc == 0 and "OUTCOME: WORK" in rv_out and "CASE: VERIFY" in rv_out, rv_out


# T2-10 [U, R->G]
def test_t2_10_test_defect_excluded_from_signature_attempts_and_repair_cap_accounting(tmp_path):
    repo, state, cfg = _setup_full_engine_repo(tmp_path)
    _, _, cand_sha, tree_sha, t_sha = _seed_stage_in_progress_wo02(repo, state, cfg)

    _write_verify_turn_and_receipt(repo, state, cand_sha, tree_sha, 1, "TEST_DEFECT", "same_sig_0000001", ["REQ-02"], t_sha)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "gate-verifier")):
        out_v, rc_v = engine.cmd_commit([])
    assert rc_v == 0, out_v

    rev_st = json.loads(gitops.git(repo, "show", "HEAD:review/stage-1/state.json").stdout)
    assert "WO-02" not in (rev_st.get("signatures") or {})
    assert "lineage:WO-02" not in (rev_st.get("signatures") or {})
    assert rev_st.get("repairs_sent", 0) == 0

    gc = _load_gate_core("t2_10")
    prev = gc._prev_signature(rev_st, "WO-02")
    act, rsn = route.route_reject(
        1, "same_sig_0000001", prev.get("sig"), 2, prev.get("n_failed"),
        rev_st.get("repairs_sent", 0), rev_st.get("cap", 6),
    )
    assert (act, rsn) == ("REPAIR", "NONE")


# T2-11 [U, R->G]
def test_t2_11_third_test_defect_on_same_wo_hands_off_to_lead_llm_no_loop(tmp_path):
    repo, state, cfg = _setup_full_engine_repo(tmp_path)
    _, _, cand_sha, tree_sha, t_sha = _seed_stage_in_progress_wo02(repo, state, cfg)

    _write_verify_turn_and_receipt(repo, state, cand_sha, tree_sha, 1, "TEST_DEFECT", "sig-1", ["REQ-02"], t_sha)
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "gate-verifier")):
        out_v, rc_v = engine.cmd_commit([])
    assert rc_v == 0, out_v
    hdr_esc = protocol.parse_header(out_v.split("MESSAGE:\n", 1)[1])

    st = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    st["test_defect_retests"] = {"WO-02": 2}
    with mock.patch.dict(os.environ, _seat_env(repo, state, cfg, "lead-architect")):
        res = engine._handle_auto_lead(repo, st, engine._head_events(repo), hdr_esc)
    assert res is None


# T2-12 [U, R->G]
def test_t2_12_reject_path_records_requests_seen_and_hides_requests_by_failing_test_from_verdict(tmp_path):
    gc = _load_gate_core("t2_12")
    nid = "verification.stage-1.test_kinds::test_assert"
    receipt, _, _, _, _ = _run_gate_with_junit(
        tmp_path,
        gc,
        JUNIT_PRODUCT_ONLY,
        rc=1,
        stats={"requests_seen": 7, "mutant_applied": 0, "by_test": {nid: 4, "other": 3}},
        node_reqs={},
    )
    assert receipt["verdict"] == "REJECT"
    assert receipt["metrics"]["requests_seen"] == 7
    assert receipt["metrics"]["requests_by_failing_test"][nid] == 4

    fm = render_verdict_frontmatter(receipt, "review/stage-1/receipts/WO-01-a1.json")
    assert '"requests_seen": 7' in fm
    assert "requests_by_failing_test" not in fm
    assert "verification/" not in fm


# T2-13 [U, R->G]
def test_t2_13_failing_tests_map_tree_fallback_uses_a1_when_a2_lacks_map():
    a1 = {
        "work_order": "WO-01",
        "attempt": 1,
        "verdict": "REJECT",
        "exit_codes": {"isolated_suite": 1},
        "metrics": {"failing_tests_by_req": {"REQ-01": ["stage-1/test_a.py::test_one"]}},
    }
    a2 = {
        "work_order": "WO-01",
        "attempt": 2,
        "verdict": "REJECT",
        "reason": "TREE",
        "exit_codes": {"diff_audit": 1, "isolated_suite": None},
        "metrics": {"failing_tests_by_req": {}},
    }
    ledger = {"reqs": {"REQ-01": {"status": "NEW"}}}
    text = engine._failing_tests_map([a1, a2], ledger, stage=1)
    assert "WO-01-a1" in text
    assert "REQ-01" in text
    assert "test_a.py::test_one" in text
