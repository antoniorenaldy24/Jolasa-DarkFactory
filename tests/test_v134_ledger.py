"""V1.3.4 T10: ledger lineage across stages. CHANGED/REMOVED/BASELINE reuse prior ids, NEW takes a
fresh one, bin/turn carries omitted prior REQs forward as BASELINE, and REMOVED REQs leave the
regression scope (gate deselection, final-scope check, Clarify)."""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))
sys.path.insert(0, os.path.join(ROOT, "verification", "lib"))

from dfref import gitops  # noqa: E402
from dfturn.plan import (  # noqa: E402
    carry_forward_rows,
    compress_req_ids,
    live_prior_reqs,
    next_free_req_id,
    parse_ledger,
    parse_wo,
    validate_dispatch_plan,
    validate_req_lineage,
)
from dfturn.protocol import parse_header  # noqa: E402

HDR = "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n"


def _led(text):
    led, errs = parse_ledger(HDR + text)
    assert errs == [], errs
    return led


S1 = _led('REQ-01 | NEW | GET /health 200 | status 200 | "health"\n'
          'REQ-02 | NEW | notes up to 1000 chars | 1001 chars -> 400 | "notes <= 1000"\n'
          'REQ-03 | NEW | GET /legacy 200 | status 200 | "legacy listing"\n')


def test_grammar_accepts_removed_and_wo_refuses_it():
    led = _led('REQ-03 | REMOVED | GET /legacy gone | no longer required | "drop the legacy listing"\n')
    assert led["reqs"]["REQ-03"]["status"] == "REMOVED"
    wos, _ = parse_wo("WO-01 | REQ-03 | drop | gone\n")
    assert any("assigns REMOVED REQ-03" in e for e in validate_dispatch_plan(led, wos, {"REQ-03"}))


def test_live_prior_reqs_removed_ends_and_omitted_stays():
    s2 = _led('REQ-02 | CHANGED | notes up to 2000 chars | 2001 chars -> 400 | "notes <= 2000"\n'
              'REQ-03 | REMOVED | legacy gone | none | "drop legacy"\n')
    live, seen = live_prior_reqs([S1, None, s2])
    assert sorted(live) == ["REQ-01", "REQ-02"] and seen == {"REQ-01", "REQ-02", "REQ-03"}
    assert live["REQ-02"]["observable"] == "notes up to 2000 chars"           # latest row wins
    assert live["REQ-01"]["status"] == "NEW"                                  # omitted by s2, still in force


def test_lineage_rules_and_actionable_hint():
    live, seen = live_prior_reqs([S1])
    ok = _led('REQ-02 | CHANGED | notes 2000 | 2001 -> 400 | "notes <= 2000"\n'
              'REQ-03 | REMOVED | gone | none | "drop"\nREQ-01 | BASELINE | GET /health 200 | status 200 | "health"\nREQ-04 | NEW | x | x | "x"\n')
    assert validate_req_lineage(ok, live, seen) == []
    # the V1.3.3 stage-4 deadlock: a fresh id marked CHANGED instead of reusing REQ-02
    bad = _led('REQ-34 | CHANGED | notes 2000 | 2001 -> 400 | "notes <= 2000"\nREQ-02 | NEW | again | x | "x"\n')
    errs = validate_req_lineage(bad, live, seen)
    assert len(errs) == 2
    assert errs[0].startswith("CHANGED REQ-34 is not a prior-stage REQ id") and "REQ-01..REQ-03" in errs[0]
    assert "next free id REQ-04" in errs[0]
    assert errs[1].startswith("NEW REQ-02 reuses a prior-stage id")
    live2, seen2 = live_prior_reqs([S1, _led('REQ-03 | REMOVED | gone | none | "drop"\n')])
    back = _led('REQ-03 | BASELINE | GET /legacy 200 | status 200 | "legacy listing"\n')
    assert "was REMOVED in an earlier stage" in validate_req_lineage(back, live2, seen2)[0]


def test_carry_forward_rows_reparse_to_the_prior_fields():
    tricky = _led('REQ-07 | NEW | GET /a returns {"x": 1} | body has "x" | "the \\"x\\" field | stays"\n')
    live, _ = live_prior_reqs([S1, tricky])
    cur = _led('REQ-02 | CHANGED | notes 2000 | 2001 -> 400 | "notes <= 2000"\n')
    rows = carry_forward_rows(cur, live)
    assert [r.split(" | ")[0] for r in rows] == ["REQ-01", "REQ-03", "REQ-07"]
    again = _led("\n".join(rows) + "\n")
    for rid in ("REQ-01", "REQ-03", "REQ-07"):
        a, b = again["reqs"][rid], live[rid]
        assert a["status"] == "BASELINE"
        assert (a["observable"], a["check"], a["quote"]) == (b["observable"], b["check"], b["quote"])


def test_id_helpers():
    assert compress_req_ids(["REQ-03", "REQ-01", "REQ-02", "REQ-07", "REQ-x.1"]) == "REQ-01..REQ-03, REQ-07, REQ-x.1"
    assert next_free_req_id({"REQ-01", "REQ-09", "REQ-x"}) == "REQ-10"
    assert next_free_req_id({"REQ-099"}) == "REQ-100" and next_free_req_id(set()) == "REQ-01"


# ---------------------------------------------------------------- end-to-end through bin/turn
def _test_code(reqs_paths):
    out = "import pytest\n"
    for rid, path in reqs_paths:
        fn = rid.lower().replace("-", "_")
        out += (f"@pytest.mark.req('{rid}')\ndef test_{fn}(http, base_url):\n"
                f"    assert http.get(base_url + '{path}').status_code == 200\n")
    return out


def _open_stage(ctx, n, ledger, wo, tests_rel, tests):
    from test_topology_d import _commit, _confirm, _extract_msg, _preturn, _write
    repo, state, cfg = ctx
    res = _preturn(repo, state, cfg, "lead-architect", "@human", f"m-d{n}", f"Stage {n} dispatch: see the ledger rows.")
    assert res["outcome"] == "WORK", res
    _write(repo, f"plan/stage-{n}/ledger.md", HDR + ledger)
    _write(repo, f"plan/stage-{n}/wo.md", wo)
    rc, out = _commit(repo, state, cfg, "lead-architect")
    if rc != 0:
        return rc, out, res
    msg_wt = _extract_msg(out)
    _confirm(repo, state, cfg, "lead-architect", parse_header(msg_wt)["commit_sha"])
    _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", f"m-wt{n}", msg_wt)
    _write(repo, tests_rel, tests)
    from test_topology_d import _stamp_test_preflight
    _stamp_test_preflight(repo, state, n)
    rc2, out2 = _commit(repo, state, cfg, "gate-verifier")
    assert rc2 == 0, out2
    msg_tr = _extract_msg(out2)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_tr)["commit_sha"])
    res_b = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", f"m-tr{n}", msg_tr)
    assert res_b["outcome"] == "SEND"
    _confirm(repo, state, cfg, "lead-architect", res_b["commit"])
    return 0, out, res_b


def _build_and_accept(ctx, n, build_msg, scope, tag="", on_build=None):
    from test_topology_d import _commit, _confirm, _extract_msg, _preturn, _stamp_preflight, _write, _write_accept_receipt
    repo, state, cfg = ctx
    res_bw = _preturn(repo, state, cfg, "core-builder", "@lead-architect", f"m-b{n}{tag}", build_msg)
    if on_build:
        on_build(res_bw)
    _write(repo, f"stage-{n}/app.py", f"print('stage {n}')\n")
    _stamp_preflight(repo, state, n)
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "VERIFY")
    assert rc == 0, out
    msg_v = _extract_msg(out)
    hdr = parse_header(msg_v)
    _confirm(repo, state, cfg, "core-builder", hdr["commit_sha"])
    _preturn(repo, state, cfg, "gate-verifier", "@core-builder", f"m-v{n}{tag}", msg_v)
    _write_accept_receipt(repo, state, n, hdr["wo"], hdr["attempt"], hdr["commit_sha"], scope)
    rc, out = _commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_acc = _extract_msg(out)
    _confirm(repo, state, cfg, "gate-verifier", parse_header(msg_acc)["commit_sha"])
    res = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", f"m-acc{n}{tag}", msg_acc)
    _confirm(repo, state, cfg, "lead-architect", res["commit"])
    return res


def _stage1(tmp_path):
    from test_topology_d import _setup_repo
    ctx = _setup_repo(tmp_path, craft_enabled=False)
    ledger = ('REQ-01 | NEW | GET /health 200 | status 200 | "health"\n'
              'REQ-02 | NEW | GET /notes 200 | status 200 | "notes <= 1000"\n'
              'REQ-03 | NEW | GET /legacy 200 | status 200 | "legacy listing"\n')
    rc, out, res_b = _open_stage(ctx, 1, ledger, "WO-01 | REQ-01, REQ-02, REQ-03 | all | green\n",
                                 "verification/stage-1/test_s1.py",
                                 _test_code([("REQ-01", "/health"), ("REQ-02", "/notes"), ("REQ-03", "/legacy")]))
    assert rc == 0, out
    done = _build_and_accept(ctx, 1, res_b["message"], ["REQ-01", "REQ-02", "REQ-03"])
    assert parse_header(done["message"])["action"] == "STAGE_DONE"
    return ctx


def _head_json(repo, rel):
    return json.loads(gitops.git(repo, "show", f"HEAD:{rel}").stdout)


def test_stage2_carry_forward_removed_and_final_scope(tmp_path):
    ctx = _stage1(tmp_path)
    repo, state, cfg = ctx
    ledger2 = ('REQ-02 | CHANGED | GET /notes allows 2000 chars | status 200 | "notes <= 2000"\n'
               'REQ-03 | REMOVED | GET /legacy no longer required | none | "the legacy listing is dropped"\n'
               'REQ-04 | NEW | GET /tags 200 | status 200 | "tags"\n')
    rc, out, res_b = _open_stage(ctx, 2, ledger2, "WO-01 | REQ-02, REQ-04 | notes and tags | green\n",
                                 "verification/stage-2/test_s2.py", _test_code([("REQ-02", "/notes"), ("REQ-04", "/tags")]))
    assert rc == 0, out
    assert "REQs: 1 NEW, 1 CHANGED, 1 REMOVED, 1 BASELINE (1 BASELINE carried forward by bin/turn)" in out
    assert "CHANGED: REQ-02" in out and "REMOVED: REQ-03" in out
    head_ledger = gitops.git(repo, "show", "HEAD:plan/stage-2/ledger.md").stdout
    assert "# BASELINE rows carried forward by bin/turn" in head_ledger
    assert 'REQ-01 | BASELINE | GET /health 200 | status 200 | "health"' in head_ledger
    st = _head_json(repo, "plan/stage-2/state.json")
    assert st["baseline_reqs"] == ["REQ-01"] and st["changed_reqs"] == ["REQ-02"] and st["removed_reqs"] == ["REQ-03"]

    import gate_core
    old = os.environ.get("DF_REPO")
    os.environ["DF_REPO"] = repo
    try:
        assert gate_core._cumulative_changed_specs(repo, 2, st) == ["REQ-02:2", "REQ-03:2"]
    finally:
        if old is None:
            os.environ.pop("DF_REPO", None)
        else:
            os.environ["DF_REPO"] = old
    # the stage closes although REQ-03 is in the ledger and in no receipt scope
    done = _build_and_accept(ctx, 2, res_b["message"], ["REQ-01", "REQ-02", "REQ-04"])
    assert parse_header(done["message"])["action"] == "STAGE_DONE", done["message"]


def test_stage2_dispatch_task_lists_prior_ids_and_refuses_new_changed_ids(tmp_path):
    from test_topology_d import _commit, _preturn, _write
    ctx = _stage1(tmp_path)
    repo, state, cfg = ctx
    res = _preturn(repo, state, cfg, "lead-architect", "@human", "m-d2", "Stage 2: notes may hold 2000 characters.")
    assert "Prior REQs in force (3): REQ-01..REQ-03" in res["raw_output"] and "next free: REQ-04" in res["raw_output"]
    assert "NEW|CHANGED|REMOVED|BASELINE" in res["raw_output"]
    _write(repo, "plan/stage-2/ledger.md", HDR + 'REQ-34 | CHANGED | notes 2000 | status 200 | "notes <= 2000"\n')
    _write(repo, "plan/stage-2/wo.md", "WO-01 | REQ-34 | notes | green\n")
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 3 and "REFUSED: CHANGED REQ-34 is not a prior-stage REQ id" in out
    assert "next free id REQ-04" in out
    assert "plan/stage-2/state.json" not in gitops.git(repo, "ls-tree", "-r", "--name-only", "HEAD", "plan/").stdout
    with open(os.path.join(repo, "plan/stage-2/ledger.md"), encoding="utf-8") as f:
        assert "carried forward" not in f.read()                 # nothing written on a refusal


def test_clarify_turns_a_carried_baseline_into_removed(tmp_path):
    from test_topology_d import _commit, _confirm, _extract_msg, _preturn, _write
    ctx = _stage1(tmp_path)
    repo, state, cfg = ctx
    ledger2 = ('REQ-02 | CHANGED | GET /notes allows 2000 chars | status 200 | "notes <= 2000"\n'
               'REQ-04 | NEW | GET /tags 200 | status 200 | "tags"\n')
    rc, out, res_b = _open_stage(ctx, 2, ledger2, "WO-01 | REQ-02, REQ-04 | notes and tags | green\n",
                                 "verification/stage-2/test_s2.py", _test_code([("REQ-02", "/notes"), ("REQ-04", "/tags")]))
    assert rc == 0, out
    st = _head_json(repo, "plan/stage-2/state.json")
    assert st["baseline_reqs"] == ["REQ-01", "REQ-03"]
    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b2", res_b["message"])
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "BLOCKED", "--reason", "DISPUTE",
                      "--note", "the stage 2 spec drops the legacy listing but REQ-03 still pins it")
    assert rc == 0, out
    msg_blk = _extract_msg(out)
    _confirm(repo, state, cfg, "core-builder", parse_header(msg_blk)["commit_sha"])
    _preturn(repo, state, cfg, "lead-architect", "@core-builder", "m-blk2", msg_blk)
    head = gitops.git(repo, "show", "HEAD:plan/stage-2/ledger.md").stdout
    _write(repo, "plan/stage-2/ledger.md", head.replace('REQ-03 | BASELINE | GET /legacy 200 | status 200 |',
                                                        'REQ-03 | REMOVED | GET /legacy 200 | no longer required |'))
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    hdr = parse_header(_extract_msg(out))
    assert hdr["action"] == "BUILD" and hdr["wo"] == "WO-01.r1a" and "REMOVED REQ-03" in out
    st = _head_json(repo, "plan/stage-2/state.json")
    assert st["baseline_reqs"] == ["REQ-01"] and st["removed_reqs"] == ["REQ-03"]
    assert st["current"] == "WO-01.r1a" and st["wo"]["WO-01.r1a"]["status"] == "IN_PROGRESS"


@pytest.mark.parametrize("edit,why", [
    (lambda t: t.replace('REQ-01 | BASELINE | GET /health 200 | status 200 | "health"\n', ""), "clarify keeps every ledger row"),
    (lambda t: t.replace("REQ-02 | CHANGED |", "REQ-02 | REMOVED |"), "only a BASELINE row can become REMOVED"),
])
def test_clarify_refusals(tmp_path, edit, why):
    from test_topology_d import _commit, _confirm, _extract_msg, _preturn, _write
    ctx = _stage1(tmp_path)
    repo, state, cfg = ctx
    ledger2 = 'REQ-02 | CHANGED | GET /notes allows 2000 chars | status 200 | "notes <= 2000"\n'
    rc, out, res_b = _open_stage(ctx, 2, ledger2, "WO-01 | REQ-02 | notes | green\n",
                                 "verification/stage-2/test_s2.py", _test_code([("REQ-02", "/notes")]))
    assert rc == 0, out
    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b2", res_b["message"])
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "BLOCKED", "--reason", "AMBIGUOUS", "--note", "unclear")
    msg_blk = _extract_msg(out)
    _confirm(repo, state, cfg, "core-builder", parse_header(msg_blk)["commit_sha"])
    _preturn(repo, state, cfg, "lead-architect", "@core-builder", "m-blk2", msg_blk)
    head = gitops.git(repo, "show", "HEAD:plan/stage-2/ledger.md").stdout
    _write(repo, "plan/stage-2/ledger.md", edit(head))
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 3 and why in out, out
