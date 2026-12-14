"""V1.3.4 T11: failing-tests map in receipts and the ESCALATE task, lineage signatures, the
--retest guard, Clarify attaching a changed prior REQ to the child WO, and TESTS_UNCHANGED.
Includes a scripted replay of the V1.3.3 stage-4 deadlock (no model, fake gate receipts)."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
sys.path.insert(0, os.path.join(ROOT, "verification", "lib"))

import gate_core  # noqa: E402
from dfref import gitops  # noqa: E402
from dfturn import engine  # noqa: E402
from dfturn.protocol import hash_file_map, parse_header  # noqa: E402
from test_v134_ledger import HDR, _build_and_accept, _head_json, _open_stage, _stage1, _test_code  # noqa: E402


def test_failing_req_map_matches_junit_ids_to_nodes():
    node_reqs = {
        "stage-1/test_s1.py::test_req_02": ["REQ-02"],
        "stage-2/test_s2.py::test_tags[a/b]": ["REQ-03"],
        "stage-2/test_s2.py::TestX::test_y": ["REQ-03", "REQ-04"],
        "stage-2/test_s2.py::test_ok": ["REQ-05"],
    }
    failing = ["stage-1.test_s1::test_req_02", "stage-2.test_s2::test_tags[a/b]", "stage-2.test_s2.TestX::test_y"]
    reqs, by_req = gate_core._failing_req_map(failing, node_reqs, ["REQ-09"])
    assert reqs == ["REQ-02", "REQ-03", "REQ-04", "REQ-09"]
    assert by_req["REQ-02"] == ["stage-1/test_s1.py::test_req_02"]
    assert by_req["REQ-03"] == ["stage-2/test_s2.py::TestX::test_y", "stage-2/test_s2.py::test_tags[a/b]"]
    assert by_req["REQ-09"] == [] and "REQ-05" not in by_req


def test_prev_signature_follows_the_lineage():
    rev = {"signatures": {"WO-01": {"sig": "a"}, "lineage:WO-01": {"sig": "b", "wo": "WO-01.r1a"}}}
    assert gate_core._prev_signature(rev, "WO-01") == {"sig": "a"}
    assert gate_core._prev_signature(rev, "WO-01.r2a")["sig"] == "b"
    assert gate_core._prev_signature(rev, "WO-02") == {}


def _reject_receipt(repo, state, n, wo, attempt, cand_sha, scope, by_req, route="ESCALATE", reason="SIGNATURE"):
    files = gitops.git(repo, "ls-tree", "-r", "--name-only", "HEAD", f"verification/stage-{n}/").stdout.split()
    fmap = {p: gitops.git(repo, "show", f"HEAD:{p}").stdout.encode() for p in files}
    failing_ids = [t.replace("/", ".").replace(".py::", "::") for v in by_req.values() for t in v]
    rc = {
        "schema": "df.receipt/1.2", "run_id": f"fake-{wo}-a{attempt}", "key": f"S{n}/{wo}/A{attempt}/VERIFY",
        "stage": n, "work_order": wo, "attempt": attempt, "commit_sha": cand_sha,
        "tree_sha": gitops.git(repo, "rev-parse", f"{cand_sha}:stage-{n}").stdout.strip(),
        "tests_sha256": hash_file_map(fmap), "tests_source": "HEAD", "scope": scope, "scope_hash": "feedface00000000",
        "verdict": "REJECT", "route": route, "reason": reason, "signature": "0123456789abcdef",
        "exit_codes": {"diff_audit": 0, "static_scan": 0, "docker_build": 0, "airgap_boot": 0, "isolated_suite": 1, "mutation_smoke": None},
        "metrics": {"tests_total": 4, "tests_failed": len(failing_ids), "failing_ids": failing_ids,
                    "failing_reqs": sorted(by_req), "failing_tests_by_req": by_req, "requests_seen": 4,
                    "mutants": {}, "mutation": "ok", "durations_s": {}},
        "gate_sha256": None, "hmac": None,
    }
    with open(os.path.join(state, "receipts", f"{n}-{wo}-a{attempt}.json"), "w", encoding="utf-8") as f:
        f.write(json.dumps(rc, indent=2, sort_keys=True) + "\n")
    return rc


def test_replay_v133_stage4_deadlock_is_resolved_by_routing(tmp_path):
    from test_topology_d import _commit, _confirm, _extract_msg, _preturn, _stamp_preflight, _write
    ctx = _stage1(tmp_path)                    # REQ-01 health, REQ-02 "notes <= 1000", REQ-03 legacy
    repo, state, cfg = ctx
    # Stage 2 raises the notes limit, but the lead does not mention REQ-02 (it is carried as BASELINE)
    ledger2 = 'REQ-04 | NEW | GET /tags 200 | status 200 | "tags"\n'
    rc, out, res_b = _open_stage(ctx, 2, ledger2, "WO-01 | REQ-04 | tags | green\n",
                                 "verification/stage-2/test_s2.py", _test_code([("REQ-04", "/tags")]))
    assert rc == 0, out
    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b2", res_b["message"])
    _write(repo, "stage-2/app.py", "print('notes up to 2000')\n")
    _stamp_preflight(repo, state, 2)
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "VERIFY")
    assert rc == 0, out
    msg_v = _extract_msg(out)
    hv = parse_header(msg_v)
    _confirm(repo, state, cfg, "core-builder", hv["commit_sha"])
    _preturn(repo, state, cfg, "gate-verifier", "@core-builder", "m-v2", msg_v)
    _reject_receipt(repo, state, 2, "WO-01", 1, hv["commit_sha"], ["REQ-01", "REQ-02", "REQ-03", "REQ-04"],
                    {"REQ-02": ["verification/stage-1/test_s1.py::test_req_02"]})   # real gate node id form
    _write(repo, "review/VERDICT.md", "---\n---\n\n## DEFECTS\n\n1. REQ-02: notes of 1500 chars are accepted; the stage-1 rule expects 400\n")
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_esc = _extract_msg(out)
    assert parse_header(msg_esc)["action"] == "ESCALATE"
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_esc)["commit_sha"])
    rev = _head_json(repo, "review/stage-2/state.json")
    assert rev["signatures"]["lineage:WO-01"]["sig"] == "0123456789abcdef"

    res = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-esc2", msg_esc)
    task = res["raw_output"]
    assert "Failing tests by REQ (WO-01-a1, REJECT):" in task
    assert "REQ-02 (BASELINE; tests from stage 1): test_s1.py::test_req_02 -> an earlier stage's test pins REQ-02" in task

    # the V1.3.3 loop: retesting a REQ whose failing test lives in a frozen earlier stage
    rc, out = _commit(repo, state, cfg, "lead-architect", "--retest", "REQ-02")
    assert rc == 3 and "the failing tests are from an earlier stage" in out
    rc, out = _commit(repo, state, cfg, "lead-architect", "--retest", "REQ-04")
    assert rc == 3 and "--retest REQ-04: no test of it failed in WO-01-a1 (failing: REQ-02)" in out

    head = gitops.git(repo, "show", "HEAD:plan/stage-2/ledger.md").stdout
    _write(repo, "plan/stage-2/ledger.md", head.replace(
        'REQ-02 | BASELINE | GET /notes 200 | status 200 | "notes <= 1000"',
        'REQ-02 | CHANGED | GET /notes accepts up to 2000 chars | 2001 chars -> 400 | "notes <= 2000"'))
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    msg_t = _extract_msg(out)
    assert "REQ-02 joins WO-01.r1a" in msg_t and parse_header(msg_t)["action"] == "WRITE_TESTS"
    _confirm(repo, state, cfg, "lead-architect", parse_header(msg_t)["commit_sha"])
    st = _head_json(repo, "plan/stage-2/state.json")
    assert st["wo"]["WO-01.r1a"]["reqs"] == ["REQ-04", "REQ-02"] and "REQ-02" in st["changed_reqs"]
    assert "REQ-02" in st["baseline_reqs"]                                  # not pruned
    assert gate_core._cumulative_changed_specs(repo, 2, st) == ["REQ-02:2"]   # stage-1 REQ-02 test retired

    res_t = _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-tr2", msg_t)
    assert "REQ-02 | CHANGED" in res_t["raw_output"]
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 3 and "missing collected tests for REQs: REQ-02" in out
    with open(os.path.join(repo, "verification/stage-2/test_s2.py"), "a", encoding="utf-8") as f:
        f.write(_test_code([("REQ-02", "/notes")]).split("\n", 1)[1])
    from test_topology_d import _stamp_test_preflight
    _stamp_test_preflight(repo, state, 2)
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_ready = _extract_msg(out)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_ready)["commit_sha"])
    res_build = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-ready2", msg_ready)
    assert parse_header(res_build["message"])["wo"] == "WO-01.r1a"
    _confirm(repo, state, cfg, "lead-architect", res_build["commit"])
    seen = {}

    def told(res_bw):                               # the builder is told to implement the changed rule
        seen["task"] = res_bw["raw_output"]
    done = _build_and_accept(ctx, 2, res_build["message"], ["REQ-01", "REQ-02", "REQ-03", "REQ-04"], tag="b", on_build=told)
    assert "REQ-02 | CHANGED | GET /notes accepts up to 2000 chars" in seen["task"]
    assert parse_header(done["message"])["action"] == "STAGE_DONE", done["message"]


def test_retest_with_byte_identical_tests_is_refused(tmp_path):
    from test_topology_d import _commit, _confirm, _extract_msg, _preturn, _setup_repo, _write
    ctx = _setup_repo(tmp_path, craft_enabled=False)
    repo, state, cfg = ctx
    rc, out, res_b = _open_stage(ctx, 1, 'REQ-01 | NEW | GET /health 200 | status 200 | "health"\n',
                                 "WO-01 | REQ-01 | health | green\n", "verification/stage-1/test_s1.py",
                                 _test_code([("REQ-01", "/health")]))
    assert rc == 0, out
    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b1", res_b["message"])
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "BLOCKED", "--reason", "DISPUTE",
                      "--note", "the test requests /health but the ledger quotes another path")
    msg_blk = _extract_msg(out)
    _confirm(repo, state, cfg, "core-builder", parse_header(msg_blk)["commit_sha"])
    _preturn(repo, state, cfg, "lead-architect", "@core-builder", "m-blk1", msg_blk)
    rc, out = _commit(repo, state, cfg, "lead-architect", "--retest", "REQ-01")    # no gate run yet: allowed
    assert rc == 0, out
    msg_t = _extract_msg(out)
    _confirm(repo, state, cfg, "lead-architect", parse_header(msg_t)["commit_sha"])
    _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-rt1", msg_t)
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 3 and "TESTS_UNCHANGED: verification/stage-1/ is identical to HEAD" in out and "REQ-01" in out
    _write(repo, "verification/stage-1/test_s1.py", _test_code([("REQ-01", "/health")]).replace(
        "== 200\n", "== 200\n    assert http.get(base_url + '/health').headers.get('content-type')\n"))
    from test_topology_d import _stamp_test_preflight
    _stamp_test_preflight(repo, state, 1)
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out


def test_failing_tests_map_formats_without_receipt_and_without_failures():
    assert "no gate receipt" in engine._failing_tests_map(None, None, 2)
    rc = {"work_order": "WO-01", "attempt": 2, "verdict": "REJECT", "exit_codes": {"docker_build": 1, "isolated_suite": None},
          "metrics": {"failing_tests_by_req": {}}}
    assert "none (failed step: docker_build)" in engine._failing_tests_map(rc, None, 2)
    many = {"work_order": "WO-01", "attempt": 1, "verdict": "REJECT", "exit_codes": {},
            "metrics": {"failing_tests_by_req": {f"REQ-{i:02d}": [f"stage-2/test_a.py::test_{i}"] for i in range(60)}}}
    text = engine._failing_tests_map(many, {"reqs": {}}, 2)
    assert len(text) <= 1200 and text.endswith("  ...\n")
