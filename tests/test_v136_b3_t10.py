"""V1.3.6 Batch 3 Commit 1 (T10): Fail-closed release-check gate across all close paths.

Contract: 22-b3-acceptance-spec.md §3.1 & §4 (16 pytest items: 14 R->G, 2 G->G).
G->G items: test_t10_06_..., test_t10_07_...
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))

from dfref import gitops  # noqa: E402
from dfref.atomic import read_json, write_json  # noqa: E402
from dfturn.protocol import format_message, parse_header  # noqa: E402
from test_topology_d import _commit, _env, _preturn, _setup_repo, _write  # noqa: E402

FIXTURES_B3 = os.path.join(REPO_ROOT, "tests", "fixtures", "b3")


def _make_fake_docker(bin_dir: str, has_runner_image: bool = True) -> str:
    path = os.path.join(bin_dir, "docker")
    img_rc = "0" if has_runner_image else "1"
    with open(path, "w", encoding="utf-8") as f:
        f.write(
            "#!/bin/sh\n"
            "if [ \"$1\" = \"image\" ] && [ \"$2\" = \"inspect\" ]; then\n"
            "  if [ \"$3\" = \"df-harness-runner\" ]; then\n"
            f"    exit {img_rc}\n"
            "  fi\n"
            "  exit 0\n"
            "fi\n"
            "exit 0\n"
        )
    os.chmod(path, 0o755)
    return path


def _make_fake_kickoff(tmp_path, track: str = "demo", stage: int = 1, stage_status: str = "pass",
                       claimed_stage: int | None = 1, overshoot: bool = False):
    pkg = tmp_path / f"kickoff-{track}-{stage}"
    (pkg / "harness").mkdir(parents=True, exist_ok=True)
    spec_dir = pkg / "challenges" / track / "spec"
    test_dir = pkg / "challenges" / track / "test"
    spec_dir.mkdir(parents=True, exist_ok=True)
    test_dir.mkdir(parents=True, exist_ok=True)
    spec_file = spec_dir / f"stage-{stage}.md"
    spec_file.write_text(f"# Stage {stage} spec\n", encoding="utf-8")

    (pkg / "fake_cfg.json").write_text(
        json.dumps({
            "overshoot": overshoot,
            "stage_status": stage_status,
            "claimed_stage": (str(claimed_stage) if claimed_stage is not None else None),
        }),
        encoding="utf-8",
    )
    (pkg / "harness" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "harness" / "cli.py").write_text("# mock cli\n", encoding="utf-8")
    (pkg / "harness" / "__main__.py").write_text(
        "import json, os, sys\n"
        "args = sys.argv[1:]\n"
        "if '--help' in args:\n"
        "    print('usage: harness')\n"
        "    sys.exit(0)\n"
        "out = args[args.index('--out') + 1]\n"
        "stage = int(args[args.index('--stage') + 1])\n"
        "track = args[args.index('--track') + 1]\n"
        "os.makedirs(out, exist_ok=True)\n"
        "cfg = json.load(open('fake_cfg.json', encoding='utf-8'))\n"
        "st_val = cfg['stage_status']\n"
        "stages = {str(k): ('pass' if k < stage else st_val) for k in range(1, stage + 1)}\n"
        "ov = (stage + 1) if cfg['overshoot'] else None\n"
        "cs = None if ov else cfg['claimed_stage']\n"
        "report = {\n"
        "    'track': track,\n"
        "    'stages': stages,\n"
        "    'highest_contiguous': stage if st_val == 'pass' else stage - 1,\n"
        "    'claimed_stage': cs,\n"
        "    'overshoot': (str(ov) if ov is not None else None),\n"
        "    'probe': {'suite': stage + 1, 'status': 'pass' if ov else 'fail'},\n"
        "    'share': 1.0,\n"
        "}\n"
        "open(os.path.join(out, 'report.json'), 'w', encoding='utf-8').write(json.dumps(report))\n"
        "sys.exit(0 if st_val == 'pass' else 1)\n",
        encoding="utf-8",
    )
    return pkg, spec_file


def _head_sha(repo: str) -> str:
    return subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def _tree_sha(repo: str, stage: int) -> str:
    return subprocess.run(
        ["git", "-C", repo, "rev-parse", "--verify", "-q", f"HEAD:stage-{stage}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _seed_stage(repo: str, state: str, *, stage: int = 1, spec_path: str | None = None,
                current: str = "CRAFT", craft_review: str = "IN_REVIEW",
                include_polish_wo: bool = False, extra_state: dict | None = None) -> tuple[str, str]:
    _write(repo, f"stage-{stage}/Dockerfile", "FROM scratch\n")
    _write(repo, f"stage-{stage}/app.py", "print('ok')\n")
    _write(repo, f"plan/stage-{stage}/ledger.md",
           "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n"
           "REQ-01 | NEW | ok | ok | \"ok\"\n")
    _write(repo, f"plan/stage-{stage}/wo.md", f"WO-01 | REQ-01 | ok | stage-{stage}/app.py\n")
    _write(repo, f"verification/stage-{stage}/test_req.py", "def test_ok():\n    assert True\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", f"OPERATOR: seed stage-{stage} files"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )
    acc_sha = _head_sha(repo)

    wos = {
        "WO-01": {"reqs": ["REQ-01"], "status": "ACCEPTED", "restore": "keep", "accepted_sha": acc_sha},
    }
    wo_order = ["WO-01"]
    if include_polish_wo:
        wos["WO-POLISH"] = {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "restore": "keep", "accepted_sha": None}
        wo_order.append("WO-POLISH")

    st = {
        "schema": "df.plan/1.2",
        "stage": stage,
        "status": "OPEN",
        "dispatch_author": "@human",
        "dispatch_tag": "D00000001",
        "interface": "http",
        "health": "/health",
        "current": current,
        "craft_review": craft_review,
        "n_wo_initial": 1,
        "icap": 5,
        "interventions": 0,
        "baseline_reqs": [],
        "changed_reqs": [],
        "clarified_reqs": [],
        "retest_reqs": [],
        "last_accepted_sha": acc_sha,
        "wo_order": wo_order,
        "wo": wos,
    }
    if spec_path:
        st["dispatch_source"] = {"file": os.path.basename(spec_path), "bytes": 15, "sha256": "0" * 64}
        os.makedirs(os.path.join(state, "inbox"), exist_ok=True)
        write_json(os.path.join(state, "inbox", f"dispatch-stage-{stage}.meta.json"), {"path": str(spec_path)})
    if extra_state:
        st.update(extra_state)

    _write(repo, f"plan/stage-{stage}/state.json", json.dumps(st, indent=2) + "\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", f"OPERATOR: seed stage-{stage} state"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )
    return _head_sha(repo), _tree_sha(repo, stage)


def _write_master_receipt(repo: str, state: str, stage: int, *, status: str, stage_tree: str | None,
                          official: bool = True, claimed_stage: int | None = None,
                          overshoot: bool | None = False, include_stage_tree: bool = True) -> dict:
    rec = {
        "schema": "df.release-check/1",
        "stage": stage,
        "official": official,
        "track": "demo" if official else None,
        "status": status,
        "claimed_stage": claimed_stage,
        "overshoot": overshoot,
        "highest_contiguous": claimed_stage,
        "stages": {str(stage): "pass"} if status == "PASS" else {},
        "reason": None if status == "PASS" else f"mock {status}",
    }
    if include_stage_tree:
        rec["stage_tree"] = stage_tree
    raw = (json.dumps(rec, indent=2, sort_keys=True) + "\n").encode("utf-8")
    os.makedirs(os.path.join(state, "receipts"), exist_ok=True)
    with open(os.path.join(state, "receipts", f"{stage}-release-check.json"), "wb") as f:
        f.write(raw)
    os.makedirs(os.path.join(repo, "review", f"stage-{stage}"), exist_ok=True)
    with open(os.path.join(repo, "review", f"stage-{stage}", "release-check.json"), "wb") as f:
        f.write(raw)
    return rec


def _open_craft_turn(repo: str, state: str, cfg: str, stage: int, head_sha: str, msg_id: str = "m-cr-1") -> dict:
    msg = format_message("@craft-reviewer", stage, "CRAFT", 1, head_sha, f"stage-{stage}/", "CRAFT_REVIEW", "NONE", ["Review"])
    res = _preturn(repo, state, cfg, "craft-reviewer", "@lead-architect", msg_id, msg)
    assert res["outcome"] == "WORK", res
    return res


def _feed_lead(repo: str, state: str, cfg: str, sender: str, msg_id: str, body: str) -> dict:
    return _preturn(repo, state, cfg, "lead-architect", sender, msg_id, body)


# ---------------------------------------------------------------------------
# T10-01 [U] R->G: releasegate.gate() == all 60 rows of release_gate_table.json
# ---------------------------------------------------------------------------
def test_t10_01_gate_matches_oracle_table():
    from dfturn import releasegate

    table = json.loads(open(os.path.join(FIXTURES_B3, "release_gate_table.json"), encoding="utf-8").read())
    rows = table["rows"]
    assert len(rows) == 60
    for row in rows:
        got = releasegate.gate(row["official"], row["status"], row["fresh"], row["polish_used"])
        want = (row["verdict"], row["block_reason"], row["code"])
        assert got == want, f"mismatch on {row}: got={got} want={want}"


# ---------------------------------------------------------------------------
# T10-02 [U] R->G: releasegate.route() == all 391 rows of release_gate_table.json
# ---------------------------------------------------------------------------
def test_t10_02_route_matches_oracle_table():
    from dfturn import releasegate

    table = json.loads(open(os.path.join(FIXTURES_B3, "release_gate_table.json"), encoding="utf-8").read())
    routes = table["routes"]
    assert len(routes) == 391
    for row in routes:
        craft_en = row.get("craft_enabled", True)
        got = releasegate.route(
            row["path"], row["official"], row["status"], row["fresh"], row["polish_used"], craft_enabled=craft_en
        )
        assert got == row["outcome"], f"mismatch on {row}: got={got} want={row['outcome']}"


# ---------------------------------------------------------------------------
# T10-03 [U] R->G: Official without receipt -> CRAFT_APPROVED refused with release-check hint
# ---------------------------------------------------------------------------
def test_t10_03_official_absent_receipt_refuses_craft_approved(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    _pkg, spec_file = _make_fake_kickoff(tmp_path)
    head_sha, _ = _seed_stage(repo, state, stage=1, spec_path=str(spec_file))
    _open_craft_turn(repo, state, cfg, 1, head_sha)
    _write(repo, "review/stage-1/craft-review.md", "VERDICT: APPROVED\nLooks solid.\n")

    rc, out = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_APPROVED")
    assert rc != 0, out
    assert "bin/run rel -- bin/release-check 1" in out
    assert "code=ABSENT" in out
    assert "status=ABSENT" in out


# ---------------------------------------------------------------------------
# T10-04 [U] R->G: FAIL/OVERSHOOT/ERROR/CWF-pre-polish -> refused with status= and CRAFT_POLISH
# ---------------------------------------------------------------------------
def test_t10_04_fail_overshoot_error_cwf_pre_polish_refused(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    _pkg, spec_file = _make_fake_kickoff(tmp_path)
    head_sha, tree_sha = _seed_stage(repo, state, stage=1, spec_path=str(spec_file))
    _open_craft_turn(repo, state, cfg, 1, head_sha)
    _write(repo, "review/stage-1/craft-review.md", "VERDICT: APPROVED\nLooks solid.\n")

    for st_val, ov, cs in (
        ("FAIL", False, None),
        ("OVERSHOOT", True, None),
        ("ERROR", None, None),
        ("CLAIMED_WITH_FAILURES", False, 1),
    ):
        _write_master_receipt(repo, state, 1, status=st_val, stage_tree=tree_sha,
                              official=True, claimed_stage=cs, overshoot=ov)
        rc, out = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_APPROVED")
        assert rc != 0, f"expected refusal for {st_val}, got rc=0: {out}"
        assert f"status={st_val}" in out, out
        assert "CRAFT_POLISH" in out, out


# ---------------------------------------------------------------------------
# T10-05 [U] R->G: Stale receipt (stage_tree != HEAD or missing stage_tree) -> refused
# ---------------------------------------------------------------------------
def test_t10_05_stale_receipt_refused(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    _pkg, spec_file = _make_fake_kickoff(tmp_path)
    head_sha, old_tree = _seed_stage(repo, state, stage=1, spec_path=str(spec_file))

    # Modify stage-1/ after receipt so HEAD:stage-1 tree changes
    _write(repo, "stage-1/app.py", "print('v2')\n")
    subprocess.run(["git", "-C", repo, "add", "stage-1/app.py"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: mutate stage-1"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )
    new_head = _head_sha(repo)
    assert _tree_sha(repo, 1) != old_tree

    _open_craft_turn(repo, state, cfg, 1, new_head, msg_id="m-cr-stale")
    _write(repo, "review/stage-1/craft-review.md", "VERDICT: APPROVED\nLooks solid.\n")

    # (a) Receipt pointing to old tree -> refused
    _write_master_receipt(repo, state, 1, status="PASS", stage_tree=old_tree, official=True, claimed_stage=1)
    rc1, out1 = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_APPROVED")
    assert rc1 != 0, out1
    assert "STALE" in out1 and "bin/run rel -- bin/release-check 1" in out1

    # (b) Legacy receipt without stage_tree -> refused
    _write_master_receipt(repo, state, 1, status="PASS", stage_tree=None, official=True,
                          claimed_stage=1, include_stage_tree=False)
    rc2, out2 = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_APPROVED")
    assert rc2 != 0, out2
    assert "STALE" in out2


# ---------------------------------------------------------------------------
# T10-06 [U] G->G: Official + fresh PASS -> CRAFT_APPROVED -> STAGE_DONE
# ---------------------------------------------------------------------------
def test_t10_06_official_fresh_pass_approves_and_closes_stage_done(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    _pkg, spec_file = _make_fake_kickoff(tmp_path, stage=1, stage_status="pass", claimed_stage=1)
    head_sha, _ = _seed_stage(repo, state, stage=1, spec_path=str(spec_file))

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    _make_fake_docker(str(fake_bin), has_runner_image=True)

    _open_craft_turn(repo, state, cfg, 1, head_sha, msg_id="m-cr-pass")
    rel_env = _env(repo, state, cfg, "craft-reviewer", {
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "DF_HARNESS_PYTHON": sys.executable,
    })
    p = subprocess.run(
        [os.path.join(repo, "bin", "run"), "rel-ok", "--", "bin/release-check", "1"],
        cwd=repo, env=rel_env, capture_output=True, text=True,
    )
    assert p.returncode == 0 and "RELEASE_CHECK: PASS" in p.stdout, p.stdout + p.stderr

    _write(repo, "review/stage-1/craft-review.md", "VERDICT: APPROVED\nClean release.\n")
    rc, out = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_APPROVED")
    assert rc == 0, out
    msg_body = out.split("MESSAGE:\n", 1)[1]
    res_lead = _feed_lead(repo, state, cfg, "@craft-reviewer", "m-lead-done", msg_body)
    assert res_lead["outcome"] == "SEND", res_lead
    hdr = parse_header(res_lead["message"])
    assert hdr is not None and hdr["action"] == "STAGE_DONE", res_lead["message"]


# ---------------------------------------------------------------------------
# T10-07 [U] G->G: Non-official without receipt -> STAGE_DONE; craft disabled -> STAGE_DONE
# ---------------------------------------------------------------------------
def test_t10_07_non_official_and_craft_disabled_close_stage_done(tmp_path):
    # (a) Non-official (no dispatch_source) without receipt -> STAGE_DONE
    r1 = tmp_path / "nonoff"
    r1.mkdir()
    repo, state, cfg = _setup_repo(r1)
    head_sha, _ = _seed_stage(repo, state, stage=1, spec_path=None)
    _open_craft_turn(repo, state, cfg, 1, head_sha, msg_id="m-cr-nonoff")
    _write(repo, "review/stage-1/craft-review.md", "VERDICT: APPROVED\nLooks fine.\n")
    rc, out = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_APPROVED")
    assert rc == 0, out
    msg_body = out.split("MESSAGE:\n", 1)[1]
    res = _feed_lead(repo, state, cfg, "@craft-reviewer", "m-lead-nonoff", msg_body)
    assert res["outcome"] == "SEND"
    hdr = parse_header(res["message"])
    assert hdr is not None and hdr["action"] == "STAGE_DONE"

    # (b) Craft disabled on official stage without receipt -> STAGE_DONE
    r2 = tmp_path / "nocraft"
    r2.mkdir()
    repo2, state2, cfg2 = _setup_repo(r2)
    cfg_doc = read_json(cfg2, {})
    cfg_doc["craft_review_enabled"] = False
    write_json(cfg2, cfg_doc)
    _pkg, spec_file = _make_fake_kickoff(r2, stage=1)
    head_sha2, _ = _seed_stage(repo2, state2, stage=1, spec_path=str(spec_file))
    _open_craft_turn(repo2, state2, cfg2, 1, head_sha2, msg_id="m-cr-off")
    _write(repo2, "review/stage-1/craft-review.md", "VERDICT: APPROVED\nFine.\n")
    rc2, out2 = _commit(repo2, state2, cfg2, "craft-reviewer", "--action", "CRAFT_APPROVED")
    assert rc2 == 0, out2
    msg_body2 = out2.split("MESSAGE:\n", 1)[1]
    res2 = _feed_lead(repo2, state2, cfg2, "@craft-reviewer", "m-lead-off", msg_body2)
    assert res2["outcome"] == "SEND"
    hdr2 = parse_header(res2["message"])
    assert hdr2 is not None and hdr2["action"] == "STAGE_DONE"


# ---------------------------------------------------------------------------
# T10-08 [U] R->G: --reason NO_PROGRESS + FAIL -> seat commits; lead -> STAGE_BLOCKED(PROTOCOL)
# ---------------------------------------------------------------------------
def test_t10_08_no_progress_with_fail_commits_and_blocks_protocol(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    _pkg, spec_file = _make_fake_kickoff(tmp_path)
    head_sha, tree_sha = _seed_stage(repo, state, stage=1, spec_path=str(spec_file))
    _write_master_receipt(repo, state, 1, status="FAIL", stage_tree=tree_sha, official=True, claimed_stage=None)

    _open_craft_turn(repo, state, cfg, 1, head_sha, msg_id="m-cr-np")
    rc, out = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_APPROVED", "--reason", "NO_PROGRESS")
    assert rc == 0, f"NO_PROGRESS commit must never deadlock: {out}"

    msg_body = out.split("MESSAGE:\n", 1)[1]
    res = _feed_lead(repo, state, cfg, "@craft-reviewer", "m-lead-np", msg_body)
    assert res["outcome"] == "SEND", res
    hdr = parse_header(res["message"])
    assert hdr is not None and hdr["action"] == "STAGE_BLOCKED" and hdr["reason"] == "PROTOCOL", res["message"]
    assert "release-check status=FAIL code=FAIL claimed_stage=none" in res["message"]
    st = read_json(os.path.join(repo, "plan", "stage-1", "state.json"), {})
    assert st["status"] == "BLOCKED"


# ---------------------------------------------------------------------------
# T10-09 [U] R->G: Emergency craft (DF_HOOK=1, no seat ctx) + OVERSHOOT -> STAGE_BLOCKED(PROTOCOL)
# ---------------------------------------------------------------------------
def test_t10_09_emergency_craft_overshoot_blocks_protocol(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    _pkg, spec_file = _make_fake_kickoff(tmp_path)
    head_sha, tree_sha = _seed_stage(repo, state, stage=1, spec_path=str(spec_file))
    _write_master_receipt(repo, state, 1, status="OVERSHOOT", stage_tree=tree_sha,
                          official=True, claimed_stage=None, overshoot=True)

    _open_craft_turn(repo, state, cfg, 1, head_sha, msg_id="m-cr-em")
    em_env = _env(repo, state, cfg, "craft-reviewer", {"DF_HOOK": "1"})
    p_em = subprocess.run(
        [sys.executable, os.path.join(repo, "bin", "turn"), "emergency", "--reason", "NO_PROGRESS"],
        cwd=repo, env=em_env, capture_output=True, text=True,
    )
    assert p_em.returncode == 0, p_em.stdout + p_em.stderr
    msg_body = p_em.stdout.split("MESSAGE:\n", 1)[1]
    res = _feed_lead(repo, state, cfg, "@craft-reviewer", "m-lead-em", msg_body)
    assert res["outcome"] == "SEND", res
    hdr = parse_header(res["message"])
    assert hdr is not None and hdr["action"] == "STAGE_BLOCKED" and hdr["reason"] == "PROTOCOL", res["message"]
    assert "release-check status=OVERSHOOT code=OVERSHOOT claimed_stage=none" in res["message"]


# ---------------------------------------------------------------------------
# T10-10 [U] R->G: Polish accepted -> RECHECK (official); RECHECK+PASS->DONE; RECHECK+FAIL->POLISH->BLOCKED; non-official->DONE
# ---------------------------------------------------------------------------
def test_t10_10_polish_accepted_recheck_flow_and_non_official(tmp_path):
    from dfturn.protocol import format_commit_body

    def _seed_polish_accept(sub, official: bool):
        sub.mkdir()
        repo, state, cfg = _setup_repo(sub)
        spec_path = None
        if official:
            _pkg, spec_file = _make_fake_kickoff(sub)
            spec_path = str(spec_file)
        _seed_stage(
            repo, state, stage=1, spec_path=spec_path,
            current="WO-POLISH", craft_review="POLISH_IN_PROGRESS", include_polish_wo=True,
        )
        # Real builder VERIFY commit for WO-POLISH
        _write(repo, "stage-1/app.py", "print('polished')\n")
        b_body = format_commit_body(
            to="@gate-verifier", stage=1, wo="WO-POLISH", attempt=1,
            artifacts="stage-1/", action="VERIFY", reason="NONE", summary_lines=["Polished"],
        )
        builder_sha = gitops.commit(
            repo=repo, author="core-builder",
            subject="S1/WO-POLISH/A1/BUILD -> VERIFY in:B",
            paths=("stage-1/app.py",), body=b_body, turn=True, extra_env={"DF_HOOK": "1"},
        )
        tree_sha = _tree_sha(repo, 1)
        # Real committed verifier ACCEPT receipt + byte-identical master receipt
        rc_text = json.dumps({
            "schema": "df.receipt/1.2",
            "stage": 1,
            "wo": "WO-POLISH",
            "attempt": 1,
            "verdict": "ACCEPT",
            "exit_codes": {"pytest": 0},
            "commit_sha": builder_sha,
            "tree_sha": tree_sha,
            "scope": ["REQ-01"],
            "metrics": {"tests_total": 1, "tests_failed": 0},
        }) + "\n"
        os.makedirs(os.path.join(state, "receipts"), exist_ok=True)
        with open(os.path.join(state, "receipts", "1-WO-POLISH-a1.json"), "w", encoding="utf-8") as f:
            f.write(rc_text)
        _write(repo, "review/stage-1/receipts/WO-POLISH-a1.json", rc_text)
        v_body = format_commit_body(
            to="@lead-architect", stage=1, wo="WO-POLISH", attempt=1,
            artifacts="review/stage-1/receipts/WO-POLISH-a1.json",
            action="ACCEPTED", reason="NONE", summary_lines=["Polish accepted"],
        )
        acc_sha = gitops.commit(
            repo=repo, author="gate-verifier",
            subject="S1/WO-POLISH/A1/VERIFY -> ACCEPTED in:B",
            paths=("review/stage-1/receipts/WO-POLISH-a1.json",), body=v_body, turn=True,
            extra_env={"DF_HOOK": "1", "DF_STATE": state, "DF_CONFIG": cfg, "DF_REPO": repo},
        )
        return repo, state, cfg, acc_sha, tree_sha

    # (a) Official: POLISH_ACCEPTED -> RECHECK, then RECHECK + fresh PASS -> STAGE_DONE
    repo, state, cfg, acc_sha, tree_sha = _seed_polish_accept(tmp_path / "off_pass", official=True)
    acc_msg = format_message("@lead-architect", 1, "WO-POLISH", 1, acc_sha,
                             "review/stage-1/receipts/WO-POLISH-a1.json",
                             "ACCEPTED", "NONE", ["Polish accepted"])
    res_recheck = _feed_lead(repo, state, cfg, "@gate-verifier", "m-acc-1", acc_msg)
    assert res_recheck["outcome"] == "SEND", res_recheck
    hdr_r = parse_header(res_recheck["message"])
    assert hdr_r is not None and hdr_r["action"] == "CRAFT_REVIEW", res_recheck["message"]
    assert "Polish accepted; RECHECK: re-run release-check (polish cap used)" in res_recheck["message"]
    st = read_json(os.path.join(repo, "plan", "stage-1", "state.json"), {})
    assert st["current"] == "CRAFT" and st["craft_review"] == "RECHECK"

    # Craft preturn during RECHECK includes reactive RECHECK line
    cr_turn = _preturn(repo, state, cfg, "craft-reviewer", "@lead-architect", "m-recheck-cr", res_recheck["message"])
    assert cr_turn["outcome"] == "WORK" and "RECHECK" in cr_turn["raw_output"]

    # RECHECK + fresh PASS -> CRAFT_APPROVED -> STAGE_DONE
    _write_master_receipt(repo, state, 1, status="PASS", stage_tree=tree_sha, official=True, claimed_stage=1)
    _write(repo, "review/stage-1/craft-review.md", "VERDICT: APPROVED\nPost-polish PASS.\n")
    rc_ok, out_ok = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_APPROVED")
    assert rc_ok == 0, out_ok
    res_done = _feed_lead(repo, state, cfg, "@craft-reviewer", "m-recheck-done", out_ok.split("MESSAGE:\n", 1)[1])
    hdr_d = parse_header(res_done["message"])
    assert hdr_d is not None and hdr_d["action"] == "STAGE_DONE", res_done["message"]

    # (b) Official RECHECK + FAIL -> CRAFT_POLISH -> LEAD_POLISH_CAP -> STAGE_BLOCKED(PROTOCOL)
    sub_b = tmp_path / "off_cap"
    sub_b.mkdir()
    repo_b, state_b, cfg_b = _setup_repo(sub_b)
    _pkg_b, spec_b = _make_fake_kickoff(sub_b)
    head_b, tree_b = _seed_stage(
        repo_b, state_b, stage=1, spec_path=str(spec_b),
        current="CRAFT", craft_review="RECHECK", include_polish_wo=True,
    )
    _write_master_receipt(repo_b, state_b, 1, status="FAIL", stage_tree=tree_b, official=True, claimed_stage=None)
    _open_craft_turn(repo_b, state_b, cfg_b, 1, head_b, msg_id="m-cap-cr")
    _write(repo_b, "review/stage-1/craft-review.md", "VERDICT: POLISH\n- stage-1/app.py:1 fix failure\n")
    rc_pol, out_pol = _commit(repo_b, state_b, cfg_b, "craft-reviewer", "--action", "CRAFT_POLISH")
    assert rc_pol == 0, out_pol
    res_blk = _feed_lead(repo_b, state_b, cfg_b, "@craft-reviewer", "m-cap-lead", out_pol.split("MESSAGE:\n", 1)[1])
    hdr_b = parse_header(res_blk["message"])
    assert hdr_b is not None and hdr_b["action"] == "STAGE_BLOCKED" and hdr_b["reason"] == "PROTOCOL", res_blk["message"]
    assert "release-check status=FAIL code=FAIL claimed_stage=none" in res_blk["message"]

    # (c) Non-official: POLISH_ACCEPTED -> STAGE_DONE directly
    repo_c, state_c, cfg_c, acc_c, _ = _seed_polish_accept(tmp_path / "nonoff_pol", official=False)
    acc_msg_c = format_message("@lead-architect", 1, "WO-POLISH", 1, acc_c,
                               "review/stage-1/receipts/WO-POLISH-a1.json",
                               "ACCEPTED", "NONE", ["Polish accepted"])
    res_c = _feed_lead(repo_c, state_c, cfg_c, "@gate-verifier", "m-acc-c", acc_msg_c)
    hdr_c = parse_header(res_c["message"])
    assert hdr_c is not None and hdr_c["action"] == "STAGE_DONE", res_c["message"]


# ---------------------------------------------------------------------------
# T10-11 [U] R->G: CWF after polish -> DONE + evidence line; CWF before polish via NO_PROGRESS -> BLOCKED
# ---------------------------------------------------------------------------
def test_t10_11_cwf_after_polish_done_vs_before_polish_blocked(tmp_path):
    # (a) After polish (RECHECK + WO-POLISH) + fresh CWF -> STAGE_DONE + exact evidence line
    d1 = tmp_path / "after_polish"
    d1.mkdir()
    repo1, state1, cfg1 = _setup_repo(d1)
    _, spec1 = _make_fake_kickoff(d1)
    h1, t1 = _seed_stage(repo1, state1, stage=1, spec_path=str(spec1),
                         current="CRAFT", craft_review="RECHECK", include_polish_wo=True)
    _write_master_receipt(repo1, state1, 1, status="CLAIMED_WITH_FAILURES", stage_tree=t1,
                          official=True, claimed_stage=1, overshoot=False)
    _open_craft_turn(repo1, state1, cfg1, 1, h1, msg_id="m-cwf-after")
    _write(repo1, "review/stage-1/craft-review.md", "VERDICT: APPROVED\nClaimed after polish.\n")
    rc1, out1 = _commit(repo1, state1, cfg1, "craft-reviewer", "--action", "CRAFT_APPROVED")
    assert rc1 == 0, out1
    res1 = _feed_lead(repo1, state1, cfg1, "@craft-reviewer", "m-lead-cwf-after", out1.split("MESSAGE:\n", 1)[1])
    hdr1 = parse_header(res1["message"])
    assert hdr1 is not None and hdr1["action"] == "STAGE_DONE", res1["message"]
    assert "release-check status=CLAIMED_WITH_FAILURES code=CLAIMED_AFTER_POLISH claimed_stage=1" in res1["message"]

    # (b) Before polish + fresh CWF via NO_PROGRESS -> STAGE_BLOCKED(PROTOCOL)
    d2 = tmp_path / "before_polish"
    d2.mkdir()
    repo2, state2, cfg2 = _setup_repo(d2)
    _, spec2 = _make_fake_kickoff(d2)
    h2, t2 = _seed_stage(repo2, state2, stage=1, spec_path=str(spec2),
                         current="CRAFT", craft_review="IN_REVIEW", include_polish_wo=False)
    _write_master_receipt(repo2, state2, 1, status="CLAIMED_WITH_FAILURES", stage_tree=t2,
                          official=True, claimed_stage=1, overshoot=False)
    _open_craft_turn(repo2, state2, cfg2, 1, h2, msg_id="m-cwf-before")
    rc2, out2 = _commit(repo2, state2, cfg2, "craft-reviewer", "--action", "CRAFT_APPROVED", "--reason", "NO_PROGRESS")
    assert rc2 == 0, out2
    res2 = _feed_lead(repo2, state2, cfg2, "@craft-reviewer", "m-lead-cwf-before", out2.split("MESSAGE:\n", 1)[1])
    hdr2 = parse_header(res2["message"])
    assert hdr2 is not None and hdr2["action"] == "STAGE_BLOCKED" and hdr2["reason"] == "PROTOCOL", res2["message"]
    assert "release-check status=CLAIMED_WITH_FAILURES code=CLAIMED_WITH_FAILURES claimed_stage=1" in res2["message"]


# ---------------------------------------------------------------------------
# T10-12 [U] R->G: Official + UNAVAILABLE / ERROR -> STAGE_BLOCKED(INFRA)
# ---------------------------------------------------------------------------
def test_t10_12_official_unavailable_and_error_block_infra(tmp_path):
    for st_val in ("UNAVAILABLE", "ERROR"):
        sub = tmp_path / st_val.lower()
        sub.mkdir()
        repo, state, cfg = _setup_repo(sub)
        _, spec_file = _make_fake_kickoff(sub)
        h, t = _seed_stage(repo, state, stage=1, spec_path=str(spec_file))
        _write_master_receipt(repo, state, 1, status=st_val, stage_tree=t,
                              official=True, claimed_stage=None, overshoot=None)
        _open_craft_turn(repo, state, cfg, 1, h, msg_id=f"m-{st_val}")
        rc, out = _commit(repo, state, cfg, "craft-reviewer", "--action", "CRAFT_APPROVED", "--reason", "NO_PROGRESS")
        assert rc == 0, out
        res = _feed_lead(repo, state, cfg, "@craft-reviewer", f"m-lead-{st_val}", out.split("MESSAGE:\n", 1)[1])
        hdr = parse_header(res["message"])
        assert hdr is not None and hdr["action"] == "STAGE_BLOCKED" and hdr["reason"] == "INFRA", res["message"]
        assert f"release-check status={st_val} code={st_val} claimed_stage=none" in res["message"]


# ---------------------------------------------------------------------------
# T10-13 [U] R->G: _auto_protocol_reissue on CRAFT and _abort_polish_and_close_stage + FAIL -> BLOCKED
# ---------------------------------------------------------------------------
def test_t10_13_protocol_recovery_and_polish_abort_with_fail_block(tmp_path, monkeypatch):
    from dfturn import engine

    # (a) _auto_protocol_reissue on CRAFT with official + FAIL -> STAGE_BLOCKED(PROTOCOL)
    d1 = tmp_path / "proto_rec"
    d1.mkdir()
    repo1, state1, cfg1 = _setup_repo(d1)
    _, spec1 = _make_fake_kickoff(d1)
    _, t1 = _seed_stage(repo1, state1, stage=1, spec_path=str(spec1), current="CRAFT", craft_review="IN_REVIEW")
    _write_master_receipt(repo1, state1, 1, status="FAIL", stage_tree=t1, official=True, claimed_stage=None)
    monkeypatch.setenv("DF_REPO", repo1)
    monkeypatch.setenv("DF_STATE", state1)
    monkeypatch.setenv("DF_CONFIG", cfg1)
    monkeypatch.delenv("DF_SEAT", raising=False)
    st1 = read_json(os.path.join(repo1, "plan", "stage-1", "state.json"), {})
    _sha1, _to1, text1 = engine._auto_protocol_reissue(
        repo1, st1, [], "S1/PROTO-1/A1/PROTOCOL", "P", "PROTOCOL recovery", extra_env={"DF_HOOK": "1"}
    )
    hdr1 = parse_header(text1)
    assert hdr1 is not None and hdr1["action"] == "STAGE_BLOCKED" and hdr1["reason"] == "PROTOCOL", text1
    assert "release-check status=FAIL code=FAIL claimed_stage=none" in text1

    # (b) _abort_polish_and_close_stage + FAIL (after restore to last_accepted_sha) -> STAGE_BLOCKED(PROTOCOL)
    d2 = tmp_path / "polish_abort"
    d2.mkdir()
    repo2, state2, cfg2 = _setup_repo(d2)
    _, spec2 = _make_fake_kickoff(d2)
    _, acc_tree = _seed_stage(repo2, state2, stage=1, spec_path=str(spec2),
                              current="WO-POLISH", craft_review="POLISH_IN_PROGRESS", include_polish_wo=True)
    # Simulate an unaccepted polish mutation to stage-1/ before abort
    _write(repo2, "stage-1/app.py", "print('broken polish')\n")
    subprocess.run(["git", "-C", repo2, "add", "stage-1/app.py"], check=True)
    subprocess.run(
        ["git", "-C", repo2, "commit", "-q", "-m", "OPERATOR: dirty polish attempt"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )
    _write_master_receipt(repo2, state2, 1, status="FAIL", stage_tree=acc_tree, official=True, claimed_stage=None)
    monkeypatch.setenv("DF_REPO", repo2)
    monkeypatch.setenv("DF_STATE", state2)
    monkeypatch.setenv("DF_CONFIG", cfg2)
    st2 = read_json(os.path.join(repo2, "plan", "stage-1", "state.json"), {})
    _sha2, _to2, text2 = engine._abort_polish_and_close_stage(
        repo2, st2, "S1/WO-POLISH/A1/BLOCKED", "B", "BLOCKED (NO_PROGRESS)", extra_env={"DF_HOOK": "1"}
    )
    hdr2 = parse_header(text2)
    assert hdr2 is not None and hdr2["action"] == "STAGE_BLOCKED" and hdr2["reason"] == "PROTOCOL", text2
    assert "release-check status=FAIL code=FAIL claimed_stage=none" in text2
    assert _tree_sha(repo2, 1) == acc_tree


# ---------------------------------------------------------------------------
# T10-14 [U] R->G: Receipt includes official and stage_tree (official=True, non-official=False)
# ---------------------------------------------------------------------------
def test_t10_14_receipt_records_official_and_stage_tree(tmp_path):
    # Official PASS
    d1 = tmp_path / "off"
    d1.mkdir()
    repo1, state1, cfg1 = _setup_repo(d1)
    _, spec1 = _make_fake_kickoff(d1, stage=1, stage_status="pass", claimed_stage=1)
    _, tree1 = _seed_stage(repo1, state1, stage=1, spec_path=str(spec1))
    fb1 = d1 / "fb"
    fb1.mkdir()
    _make_fake_docker(str(fb1), has_runner_image=True)
    p1 = subprocess.run(
        [os.path.join(repo1, "bin", "run"), "rel1", "--", "bin/release-check", "1"],
        cwd=repo1,
        env=_env(repo1, state1, cfg1, "craft-reviewer", {
            "PATH": f"{fb1}:{os.environ.get('PATH', '')}",
            "DF_HARNESS_PYTHON": sys.executable,
        }),
        capture_output=True, text=True,
    )
    assert p1.returncode == 0, p1.stdout + p1.stderr
    rec1 = read_json(os.path.join(state1, "receipts", "1-release-check.json"), {})
    assert rec1.get("official") is True
    assert rec1.get("stage_tree") == tree1

    # Official with missing runner image -> official=True, status=UNAVAILABLE, stage_tree=tree1
    fb_no = d1 / "fb_no"
    fb_no.mkdir()
    _make_fake_docker(str(fb_no), has_runner_image=False)
    p1b = subprocess.run(
        [os.path.join(repo1, "bin", "run"), "rel1b", "--", "bin/release-check", "1"],
        cwd=repo1,
        env=_env(repo1, state1, cfg1, "craft-reviewer", {
            "PATH": f"{fb_no}:{os.environ.get('PATH', '')}",
            "DF_HARNESS_PYTHON": sys.executable,
        }),
        capture_output=True, text=True,
    )
    assert p1b.returncode == 0
    rec1b = read_json(os.path.join(state1, "receipts", "1-release-check.json"), {})
    assert rec1b.get("official") is True and rec1b.get("status") == "UNAVAILABLE"
    assert rec1b.get("stage_tree") == tree1

    # Non-official -> official=False, stage_tree=tree2
    d2 = tmp_path / "nonoff"
    d2.mkdir()
    repo2, state2, cfg2 = _setup_repo(d2)
    _, tree2 = _seed_stage(repo2, state2, stage=1, spec_path=None)
    p2 = subprocess.run(
        [os.path.join(repo2, "bin", "run"), "rel2", "--", "bin/release-check", "1"],
        cwd=repo2,
        env=_env(repo2, state2, cfg2, "craft-reviewer"),
        capture_output=True, text=True,
    )
    assert p2.returncode == 0
    rec2 = read_json(os.path.join(state2, "receipts", "1-release-check.json"), {})
    assert rec2.get("official") is False and rec2.get("status") == "UNAVAILABLE"
    assert rec2.get("stage_tree") == tree2


# ---------------------------------------------------------------------------
# T10-15 [U] R->G: --selftest prints RELEASE_CHECK_SELFTEST_IMAGE; fresh-run step 9 fails on missing
# ---------------------------------------------------------------------------
def test_t10_15_selftest_image_line_and_fresh_run_step9_fails_missing(tmp_path):
    script = os.path.join(REPO_ROOT, "bin", "release-check")
    pkg, _ = _make_fake_kickoff(tmp_path, stage=1)

    fb_yes = tmp_path / "fb_yes"
    fb_yes.mkdir()
    _make_fake_docker(str(fb_yes), has_runner_image=True)
    fb_no = tmp_path / "fb_no"
    fb_no.mkdir()
    _make_fake_docker(str(fb_no), has_runner_image=False)

    base_env = dict(os.environ)
    for k in ("DF_SEAT", "DF_HARNESS_PKG", "DF_HARNESS_TRACK", "DF_KICKOFF_ROOTS"):
        base_env.pop(k, None)
    base_env["DF_REPO"] = REPO_ROOT
    base_env["DF_STATE"] = str(tmp_path / "st")
    base_env["DF_HARNESS_PYTHON"] = sys.executable

    r_yes = subprocess.run(
        [script, "--selftest"],
        env=dict(base_env, DF_HARNESS_PKG=str(pkg), PATH=f"{fb_yes}:{base_env.get('PATH', '')}"),
        capture_output=True, text=True,
    )
    assert r_yes.returncode == 0, r_yes.stdout + r_yes.stderr
    assert "RELEASE_CHECK_SELFTEST: PASS" in r_yes.stdout
    assert "RELEASE_CHECK_SELFTEST_IMAGE: present" in r_yes.stdout

    r_no = subprocess.run(
        [script, "--selftest"],
        env=dict(base_env, DF_HARNESS_PKG=str(pkg), PATH=f"{fb_no}:{base_env.get('PATH', '')}"),
        capture_output=True, text=True,
    )
    assert r_no.returncode == 0, r_no.stdout + r_no.stderr
    assert "RELEASE_CHECK_SELFTEST: PASS" in r_no.stdout
    assert "RELEASE_CHECK_SELFTEST_IMAGE: missing" in r_no.stdout

    empty_root = tmp_path / "empty_k"
    empty_root.mkdir()
    r_unav = subprocess.run(
        [script, "--selftest"],
        env=dict(base_env, DF_KICKOFF_ROOTS=str(empty_root)),
        capture_output=True, text=True,
    )
    assert r_unav.returncode == 0 and "RELEASE_CHECK_SELFTEST_IMAGE:" not in r_unav.stdout

    # fresh-run step 9 MUST FAIL when --selftest emits RELEASE_CHECK_SELFTEST_IMAGE: missing
    from test_v136_b2_t6 import _make_stub_host_env
    fr_sb = tmp_path / "fr_sb"
    fr_sb.mkdir()
    h = _make_stub_host_env(fr_sb)
    uuid_test = "11111111-2222-4333-8444-555555555555"
    fr_env = dict(os.environ)
    for k in ("DF_SEAT", "DF_HARNESS_PKG", "DF_HARNESS_TRACK", "DF_KICKOFF_ROOTS"):
        fr_env.pop(k, None)
    fr_env.update({
        "DF_HOST_DIR": str(h["host_dir"]),
        "DF_STATE_DIR": str(h["state_dir"]),
        "DF_HARNESS_PKG": str(pkg),
        "DF_HARNESS_PYTHON": sys.executable,
        "PATH": f"{fb_no}:{h['fake_bin']}:{fr_env.get('PATH', '')}",
    })
    r_fr = subprocess.run(
        ["bash", h["fctl"], "fresh-run", h["repo"], "--room", uuid_test, "--skip-budget"],
        env=fr_env, capture_output=True, text=True,
    )
    assert r_fr.returncode != 0, r_fr.stdout + r_fr.stderr
    assert "step 9/release-check" in (r_fr.stdout + r_fr.stderr)
    assert "FRESH_RUN_READY" not in r_fr.stdout


# ---------------------------------------------------------------------------
# T10-16 [U] R->G: Queue NEED_RELEASE_CHECK reuses fresh master receipt (0 host runs)
# ---------------------------------------------------------------------------
def test_t10_16_queue_need_release_check_reuses_fresh_master_receipt(tmp_path, monkeypatch):
    from dfturn.adapter import DarkFactoryAdapter

    repo, state, cfg = _setup_repo(tmp_path)
    spec_dir = tmp_path / "specs"
    spec_dir.mkdir()
    s2 = spec_dir / "stage-2.md"
    s2.write_text("# Stage 2 queued\n", encoding="utf-8")
    s2_st = os.stat(s2)

    cfg_doc = read_json(cfg, {})
    cfg_doc["kickoff_roots"] = [str(spec_dir)]
    write_json(cfg, cfg_doc)

    _, tree1 = _seed_stage(
        repo, state, stage=1, spec_path=None,
        current="BLOCKED", craft_review="SKIPPED",
        extra_state={
            "status": "BLOCKED",
            "queue_run": True,
            "spec_queue": [{
                "stage": 2,
                "path": str(s2),
                "bytes": s2_st.st_size,
                "mtime_ns": s2_st.st_mtime_ns,
            }],
        },
    )

    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.delenv("DF_SEAT", raising=False)

    # Fresh master receipt with claimed_stage=1 -> 0 host executions, queue advances
    _write_master_receipt(repo, state, 1, status="CLAIMED_WITH_FAILURES", stage_tree=tree1,
                          official=True, claimed_stage=1, overshoot=False)

    adapter = object.__new__(DarkFactoryAdapter)
    adapter._seat = "lead-architect"
    adapter._repo = repo
    adapter._state = state
    adapter._queue_eval_active = False
    adapter._log_jsonl = lambda *_a, **_kw: None

    calls = {"host_rel": 0, "reinject": 0, "notices": []}

    def _stub_host_rel(_n):
        calls["host_rel"] += 1
        return 0, {"status": "FAIL", "claimed_stage": None}, ""

    async def _stub_notice(_room, text, tools=None):
        calls["notices"].append(text)

    async def _stub_reinject(_room, _msg, tools_override=None):
        calls["reinject"] += 1

    async def _stub_final(_room, _reason, tools=None):
        calls["notices"].append("FINAL_REPORT")

    adapter._run_host_release_check = _stub_host_rel
    adapter._post_queue_notice = _stub_notice
    adapter._run_internal_reinject = _stub_reinject
    adapter._emit_and_post_final_report = _stub_final
    adapter._synthetic_message = lambda rid, d: d

    res = asyncio.run(adapter._evaluate_lead_queue("room-1"))
    assert res == "advanced_after_claim", res
    assert calls["host_rel"] == 0, f"expected 0 host release-check calls, got {calls['host_rel']}"
    assert calls["reinject"] == 1

    # Stale receipt (mismatched stage_tree) -> MUST invoke host release-check
    _write_master_receipt(repo, state, 1, status="CLAIMED_WITH_FAILURES", stage_tree="0" * 40,
                          official=True, claimed_stage=1, overshoot=False)
    res_stale = asyncio.run(adapter._evaluate_lead_queue("room-1"))
    assert res_stale == "stopped_unclaimed", res_stale
    assert calls["host_rel"] == 1
