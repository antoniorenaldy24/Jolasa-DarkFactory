"""V1.3.6 Batch 2 — Docker E2E tests (T8-09b; T5-13b, T7-09..T7-14 added in their commits)."""
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN_LIB = os.path.join(ROOT, "bin", "lib")
if BIN_LIB not in sys.path:
    sys.path.insert(0, BIN_LIB)


def _has_runner_image() -> bool:
    return bool(
        shutil.which("docker")
        and subprocess.run(["docker", "image", "inspect", "df-runner:v1"], capture_output=True).returncode == 0
    )


def _load_preflight_mod(name: str = "tp_b2_docker"):
    p = os.path.join(ROOT, "bin", "test-preflight")
    loader = importlib.machinery.SourceFileLoader(name, p)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


# T8-09b [D] R->G
def test_t8_09b_live_hardened_preflight_valid_suite_ok(tmp_path):
    assert _has_runner_image(), "docker and df-runner:v1 required for T8-09b"
    from test_v136_b1_t3 import _setup_write_tests_repo, _write

    repo, state, cfg, env = _setup_write_tests_repo(tmp_path)
    _write(
        repo,
        "verification/stage-1/test_valid.py",
        "import pytest\n\n"
        "@pytest.mark.req('REQ-01')\n"
        "def test_health(http):\n"
        "    r = http.get('/health')\n"
        "    assert r.status_code == 200 and r.json().get('status') == 'ok'\n",
    )
    tp = _load_preflight_mod("tp_t8_09b")
    recorded_cmds = []
    real_run = subprocess.run

    def spy_run(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd[:2] == ["docker", "run"]:
            recorded_cmds.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    with mock.patch.dict(os.environ, env):
        with mock.patch.object(tp.subprocess, "run", side_effect=spy_run):
            doc, rc = tp.run_preflight(1, repo=repo, config_path=cfg)

    assert rc == 0 and doc["status"] == "OK", doc
    assert doc["selected_count"] == 1
    assert doc["executed_a"] == doc["selected_count"] and doc["executed_b"] == doc["selected_count"], doc
    assert len(recorded_cmds) >= 1
    cmd_s = " ".join(recorded_cmds[0])
    for flag in (
        "--cpus 2", "--memory 2g", "--pids-limit 512", "--cap-drop ALL",
        "--security-opt no-new-privileges", "--read-only",
        "--tmpfs /tmp:rw,size=256m", "-e PYTHONDONTWRITEBYTECODE=1",
    ):
        assert flag in cmd_s, (flag, cmd_s)


# ---------------------------------------------------------------------------
# T5-13b [D] R->G: missing runner image (DF_RUNNER_IMAGE=df-nonexistent:none) -> INFRA exit 75
# ---------------------------------------------------------------------------
def test_t5_13b_preflight_missing_runner_image_infra(tmp_path, monkeypatch):
    import importlib.util
    import json
    import shutil
    import subprocess

    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    os.makedirs(repo, exist_ok=True)
    for sub in ("preflight", "logs/events"):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
    shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(repo, "bin"))
    shutil.copytree(os.path.join(ROOT, "verification"), os.path.join(repo, "verification"))
    os.makedirs(os.path.join(repo, "plan", "stage-1"), exist_ok=True)
    os.makedirs(os.path.join(repo, "verification", "stage-1"), exist_ok=True)
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({"allow_skip_preflight": False, "preflight_budget_s": 55}, f)
    with open(os.path.join(repo, "plan", "stage-1", "ledger.md"), "w", encoding="utf-8") as f:
        f.write('INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n\nREQ-01 | NEW | Health returns 200 | GET /health 200 | "health returns 200"\n')
    with open(os.path.join(repo, "plan", "stage-1", "state.json"), "w", encoding="utf-8") as f:
        json.dump(
            {
                "stage": 1,
                "status": "OPEN",
                "interface": "http",
                "health": "/health",
                "baseline_reqs": [],
                "wos": {"WO-01": {"reqs": ["REQ-01"], "status": "PENDING"}},
                "dispatch_author": "@renaldy",
            },
            f,
        )
    with open(os.path.join(repo, "verification", "stage-1", "test_health.py"), "w", encoding="utf-8") as f:
        f.write(
            "import pytest\n\n"
            "@pytest.mark.req('REQ-01')\n"
            "def test_health(http):\n"
            "    r = http.get('/health')\n"
            "    assert r.status_code == 200\n"
        )
    subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.name", "operator"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.email", "operator@factory.local"], check=True)
    subprocess.run(["git", "-C", repo, "add", "."], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed"], check=True)

    monkeypatch.delenv("DF_SEAT", raising=False)
    monkeypatch.setenv("DF_REPO", repo)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_CONFIG", cfg)
    monkeypatch.setenv("DF_RUNNER_IMAGE", "df-nonexistent:none")

    import importlib.machinery

    loader = importlib.machinery.SourceFileLoader("tp_t5_13b", os.path.join(ROOT, "bin", "test-preflight"))
    spec = importlib.util.spec_from_loader("tp_t5_13b", loader)
    tp = importlib.util.module_from_spec(spec)
    loader.exec_module(tp)

    doc, rc = tp.run_preflight(1, repo=repo, config_path=cfg, infra_retry_delay_s=0.01)
    assert rc == 75, f"expected rc=75, got {rc} doc={doc}"
    assert doc["status"] == "INFRA"
    assert doc["reasons"] == []
    assert doc.get("attempts") == 2
    assert doc.get("infra_reason")


# ---------------------------------------------------------------------------
# T7 Docker helper
# ---------------------------------------------------------------------------

def _run_gate_t7(repo: str, state: str, allow: str, stage: int, wo: str, attempt: int, cand_sha: str) -> dict:
    import json
    import subprocess
    import sys

    turn_p = os.path.join(state, "turn", "gate-verifier.json")
    os.makedirs(os.path.dirname(turn_p), exist_ok=True)
    json.dump(
        {
            "mode": "WORK",
            "case": "VERIFY",
            "key": f"S{stage}/{wo}/A{attempt}/VERIFY",
            "stage": stage,
            "wo": wo,
            "attempt": attempt,
            "in_tag": "B",
            "in_commit_sha": cand_sha,
        },
        open(turn_p, "w", encoding="utf-8"),
    )
    env = dict(
        os.environ,
        DF_REPO=repo,
        DF_STATE=state,
        DF_SEAT="gate-verifier",
        DF_MANIFEST=os.path.join(state, "none"),
        DF_BASE_IMAGES_FILE=allow,
    )
    p = subprocess.run(
        [sys.executable, os.path.join(repo, "verification", "lib", "gate_core.py"), "run"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )
    rc_path = os.path.join(state, "receipts", f"{stage}-{wo}-a{attempt}.json")
    assert os.path.isfile(rc_path), f"missing receipt (rc={p.returncode}):\n{p.stdout}\n{p.stderr}"
    return json.load(open(rc_path, encoding="utf-8"))


def _make_gate_repo(tmp_path, *, stage: int = 1, ledger_text: str, wo_text: str, stage_files: dict[str, dict[str, str]], test_files: dict[str, str], prev_ledger: str | None = None):
    import json
    import shutil
    import subprocess
    import sys

    bin_lib = os.path.join(ROOT, "bin", "lib")
    if bin_lib not in sys.path:
        sys.path.insert(0, bin_lib)
    from dfturn.plan import parse_ledger

    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    os.makedirs(repo, exist_ok=True)
    for sub in ("receipts", "mutants", "logs/gate", "turn"):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
    shutil.copytree(os.path.join(ROOT, "bin"), os.path.join(repo, "bin"))
    shutil.copytree(os.path.join(ROOT, "verification"), os.path.join(repo, "verification"))
    allow = str(tmp_path / "base-images.txt")
    open(allow, "w", encoding="utf-8").write("python:3.12-alpine\nscratch\n")

    parsed, errs = parse_ledger(ledger_text)
    assert not errs and parsed is not None, errs

    if stage >= 2 and prev_ledger is not None:
        p_prev, e_prev = parse_ledger(prev_ledger)
        assert not e_prev and p_prev is not None, e_prev
        os.makedirs(os.path.join(repo, "plan", "stage-1"), exist_ok=True)
        open(os.path.join(repo, "plan", "stage-1", "ledger.md"), "w", encoding="utf-8").write(prev_ledger)
        json.dump(
            {
                "schema": "df.plan/1.2",
                "stage": 1,
                "status": "DONE",
                "interface": p_prev["interface"],
                "health": p_prev["health"],
                "request_limit": p_prev["request_limit"],
                "concurrency_limit": p_prev["concurrency_limit"],
                "sla_probe_paths": p_prev["sla_probe_paths"],
                "ui_paths": p_prev["ui_paths"],
                "baseline_reqs": [],
                "wo_order": ["WO-01"],
                "wo": {"WO-01": {"reqs": list(p_prev["req_order"]), "status": "ACCEPTED"}},
            },
            open(os.path.join(repo, "plan", "stage-1", "state.json"), "w", encoding="utf-8"),
        )

    os.makedirs(os.path.join(repo, "plan", f"stage-{stage}"), exist_ok=True)
    os.makedirs(os.path.join(repo, "review", f"stage-{stage}"), exist_ok=True)
    open(os.path.join(repo, "plan", f"stage-{stage}", "ledger.md"), "w", encoding="utf-8").write(ledger_text)
    open(os.path.join(repo, "plan", f"stage-{stage}", "wo.md"), "w", encoding="utf-8").write(wo_text)
    json.dump(
        {
            "schema": "df.plan/1.2",
            "stage": stage,
            "status": "OPEN",
            "interface": parsed["interface"],
            "health": parsed["health"],
            "request_limit": parsed["request_limit"],
            "concurrency_limit": parsed["concurrency_limit"],
            "sla_probe_paths": parsed["sla_probe_paths"],
            "ui_paths": parsed["ui_paths"],
            "baseline_reqs": [r for r in parsed["req_order"] if parsed["reqs"][r]["status"] == "BASELINE"],
            "changed_reqs": [r for r in parsed["req_order"] if parsed["reqs"][r]["status"] == "CHANGED"],
            "removed_reqs": [r for r in parsed["req_order"] if parsed["reqs"][r]["status"] == "REMOVED"],
            "wo_order": ["WO-01"],
            "wo": {"WO-01": {"reqs": [r for r in parsed["req_order"] if parsed["reqs"][r]["status"] != "REMOVED"], "status": "IN_PROGRESS"}},
            "last_accepted_sha": None,
            "stage_init_sha": None,
        },
        open(os.path.join(repo, "plan", f"stage-{stage}", "state.json"), "w", encoding="utf-8"),
    )
    json.dump(
        {"schema": "df.review/1.2", "stage": stage, "repairs_sent": 0, "cap": 6, "rejected": [], "signatures": {}, "verdicts": []},
        open(os.path.join(repo, "review", f"stage-{stage}", "state.json"), "w", encoding="utf-8"),
    )

    for rel, content in test_files.items():
        full = os.path.join(repo, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        open(full, "w", encoding="utf-8").write(content)

    subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.name", "operator"], check=True)
    subprocess.run(["git", "-C", repo, "config", "user.email", "operator@factory.local"], check=True)
    subprocess.run(["git", "-C", repo, "add", "."], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: setup"], check=True)
    init_sha = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

    # Update stage_init_sha in state.json
    st_p = os.path.join(repo, "plan", f"stage-{stage}", "state.json")
    st_doc = json.load(open(st_p, encoding="utf-8"))
    st_doc["stage_init_sha"] = init_sha
    json.dump(st_doc, open(st_p, "w", encoding="utf-8"))
    subprocess.run(["git", "-C", repo, "add", st_p], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: pin init sha"], check=True)

    # Commit candidate files (may include stage-1/ and stage-2/)
    for sdir, fmap in stage_files.items():
        for fn, content in fmap.items():
            full = os.path.join(repo, sdir, fn)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            open(full, "w", encoding="utf-8").write(content)
    subprocess.run(["git", "-C", repo, "add", "."], check=True)
    subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: cand"], check=True)
    cand_sha = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    return repo, state, allow, cand_sha


# ---------------------------------------------------------------------------
# T7-09 [D] R->G: Gate pb on blob_server -> REJECT, failed_step=sla_probe, status=FAIL, 2 runs, 0 leftover containers
# ---------------------------------------------------------------------------
def test_t7_09_gate_pb_blob_server_fails_sla_probe(tmp_path, monkeypatch):
    import subprocess
    import sys

    sys.path.insert(0, os.path.join(ROOT, "verification", "lib"))
    import gate_core

    blob_src = open(os.path.join(ROOT, "tests", "fixtures", "b2", "sla", "blob_server.py"), encoding="utf-8").read()
    dockerfile = (
        "FROM python:3.12-alpine\n"
        "WORKDIR /app\n"
        "COPY blob_server.py /app/blob_server.py\n"
        "RUN adduser -D app && mkdir -p /tmp/data && chown -R app:app /app /tmp/data\n"
        "USER app\n"
        "EXPOSE 8080\n"
        'CMD ["python3", "/app/blob_server.py", "8080", "/tmp/data/blob.db"]\n'
    )
    ledger = (
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: 1.0\nCONCURRENCY_LIMIT: 50\n"
        "SLA_PROBE_PATHS: /records, /records/7\n"
        'REQ-01 | NEW | Records API | GET /records 200 | "Records API"\n'
    )
    tests = {
        "verification/stage-1/test_records.py": (
            "import pytest\n\n"
            "@pytest.mark.req('REQ-01')\n"
            "def test_seed_and_read(http, base_url):\n"
            "    r = http.post(base_url + '/_seed?n=3000&size=400', timeout=10)\n"
            "    assert r.status_code == 201\n"
            "    g = http.get(base_url + '/records/7', timeout=10)\n"
            "    assert g.status_code == 200 and g.json()['id'] == '7'\n"
        )
    }
    repo, state, allow, cand_sha = _make_gate_repo(
        tmp_path,
        stage=1,
        ledger_text=ledger,
        wo_text="WO-01 | REQ-01 | records | green\n",
        stage_files={"stage-1": {"Dockerfile": dockerfile, "blob_server.py": blob_src}},
        test_files=tests,
    )
    monkeypatch.delenv("DF_SEAT", raising=False)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_BASE_IMAGES_FILE", allow)

    receipt = _run_gate_t7(repo, state, allow, 1, "WO-01", 1, cand_sha)
    assert receipt["verdict"] == "REJECT", receipt
    assert receipt["route"] == "REPAIR", receipt
    assert receipt["exit_codes"].get("sla_probe") == 1, receipt["exit_codes"]
    sla_m = receipt["metrics"].get("sla") or {}
    assert sla_m.get("status") == "FAIL", sla_m
    assert len(sla_m.get("runs") or []) == 2, sla_m
    assert any(fid.startswith("sla_probe::") for fid in receipt["metrics"].get("failing_ids") or []), receipt["metrics"]

    # 0 leftover darkfactory.run containers
    rem = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label=darkfactory.run={receipt['run_id']}"],
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert rem == "", f"leftover containers: {rem}"


# ---------------------------------------------------------------------------
# T7-10 [D] R->G: Gate pb on ref_server -> ACCEPT, metrics.sla.status=PASS, 1 run
# ---------------------------------------------------------------------------
def test_t7_10_gate_pb_ref_server_passes_sla_probe(tmp_path, monkeypatch):
    import sys

    sys.path.insert(0, os.path.join(ROOT, "verification", "lib"))
    import gate_core

    ref_src = open(os.path.join(ROOT, "tests", "fixtures", "b2", "sla", "ref_server.py"), encoding="utf-8").read()
    dockerfile = (
        "FROM python:3.12-alpine\n"
        "WORKDIR /app\n"
        "COPY ref_server.py /app/ref_server.py\n"
        "RUN adduser -D app && chown -R app:app /app\n"
        "USER app\n"
        "EXPOSE 8080\n"
        'CMD ["python3", "/app/ref_server.py", "8080"]\n'
    )
    ledger = (
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: 1.0\nCONCURRENCY_LIMIT: 50\n"
        "SLA_PROBE_PATHS: /records, /records/7\n"
        'REQ-01 | NEW | Records API | GET /records 200 | "Records API"\n'
    )
    tests = {
        "verification/stage-1/test_records.py": (
            "import pytest\n\n"
            "@pytest.mark.req('REQ-01')\n"
            "def test_seed_and_read(http, base_url):\n"
            "    r = http.post(base_url + '/_seed?n=3000&size=400', timeout=10)\n"
            "    assert r.status_code == 201 and r.json()['count'] == 3000\n"
            "    g = http.get(base_url + '/records/7', timeout=10)\n"
            "    assert g.status_code == 200 and g.json()['id'] == '7'\n"
            "    lst = http.get(base_url + '/records', timeout=10)\n"
            "    assert lst.status_code == 200 and len(lst.json()['items']) == 50\n"
        )
    }
    repo, state, allow, cand_sha = _make_gate_repo(
        tmp_path,
        stage=1,
        ledger_text=ledger,
        wo_text="WO-01 | REQ-01 | records | green\n",
        stage_files={"stage-1": {"Dockerfile": dockerfile, "ref_server.py": ref_src}},
        test_files=tests,
    )
    monkeypatch.delenv("DF_SEAT", raising=False)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_BASE_IMAGES_FILE", allow)

    receipt = _run_gate_t7(repo, state, allow, 1, "WO-01", 1, cand_sha)
    assert receipt["verdict"] == "ACCEPT", receipt
    sla_m = receipt["metrics"].get("sla") or {}
    assert sla_m.get("status") == "PASS", sla_m
    assert len(sla_m.get("runs") or []) == 1, sla_m


# ---------------------------------------------------------------------------
# T7-11 [D] R->G: SLA SKIPPED on REQUEST_LIMIT: none, INTERFACE: cli, and suite failure
# ---------------------------------------------------------------------------
def test_t7_11_sla_probe_skipped_on_none_cli_and_suite_fail(tmp_path, monkeypatch):
    import sys

    sys.path.insert(0, os.path.join(ROOT, "verification", "lib"))
    import gate_core

    ref_src = open(os.path.join(ROOT, "tests", "fixtures", "b2", "sla", "ref_server.py"), encoding="utf-8").read()
    http_df = (
        "FROM python:3.12-alpine\nWORKDIR /app\nCOPY ref_server.py /app/ref_server.py\n"
        "RUN adduser -D app && chown -R app:app /app\nUSER app\nEXPOSE 8080\n"
        'CMD ["python3", "/app/ref_server.py", "8080"]\n'
    )
    monkeypatch.delenv("DF_SEAT", raising=False)

    # (a) REQUEST_LIMIT: none -> SKIPPED (no_request_limit)
    r1, s1, a1, c1 = _make_gate_repo(
        tmp_path / "case_none",
        stage=1,
        ledger_text='INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | ok | ok | "ok"\n',
        wo_text="WO-01 | REQ-01 | ok | green\n",
        stage_files={"stage-1": {"Dockerfile": http_df, "ref_server.py": ref_src}},
        test_files={"verification/stage-1/test_ok.py": "import pytest\n@pytest.mark.req('REQ-01')\ndef test_ok(http, base_url):\n    r = http.get(base_url + '/records')\n    assert r.status_code == 200 and 'count' in r.json()\n"},
    )
    monkeypatch.setenv("DF_STATE", s1)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(s1, "none"))
    monkeypatch.setenv("DF_BASE_IMAGES_FILE", a1)
    rec1 = _run_gate_t7(r1, s1, a1, 1, "WO-01", 1, c1)
    assert rec1["metrics"]["sla"]["status"] == "SKIPPED"
    assert rec1["metrics"]["sla"]["skip_reason"] == "no_request_limit"

    # (b) INTERFACE: cli -> SKIPPED (non_http_interface)
    cli_df = (
        "FROM python:3.12-alpine\nWORKDIR /app\n"
        "RUN printf '#!/usr/bin/env python3\\nimport sys\\nprint(\"v1\" if \"--version\" in sys.argv else \"ok-42\")\\n' > /app/tool.py && chmod +x /app/tool.py && adduser -D app\n"
        'USER app\nENTRYPOINT ["python3", "/app/tool.py"]\n'
    )
    r2, s2, a2, c2 = _make_gate_repo(
        tmp_path / "case_cli",
        stage=1,
        ledger_text='INTERFACE: cli\nHEALTH: --version\nREQUEST_LIMIT: 1.0\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | cli | cli | "cli"\n',
        wo_text="WO-01 | REQ-01 | cli | green\n",
        stage_files={"stage-1": {"Dockerfile": cli_df}},
        test_files={"verification/stage-1/test_cli.py": "import pytest\n@pytest.mark.req('REQ-01')\ndef test_cli(run_cli):\n    rc, out, _ = run_cli([])\n    assert rc == 0 and 'ok-42' in out\n"},
    )
    monkeypatch.setenv("DF_STATE", s2)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(s2, "none"))
    monkeypatch.setenv("DF_BASE_IMAGES_FILE", a2)
    rec2 = _run_gate_t7(r2, s2, a2, 1, "WO-01", 1, c2)
    assert rec2["metrics"]["sla"]["status"] == "SKIPPED"
    assert rec2["metrics"]["sla"]["skip_reason"] == "non_http_interface"

    # (c) Suite fails -> SKIPPED (suite_failed)
    r3, s3, a3, c3 = _make_gate_repo(
        tmp_path / "case_fail",
        stage=1,
        ledger_text='INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: 1.0\nCONCURRENCY_LIMIT: 10\nSLA_PROBE_PATHS: /records\nREQ-01 | NEW | ok | ok | "ok"\n',
        wo_text="WO-01 | REQ-01 | ok | green\n",
        stage_files={"stage-1": {"Dockerfile": http_df, "ref_server.py": ref_src}},
        test_files={"verification/stage-1/test_fail.py": "import pytest\n@pytest.mark.req('REQ-01')\ndef test_fail(http, base_url):\n    r = http.get(base_url + '/records')\n    assert r.status_code == 999\n"},
    )
    monkeypatch.setenv("DF_STATE", s3)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(s3, "none"))
    monkeypatch.setenv("DF_BASE_IMAGES_FILE", a3)
    rec3 = _run_gate_t7(r3, s3, a3, 1, "WO-01", 1, c3)
    assert rec3["verdict"] == "REJECT"
    assert rec3["metrics"]["sla"]["status"] == "SKIPPED"
    assert rec3["metrics"]["sla"]["skip_reason"] == "suite_failed"


# ---------------------------------------------------------------------------
# T7-12 [D] R->G: faultproxy p99 overhead vs direct (50 concurrent x 4) <= 20 ms
# ---------------------------------------------------------------------------
def test_t7_12_faultproxy_p99_overhead_le_20ms(tmp_path):
    import json
    import math
    import shutil
    import subprocess
    import time

    def _pct(vals, q):
        v = sorted(vals)
        return v[max(0, math.ceil(q * len(v)) - 1)] if v else 0.0

    run_id = f"t7-12-{os.getpid()}"
    net = f"df-net-{run_id}"
    cand = f"df-cand-{run_id}"
    proxy = f"df-proxy-{run_id}"
    stats_dir = str(tmp_path / "stats")
    os.makedirs(stats_dir)
    os.chmod(stats_dir, 0o777)
    ref_py = os.path.join(ROOT, "tests", "fixtures", "b2", "sla", "ref_server.py")
    proxy_py = os.path.join(ROOT, "verification", "lib", "faultproxy", "proxy.py")
    probe_py = os.path.join(ROOT, "verification", "lib", "sla_probe.py")

    try:
        subprocess.run(["docker", "network", "create", "--internal", "--label", f"darkfactory.run={run_id}", net], check=True, capture_output=True)
        subprocess.run([
            "docker", "run", "-d", "--name", cand, "--label", f"darkfactory.run={run_id}",
            "--network", net, "--network-alias", "cand",
            "-v", f"{ref_py}:/app/ref_server.py:ro",
            "python:3.12-alpine", "python3", "/app/ref_server.py", "8080",
        ], check=True, capture_output=True)
        subprocess.run([
            "docker", "run", "-d", "--name", proxy, "--label", f"darkfactory.run={run_id}",
            "--network", net, "--network-alias", "sut",
            "-v", f"{stats_dir}:/df-stats",
            "-v", f"{proxy_py}:/proxy.py:ro",
            "-e", "UPSTREAM_URL=http://cand:8080",
            "-e", "PROXY_MODE=pass",
            "-e", "PROXY_INTERFACE=http",
            "-e", "HEALTH_PATH=/health",
            "-e", "MUTANT_SEED=t712",
            "-e", "STATS_PATH=/df-stats/proxy.json",
            "-e", "PORT=8080",
            "df-faultproxy:v1",
        ], check=True, capture_output=True)
        time.sleep(1.2)
        subprocess.run([
            "docker", "run", "--rm", "--label", f"darkfactory.run={run_id}", "--network", net,
            "python:3.12-alpine", "python3", "-c",
            "import urllib.request; urllib.request.urlopen(urllib.request.Request('http://cand:8080/_seed?n=3000&size=400', method='POST')).read()",
        ], check=True, capture_output=True)

        out_dir = str(tmp_path / "out")
        os.makedirs(out_dir)
        os.chmod(out_dir, 0o777)
        p99 = {}
        for label, target in (("direct", "http://cand:8080"), ("proxy", "http://sut:8080")):
            subprocess.run([
                "docker", "run", "--rm", "--label", f"darkfactory.run={run_id}", "--network", net,
                "-v", f"{probe_py}:/app/sla_probe.py:ro",
                "-v", f"{out_dir}:/df-out",
                "python:3.12-alpine", "python3", "/app/sla_probe.py",
                target, "1.0", "50", f"/df-out/{label}.json", "/records", "/records/7",
            ], check=True, capture_output=True)
            doc = json.load(open(os.path.join(out_dir, f"{label}.json"), encoding="utf-8"))
            assert doc["runs"] and doc["runs"][0]["errors"] == 0, doc
            p99[label] = float(doc["runs"][0]["p99"]) * 1000.0
        overhead_ms = p99["proxy"] - p99["direct"]
        assert overhead_ms <= 20.0, f"faultproxy p99 overhead {overhead_ms:.2f} ms > 20 ms (direct={p99['direct']:.2f}, proxy={p99['proxy']:.2f})"
    finally:
        for c in (proxy, cand):
            subprocess.run(["docker", "rm", "-f", c], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["docker", "network", "rm", net], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------------------
# T7-12b [D] R->G: flush handshake guarantees request < 50 ms before stats read is counted
# ---------------------------------------------------------------------------
def test_t7_12b_faultproxy_flush_handshake_counts_last_50ms_request(tmp_path):
    import json
    import subprocess
    import time

    run_id = f"t7-12b-{os.getpid()}"
    net = f"df-net-{run_id}"
    cand = f"df-cand-{run_id}"
    proxy = f"df-proxy-{run_id}"
    stats_dir = str(tmp_path / "stats")
    os.makedirs(stats_dir)
    os.chmod(stats_dir, 0o777)
    ref_py = os.path.join(ROOT, "tests", "fixtures", "b2", "sla", "ref_server.py")
    proxy_py = os.path.join(ROOT, "verification", "lib", "faultproxy", "proxy.py")

    try:
        subprocess.run(["docker", "network", "create", "--internal", "--label", f"darkfactory.run={run_id}", net], check=True, capture_output=True)
        subprocess.run([
            "docker", "run", "-d", "--name", cand, "--label", f"darkfactory.run={run_id}",
            "--network", net, "--network-alias", "cand",
            "-v", f"{ref_py}:/app/ref_server.py:ro",
            "python:3.12-alpine", "python3", "/app/ref_server.py", "8080",
        ], check=True, capture_output=True)
        # Set STATS_FLUSH_INTERVAL_S=60 so ONLY the explicit /__df_flush handshake can flush within 50ms!
        subprocess.run([
            "docker", "run", "-d", "--name", proxy, "--label", f"darkfactory.run={run_id}",
            "--network", net, "--network-alias", "sut",
            "-v", f"{stats_dir}:/df-stats",
            "-v", f"{proxy_py}:/proxy.py:ro",
            "-e", "UPSTREAM_URL=http://cand:8080",
            "-e", "PROXY_MODE=pass",
            "-e", "PROXY_INTERFACE=http",
            "-e", "HEALTH_PATH=/health",
            "-e", "MUTANT_SEED=t712b",
            "-e", "STATS_PATH=/df-stats/proxy.json",
            "-e", "STATS_FLUSH_INTERVAL_S=60",
            "-e", "PORT=8080",
            "df-faultproxy:v1",
        ], check=True, capture_output=True)
        time.sleep(1.0)
        # Send 1 request and immediately (< 50 ms) call /__df_flush
        p = subprocess.run([
            "docker", "run", "--rm", "--label", f"darkfactory.run={run_id}", "--network", net,
            "python:3.12-alpine", "python3", "-c",
            "import urllib.request; "
            "req=urllib.request.Request('http://sut:8080/records', headers={'X-DF-Test-Id':'test_last_50ms'}); "
            "assert urllib.request.urlopen(req).status==200; "
            "r=urllib.request.urlopen('http://sut:8080/__df_flush'); assert r.status==204",
        ], capture_output=True, text=True)
        assert p.returncode == 0, p.stdout + p.stderr
        st = json.load(open(os.path.join(stats_dir, "proxy.json"), encoding="utf-8"))
        assert st["requests_seen"] == 1, st
        assert st["by_test"].get("test_last_50ms") == 1, st
    finally:
        for c in (proxy, cand):
            subprocess.run(["docker", "rm", "-f", c], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["docker", "network", "rm", net], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------------------
# T7-13b [D] R->G: Live multi-path UI audit (2 paths -> 2 pages + 4 JPEG previews)
# ---------------------------------------------------------------------------
def test_t7_13b_live_ui_audit_two_paths_four_previews(tmp_path, monkeypatch):
    import json
    import sys

    sys.path.insert(0, os.path.join(ROOT, "verification", "lib"))
    import gate_core

    srv_py = (
        "from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def do_GET(self):\n"
        "        if self.path == '/health':\n"
        "            b = b'ok'; ct = 'text/plain'\n"
        "        elif self.path in ('/', '/console'):\n"
        "            title = 'Home' if self.path == '/' else 'Console'\n"
        "            b = f'<!doctype html><html><head><meta name=\"viewport\" content=\"width=device-width\"><title>{title}</title></head><body><h1>{title}</h1><button>Go</button></body></html>'.encode()\n"
        "            ct = 'text/html; charset=utf-8'\n"
        "        else:\n"
        "            self.send_response(404); self.end_headers(); return\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', ct)\n"
        "        self.send_header('Content-Security-Policy', \"default-src 'self'\")\n"
        "        self.send_header('X-Content-Type-Options', 'nosniff')\n"
        "        self.send_header('Content-Length', str(len(b)))\n"
        "        self.end_headers(); self.wfile.write(b)\n"
        "ThreadingHTTPServer(('0.0.0.0', 8080), H).serve_forever()\n"
    )
    dockerfile = (
        "FROM python:3.12-alpine\nWORKDIR /app\nCOPY srv.py /app/srv.py\n"
        "RUN adduser -D app && chown -R app:app /app\nUSER app\nEXPOSE 8080\n"
        'CMD ["python3", "/app/srv.py"]\n'
    )
    ledger = (
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n"
        "UI_PATHS: /, /console\n"
        'REQ-01 | NEW | UI pages | GET / and /console | "UI"\n'
    )
    tests = {
        "verification/stage-1/test_ui.py": (
            "import pytest\n@pytest.mark.req('REQ-01')\ndef test_pages(http, base_url):\n"
            "    r1 = http.get(base_url + '/')\n"
            "    assert r1.status_code == 200 and '<h1>Home</h1>' in r1.text\n"
            "    r2 = http.get(base_url + '/console')\n"
            "    assert r2.status_code == 200 and '<h1>Console</h1>' in r2.text\n"
        )
    }
    repo, state, allow, cand_sha = _make_gate_repo(
        tmp_path,
        stage=1,
        ledger_text=ledger,
        wo_text="WO-01 | REQ-01 | ui | green\n",
        stage_files={"stage-1": {"Dockerfile": dockerfile, "srv.py": srv_py}},
        test_files=tests,
    )
    monkeypatch.delenv("DF_SEAT", raising=False)
    monkeypatch.setenv("DF_STATE", state)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state, "none"))
    monkeypatch.setenv("DF_BASE_IMAGES_FILE", allow)

    receipt = _run_gate_t7(repo, state, allow, 1, "WO-01", 1, cand_sha)
    assert receipt["verdict"] == "ACCEPT", receipt
    audit_path = os.path.join(repo, "review", "stage-1", "ui-audit.json")
    audit = json.load(open(audit_path, encoding="utf-8"))
    assert len(audit.get("pages") or []) == 2, audit
    assert [p["path"] for p in audit["pages"]] == ["/", "/console"]
    for pname in ("ui-preview.jpg", "ui-preview-mobile.jpg", "ui-preview-1.jpg", "ui-preview-1-mobile.jpg"):
        pfull = os.path.join(repo, "review", "stage-1", pname)
        assert os.path.isfile(pfull) and os.path.getsize(pfull) > 500, pname


# ---------------------------------------------------------------------------
# T7-14 [D] R->G: Stage 2 previous_base_url container (built from candidate stage-1/); broken prev -> INFRA
# ---------------------------------------------------------------------------
def test_t7_14_stage2_previous_base_url_and_prev_build_infra(tmp_path, monkeypatch):
    import sys

    sys.path.insert(0, os.path.join(ROOT, "verification", "lib"))
    import gate_core

    ref_src = open(os.path.join(ROOT, "tests", "fixtures", "b2", "sla", "ref_server.py"), encoding="utf-8").read()
    good_df = (
        "FROM python:3.12-alpine\nWORKDIR /app\nCOPY ref_server.py /app/ref_server.py\n"
        "RUN adduser -D app && chown -R app:app /app\nUSER app\nEXPOSE 8080\n"
        'CMD ["python3", "/app/ref_server.py", "8080"]\n'
    )
    prev_ledger = 'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | ok | ok | "ok"\n'
    s2_ledger = (
        "INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n"
        'REQ-01 | BASELINE | ok | ok | "ok"\n'
        'REQ-02 | NEW | upgrade | upgrade | "upgrade"\n'
    )
    tests = {
        "verification/stage-1/test_s1.py": (
            "import pytest\n@pytest.mark.req('REQ-01')\ndef test_s1(http, base_url):\n"
            "    r = http.get(base_url + '/records')\n"
            "    assert r.status_code == 200\n"
            "    data = r.json()\n"
            "    assert data.get('count') == 0 and data.get('items') == []\n"
        ),
        "verification/stage-2/test_upgrade.py": (
            "import pytest\n@pytest.mark.req('REQ-02')\ndef test_prev_health(http, base_url, previous_base_url):\n"
            "    assert previous_base_url == 'http://prev:8080'\n"
            "    r_prev = http.get(previous_base_url + '/health')\n"
            "    assert r_prev.status_code == 200 and r_prev.json()['status'] == 'ok'\n"
            "    r_cur = http.get(base_url + '/records')\n"
            "    assert r_cur.status_code == 200 and 'count' in r_cur.json()\n"
        ),
    }

    # (a) Valid stage-1 + stage-2 -> ACCEPT (upgrade test hits prev:8080/health; mutants exclude @upgrade!)
    repo1, state1, allow1, cand1 = _make_gate_repo(
        tmp_path / "good_s2",
        stage=2,
        prev_ledger=prev_ledger,
        ledger_text=s2_ledger,
        wo_text="WO-01 | REQ-02 | upgrade | green\n",
        stage_files={
            "stage-1": {"Dockerfile": good_df, "ref_server.py": ref_src},
            "stage-2": {"Dockerfile": good_df, "ref_server.py": ref_src},
        },
        test_files=tests,
    )
    monkeypatch.delenv("DF_SEAT", raising=False)
    monkeypatch.setenv("DF_STATE", state1)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state1, "none"))
    monkeypatch.setenv("DF_BASE_IMAGES_FILE", allow1)
    rec1 = _run_gate_t7(repo1, state1, allow1, 2, "WO-01", 1, cand1)
    assert rec1["verdict"] == "ACCEPT", rec1

    # (b) Broken stage-1/Dockerfile in stage 2 -> receipt verdict INFRA (NOT builder REJECT)
    bad_df = "FROM python:3.12-alpine\nRUN false\n"
    repo2, state2, allow2, cand2 = _make_gate_repo(
        tmp_path / "bad_prev",
        stage=2,
        prev_ledger=prev_ledger,
        ledger_text=s2_ledger,
        wo_text="WO-01 | REQ-02 | upgrade | green\n",
        stage_files={
            "stage-1": {"Dockerfile": bad_df},
            "stage-2": {"Dockerfile": good_df, "ref_server.py": ref_src},
        },
        test_files=tests,
    )
    monkeypatch.setenv("DF_STATE", state2)
    monkeypatch.setenv("DF_MANIFEST", os.path.join(state2, "none"))
    monkeypatch.setenv("DF_BASE_IMAGES_FILE", allow2)
    rec2 = _run_gate_t7(repo2, state2, allow2, 2, "WO-01", 1, cand2)
    assert rec2["verdict"] == "INFRA", rec2
    assert rec2["reason"] == "INFRA", rec2
