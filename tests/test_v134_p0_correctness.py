"""V1.3.4 P0 Commit 1: F2 (verbatim BASELINE drift check), F5 (keep_ids dedupe & REMOVED excluded
from changed_reqs), and F6 ((+N more WOs) indicator in DISPATCH summary)."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfref import gitops  # noqa: E402
from dfturn import engine  # noqa: E402
from dfturn.plan import live_prior_reqs, parse_ledger, validate_req_lineage  # noqa: E402
from dfturn.protocol import parse_header  # noqa: E402
from test_v134_ledger import HDR, S1, _head_json, _led, _open_stage, _stage1, _test_code  # noqa: E402


def test_f2_baseline_drift_rejected_while_whitespace_and_quote_changes_allowed():
    live, seen = live_prior_reqs([S1])
    # Exact match with different quote and collapsed whitespace -> allowed
    ok = _led(
        'REQ-01 | BASELINE | GET   /health\t200 | status   200 | "carried from s1"\n'
        'REQ-02 | CHANGED | notes up to 2000 chars | 2001 chars -> 400 | "notes <= 2000"\n'
    )
    assert validate_req_lineage(ok, live, seen) == []

    # Silent observable drift (like V1.3.3 S4 dropping "notes" from REQ-05) -> refused
    bad_obs = _led('REQ-01 | BASELINE | GET /health 200 ok | status 200 | "health"\n')
    errs_obs = validate_req_lineage(bad_obs, live, seen)
    assert errs_obs and "BASELINE REQ-01" in errs_obs[0] and "observable" in errs_obs[0]

    # Silent check drift -> refused
    bad_chk = _led('REQ-01 | BASELINE | GET /health 200 | status 204 | "health"\n')
    errs_chk = validate_req_lineage(bad_chk, live, seen)
    assert errs_chk and "BASELINE REQ-01" in errs_chk[0] and "check" in errs_chk[0]


def test_f5a_build_keep_ids_excludes_target_ids(tmp_path):
    from test_topology_d import _setup_repo, _write

    repo, _state, _cfg = _setup_repo(tmp_path, craft_enabled=False)
    _write(
        repo,
        "plan/stage-2/ledger.md",
        HDR
        + 'REQ-01 | BASELINE | GET /health 200 | status 200 | "health"\n'
        + 'REQ-02 | CHANGED | notes up to 2000 chars | 2001 -> 400 | "notes <= 2000"\n'
        + 'REQ-04 | NEW | GET /tags 200 | status 200 | "tags"\n',
    )
    st = {
        "stage": 2,
        "interface": "http",
        "health": "/health",
        "baseline_reqs": ["REQ-01", "REQ-02"],
        "removed_reqs": [],
        "wo": {
            "WO-01.r1a": {"reqs": ["REQ-04", "REQ-02"], "status": "IN_PROGRESS"},
        },
    }
    task, _ = engine._build_task_block(repo, "BUILD", 2, st, "WO-01.r1a", 1, {})
    keep_line = next(l for l in task.splitlines() if l.startswith("Keep green REQs:"))
    assert "REQ-01" in keep_line
    assert "REQ-02" not in keep_line
    assert "REQ-04" not in keep_line


def test_f5b_clarify_removed_req_excluded_from_changed_reqs(tmp_path):
    from test_topology_d import _commit, _confirm, _extract_msg, _preturn, _write

    ctx = _stage1(tmp_path)
    repo, state, cfg = ctx
    ledger2 = (
        'REQ-02 | CHANGED | GET /notes allows 2000 chars | status 200 | "notes <= 2000"\n'
        'REQ-04 | NEW | GET /tags 200 | status 200 | "tags"\n'
    )
    rc, out, res_b = _open_stage(
        ctx, 2, ledger2, "WO-01 | REQ-02, REQ-04 | notes and tags | green\n",
        "verification/stage-2/test_s2.py", _test_code([("REQ-02", "/notes"), ("REQ-04", "/tags")]),
    )
    assert rc == 0, out
    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b2", res_b["message"])
    rc, out = _commit(repo, state, cfg, "core-builder", "--action", "BLOCKED", "--reason", "DISPUTE", "--note", "REQ-03 removed")
    assert rc == 0, out
    msg_blk = _extract_msg(out)
    _confirm(repo, state, cfg, "core-builder", parse_header(msg_blk)["commit_sha"])
    _preturn(repo, state, cfg, "lead-architect", "@core-builder", "m-blk2", msg_blk)
    head = gitops.git(repo, "show", "HEAD:plan/stage-2/ledger.md").stdout
    _write(
        repo,
        "plan/stage-2/ledger.md",
        head.replace(
            "REQ-03 | BASELINE | GET /legacy 200 | status 200 |",
            "REQ-03 | REMOVED | GET /legacy 200 | no longer required |",
        ),
    )
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    st = _head_json(repo, "plan/stage-2/state.json")
    assert "REQ-03" in st["removed_reqs"]
    assert "REQ-03" not in st["changed_reqs"]
    assert "REQ-02" in st["changed_reqs"]


def test_f6_dispatch_summary_reports_remaining_wo_count_when_over_4(tmp_path):
    from test_topology_d import _commit, _preturn, _setup_repo, _write

    repo, state, cfg = _setup_repo(tmp_path, craft_enabled=False)
    _preturn(repo, state, cfg, "lead-architect", "@human", "m-d1", "Build 6 endpoints /e1../e6")
    ledger = HDR + "".join(
        f'REQ-0{i} | NEW | GET /e{i} returns 200 | status 200 | "e{i}"\n' for i in range(1, 7)
    )
    wos = "".join(
        f"WO-0{i} | REQ-0{i} | endpoint {i} | /e{i} 200\n" for i in range(1, 7)
    )
    _write(repo, "plan/stage-1/ledger.md", ledger)
    _write(repo, "plan/stage-1/wo.md", wos)
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    assert "(+2 more WOs)" in out
