"""V1.3.6 Batch 1 (T4): Mutant runner `-x` (fail-fast) & loose DF_REQUEST_LIMIT=10.0,
rc=124 timeout classification guard, monotonic `mutant_details` telemetry, `mutation: weak`
visibility in ACCEPTED event summary & stage state.json, mutation_decision guard table,
and real `OpencodeMessageInfo.model_validate` breaker guard (0 skips in venv 3.12).

Red-Green contract:
- T4-01, T4-02, T4-04, T4-05 are R->G (FAIL on baa3532, PASS on T4 HEAD).
- T4-03, T4-06, T4-07 are declared G->G guards (PASS on both baa3532 and T4 HEAD).
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest import mock

import pytest
from band.integrations.opencode.events import OpencodeMessageInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin", "lib"))

from dfref import gitops, route  # noqa: E402
from dfturn import adapter as df_adapter, engine, protocol  # noqa: E402
from dfturn.plan import render_verdict_frontmatter  # noqa: E402


def _load_gate_core(tag: str = "t4"):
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


def _setup_minimal_gate_repo(tmp_path):
    repo = tmp_path / "repo"
    state = tmp_path / "state"
    (repo / "plan" / "stage-1").mkdir(parents=True)
    (repo / "review" / "stage-1" / "receipts").mkdir(parents=True)
    (repo / "stage-1").mkdir(parents=True)
    (repo / "verification" / "stage-1").mkdir(parents=True)
    for sub in ("turn", "mutants", "receipts", "logs/gate"):
        (state / sub).mkdir(parents=True, exist_ok=True)
    (repo / "plan" / "stage-1" / "ledger.md").write_text(
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | ok | get /health | "ok"\n',
        encoding="utf-8",
    )
    (repo / "plan" / "stage-1" / "state.json").write_text(
        json.dumps({
            "schema": "df.plan/1.2", "stage": 1, "status": "OPEN",
            "interface": "http", "health": "/health",
            "baseline_reqs": [], "changed_reqs": [], "removed_reqs": [],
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
        'import pytest\n@pytest.mark.req("REQ-01")\ndef test_a(http, base_url):\n    assert http.get(base_url + "/health").status_code == 200\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "operator"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "operator@factory.local"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "OPERATOR: seed t4"], check=True)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    (state / "turn" / "gate-verifier.json").write_text(
        json.dumps({"case": "VERIFY", "stage": 1, "wo": "WO-01", "attempt": 1, "key": "S1/WO-01/A1/VERIFY", "in_commit_sha": sha}),
        encoding="utf-8",
    )
    allow = tmp_path / "base-images.txt"
    allow.write_text("python:3.12-slim\n", encoding="utf-8")
    return repo, state, allow, sha


def _capture_runner_cmd(tmp_path, gc, proxy_mode: str, pair_tag: str, sla_cfg: dict | None = None) -> list[str]:
    seen: list[list[str]] = []

    def fake_run(cmd, **kw):
        seen.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with mock.patch.object(gc.subprocess, "run", side_effect=fake_run), \
         mock.patch.object(gc, "_wait_proxy_ready", return_value=True), \
         mock.patch.object(gc, "_capture_ui_audit", return_value=(None, {})):
        gc._run_suite_pair(
            run_id=f"t4-{pair_tag}",
            pair_tag=pair_tag,
            cand_image="df-cand:abc",
            iface="http",
            health="/health",
            proxy_mode=proxy_mode,
            mutant_seed="seed",
            tests_dir=str(tmp_path),
            plugin_path=str(tmp_path / "df_req.py"),
            scope=["REQ-01"],
            changed=[],
            cpus="1.0",
            memory="1536m",
            timeout_s=30,
            sla_cfg=sla_cfg,
        )
    cmds = [c for c in seen if "/work/verification" in c]
    assert len(cmds) == 1
    return cmds[0]


# T4-01 [U, R->G]
def test_t4_01_mutants_pass_dash_x_and_pb_does_not(tmp_path):
    gc = _load_gate_core("t4_01")
    pb_cmd = _capture_runner_cmd(tmp_path, gc, "pass", "pb")
    img_pb = pb_cmd.index(gc._runner_image())
    assert "-x" not in pb_cmd[img_pb + 1 :], pb_cmd

    for m in ("M1", "M2", "M3"):
        m_cmd = _capture_runner_cmd(tmp_path, gc, m, m.lower())
        img_m = m_cmd.index(gc._runner_image())
        assert "-x" in m_cmd[img_m + 1 :], (m, m_cmd)


# T4-02 [U, R->G] (updated in B2 T7 A2-7.3: pb honors ledger REQUEST_LIMIT, mutants always force 10.0)
def test_t4_02_mutants_always_set_df_request_limit_10_and_pb_does_not_force_it(tmp_path):
    gc = _load_gate_core("t4_02")
    sla = {"request_limit": 1.5}
    pb_cmd = _capture_runner_cmd(tmp_path, gc, "pass", "pb", sla_cfg=sla)
    img_pb = pb_cmd.index(gc._runner_image())
    assert "DF_REQUEST_LIMIT=1.5" in pb_cmd[:img_pb], pb_cmd
    assert "DF_REQUEST_LIMIT=10.0" not in pb_cmd[:img_pb], pb_cmd

    for m in ("M1", "M2", "M3"):
        m_cmd = _capture_runner_cmd(tmp_path, gc, m, m.lower(), sla_cfg=sla)
        img_m = m_cmd.index(gc._runner_image())
        idx = m_cmd.index("DF_REQUEST_LIMIT=10.0")
        assert m_cmd[idx - 1] == "-e" and idx < img_m, (m, m_cmd)


# T4-03 [U, G->G guard]
def test_t4_03_mutant_rc_124_is_timeout_and_not_killed_guard(tmp_path):
    gc = _load_gate_core("t4_03")
    repo, state, allow, _ = _setup_minimal_gate_repo(tmp_path)
    real_run = subprocess.run

    def fake_pair(**kw):
        pm = kw["proxy_mode"]
        if pm == "pass":
            return {
                "rc": 0, "output": "",
                "report": {"req_counts": {"REQ-01": 1}, "node_reqs": {"stage-1/test_a.py::test_a": ["REQ-01"]}},
                "stats": {"requests_seen": 1, "mutant_applied": 0, "by_test": {"stage-1/test_a.py::test_a": 1}},
                "tests_total": 1, "tests_failed": 0, "failing_ids": [], "first_class": "None",
                "failure_details": [], "organizer_checks_ok": True, "organizer_output": "",
                "ui_audit": None, "ui_previews": {},
            }
        return {
            "rc": 124 if pm == "M2" else 1, "output": "",
            "report": {}, "stats": {"requests_seen": 1, "mutant_applied": 1, "by_test": {}},
            "tests_total": 1, "tests_failed": 0 if pm == "M2" else 1, "failing_ids": [], "first_class": "None",
            "failure_details": [], "organizer_checks_ok": True, "organizer_output": "",
            "ui_audit": None, "ui_previews": {},
        }

    with mock.patch.dict(os.environ, {
        "DF_REPO": str(repo), "DF_STATE": str(state),
        "DF_MANIFEST": str(tmp_path / "no-manifest"), "DF_BASE_IMAGES_FILE": str(allow),
    }), mock.patch.object(gc, "_docker_image_exists", return_value=True), \
         mock.patch.object(gc.subprocess, "run", side_effect=lambda cmd, **kw: real_run(cmd, **kw) if cmd and cmd[0] in ("git", "tar") else SimpleNamespace(returncode=0, stdout="ok\n", stderr="")), \
         mock.patch.object(gc, "_run_suite_pair", side_effect=fake_pair):
        receipt, _, _, _ = gc._execute_gate_once("run-t4-03")
    assert receipt["metrics"]["mutants"]["M2"] == "timeout"
    assert receipt["metrics"]["mutants"]["M1"] == "killed"
    assert receipt["metrics"]["mutants"]["M3"] == "killed"
    assert receipt["verdict"] == "ACCEPT"


# T4-04 [U, R->G]
def test_t4_04_mutant_details_records_status_rc_and_monotonic_duration(tmp_path, monkeypatch):
    gc = _load_gate_core("t4_04")
    repo, state, allow, _ = _setup_minimal_gate_repo(tmp_path)
    real_run = subprocess.run

    wall = [5000.0]
    monkeypatch.setattr(gc.time, "time", lambda: (wall.__setitem__(0, wall[0] - 50.0) or wall[0]))

    def fake_pair(**kw):
        pm = kw["proxy_mode"]
        if pm == "pass":
            return {
                "rc": 0, "output": "",
                "report": {"req_counts": {"REQ-01": 1}, "node_reqs": {"stage-1/test_a.py::test_a": ["REQ-01"]}},
                "stats": {"requests_seen": 1, "mutant_applied": 0, "by_test": {"stage-1/test_a.py::test_a": 1}},
                "tests_total": 1, "tests_failed": 0, "failing_ids": [], "first_class": "None",
                "failure_details": [], "organizer_checks_ok": True, "organizer_output": "",
                "ui_audit": None, "ui_previews": {},
            }
        rc_map = {"M1": 1, "M2": 124, "M3": 0}
        app_map = {"M1": 2, "M2": 1, "M3": 0}
        return {
            "rc": rc_map[pm], "output": "",
            "report": {}, "stats": {"requests_seen": 1, "mutant_applied": app_map[pm], "by_test": {}},
            "tests_total": 1, "tests_failed": 1 if pm == "M1" else 0, "failing_ids": [], "first_class": "None",
            "failure_details": [], "organizer_checks_ok": True, "organizer_output": "",
            "ui_audit": None, "ui_previews": {},
        }

    with mock.patch.dict(os.environ, {
        "DF_REPO": str(repo), "DF_STATE": str(state),
        "DF_MANIFEST": str(tmp_path / "no-manifest"), "DF_BASE_IMAGES_FILE": str(allow),
    }), mock.patch.object(gc, "_docker_image_exists", return_value=True), \
         mock.patch.object(gc.subprocess, "run", side_effect=lambda cmd, **kw: real_run(cmd, **kw) if cmd and cmd[0] in ("git", "tar") else SimpleNamespace(returncode=0, stdout="ok\n", stderr="")), \
         mock.patch.object(gc, "_run_suite_pair", side_effect=fake_pair):
        receipt, _, _, _ = gc._execute_gate_once("run-t4-04")

    md = receipt["metrics"]["mutant_details"]
    assert set(md.keys()) == {"M1", "M2", "M3"}
    assert md["M1"]["status"] == "killed" and md["M1"]["rc"] == 1
    assert md["M2"]["status"] == "timeout" and md["M2"]["rc"] == 124
    assert md["M3"]["status"] == "invalid" and md["M3"]["rc"] == 0
    for m, info in md.items():
        assert info["status"] in ("killed", "survived", "timeout", "invalid")
        assert isinstance(info["rc"], int)
        assert isinstance(info["duration_s"], float) and info["duration_s"] >= 0.0


# T4-05 [U, R->G]
def test_t4_05_weak_mutation_flag_visible_in_accepted_event_summary_and_state_json(tmp_path):
    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo)
    for sub in ("inbox", "outbox", "confirmed", "counters", "turn", "receipts", "mutants", "jobs", "defer", "stash", "logs/gate", "preflight"):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({"turn_budget_s": 1200, "craft_review_enabled": False, "reinject_cap": {"lead-architect": 3, "core-builder": 2, "gate-verifier": 2}, "defer_cap": 3}, f)

    shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(repo, "bin"))
    shutil.copytree(os.path.join(ROOT, ".githooks"), os.path.join(repo, ".githooks"))
    shutil.copytree(os.path.join(ROOT, "verification"), os.path.join(repo, "verification"))
    shutil.copy2(os.path.join(ROOT, ".gitignore"), os.path.join(repo, ".gitignore"))
    shutil.copy2(os.path.join(ROOT, "FACTORY.md"), os.path.join(repo, "FACTORY.md"))

    def _w(rel: str, txt: str):
        full = os.path.join(repo, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="\n") as f:
            f.write(txt)

    _w("plan/stage-1/ledger.md", 'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | ok | get /health | "ok"\nREQ-02 | NEW | two | get /two | "two"\n')
    _w("plan/stage-1/wo.md", "WO-01 | REQ-01 | ok | green\nWO-02 | REQ-02 | two | green\n")
    st = {
        "schema": "df.plan/1.2", "stage": 1, "status": "OPEN", "interface": "http", "health": "/health",
        "baseline_reqs": [], "changed_reqs": [], "removed_reqs": [], "retest_reqs": [], "clarified_reqs": [],
        "wo_order": ["WO-01", "WO-02"],
        "wo": {
            "WO-01": {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "restore": "last_accepted", "accepted_sha": None},
            "WO-02": {"reqs": ["REQ-02"], "status": "PENDING", "restore": "last_accepted", "accepted_sha": None},
        },
        "current": "WO-01", "interventions": 0, "icap": 5, "last_accepted_sha": None,
    }
    test_src = 'import pytest\n@pytest.mark.req("REQ-01")\ndef test_a():\n    assert True\n'
    _w("verification/stage-1/test_a.py", test_src)
    t_sha = protocol.hash_file_map({"verification/stage-1/test_a.py": test_src.encode("utf-8")})
    _w("plan/stage-1/state.json", json.dumps(st, indent=2) + "\n")
    _w("review/stage-1/state.json", json.dumps({"schema": "df.review/1.2", "stage": 1, "cap": 6, "repairs_sent": 0, "tests_version": 1, "tests_sha256": t_sha, "rejected": [], "signatures": {}, "verdicts": []}, indent=2) + "\n")
    _w("stage-1/Dockerfile", "FROM python:3.12-slim\n")
    _w("stage-1/app.py", "X = 1\n")

    subprocess.run(["git", "-C", repo, "init", "-b", "main", "-q"], check=True)
    subprocess.run(["git", "-C", repo, "config", "core.hooksPath", ".githooks"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.name", "operator"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.email", "operator@factory.local"], check=True)
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    env_op = dict(os.environ, **gitops.ident_env("operator"))
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed t4-05"], check=True, env=env_op)

    _w("stage-1/app.py", "X = 2\n")
    env_b = {"DF_REPO": repo, "DF_STATE": state, "DF_CONFIG": cfg, "DF_MANIFEST": os.path.join(state, "no-manifest"), "DF_SEAT": "core-builder"}
    with mock.patch.dict(os.environ, env_b):
        cand_sha = gitops.commit(
            repo=repo, author="core-builder",
            subject=protocol.format_commit_subject("S1/WO-01/A1/BUILD", "VERIFY", "B"),
            paths=["stage-1/"],
            body=protocol.format_commit_body(to="@gate-verifier", stage=1, wo="WO-01", attempt=1, artifacts="stage-1/", action="VERIFY", reason="NONE", summary_lines=["ready"]),
            turn=True,
        )
    tree_sha = gitops.git(repo, "rev-parse", f"{cand_sha}:stage-1").stdout.strip()

    key = protocol.make_key(1, "WO-01", 1, "VERIFY")
    with open(os.path.join(state, "turn", "gate-verifier.json"), "w", encoding="utf-8") as f:
        json.dump({"seat": "gate-verifier", "key": key, "mode": "WORK", "case": "VERIFY", "stage": 1, "wo": "WO-01", "attempt": 1, "in_tag": "B", "in_commit_sha": cand_sha, "reason": "NONE"}, f)

    # Confirm mutation_decision returns weak on 2nd survival of M2
    mut_path = os.path.join(state, "mutants", "weak-test.json")
    assert route.mutation_decision(key, "sha1", 3, {"M1": True, "M2": False, "M3": True}, path=mut_path) == ("MUTANT_SURVIVED", "NONE", "NONE", "first")
    assert route.mutation_decision(key, "sha2", 3, {"M1": True, "M2": False, "M3": True}, path=mut_path) == ("ACCEPT", "ACCEPTED", "NONE", "weak")

    rc_doc = {
        "schema": "df.receipt/1.2", "run_id": "r-weak", "key": key, "stage": 1, "work_order": "WO-01", "attempt": 1,
        "commit_sha": cand_sha, "tree_sha": tree_sha, "tests_sha256": t_sha, "tests_source": "HEAD",
        "scope": ["REQ-01"], "scope_hash": "abc", "verdict": "ACCEPT", "route": "ACCEPTED", "reason": "NONE",
        "signature": None,
        "exit_codes": {"diff_audit": 0, "static_scan": 0, "docker_build": 0, "airgap_boot": 0, "isolated_suite": 0, "mutation_smoke": 0},
        "metrics": {
            "tests_total": 1, "tests_failed": 0, "failing_ids": [], "requests_seen": 3,
            "mutants": {"M1": "killed", "M2": "survived", "M3": "killed"},
            "mutation": "weak",
            "mutant_details": {
                "M1": {"status": "killed", "rc": 1, "duration_s": 0.5},
                "M2": {"status": "survived", "rc": 0, "duration_s": 0.6},
                "M3": {"status": "killed", "rc": 1, "duration_s": 0.4},
            },
            "durations_s": {"isolated_suite": 1.0},
        },
        "gate_sha256": None, "hmac": None,
    }
    with open(os.path.join(state, "receipts", "1-WO-01-a1.json"), "w", encoding="utf-8") as f:
        json.dump(rc_doc, f, indent=2, sort_keys=True)
    _w("review/VERDICT.md", render_verdict_frontmatter(rc_doc, "review/stage-1/receipts/WO-01-a1.json") + "\n## DEFECTS\n\nnone\n")

    env_v = {"DF_REPO": repo, "DF_STATE": state, "DF_CONFIG": cfg, "DF_MANIFEST": os.path.join(state, "no-manifest"), "DF_SEAT": "gate-verifier"}
    with mock.patch.dict(os.environ, env_v):
        out_acc, rc_acc = engine.cmd_commit([])
    assert rc_acc == 0, out_acc
    msg_acc = out_acc.split("MESSAGE:\n", 1)[1]
    assert "mutation: weak" in msg_acc, msg_acc

    # Lead processes ACCEPTED -> plan/stage-1/state.json WO-01 field has mutation: "weak"
    hdr_acc = protocol.parse_header(msg_acc)
    st_now = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    env_l = dict(env_v, DF_SEAT="lead-architect")
    with mock.patch.dict(os.environ, env_l), mock.patch.object(engine, "HOST_CONFIG_PATH", cfg):
        auto = engine._handle_auto_lead(repo, st_now, engine._head_events(repo), hdr_acc)
    assert auto is not None
    st_after = json.loads(gitops.git(repo, "show", "HEAD:plan/stage-1/state.json").stdout)
    assert st_after["wo"]["WO-01"].get("mutation") == "weak", st_after["wo"]["WO-01"]


# T4-06 [U, G->G guard]
def test_t4_06_mutation_decision_truth_table_guard(tmp_path):
    p = lambda name: str(tmp_path / f"{name}.json")
    # 1. no-traffic
    assert route.mutation_decision("k1", "t1", 0, {"M1": True, "M2": True, "M3": True}, path=p("m1")) == ("WEAK_TESTS", "ESCALATE", "WEAK_TESTS", "no-traffic")
    # 2. ok (all killed or None)
    assert route.mutation_decision("k2", "t1", 4, {"M1": True, "M2": None, "M3": True}, path=p("m2")) == ("ACCEPT", "ACCEPTED", "NONE", "ok")
    # 3. first survival -> MUTANT_SURVIVED / first
    p3 = p("m3")
    assert route.mutation_decision("k3", "t1", 4, {"M1": True, "M2": False, "M3": True}, path=p3) == ("MUTANT_SURVIVED", "NONE", "NONE", "first")
    # 4. tests-unchanged -> MUTANT_SURVIVED / tests-unchanged (not counted)
    assert route.mutation_decision("k3", "t1", 4, {"M1": True, "M2": False, "M3": True}, path=p3) == ("MUTANT_SURVIVED", "NONE", "NONE", "tests-unchanged")
    # 5. 2nd survival with M2 only (different tests_sha) -> ACCEPT / weak
    assert route.mutation_decision("k3", "t2", 4, {"M1": True, "M2": False, "M3": True}, path=p3) == ("ACCEPT", "ACCEPTED", "NONE", "weak")
    # 6. 2nd survival with M1 -> WEAK_TESTS / m1-survived
    p4 = p("m4")
    assert route.mutation_decision("k4", "t1", 4, {"M1": False, "M2": True, "M3": True}, path=p4) == ("MUTANT_SURVIVED", "NONE", "NONE", "first")
    assert route.mutation_decision("k4", "t2", 4, {"M1": False, "M2": True, "M3": True}, path=p4) == ("WEAK_TESTS", "ESCALATE", "WEAK_TESTS", "m1-survived")


# T4-07 [U, G->G guard]
def test_t4_07_real_opencode_message_info_breaker_guard(tmp_path):
    ad = df_adapter.DarkFactoryAdapter(
        seat="gate-verifier",
        repo=str(tmp_path),
        opencode_url="http://127.0.0.1:4098",
        provider_id="openrouter",
        model_id="deepseek/deepseek-v4.1-flash-1017",
    )

    class _DummyState:
        room_id = "room-t4"
        session_id = "ses-t4"
        turn = None

        def record_message(self, info, emit_usage=False):
            pass

    st = _DummyState()

    # 1. Real OpencodeMessageInfo with finish="length" activates breaker
    m_len = OpencodeMessageInfo.model_validate({"id": "m1", "role": "assistant", "finish": "length"})
    asyncio.run(ad._handle_message_update(st, m_len))
    assert "room-t4" in ad._last_finish_length_rooms

    # 2. Real OpencodeMessageInfo with finish="tool-calls" + output=120 clears breaker
    m_ok = OpencodeMessageInfo.model_validate({
        "id": "m2", "role": "assistant", "finish": "tool-calls",
        "tokens": {"output": 120, "reasoning": 50},
    })
    asyncio.run(ad._handle_message_update(st, m_ok))
    assert "room-t4" not in ad._last_finish_length_rooms

    # 3. Real OpencodeMessageInfo with reasoning=16384, output=0, no finish activates breaker
    m_ex = OpencodeMessageInfo.model_validate({
        "id": "m3", "role": "assistant",
        "tokens": {"output": 0, "reasoning": 16384},
    })
    asyncio.run(ad._handle_message_update(st, m_ex))
    assert "room-t4" in ad._last_finish_length_rooms
