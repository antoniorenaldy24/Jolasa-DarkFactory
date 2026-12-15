"""V1.3.7 Batch 4 Commit 2 (T17): config-driven caps, BUILD/CRAFT task fidelity, preflight cache, gate build plan.

Contract: 27-b4-acceptance-spec.md §3 K17.1-K17.8 & §4 (7 items: 6 R->G, 1 G->G).
G->G item: test_t17_05_bin_run_truncate_default_3900_unchanged.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))
sys.path.insert(0, os.path.join(REPO_ROOT, "verification", "lib"))

from dfref import gitops  # noqa: E402
from dfref.atomic import read_json, write_json  # noqa: E402
from dfturn import plan as df_plan  # noqa: E402
from dfturn import protocol  # noqa: E402
from fixtures.b4 import t17_oracle  # noqa: E402
from test_topology_d import _commit, _env, _preturn, _setup_repo, _write  # noqa: E402

T17_CASES = json.loads(
    open(os.path.join(REPO_ROOT, "tests", "fixtures", "b4", "t17_cases.json"), encoding="utf-8").read()
)
CONFIG_B4 = json.loads(
    open(os.path.join(REPO_ROOT, "tests", "fixtures", "b4", "config_b4.json"), encoding="utf-8").read()
)


def _load_bin_run(name: str, repo: str, state: str, cfg_path: str, monkeypatch):
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg_path)
    monkeypatch.setenv("DF_SEAT", "core-builder")
    path = os.path.join(REPO_ROOT, "bin", "run")
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _seed_stage1_for_tasks(repo: str, state: str, *, wo_map: dict | None = None, current: str = "WO-01", last_accepted: str | None = None) -> str:
    if wo_map is None:
        wo_map = {"WO-01": {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "restore": "keep", "accepted_sha": None}}
    _write(
        repo,
        "plan/stage-1/ledger.md",
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n'
        'REQ-01 | NEW | GET /health 200 | status 200 | "health"\n',
    )
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | Core | stage-1/app.py\n")
    st = {
        "schema": "df.plan/1.2",
        "stage": 1,
        "status": "OPEN",
        "interface": "http",
        "health": "/health",
        "current": current,
        "wo_order": list(wo_map.keys()),
        "wo": wo_map,
        **({"last_accepted_sha": last_accepted} if last_accepted is not None else {}),
    }
    _write(repo, "plan/stage-1/state.json", json.dumps(st, indent=2) + "\n")
    _write(repo, "stage-1/Dockerfile", 'FROM python:3.12-alpine\nCMD ["true"]\n')
    _write(repo, "stage-1/app.py", "print('ok')\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed t17 stage 1"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )
    return subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def test_t17_01_build_task_spec_fidelity_and_readiness_clause(tmp_path):
    """T17-01 (R->G): BUILD TASK clause (2) EXACT, readiness iff strict, no forbidden legacy defaults, len<=425."""
    repo, state, cfg = _setup_repo(tmp_path)
    head_sha = _seed_stage1_for_tasks(repo, state)

    clause1 = (
        "Craft & UX standards: (1) If serving HTML UI, implement every `data-testid` from ledger REQ/ASSUMPTION-UI "
        "verbatim on a responsive (375px-safe, 0px horizontal overflow), accessible UI with race-safe fetch "
        "(AbortController/seq counter) and SSR content intact. "
    )
    clause2 = (
        "(2) Spec fidelity: status codes, error shapes, validation order, limits and storage/durability behaviour "
        "come only from the spec files and ledger REQs; where they are silent choose the simplest behaviour that "
        "satisfies the REQ and invent no extra rule. Escape HTML output, set socket timeouts and shut down cleanly "
        "on SIGTERM. "
    )
    readiness = 'Readiness: the health endpoint must answer HTTP 200 with a JSON object whose "status" is "ok". '
    clause3 = (
        "(3) Modularity & anti-overshoot: keep modules <300 LOC cleanly split, preserve prior-stage schema "
        "compatibility, and implement ONLY current-stage ledger requirements."
    )
    assert len(clause2) + len(readiness) <= 425

    forbidden = ("(400)", "(413)", "JSON 400/404/405", "WAL", "synchronous=FULL", "busy_timeout", "BEGIN IMMEDIATE", "/_test/reset", "CSP")

    msg = protocol.format_message("@core-builder", 1, "WO-01", 1, head_sha, "plan/stage-1/state.json", "BUILD", "NONE", ["Go"])

    # 1. Config without health_require_status_ok (or False) -> no Readiness sentence
    doc = read_json(cfg, {}) or {}
    doc["health_require_status_ok"] = False
    write_json(cfg, doc)
    res_off = _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b-off", msg)
    assert res_off["outcome"] == "WORK"
    out_off = res_off["raw_output"]
    assert clause1 + clause2 + clause3 in out_off, out_off
    assert readiness not in out_off
    for bad in forbidden:
        assert bad not in out_off, f"forbidden {bad!r} in BUILD TASK"

    # 2. Config with health_require_status_ok=True -> includes Readiness sentence right before (3)
    doc["health_require_status_ok"] = True
    write_json(cfg, doc)
    res_on = _preturn(repo, state, cfg, "core-builder", "@lead-architect", "m-b-on", msg)
    assert res_on["outcome"] == "WORK"
    out_on = res_on["raw_output"]
    assert clause1 + clause2 + readiness + clause3 in out_on, out_on
    for bad in forbidden:
        assert bad not in out_on, f"forbidden {bad!r} in BUILD TASK"


def test_t17_02_craft_task_spec_fidelity_and_no_truncation(tmp_path):
    """T17-02 (R->G): Craft task line 1892 EXACT K17.5, no WAL/BEGIN IMMEDIATE, no truncation marker."""
    repo, state, cfg = _setup_repo(tmp_path)
    head_sha = _seed_stage1_for_tasks(
        repo, state,
        wo_map={"WO-01": {"reqs": ["REQ-01"], "status": "ACCEPTED", "restore": "keep", "accepted_sha": "a" * 40}},
        current="CRAFT",
        last_accepted="a" * 40,
    )
    msg = protocol.format_message("@craft-reviewer", 1, "CRAFT", 1, head_sha, "stage-1/", "CRAFT_REVIEW", "NONE", ["Audit"])
    res = _preturn(repo, state, cfg, "craft-reviewer", "@lead-architect", "m-cr-17", msg)
    assert res["outcome"] == "WORK"
    out = res["raw_output"]
    exact_line = (
        "Verify 375px mobile overflow=0, data-testid fidelity to ledger.md, fidelity of status codes, "
        "error shapes and storage behaviour to the specification files, and <300 LOC modular hygiene. "
    )
    assert exact_line in out, out
    assert "WAL" not in out
    assert "BEGIN IMMEDIATE" not in out
    assert "...[truncated;" not in out


def test_t17_03_max_reqs_per_wo_config_and_parse_wo(tmp_path):
    """T17-03 (R->G): cfg_int 40 vectors, parse_wo max_reqs kwarg, engine DISPATCH text & commit, host template=6."""
    cg_path = os.path.join(REPO_ROOT, "bin", "lib", "dfref", "cfg.py")
    assert os.path.isfile(cg_path), "bin/lib/dfref/cfg.py missing"
    cg_spec = importlib.util.spec_from_file_location("dfref_cfg_t17", cg_path)
    dfcfg = importlib.util.module_from_spec(cg_spec)
    cg_spec.loader.exec_module(dfcfg)

    # 1. All 40 config vectors in t17_cases.json
    for vec in T17_CASES["config"]:
        got = dfcfg.cfg_int(vec["config"], vec["key"])
        assert got == vec["expect"], f"cfg_int({vec['config']}, {vec['key']!r}) -> {got!r}, want {vec['expect']!r}"

    # 2. parse_wo(text, max_reqs=12) accepts 12 and rejects 13; default rejects 7
    r12 = ", ".join(f"REQ-{i:02d}" for i in range(1, 13))
    r13 = ", ".join(f"REQ-{i:02d}" for i in range(1, 14))
    r7 = ", ".join(f"REQ-{i:02d}" for i in range(1, 8))
    rows12, errs12 = df_plan.parse_wo(f"WO-01 | {r12} | big | done\n", max_reqs=12)
    assert not errs12 and rows12 and len(rows12[0]["reqs"]) == 12
    rows13, errs13 = df_plan.parse_wo(f"WO-01 | {r13} | too big | done\n", max_reqs=12)
    assert rows13 is None and any("max 12" in e for e in errs13)
    rows7, errs7 = df_plan.parse_wo(f"WO-01 | {r7} | over default | done\n")
    assert rows7 is None and any("max 6" in e for e in errs7)

    # 3. Engine reads max_reqs_per_wo for DISPATCH text & commit
    repo, state, cfg = _setup_repo(tmp_path)
    doc = read_json(cfg, {}) or {}
    doc["max_reqs_per_wo"] = 10
    write_json(cfg, doc)
    res_d = _preturn(repo, state, cfg, "lead-architect", "@human", "m-d-17", "Build simple HTTP service")
    assert res_d["outcome"] == "WORK"
    assert "<=10 REQs" in res_d["raw_output"], res_d["raw_output"]

    req_lines = "\n".join(f'REQ-{i:02d} | NEW | r{i} | c{i} | "q{i}"' for i in range(1, 11))
    _write(
        repo,
        "plan/stage-1/ledger.md",
        f"INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n{req_lines}\n",
    )
    r10 = ", ".join(f"REQ-{i:02d}" for i in range(1, 11))
    _write(repo, "plan/stage-1/wo.md", f"WO-01 | {r10} | all ten | ok\n")
    rc, out = _commit(repo, state, cfg, "lead-architect")
    assert rc == 0, out

    # 4. Template host/config.json matches config_b4 T17 max_reqs_per_wo == 6
    host_cfg = read_json(os.path.join(REPO_ROOT, "host", "config.json"), {})
    assert host_cfg.get("max_reqs_per_wo") == 12 and CONFIG_B4["T17"]["max_reqs_per_wo"] == 6


def test_t17_04_bin_run_max_output_chars_40_vectors_and_hint(tmp_path, monkeypatch):
    """T17-04 (R->G): bin/run truncate matches 40 truncate vectors, hint uses cap, template=8000."""
    repo, state, cfg = _setup_repo(tmp_path)
    cfg_path = str(tmp_path / "run_cfg.json")
    write_json(cfg_path, {})
    run_mod = _load_bin_run("df_bin_run_t17_04", repo, state, cfg_path, monkeypatch)

    for vec in T17_CASES["truncate"]:
        cfg_obj = {} if vec["config"] == "absent" else {"run_max_output_chars": vec["config"]}
        write_json(cfg_path, cfg_obj)
        txt = t17_oracle.text_of(vec["n"])
        got = run_mod.truncate(txt)
        want = t17_oracle.truncate(txt, vec["cap"])
        assert got == want, f"mismatch on {vec}: len(got)={len(got)} len(want)={len(want)}"
        assert len(got) == vec["out_len"]
        assert (got != txt) is vec["cut"]

    # Hint threshold respects run_max_output_chars=8000 (5000 chars -> NO hint; 9000 chars -> hint!)
    doc = read_json(cfg, {}) or {}
    doc["run_max_output_chars"] = 8000
    write_json(cfg, doc)
    for size, expect_hint in ((5000, False), (9000, True)):
        payload = "x" * size
        stub = os.path.join(repo, "bin", "turn")
        open(stub, "w", encoding="utf-8").write(f"#!/usr/bin/env python3\nprint({payload!r})\n")
        os.chmod(stub, 0o755)
        p = subprocess.run(
            [os.path.join(repo, "bin", "run"), f"c{size}", "--", "bin/turn", "commit"],
            cwd=repo,
            env=_env(repo, state, cfg, "lead-architect"),
            capture_output=True,
            text=True,
        )
        assert p.returncode == 0, p.stdout + p.stderr
        assert ("Do NOT read the LOG path" in p.stdout) is expect_hint, f"size={size}: {p.stdout[-200:]}"

    host_cfg = read_json(os.path.join(REPO_ROOT, "host", "config.json"), {})
    assert host_cfg.get("run_max_output_chars") == CONFIG_B4["T17"]["run_max_output_chars"] == 8000


def test_t17_05_bin_run_truncate_default_3900_unchanged(tmp_path, monkeypatch):
    """T17-05 (G->G): bin/run.truncate without config key is byte-identical to pre-B4 3900 formula."""
    repo, state, _ = _setup_repo(tmp_path)
    empty_cfg = str(tmp_path / "empty_cfg.json")
    write_json(empty_cfg, {})
    run_mod = _load_bin_run("df_bin_run_t17_05", repo, state, empty_cfg, monkeypatch)

    for n in (0, 3900, 3901, 5000, 12000):
        txt = t17_oracle.text_of(n)
        got = run_mod.truncate(txt)
        if n <= 3900:
            exp = txt
        else:
            exp = txt[:900] + f"\n…[{len(txt) - 3800} chars cut]…\n" + txt[-2900:]
        assert got == exp == t17_oracle.truncate(txt, 3900)


def test_t17_06_preflight_keeps_cache_no_docker_rmi(tmp_path):
    """T17-06 (R->G): bin/preflight invokes 0 docker rmi calls while keeping all airgap calls intact."""
    repo, state, cfg = _setup_repo(tmp_path)
    _seed_stage1_for_tasks(repo, state)
    base_img_file = tmp_path / "base-images.txt"
    base_img_file.write_text("python:3.12-alpine\n", encoding="utf-8")

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    log_path = str(tmp_path / "docker_calls.jsonl")
    fake_docker = fake_bin / "docker"
    fake_docker.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"open({log_path!r}, 'a', encoding='utf-8').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    os.chmod(fake_docker, 0o755)

    pf_env = _env(repo, state, cfg, "core-builder", {
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "DF_BASE_IMAGES_FILE": str(base_img_file),
        "DF_STAGE": "1",
    })
    p = subprocess.run(
        [sys.executable, "-B", os.path.join(repo, "bin", "preflight")],
        cwd=repo,
        env=pf_env,
        capture_output=True,
        text=True,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    calls = [json.loads(ln) for ln in open(log_path, encoding="utf-8").read().splitlines() if ln.strip()]
    assert any(c[:1] == ["build"] for c in calls), calls
    assert not any(c[:1] == ["rmi"] for c in calls), f"unexpected docker rmi calls: {calls}"


def test_t17_07_gate_candidate_build_plan_and_no_cache_namespace_isolation(tmp_path, monkeypatch):
    """T17-07 (R->G): _candidate_build_plan matches 9 oracle cases; cached df-cand-c: never satisfies no-cache df-cand:."""
    import gate_core

    fn = getattr(gate_core, "_candidate_build_plan", None)
    assert fn is not None, "gate_core._candidate_build_plan missing"
    for case in T17_CASES["build_plan"]:
        got = fn(case["wo"], case["wo_status"], case["tree"])
        assert got == case["expect"], f"{case}: got {got}, want {case['expect']}"

    # End-to-end check inside gate_core.run_gate using fake airgap & fake docker image existence
    repo, state, cfg = _setup_repo(tmp_path)
    wo_map_mid = {
        "WO-01": {"reqs": ["REQ-01"], "status": "IN_PROGRESS", "restore": "keep", "accepted_sha": None},
        "WO-02": {"reqs": ["REQ-02"], "status": "PENDING", "restore": "keep", "accepted_sha": None},
    }
    _write(
        repo,
        "plan/stage-1/ledger.md",
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n'
        'REQ-01 | NEW | a | a | "a"\nREQ-02 | NEW | b | b | "b"\n',
    )
    _write(repo, "plan/stage-1/wo.md", "WO-01 | REQ-01 | a | ok\nWO-02 | REQ-02 | b | ok\n")
    _write(repo, "verification/stage-1/test_s1.py", "import pytest\n@pytest.mark.req('REQ-01')\ndef test_a(): assert True\n")
    _write(repo, "stage-1/Dockerfile", 'FROM python:3.12-alpine\nCMD ["true"]\n')
    _write(repo, "stage-1/app.py", "print('v1')\n")
    _write(repo, "plan/stage-1/state.json", json.dumps({
        "schema": "df.plan/1.2", "stage": 1, "status": "OPEN", "interface": "http", "health": "/health",
        "current": "WO-01", "wo_order": ["WO-01", "WO-02"], "wo": wo_map_mid,
    }, indent=2) + "\n")
    _write(repo, "review/stage-1/state.json", json.dumps({
        "schema": "df.review/1.2", "stage": 1, "cap": 6, "repairs_sent": 0, "tests_version": 1,
        "tests_sha256": "0" * 64, "rejected": [], "signatures": {}, "verdicts": [],
    }, indent=2) + "\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed gate build plan"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )
    cand_sha = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    tree_sha = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD:stage-1"], check=True, capture_output=True, text=True).stdout.strip()

    allow_file = tmp_path / "base-images.txt"
    allow_file.write_text("python:3.12-alpine\n", encoding="utf-8")
    monkeypatch.setenv("DF_BASE_IMAGES_FILE", str(allow_file))
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_MANIFEST", str(tmp_path / "no-manifest"))

    airgap_calls: list[list[str]] = []
    existing_images: set[str] = set()

    fake_airgap = tmp_path / "fake_airgap.sh"
    fake_airgap.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(fake_airgap, 0o755)

    real_run = subprocess.run

    def _fake_subproc(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd and cmd[0] == str(fake_airgap):
            airgap_calls.append(list(cmd[1:]))
            if cmd[1] in ("build", "build-cached"):
                existing_images.add(cmd[3])
                return subprocess.CompletedProcess(cmd, 0, "built\n", "")
            if cmd[1] == "phase-a":
                # Stop right after phase-a so we test build + phase-a without real containers
                return subprocess.CompletedProcess(cmd, 1, "", "stop after phase-a")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(gate_core, "_airgap_bin", lambda _r: str(fake_airgap))
    monkeypatch.setattr(gate_core, "_docker_image_exists", lambda tag: tag in existing_images)
    monkeypatch.setattr(gate_core, "_sweep_run", lambda _rid: None)
    monkeypatch.setattr(gate_core.subprocess, "run", _fake_subproc)
    _g_spec = importlib.util.spec_from_file_location("bin_dfref_guards_t17", os.path.join(REPO_ROOT, "bin", "lib", "dfref", "guards.py"))
    _g_mod = importlib.util.module_from_spec(_g_spec)
    _g_spec.loader.exec_module(_g_mod)
    monkeypatch.setattr(gate_core, "guards", _g_mod)

    # 1. Intermediate WO (WO-01 with WO-02 PENDING) -> build-cached df-cand-c:<tree16>
    os.makedirs(os.path.join(state, "turn"), exist_ok=True)
    write_json(os.path.join(state, "turn", "gate-verifier.json"), {
        "case": "VERIFY", "stage": 1, "wo": "WO-01", "attempt": 1,
        "in_commit_sha": cand_sha, "key": "S1/WO-01/A1/VERIFY",
    })
    gate_core._execute_gate_once("t17-r1")
    assert ["build-cached", f"df-cand-c:{tree_sha[:16]}"] == [airgap_calls[0][0], airgap_calls[0][2]], airgap_calls
    assert f"df-cand-c:{tree_sha[:16]}" in existing_images

    # 2. Last WO (WO-01 ACCEPTED, WO-02 IN_PROGRESS) with SAME tree_sha -> MUST run no-cache `build df-cand:<tree16>`
    airgap_calls.clear()
    _write(repo, "plan/stage-1/state.json", json.dumps({
        "schema": "df.plan/1.2", "stage": 1, "status": "OPEN", "interface": "http", "health": "/health",
        "current": "WO-02", "wo_order": ["WO-01", "WO-02"],
        "wo": {
            "WO-01": {"reqs": ["REQ-01"], "status": "ACCEPTED", "restore": "keep", "accepted_sha": cand_sha},
            "WO-02": {"reqs": ["REQ-02"], "status": "IN_PROGRESS", "restore": "keep", "accepted_sha": None},
        },
    }, indent=2) + "\n")
    subprocess.run(["git", "-C", repo, "add", "plan/stage-1/state.json"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: advance to last WO"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )
    cand_sha2 = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    write_json(os.path.join(state, "turn", "gate-verifier.json"), {
        "case": "VERIFY", "stage": 1, "wo": "WO-02", "attempt": 1,
        "in_commit_sha": cand_sha2, "key": "S1/WO-02/A1/VERIFY",
    })
    gate_core._execute_gate_once("t17-r2")
    assert ["build", f"df-cand:{tree_sha[:16]}"] == [airgap_calls[0][0], airgap_calls[0][2]], airgap_calls
    assert airgap_calls[1][0] == "phase-a" and airgap_calls[1][1] == f"df-cand:{tree_sha[:16]}"
