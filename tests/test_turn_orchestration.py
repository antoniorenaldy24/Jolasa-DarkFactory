import hashlib
import json
import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfref import gitops, inbox, outbox
from dfturn.protocol import hash_file_map, parse_header


def _write(repo: str, rel: str, text: str) -> None:
    p = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _setup_repo(tmp_path):
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg_path = str(tmp_path / "config.json")
    os.makedirs(repo)
    for sub in ("inbox", "outbox", "confirmed", "counters", "turn", "receipts", "mutants", "jobs", "defer", "stash", "logs", "preflight"):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump({
            "turn_budget_s": 1200,
            "reinject_cap": {"lead-architect": 3, "core-builder": 2, "gate-verifier": 2},
            "defer_cap": 3,
        }, f)

    shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(repo, "bin"))
    shutil.copytree(os.path.join(ROOT, ".githooks"), os.path.join(repo, ".githooks"))
    shutil.copy2(os.path.join(ROOT, ".gitignore"), os.path.join(repo, ".gitignore"))
    shutil.copy2(os.path.join(ROOT, "FACTORY.md"), os.path.join(repo, "FACTORY.md"))
    os.makedirs(os.path.join(repo, "plan"), exist_ok=True)
    os.makedirs(os.path.join(repo, "review"), exist_ok=True)
    os.makedirs(os.path.join(repo, "verification"), exist_ok=True)

    subprocess.run(["git", "-C", repo, "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", repo, "config", "core.hooksPath", ".githooks"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.name", "operator"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.email", "operator@factory.local"], check=True)
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    env = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: init test repo"], check=True, env=env)
    return repo, state, cfg_path


def _env(repo: str, state: str, cfg: str, seat: str, extra: dict | None = None) -> dict:
    e = dict(os.environ)
    e.update({
        "DF_REPO": repo,
        "DF_STATE": state,
        "DF_CONFIG": cfg,
        "DF_MANIFEST": os.path.join(state, "nonexistent-manifest"),
        "DF_SEAT": seat,
    })
    if extra:
        e.update(extra)
    return e


def _preturn(repo: str, state: str, cfg: str, seat: str, sender: str, msg_id: str, body: str) -> dict:
    p = subprocess.run(
        [os.path.join(repo, "bin", "preturn-hook"), "--sender", sender, "--message-id", msg_id],
        input=body,
        text=True,
        capture_output=True,
        cwd=repo,
        env=_env(repo, state, cfg, seat),
    )
    assert p.returncode == 0, f"preturn failed: rc={p.returncode}\nstdout={p.stdout}\nstderr={p.stderr}"
    return json.loads(p.stdout)


def _outbox(repo: str, state: str, cfg: str, seat: str, *args: str) -> dict:
    p = subprocess.run(
        [os.path.join(repo, "bin", "outbox-hook"), *args],
        text=True,
        capture_output=True,
        cwd=repo,
        env=_env(repo, state, cfg, seat),
    )
    assert p.returncode == 0, f"outbox failed: rc={p.returncode}\nstdout={p.stdout}\nstderr={p.stderr}"
    return json.loads(p.stdout)


def _run_turn_commit(repo: str, state: str, cfg: str, seat: str, *args: str) -> tuple[int, str]:
    p = subprocess.run(
        [os.path.join(repo, "bin", "run"), "commit", "--", "bin/turn", "commit", *args],
        text=True,
        capture_output=True,
        cwd=repo,
        env=_env(repo, state, cfg, seat),
    )
    return p.returncode, p.stdout


def _extract_message(output: str) -> str:
    idx = output.find("MESSAGE:\n")
    assert idx != -1, f"MESSAGE block not found in:\n{output}"
    return output[idx + len("MESSAGE:\n"):].strip()


def _stamp_test_preflight(repo: str, state: str, stage: int) -> str:
    from dfturn import engine as _eng, protocol as _proto
    wt = _eng._read_worktree_files(repo, f"verification/stage-{stage}/")
    t_sha = _proto.hash_file_map(wt)
    p = os.path.join(state, "preflight", f"stage-{stage}-tests.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"stage": stage, "status": "OK", "tests_sha": t_sha, "docker_skipped": False}, f)
    return t_sha


def _stamp_preflight(repo: str, state: str, stage: int) -> str:
    old = os.environ.get("DF_STATE")
    os.environ["DF_STATE"] = state
    try:
        tree = gitops.tree_of_worktree(repo, f"stage-{stage}")
    finally:
        if old is None:
            os.environ.pop("DF_STATE", None)
        else:
            os.environ["DF_STATE"] = old
    assert tree
    p = os.path.join(state, "preflight", f"{tree}.ok")
    with open(p, "w", encoding="utf-8") as f:
        f.write("ok\n")
    return tree


def _write_receipt(repo: str, state: str, stage: int, wo: str, attempt: int, cand_sha: str, tree_sha: str, verdict: str, route: str, reason: str, scope: list[str]) -> dict:
    v_dir = os.path.join(repo, f"verification/stage-{stage}")
    fmap = {}
    for cur, _, files in os.walk(v_dir):
        for fn in sorted(files):
            full = os.path.join(cur, fn)
            rel = os.path.relpath(full, repo).replace(os.sep, "/")
            fmap[rel] = open(full, "rb").read()
    tests_sha = hash_file_map(fmap)
    rc = {
        "schema": "df.receipt/1.2",
        "run_id": f"run-{stage}-{wo}-a{attempt}",
        "key": f"S{stage}/{wo}/A{attempt}/VERIFY",
        "stage": stage,
        "work_order": wo,
        "attempt": attempt,
        "commit_sha": cand_sha,
        "tree_sha": tree_sha,
        "tests_sha256": tests_sha,
        "tests_source": "HEAD",
        "scope": scope,
        "scope_hash": hashlib.sha256(",".join(sorted(scope)).encode()).hexdigest()[:16],
        "verdict": verdict,
        "route": route,
        "reason": reason,
        "signature": "deadbeef12345678" if verdict == "REJECT" else None,
        "exit_codes": {"diff_audit": 0, "static_scan": 0, "docker_build": 0, "airgap_boot": 0, "isolated_suite": 0 if verdict == "ACCEPT" else 1, "mutation_smoke": 0},
        "metrics": {"tests_total": len(scope), "tests_failed": 0 if verdict == "ACCEPT" else 1, "failing_ids": [] if verdict == "ACCEPT" else ["t::f"], "requests_seen": 5, "mutants": {"M1": "killed"}, "mutation": "ok", "durations_s": {}},
        "gate_sha256": None,
        "hmac": None,
    }
    p = os.path.join(state, "receipts", f"{stage}-{wo}-a{attempt}.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(rc, f, indent=2)
    return rc


def test_full_two_stage_flow_and_t1_replay_t2_crash_recovery(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)

    res = _preturn(repo, state, cfg, "lead-architect", "@human", "m-disp-1", "Build an HTTP health service returning 200 on /health")
    assert res["outcome"] == "WORK"
    assert "DISPATCH" in res["raw_output"]

    _write(repo, "plan/stage-1/ledger.md", (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        'REQ-01 | NEW | GET /health returns 200 ok | GET /health status 200 | "returning 200 on /health"\n'
    ))
    _write(repo, "plan/stage-1/wo.md", (
        "WO-01 | REQ-01 | Implement health endpoint | GET /health returns 200\n"
    ))

    rc, out = _run_turn_commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    msg_wt = _extract_message(out)
    hdr_wt = parse_header(msg_wt)
    assert hdr_wt["action"] == "WRITE_TESTS" and hdr_wt["wo"] == "TESTS"

    rep1 = _preturn(repo, state, cfg, "lead-architect", "@human", "m-disp-1-dup", "Build an HTTP health service returning 200 on /health")
    assert rep1["outcome"] == "SEND"
    assert "VIA: REPLAY" in rep1["message"]

    _outbox(repo, state, cfg, "lead-architect", "--confirm", hdr_wt["commit_sha"])
    rep2 = _preturn(repo, state, cfg, "lead-architect", "@human", "m-disp-1-dup2", "Build an HTTP health service returning 200 on /health")
    assert rep2["outcome"] == "NO_REPLY"

    res_v = _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt-1", msg_wt)
    assert res_v["outcome"] == "WORK"
    _write(repo, "verification/stage-1/test_health.py", (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_health(http, base_url):\n"
        "    r = http.get(base_url + '/health')\n"
        "    assert r.status_code == 200\n"
    ))
    _stamp_test_preflight(repo, state, 1)
    rc, out = _run_turn_commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_tr = _extract_message(out)
    _outbox(repo, state, cfg, "gate-verifier", "--confirm", parse_header(msg_tr)["commit_sha"])

    res_auto_build = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-tr-1", msg_tr)
    assert res_auto_build["outcome"] == "SEND"
    msg_build = res_auto_build["message"]
    assert parse_header(msg_build)["action"] == "BUILD" and parse_header(msg_build)["wo"] == "WO-01"
    _outbox(repo, state, cfg, "lead-architect", "--confirm", res_auto_build["commit"])

    res_b1 = _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b-1", msg_build)
    assert res_b1["outcome"] == "WORK"
    _write(repo, "stage-1/app.py", "print('ok')\n")
    res_b1_redeliver = _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b-1-retry", msg_build)
    assert res_b1_redeliver["outcome"] == "WORK"
    assert os.path.isfile(os.path.join(repo, "stage-1/app.py"))

    rc_no_pre, out_no_pre = _run_turn_commit(repo, state, cfg, "core-builder", "--action", "VERIFY")
    assert rc_no_pre == 3 and "preflight" in out_no_pre

    tree1 = _stamp_preflight(repo, state, 1)
    rc, out = _run_turn_commit(repo, state, cfg, "core-builder", "--action", "VERIFY")
    assert rc == 0, out
    msg_ver = _extract_message(out)
    cand_sha = parse_header(msg_ver)["commit_sha"]
    _outbox(repo, state, cfg, "core-builder", "--confirm", cand_sha)

    res_gv = _preturn(repo, state, cfg, "gate-verifier", "@core-builder", "m-v-1", msg_ver)
    assert res_gv["outcome"] == "WORK"
    _write_receipt(repo, state, 1, "WO-01", 1, cand_sha, tree1, "ACCEPT", "ACCEPTED", "NONE", ["REQ-01"])
    rc, out = _run_turn_commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_acc = _extract_message(out)
    assert parse_header(msg_acc)["action"] == "ACCEPTED"
    _outbox(repo, state, cfg, "gate-verifier", "--confirm", parse_header(msg_acc)["commit_sha"])

    res_done = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-acc-1", msg_acc)
    assert res_done["outcome"] == "SEND"
    assert res_done["to"] == "@human"
    assert parse_header(res_done["message"])["action"] == "STAGE_DONE"
    _outbox(repo, state, cfg, "lead-architect", "--confirm", res_done["commit"])

    frozen = open(os.path.join(repo, "plan/frozen"), encoding="utf-8").read()
    assert "stage-1/" in frozen

    res_d2 = _preturn(repo, state, cfg, "lead-architect", "@human", "m-disp-2", "Stage 2: add /version returning 200")
    assert res_d2["outcome"] == "WORK"
    assert os.path.isfile(os.path.join(repo, "stage-2/app.py"))
    _write(repo, "plan/stage-2/ledger.md", (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        'REQ-01 | BASELINE | GET /health returns 200 ok | GET /health status 200 | "stage-1"\n'
        'REQ-02 | NEW | GET /version returns 200 | GET /version status 200 | "add /version returning 200"\n'
    ))
    _write(repo, "plan/stage-2/wo.md", (
        "WO-01 | REQ-02 | Add version endpoint | GET /version returns 200\n"
    ))
    rc, out = _run_turn_commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    assert parse_header(_extract_message(out))["stage"] == 2


def test_t15_abandoned_turn_reinject_emergency_and_sweep(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)

    res = _preturn(repo, state, cfg, "lead-architect", "@human", "m-d1", "Build CLI echo tool")
    assert res["outcome"] == "WORK"
    tkey = res["turn_key"]

    for _ in range(3):
        dec = _outbox(repo, state, cfg, "lead-architect", "--turn-key", tkey, "--no-reply-called", "1")
        assert dec["decision"] == "REINJECT"

    dec_em = _outbox(repo, state, cfg, "lead-architect", "--turn-key", tkey)
    assert dec_em["decision"] == "EMERGENCY"
    assert dec_em["to"] == "@human"
    assert parse_header(dec_em["message"])["action"] == "STAGE_BLOCKED"

    sw = _outbox(repo, state, cfg, "lead-architect", "--sweep")
    assert len(sw["pending"]) == 1
    assert sw["pending"][0]["slot"]["commit"] == dec_em["commit"]

    _outbox(repo, state, cfg, "lead-architect", "--confirm", dec_em["commit"])
    sw2 = _outbox(repo, state, cfg, "lead-architect", "--sweep")
    assert sw2["pending"] == []


def test_t25_clarify_retest_and_tests_escalation(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)

    _preturn(repo, state, cfg, "lead-architect", "@human", "m-d1", "Build calculator")
    _write(repo, "plan/stage-1/ledger.md", (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        'REQ-01 | NEW | POST /add sums two ints | returns sum | "calculator"\n'
    ))
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Add endpoint | returns sum\n")
    rc, out = _run_turn_commit(repo, state, cfg, "lead-architect")
    assert rc == 0
    msg_wt = _extract_message(out)
    _outbox(repo, state, cfg, "lead-architect", "--confirm", parse_header(msg_wt)["commit_sha"])

    _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt-1", msg_wt)
    rc, out = _run_turn_commit(repo, state, cfg, "gate-verifier", "--action", "ESCALATE", "--reason", "NO_PROGRESS")
    assert rc == 0, out
    msg_esc_tests = _extract_message(out)
    _outbox(repo, state, cfg, "gate-verifier", "--confirm", parse_header(msg_esc_tests)["commit_sha"])

    res_auto_tr = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-et-1", msg_esc_tests)
    assert res_auto_tr["outcome"] == "SEND"
    hdr_tr1 = parse_header(res_auto_tr["message"])
    assert hdr_tr1["action"] == "WRITE_TESTS" and hdr_tr1["wo"] == "TESTS.r1"
    _outbox(repo, state, cfg, "lead-architect", "--confirm", res_auto_tr["commit"])

    _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt-2", res_auto_tr["message"])
    _write(repo, "verification/stage-1/test_calc.py", (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_add(http, base_url):\n"
        "    assert http.post(base_url + '/add', json={'a': 1, 'b': 2}).status_code == 200\n"
    ))
    _stamp_test_preflight(repo, state, 1)
    rc, out = _run_turn_commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_tr = _extract_message(out)
    _outbox(repo, state, cfg, "gate-verifier", "--confirm", parse_header(msg_tr)["commit_sha"])

    res_b = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-tr-2", msg_tr)
    assert res_b["outcome"] == "SEND"
    msg_b = res_b["message"]
    _outbox(repo, state, cfg, "lead-architect", "--confirm", res_b["commit"])

    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b-1", msg_b)
    rc, out = _run_turn_commit(repo, state, cfg, "core-builder", "--action", "BLOCKED", "--reason", "AMBIGUOUS", "--note", "Need float or int spec")
    assert rc == 0, out
    msg_blk = _extract_message(out)
    _outbox(repo, state, cfg, "core-builder", "--confirm", parse_header(msg_blk)["commit_sha"])

    res_l = _preturn(repo, state, cfg, "lead-architect", "@core-builder", "m-blk-1", msg_blk)
    assert res_l["outcome"] == "WORK"
    _write(repo, "plan/stage-1/ledger.md", (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        'REQ-01 | NEW | POST /add sums two 64-bit integers | returns integer sum | "calculator"\n'
    ))
    rc, out = _run_turn_commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    hdr_clar = parse_header(_extract_message(out))
    assert hdr_clar["action"] == "WRITE_TESTS" and hdr_clar["wo"] == "TESTS.r2"
    st = json.load(open(os.path.join(repo, "plan/stage-1/state.json"), encoding="utf-8"))
    assert "WO-01.r1a" in st["wo"] and st["wo"]["WO-01.r1a"]["restore"] == "keep"
    assert st["changed_reqs"] == ["REQ-01"]
    _outbox(repo, state, cfg, "lead-architect", "--confirm", hdr_clar["commit_sha"])

    _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt-3", _extract_message(out))
    _stamp_test_preflight(repo, state, 1)
    rc, out = _run_turn_commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    _outbox(repo, state, cfg, "gate-verifier", "--confirm", parse_header(_extract_message(out))["commit_sha"])

    res_b2 = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-tr-3", _extract_message(out))
    assert res_b2["outcome"] == "SEND"
    assert parse_header(res_b2["message"])["wo"] == "WO-01.r1a"
    _outbox(repo, state, cfg, "lead-architect", "--confirm", res_b2["commit"])

    _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b-2", res_b2["message"])
    rc, out = _run_turn_commit(repo, state, cfg, "core-builder", "--action", "BLOCKED", "--reason", "DISPUTE", "--note", "Test expects wrong field")
    assert rc == 0, out
    msg_blk2 = _extract_message(out)
    _outbox(repo, state, cfg, "core-builder", "--confirm", parse_header(msg_blk2)["commit_sha"])

    res_l2 = _preturn(repo, state, cfg, "lead-architect", "@core-builder", "m-blk-2", msg_blk2)
    assert res_l2["outcome"] == "WORK"
    rc, out = _run_turn_commit(repo, state, cfg, "lead-architect", "--retest", "REQ-01")
    assert rc == 0, out
    hdr_rt = parse_header(_extract_message(out))
    assert hdr_rt["action"] == "WRITE_TESTS" and hdr_rt["wo"] == "TESTS.r3"
    st2 = json.load(open(os.path.join(repo, "plan/stage-1/state.json"), encoding="utf-8"))
    assert st2["retest_reqs"] == ["REQ-01"]
    assert "WO-01.r2a" in st2["wo"] and st2["wo"]["WO-01.r2a"]["restore"] == "keep"


def test_dispatch_begin_inlines_body_without_state_path_and_caps_length(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    body = "Build Stage 1 Task Tracker HTTP service.\nGET /health returns 200."
    res = _preturn(repo, state, cfg, "lead-architect", "@human", "m-inline-1", body)
    assert res["outcome"] == "WORK"
    raw = res["raw_output"]
    assert state not in raw
    assert "/var/factory" not in raw
    assert "Dispatch file:" not in raw
    assert "Build Stage 1 Task Tracker HTTP service." in raw
    assert "NEXT: bin/run commit -- bin/turn commit" in raw
    saved = open(os.path.join(state, "inbox/dispatch-stage-1.md"), encoding="utf-8").read()
    assert saved == body

    repo2, state2, cfg2 = _setup_repo(tmp_path / "long")
    long_body = "HEADER\n" + ("requirement line 1234567890\n" * 150)
    res2 = _preturn(repo2, state2, cfg2, "lead-architect", "@human", "m-inline-long", long_body)
    assert res2["outcome"] == "WORK"
    raw2 = res2["raw_output"]
    assert len(raw2) < 3800
    # V1.3.4 T9: a long dispatch is not inlined as a truncated copy; the TASK gives a read plan
    assert "...[truncated;" not in raw2 and "It is NOT inlined" in raw2
    assert "offset=1 limit=140 (lines 1-140)" in raw2 and "(lines 141-151)" in raw2
    assert "NEXT: bin/run commit -- bin/turn commit" in raw2
    assert state2 not in raw2
    assert open(os.path.join(state2, "inbox/dispatch-stage-1.md"), encoding="utf-8").read() == long_body


def test_build_task_includes_ledger_constraints_and_dispatch_grammar_lists_constraint(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    res = _preturn(repo, state, cfg, "lead-architect", "@human", "m-c1", "Build Python 3.12-alpine HTTP app")
    assert res["outcome"] == "WORK"
    assert "CONSTRAINT:" in res["raw_output"]

    _write(repo, "plan/stage-1/ledger.md", (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        "CONSTRAINT: Python 3 standard library only, Dockerfile using FROM python:3.12-alpine\n"
        'REQ-01 | NEW | GET /health returns 200 | status 200 | "Build Python"\n'
    ))
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Implement health | 200 ok\n")
    rc, out = _run_turn_commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    msg_wt = _extract_message(out)
    _outbox(repo, state, cfg, "lead-architect", "--confirm", parse_header(msg_wt)["commit_sha"])

    res_wt = _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt-c1", msg_wt)
    assert res_wt["outcome"] == "WORK"
    assert "Shared container note:" in res_wt["raw_output"]
    assert "wait_for_load_state" in res_wt["raw_output"]
    _write(repo, "verification/stage-1/test_h.py", (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_h(http, base_url):\n"
        "    assert http.get(base_url + '/health').status_code == 200\n"
    ))
    _stamp_test_preflight(repo, state, 1)
    rc, out = _run_turn_commit(repo, state, cfg, "gate-verifier")
    assert rc == 0, out
    msg_tr = _extract_message(out)
    _outbox(repo, state, cfg, "gate-verifier", "--confirm", parse_header(msg_tr)["commit_sha"])

    res_b = _preturn(repo, state, cfg, "lead-architect", "@gate-verifier", "m-tr-c1", msg_tr)
    assert res_b["outcome"] == "SEND"
    _outbox(repo, state, cfg, "lead-architect", "--confirm", res_b["commit"])

    res_build = _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-bld-c1", res_b["message"])
    assert res_build["outcome"] == "WORK"
    assert "Python 3 standard library only, Dockerfile using FROM python:3.12-alpine" in res_build["raw_output"]
    assert "AS test` BEFORE the final runtime stage" in res_build["raw_output"]
    assert "Never start background servers" in res_build["raw_output"]


def test_faultproxy_exempts_untagged_health_probe_but_counts_tagged_health_test(tmp_path, monkeypatch):
    import importlib.util
    import threading
    import urllib.request
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class _Upstream(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return
        def do_GET(self):
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    up = HTTPServer(("127.0.0.1", 0), _Upstream)
    up_port = up.server_address[1]
    t_up = threading.Thread(target=up.serve_forever, daemon=True)
    t_up.start()

    stats_file = str(tmp_path / "proxy.json")
    monkeypatch.setenv("UPSTREAM_URL", f"http://127.0.0.1:{up_port}")
    monkeypatch.setenv("PROXY_MODE", "M1")
    monkeypatch.setenv("PROXY_INTERFACE", "http")
    monkeypatch.setenv("HEALTH_PATH", "/health")
    monkeypatch.setenv("STATS_PATH", stats_file)

    spec = importlib.util.spec_from_file_location("df_faultproxy_test", os.path.join(ROOT, "verification/lib/faultproxy/proxy.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    px = HTTPServer(("127.0.0.1", 0), mod.FaultProxyHandler)
    px_port = px.server_address[1]
    t_px = threading.Thread(target=px.serve_forever, daemon=True)
    t_px.start()
    try:
        # 1. Untagged readiness probe on /health must NOT be mutated or counted
        with urllib.request.urlopen(f"http://127.0.0.1:{px_port}/health", timeout=5) as r:
            assert r.status == 200
        assert mod.STATS["requests_seen"] == 0
        assert mod.STATS["mutant_applied"] == 0

        # 2. Tagged pytest test on /health MUST be mutated under M1 and counted
        req = urllib.request.Request(
            f"http://127.0.0.1:{px_port}/health",
            headers={"X-DF-Test-Id": "verification/stage-1/test_health.py::test_ok"},
        )
        try:
            urllib.request.urlopen(req, timeout=5)
            assert False, "expected HTTP 500 from M1 mutant"
        except urllib.error.HTTPError as err:
            assert err.code == 500
        assert mod.STATS["requests_seen"] == 1
        assert mod.STATS["mutant_applied"] == 1
    finally:
        px.shutdown()
        px.server_close()
        up.shutdown()
        up.server_close()


def test_write_tests_commit_rejects_playwright_void_assert_and_syntax_errors(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    _preturn(repo, state, cfg, "lead-architect", "@human", "m-ast-1", "Build web page")
    _write(repo, "plan/stage-1/ledger.md", (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        'REQ-01 | NEW | GET / shows heading | heading visible | "Build web page"\n'
    ))
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Render page | heading visible\n")
    rc, out = _run_turn_commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out
    msg_wt = _extract_message(out)
    _outbox(repo, state, cfg, "lead-architect", "--confirm", parse_header(msg_wt)["commit_sha"])

    _preturn(repo, state, cfg, "gate-verifier", "@lead-architect", "m-wt-ast", msg_wt)
    # 1. Broken Playwright void assert must be refused deterministically before freeze
    _write(repo, "verification/stage-1/test_ui.py", (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_ui(base_url, page):\n"
        "    page.goto(base_url)\n"
        "    assert page.wait_for_load_state('networkidle')\n"
        "    assert page.locator('h1').count() > 0\n"
    ))
    rc_bad, out_bad = _run_turn_commit(repo, state, cfg, "gate-verifier")
    assert rc_bad == 3
    assert "wait_for_load_state" in out_bad

    # 2. Syntax error must also be refused before freeze
    _write(repo, "verification/stage-1/test_ui.py", "def broken(:\n    pass\n")
    rc_syn, out_syn = _run_turn_commit(repo, state, cfg, "gate-verifier")
    assert rc_syn == 3
    assert "syntax error" in out_syn

    # 3. Clean Playwright call without wrapping void method in assert passes
    _write(repo, "verification/stage-1/test_ui.py", (
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_ui(base_url, page):\n"
        "    page.goto(base_url)\n"
        "    page.wait_for_load_state('networkidle')\n"
        "    assert page.locator('h1').count() > 0\n"
    ))
    _stamp_test_preflight(repo, state, 1)
    rc_ok, out_ok = _run_turn_commit(repo, state, cfg, "gate-verifier")
    assert rc_ok == 0, out_ok


def test_bin_run_denies_pkill_killall_and_broadcast_kill(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    env = {**os.environ, "DF_STATE": state, "DF_REPO": repo, "DF_SEAT": "core-builder", "DF_CONFIG": cfg}
    run_bin = os.path.join(repo, "bin", "run")
    for args in (
        ["k1", "--", "pkill", "-f", "python.*app.py"],
        ["k2", "-c", "pkill -f python"],
        ["k3", "--", "killall", "python3"],
        ["k4", "--", "kill", "-9", "-1"],
    ):
        r = subprocess.run([run_bin, *args], capture_output=True, text=True, cwd=repo, env=env)
        assert r.returncode == 126, f"expected 126 for {args}, got {r.returncode}: {r.stdout} {r.stderr}"
        assert "DENIED:" in r.stdout


def test_dispatch_commit_rejects_ungrounded_organizer_check_and_accepts_verbatim(tmp_path):
    repo, state, cfg = _setup_repo(tmp_path)
    _preturn(repo, state, cfg, "lead-architect", "@human", "m-org-1", "Build Task Tracker on port 8080.\nGET /health returns 200.")
    _write(repo, "plan/stage-1/ledger.md", (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        "ORGANIZER_CHECK: python -m http.server --version\n"
        'REQ-01 | NEW | GET /health returns 200 | curl /health | "GET /health returns 200."\n'
    ))
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Health endpoint | 200 ok\n")
    rc_bad, out_bad = _run_turn_commit(repo, state, cfg, "lead-architect")
    assert rc_bad == 3
    assert "not present verbatim in dispatch" in out_bad

    # Removing invented ORGANIZER_CHECK passes
    _write(repo, "plan/stage-1/ledger.md", (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        'REQ-01 | NEW | GET /health returns 200 | curl /health | "GET /health returns 200."\n'
    ))
    rc_ok, out_ok = _run_turn_commit(repo, state, cfg, "lead-architect")
    assert rc_ok == 0, out_ok

    # Explicit organizer command verbatim in dispatch is accepted
    repo2, state2, cfg2 = _setup_repo(tmp_path / "explicit")
    _preturn(repo2, state2, cfg2, "lead-architect", "@human", "m-org-2", "Build service.\nRun organizer check: curl -sf $BASE_URL/health")
    _write(repo2, "plan/stage-1/ledger.md", (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        "ORGANIZER_CHECK: curl -sf $BASE_URL/health\n"
        'REQ-01 | NEW | GET /health returns 200 | curl /health | "Build service."\n'
    ))
    _write(repo2, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Health endpoint | 200 ok\n")
    rc_ok2, out_ok2 = _run_turn_commit(repo2, state2, cfg2, "lead-architect")
    assert rc_ok2 == 0, out_ok2

    # HTTP HEALTH with method prefix ("GET /health") must be rejected deterministically
    repo3, state3, cfg3 = _setup_repo(tmp_path / "bad_health")
    _preturn(repo3, state3, cfg3, "lead-architect", "@human", "m-org-3", "Build service.\nGET /health returns 200.")
    _write(repo3, "plan/stage-1/ledger.md", (
        "INTERFACE: http\n"
        "HEALTH: GET /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        'REQ-01 | NEW | GET /health returns 200 | curl /health | "GET /health returns 200."\n'
    ))
    _write(repo3, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Health endpoint | 200 ok\n")
    rc_bh, out_bh = _run_turn_commit(repo3, state3, cfg3, "lead-architect")
    assert rc_bh == 3
    assert "URL path starting with '/'" in out_bh


def test_phase_b_candidate_readiness_failure_returns_reject_result_not_infra(tmp_path, monkeypatch):
    import importlib.util
    from types import SimpleNamespace

    spec = importlib.util.spec_from_file_location("df_gate_core_test", os.path.join(ROOT, "verification/lib/gate_core.py"))
    gc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gc)

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["docker", "logs"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="Traceback: ModuleNotFoundError")
        if cmd[:2] == ["docker", "inspect"]:
            return SimpleNamespace(returncode=0, stdout="true\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

    monkeypatch.setattr(gc.subprocess, "run", fake_run)
    monkeypatch.setattr(gc, "_wait_proxy_ready", lambda *a, **kw: False)

    res = gc._run_suite_pair(
        run_id="r1", pair_tag="pb", cand_image="df-cand:abc", iface="http", health="/health",
        proxy_mode="pass", mutant_seed="seed", tests_dir=str(tmp_path), plugin_path=str(tmp_path / "p.py"),
        scope=["REQ-01"], changed=[], cpus="2", memory="2g", timeout_s=10,
    )
    assert res["rc"] == 1
    assert res["failing_ids"] == ["candidate_readiness"]
    assert "ModuleNotFoundError" in res["output"]

    # If proxy itself is not running, must still raise InfraError
    def fake_run_dead_proxy(cmd, **kwargs):
        if cmd[:2] == ["docker", "inspect"]:
            return SimpleNamespace(returncode=0, stdout="false\n", stderr="")
        return fake_run(cmd, **kwargs)

    monkeypatch.setattr(gc.subprocess, "run", fake_run_dead_proxy)
    with pytest.raises(gc.InfraError):
        gc._run_suite_pair(
            run_id="r2", pair_tag="pb", cand_image="df-cand:abc", iface="http", health="/health",
            proxy_mode="pass", mutant_seed="seed", tests_dir=str(tmp_path), plugin_path=str(tmp_path / "p.py"),
            scope=["REQ-01"], changed=[], cpus="2", memory="2g", timeout_s=10,
        )


def test_gate_runner_uses_importlib_mode_for_multistage_suites(tmp_path, monkeypatch):
    import importlib.util
    from types import SimpleNamespace

    spec = importlib.util.spec_from_file_location("df_gate_core_test_imp", os.path.join(ROOT, "verification/lib/gate_core.py"))
    gc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gc)

    seen_cmds = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(gc.subprocess, "run", fake_run)
    monkeypatch.setattr(gc, "_wait_proxy_ready", lambda *a, **kw: True)

    gc._run_suite_pair(
        run_id="r3", pair_tag="pb", cand_image="df-cand:abc", iface="http", health="/health",
        proxy_mode="pass", mutant_seed="seed", tests_dir=str(tmp_path), plugin_path=str(tmp_path / "p.py"),
        scope=["REQ-01", "REQ-06"], changed=[], cpus="2", memory="2g", timeout_s=10,
    )
    runner_cmds = [c for c in seen_cmds if "/work/verification" in c]
    assert len(runner_cmds) == 1
    assert "--import-mode=importlib" in runner_cmds[0]


def test_ast_check_rejects_empty_http_collection_assertion():
    from dfturn import engine

    bad = {"verification/stage-2/test_api.py": 'def test_x(http):\n    data = http.get("/tasks").json()\n    assert len(data["tasks"]) == 0\n'}
    errs = engine._check_verifier_test_ast(bad, interface="http")
    assert any("empty global HTTP collection" in e for e in errs)
    # CLI interface or filtered local variable is allowed
    assert engine._check_verifier_test_ast(bad, interface="cli") == []
    good = {"verification/stage-2/test_api.py": 'def test_x(http):\n    mine = [t for t in [] if t]\n    assert len(mine) == 0\n'}
    assert engine._check_verifier_test_ast(good, interface="http") == []


def test_write_tests_retest_includes_verdict_context(monkeypatch):
    from dfturn import engine

    monkeypatch.setattr(
        engine,
        "_read_head_file",
        lambda repo, rel: (
            'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-07 | NEW | filter | curl | "filter"\n'
            if rel.endswith("ledger.md")
            else "## DEFECTS\n1. REQ-07: AssertionError: assert 3 == 2\n"
            if rel == "review/VERDICT.md"
            else None
        ),
    )
    st = {"interface": "http", "health": "/health", "changed_reqs": [], "retest_reqs": ["REQ-07"]}
    task, _ = engine._build_task_block("/tmp/fake", "WRITE_TESTS", 2, st, "TESTS.r1", 1, {})
    assert "Retest context" in task
    assert "AssertionError: assert 3 == 2" in task
    assert "NEVER assert exact global collection counts" in task
