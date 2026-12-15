"""V1.3.7 Batch 4 Commit 1 (T16): strict readiness, F1 airgap env scrub, release-check diagnostics & hook guard.

Contract: 27-b4-acceptance-spec.md §3 K16.1-K16.9 & §4 (12 items: 10 R->G, 2 G->G).
"""
from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import os
import stat
import subprocess
import sys
import threading

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))
sys.path.insert(0, os.path.join(REPO_ROOT, "verification", "lib"))

from dfref import gitops  # noqa: E402
from dfturn import secretscan  # noqa: E402
from dfturn.protocol import format_message  # noqa: E402
from fixtures.b4 import health_oracle, release_summary_oracle  # noqa: E402
from test_topology_d import _env, _preturn, _setup_repo, _write  # noqa: E402


def _make_fake_docker_for_airgap(bin_dir: str, log_path: str, stdin_path: str) -> str:
    path = os.path.join(bin_dir, "docker")
    script = (
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"log_path = {log_path!r}\n"
        f"stdin_path = {stdin_path!r}\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['image', 'inspect']:\n"
        "    print('')\n"
        "    sys.exit(0)\n"
        "if args[:1] == ['run'] and '--rm' in args and 'python3' in args:\n"
        "    data = sys.stdin.buffer.read()\n"
        "    open(stdin_path, 'wb').write(data)\n"
        "with open(log_path, 'a', encoding='utf-8') as f:\n"
        "    f.write(json.dumps({'args': args, 'env': dict(os.environ)}) + '\\n')\n"
        "sys.exit(0)\n"
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(script)
    os.chmod(path, 0o755)
    return path


def _make_fake_docker_simple(bin_dir: str) -> str:
    path = os.path.join(bin_dir, "docker")
    with open(path, "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\nexit 0\n")
    os.chmod(path, 0o755)
    return path


def _make_fake_kickoff_t16(tmp_path, track: str = "demo"):
    pkg = tmp_path / "kickoff-t16"
    (pkg / "harness").mkdir(parents=True)
    spec_dir = pkg / "challenges" / track / "spec"
    test_dir = pkg / "challenges" / track / "test"
    spec_dir.mkdir(parents=True)
    test_dir.mkdir(parents=True)
    spec_file = spec_dir / "stage-2.md"
    spec_file.write_text("# Stage 2 spec\n", encoding="utf-8")
    (pkg / "harness" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "harness" / "cli.py").write_text("# mock\n", encoding="utf-8")
    (pkg / "harness" / "__main__.py").write_text(
        "import json, os, sys\n"
        "args = sys.argv[1:]\n"
        "out = args[args.index('--out') + 1]\n"
        "os.makedirs(out)\n"
        "cfg = json.load(open('scenario.json', encoding='utf-8'))\n"
        "for name, val in (cfg.get('files') or {}).items():\n"
        "    open(os.path.join(out, name), 'w', encoding='utf-8').write(val)\n"
        "for name, target in (cfg.get('symlinks') or {}).items():\n"
        "    os.symlink(target, os.path.join(out, name))\n"
        "if cfg.get('report') is not None:\n"
        "    open(os.path.join(out, 'report.json'), 'w', encoding='utf-8').write(json.dumps(cfg['report']))\n"
        "sys.exit(int(cfg.get('rc', 0)))\n",
        encoding="utf-8",
    )
    return pkg, spec_file


def _seed_stage(repo: str, stage: int, spec_path: str) -> str:
    st = {
        "schema": "df.plan/1",
        "stage": stage,
        "status": "OPEN",
        "current": "CRAFT",
        "wo_order": ["WO-01"],
        "wo": {"WO-01": {"reqs": ["REQ-01"], "status": "ACCEPTED", "restore": "keep", "accepted_sha": "a" * 40}},
        "dispatch_source": {"path": str(spec_path), "bytes": 15, "sha256": "0" * 64},
    }
    _write(repo, f"plan/stage-{stage}/state.json", json.dumps(st, indent=2) + "\n")
    _write(
        repo,
        f"plan/stage-{stage}/ledger.md",
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\n'
        'REQ-01 | NEW | ok | ok | "ok"\n',
    )
    _write(repo, f"plan/stage-{stage}/wo.md", f"WO-01 | REQ-01 | ok | stage-{stage}/app.py\n")
    _write(repo, f"stage-{stage}/Dockerfile", "FROM python:3.12-alpine\n")
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", f"OPERATOR: seed stage {stage}"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )
    return subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def _run_rel(repo: str, state: str, cfg: str, fake_bin: str, stage: int) -> subprocess.CompletedProcess:
    env = _env(repo, state, cfg, "craft-reviewer", {
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "DF_HARNESS_PYTHON": sys.executable,
    })
    return subprocess.run(
        [sys.executable, "-B", os.path.join(repo, "bin", "release-check"), str(stage)],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )


def test_t16_01_health_probe_ready_24_vectors():
    """T16-01 (R->G): health_probe.ready matches all 24 vectors in health_oracle."""
    import health_probe  # imported inside test for clean R->G

    for vid, status, body, strict, exp in health_oracle.VECTORS:
        got = health_probe.ready(status, body, strict)
        assert got is exp, f"{vid}: ready({status}, {body!r}, {strict}) -> {got!r}, expected {exp!r}"


def test_t16_02_airgap_phase_a_default_no_strict_and_candidate_args(tmp_path):
    """T16-02 (G->G): airgap.sh phase-a without flag omits PROBE_STRICT and keeps candidate docker args."""
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    log_path = str(tmp_path / "docker.jsonl")
    stdin_path = str(tmp_path / "stdin.bin")
    _make_fake_docker_for_airgap(str(fake_bin), log_path, stdin_path)

    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env.pop("DF_HEALTH_REQUIRE_STATUS_OK", None)

    p = subprocess.run(
        [os.path.join(REPO_ROOT, "bin", "lib", "airgap.sh"), "phase-a", "myimg:1", "http", "/health", "r1", "5"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    calls = [json.loads(ln) for ln in open(log_path, encoding="utf-8").read().splitlines() if ln.strip()]
    cand_calls = [c["args"] for c in calls if c["args"][:2] == ["run", "-d"]]
    probe_calls = [c["args"] for c in calls if c["args"][:2] == ["run", "--rm"]]
    assert len(cand_calls) == 1
    assert len(probe_calls) == 1
    cand = cand_calls[0]
    for pair in (("--network", "none"), ("--cpus", "2"), ("--memory", "2g"), ("--user", "65532:65532"), ("-e", "PORT=8080")):
        assert any(cand[i] == pair[0] and cand[i + 1] == pair[1] for i in range(len(cand) - 1)), f"missing {pair} in {cand}"
    probe = probe_calls[0]
    assert not any("PROBE_STRICT" in a for a in probe), f"unexpected PROBE_STRICT in {probe}"


def test_t16_03_airgap_strict_flag_stdin_and_local_loopback_probe(tmp_path):
    """T16-03 (R->G): DF_HEALTH_REQUIRE_STATUS_OK=1 passes PROBE_STRICT=1 and feeds health_probe.py on stdin."""
    probe_file = os.path.join(REPO_ROOT, "bin", "lib", "health_probe.py")
    assert os.path.isfile(probe_file), "bin/lib/health_probe.py missing"

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    log_path = str(tmp_path / "docker.jsonl")
    stdin_path = str(tmp_path / "stdin.bin")
    _make_fake_docker_for_airgap(str(fake_bin), log_path, stdin_path)

    env = dict(os.environ)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env["DF_HEALTH_REQUIRE_STATUS_OK"] = "1"

    p = subprocess.run(
        [os.path.join(REPO_ROOT, "bin", "lib", "airgap.sh"), "phase-a", "myimg:1", "http", "/health", "r2", "5"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    calls = [json.loads(ln) for ln in open(log_path, encoding="utf-8").read().splitlines() if ln.strip()]
    probe_calls = [c["args"] for c in calls if c["args"][:2] == ["run", "--rm"]]
    assert len(probe_calls) == 1
    probe = probe_calls[0]
    assert any(probe[i] == "-e" and probe[i + 1] == "PROBE_STRICT=1" for i in range(len(probe) - 1)), probe
    assert open(stdin_path, "rb").read() == open(probe_file, "rb").read()

    # Run health_probe.py directly against local loopback server for b"ok" vs {"status":"ok"}
    resp_holder = {"status": 200, "body": b"ok BODY_CANARY_NEVER_ECHO"}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = resp_holder["body"]
            self.send_response(resp_holder["status"])
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base_probe_env = {
            "PATH": os.environ.get("PATH", ""),
            "PROBE_HOST": "127.0.0.1",
            "PROBE_PORT": str(port),
            "PROBE_HEALTH": "/health",
            "PROBE_TIMEOUT": "0.6",
        }
        # 1. b"ok" with strict=1 -> FAIL with fixed reason and no body leak
        r1 = subprocess.run(
            [sys.executable, "-B", probe_file],
            env={**base_probe_env, "PROBE_STRICT": "1"},
            capture_output=True,
            text=True,
        )
        assert r1.returncode == 1, r1.stdout + r1.stderr
        assert 'http 200 without {"status": "ok"}' in r1.stderr
        assert "BODY_CANARY_NEVER_ECHO" not in (r1.stdout + r1.stderr)

        # 2. b"ok" with strict=0 -> PASS
        r2 = subprocess.run(
            [sys.executable, "-B", probe_file],
            env={**base_probe_env, "PROBE_STRICT": "0"},
            capture_output=True,
            text=True,
        )
        assert r2.returncode == 0, r2.stdout + r2.stderr

        # 3. {"status":"ok"} with strict=1 -> PASS
        resp_holder["body"] = b'{"status": "ok"}'
        r3 = subprocess.run(
            [sys.executable, "-B", probe_file],
            env={**base_probe_env, "PROBE_STRICT": "1"},
            capture_output=True,
            text=True,
        )
        assert r3.returncode == 0, r3.stdout + r3.stderr
    finally:
        srv.shutdown()
        srv.server_close()


def test_t16_04_childenv_airgap_env_and_config_template():
    """T16-04 (R->G): childenv.airgap_env enforces config truthiness and host/config.json matches config_b4 T16."""
    ce_path = os.path.join(REPO_ROOT, "bin", "lib", "dfref", "childenv.py")
    assert os.path.isfile(ce_path), "bin/lib/dfref/childenv.py missing"
    ce_spec = importlib.util.spec_from_file_location("dfref_childenv_t16", ce_path)
    childenv = importlib.util.module_from_spec(ce_spec)
    ce_spec.loader.exec_module(childenv)

    base = {"PATH": "/usr/bin", "DF_HEALTH_REQUIRE_STATUS_OK": "1"}
    e_true = childenv.airgap_env(base, {"health_require_status_ok": True})
    assert e_true.get("DF_HEALTH_REQUIRE_STATUS_OK") == "1"

    e_false = childenv.airgap_env(base, {"health_require_status_ok": False})
    assert "DF_HEALTH_REQUIRE_STATUS_OK" not in e_false

    e_absent = childenv.airgap_env(base, {})
    assert "DF_HEALTH_REQUIRE_STATUS_OK" not in e_absent

    e_str = childenv.airgap_env(base, {"health_require_status_ok": "true"})
    assert "DF_HEALTH_REQUIRE_STATUS_OK" not in e_str

    cfg_b4 = json.loads(open(os.path.join(REPO_ROOT, "tests", "fixtures", "b4", "config_b4.json"), encoding="utf-8").read())
    host_cfg = json.loads(open(os.path.join(REPO_ROOT, "host", "config.json"), encoding="utf-8").read())
    for k, v in cfg_b4["T16"].items():
        assert host_cfg.get(k) is v, f"host/config.json[{k!r}]={host_cfg.get(k)!r} != {v!r}"


def test_t16_05_f1_airgap_env_canary_scrub(tmp_path, monkeypatch):
    """T16-05 (R->G): bin/preflight and gate_core._allow_build_net_env scrub secret names & OPENCODE_SERVER_PASSWORD."""
    canaries = {
        "BAND_API_KEY": "canary-band-secret-111",
        "OPENROUTER_API_KEY": "canary-or-secret-222",
        "OPENCODE_SERVER_PASSWORD": "canary-oc-pw-333",
        "DF_CANARY_TOKEN": "canary-tok-444",
    }
    import gate_core

    cfg_file = tmp_path / "cfg.json"
    cfg_file.write_text(json.dumps({"health_require_status_ok": True, "allow_build_net": False}), encoding="utf-8")
    for k, v in canaries.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DF_CONFIG", str(cfg_file))

    gc_env = gate_core._allow_build_net_env()
    for k, v in canaries.items():
        assert k not in gc_env, f"gate_core leaked key {k}"
        assert v not in gc_env.values(), f"gate_core leaked value of {k}"
    assert gc_env.get("DF_HEALTH_REQUIRE_STATUS_OK") == "1"

    # Also verify bin/preflight end-to-end with fake docker logging received env
    repo, state, cfg = _setup_repo(tmp_path)
    _write(repo, "stage-1/Dockerfile", "FROM python:3.12-alpine\nCMD [\"true\"]\n")
    _write(repo, "stage-1/app.py", "print('ok')\n")
    _write(
        repo,
        "plan/stage-1/ledger.md",
        'INTERFACE: http\nHEALTH: /health\nREQUEST_LIMIT: none\nCONCURRENCY_LIMIT: none\nREQ-01 | NEW | a | b | "c"\n',
    )
    _write(repo, "plan/stage-1/state.json", json.dumps({"schema": "df.plan/1", "stage": 1, "status": "OPEN"}))
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed preflight"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator")),
    )
    base_img_file = tmp_path / "base-images.txt"
    base_img_file.write_text("python:3.12-alpine\n", encoding="utf-8")

    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    log_path = str(tmp_path / "preflight_docker.jsonl")
    stdin_path = str(tmp_path / "preflight_stdin.bin")
    _make_fake_docker_for_airgap(str(fake_bin), log_path, stdin_path)

    pf_env = _env(repo, state, cfg, "core-builder", {
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "DF_BASE_IMAGES_FILE": str(base_img_file),
        "DF_STAGE": "1",
        **canaries,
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
    assert calls, "expected fake docker invocations from bin/preflight"
    for c in calls:
        for k, v in canaries.items():
            assert k not in c["env"], f"bin/preflight leaked {k} to {c['args']}"
            assert v not in c["env"].values(), f"bin/preflight leaked value of {k}"


def test_t16_06_release_check_startup_code_12_vectors_no_line2_leak(tmp_path):
    """T16-06 (R->G): startup_code matches all 12 STARTUP_VECTORS and never leaks line 2 of startup.log."""
    repo, state, cfg = _setup_repo(tmp_path)
    pkg, spec_file = _make_fake_kickoff_t16(tmp_path)
    _seed_stage(repo, 2, str(spec_file))
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    _make_fake_docker_simple(str(fake_bin))

    for vid, st_val, raw_startup, exp in release_summary_oracle.STARTUP_VECTORS:
        canary = f"LINE2_CANARY_{vid}_DO_NOT_LEAK"
        first_line = (raw_startup or "").split("\n", 1)[0]
        rest = (raw_startup or "").split("\n", 1)[1] if "\n" in (raw_startup or "") else ""
        startup_body = first_line + "\n" + canary + ("\n" + rest if rest else "\n")
        report = {
            "track": "demo",
            "stages": {},
            "highest_contiguous": 0,
            "claimed_stage": None,
            "overshoot": None,
        }
        if st_val is not None:
            report["state"] = st_val
        (pkg / "scenario.json").write_text(
            json.dumps({"report": report, "files": {"startup.log": startup_body}, "rc": 1}),
            encoding="utf-8",
        )
        p = _run_rel(repo, state, cfg, str(fake_bin), 2)
        assert p.returncode == 0, f"{vid}: {p.stdout + p.stderr}"
        rec = json.loads(open(os.path.join(state, "receipts", "2-release-check.json"), encoding="utf-8").read())
        repo_rec_text = open(os.path.join(repo, "review", "stage-2", "release-check.json"), encoding="utf-8").read()
        if exp is None:
            assert "startup_code" not in rec, f"{vid}: unexpected startup_code={rec.get('startup_code')}"
            assert "STARTUP:" not in p.stdout, f"{vid}: unexpected STARTUP line"
        else:
            assert rec.get("startup_code") == exp, f"{vid}: got {rec.get('startup_code')!r}, want {exp!r}"
            assert f"STARTUP: {exp}" in p.stdout.splitlines(), f"{vid}: missing STARTUP: {exp} in {p.stdout!r}"
        assert canary not in p.stdout
        assert canary not in repo_rec_text
        sidecar = os.path.join(state, "receipts", "2-release-failures.json")
        if os.path.exists(sidecar):
            assert canary not in open(sidecar, encoding="utf-8").read()


def test_t16_07_release_check_fail_sidecar_receipt_stdout_and_stage3_isolation(tmp_path):
    """T16-07 (R->G): FAIL writes 0600 sidecar, count/sha on receipts (no node-ids), stdout block last, 0 stage-3 leaks."""
    from dfturn import releasesummary  # imported inside test for clean R->G

    # Oracle parity on all 15 EXTRACT_VECTORS
    for vid, logs, stage_n, status, exp in release_summary_oracle.EXTRACT_VECTORS:
        got = releasesummary.extract(logs, stage_n, status)
        assert got == exp, f"{vid}: {got!r} != {exp!r}"

    repo, state, cfg = _setup_repo(tmp_path)
    pkg, spec_file = _make_fake_kickoff_t16(tmp_path)
    _seed_stage(repo, 2, str(spec_file))
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    _make_fake_docker_simple(str(fake_bin))

    logs = release_summary_oracle.EXTRACT_VECTORS[0][1]  # E01: stage-1.log, stage-2.log, stage-3.log (NEXT_STAGE_CANARY)
    exp_lines = release_summary_oracle.extract(logs, 2, "FAIL")
    exp_sha = hashlib.sha256("\n".join(exp_lines).encode("utf-8")).hexdigest()
    exp_blk = release_summary_oracle.stdout_block(exp_lines)

    (pkg / "scenario.json").write_text(
        json.dumps({
            "report": {
                "state": "completed",
                "track": "demo",
                "stages": {"1": "fail", "2": "fail"},
                "highest_contiguous": 0,
                "claimed_stage": None,
                "overshoot": None,
            },
            "files": logs,
            "rc": 1,
        }),
        encoding="utf-8",
    )
    p = _run_rel(repo, state, cfg, str(fake_bin), 2)
    assert p.returncode == 0, p.stdout + p.stderr

    sidecar_path = os.path.join(state, "receipts", "2-release-failures.json")
    assert os.path.isfile(sidecar_path)
    assert stat.S_IMODE(os.stat(sidecar_path).st_mode) == 0o600
    sc = json.loads(open(sidecar_path, encoding="utf-8").read())
    assert sc == {"schema": "df.release_failures/1", "stage": 2, "status": "FAIL", "lines": exp_lines}

    m_bytes = open(os.path.join(state, "receipts", "2-release-check.json"), "rb").read()
    c_bytes = open(os.path.join(repo, "review", "stage-2", "release-check.json"), "rb").read()
    assert m_bytes == c_bytes
    rec = json.loads(m_bytes.decode("utf-8"))
    assert rec["failure_summary_count"] == len(exp_lines)
    assert rec["failure_summary_sha256"] == exp_sha
    assert "test_a.py" not in m_bytes.decode("utf-8")
    assert "NEXT_STAGE_CANARY" not in m_bytes.decode("utf-8")
    assert "NEXT_STAGE_CANARY" not in p.stdout
    assert p.stdout.rstrip("\n").endswith(exp_blk)

    # Subsequent run with empty failures removes stale sidecar and omits summary keys
    (pkg / "scenario.json").write_text(
        json.dumps({
            "report": {
                "state": "completed",
                "track": "demo",
                "stages": {"1": "pass", "2": "pass"},
                "highest_contiguous": 2,
                "claimed_stage": "2",
                "overshoot": None,
            },
            "files": {},
            "rc": 0,
        }),
        encoding="utf-8",
    )
    p2 = _run_rel(repo, state, cfg, str(fake_bin), 2)
    assert p2.returncode == 0, p2.stdout + p2.stderr
    assert not os.path.exists(sidecar_path)
    rec2 = json.loads(open(os.path.join(state, "receipts", "2-release-check.json"), encoding="utf-8").read())
    assert "failure_summary_count" not in rec2 and "failure_summary_sha256" not in rec2


def test_t16_08_release_check_claimed_with_failures_and_probe_purge(tmp_path):
    """T16-08 (R->G): CLAIMED_WITH_FAILURES emits sidecar/stdout block and purges stage-3.* & probe*."""
    repo, state, cfg = _setup_repo(tmp_path)
    pkg, spec_file = _make_fake_kickoff_t16(tmp_path)
    _seed_stage(repo, 2, str(spec_file))
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    _make_fake_docker_simple(str(fake_bin))

    logs = dict(release_summary_oracle.EXTRACT_VECTORS[0][1])
    logs["stage-3.counts.json"] = '{"collected": 9, "note": "NEXT_STAGE_CANARY"}'
    logs["probe.log"] = "=========================== short test summary info ============================\nFAILED stage_3/test_p.py::test_probe - NEXT_STAGE_CANARY\n"
    exp_lines = release_summary_oracle.extract(logs, 2, "CLAIMED_WITH_FAILURES")

    (pkg / "scenario.json").write_text(
        json.dumps({
            "report": {
                "state": "completed",
                "track": "demo",
                "stages": {"1": "pass", "2": "fail"},
                "highest_contiguous": 1,
                "claimed_stage": "2",
                "overshoot": None,
            },
            "files": logs,
            "rc": 1,
        }),
        encoding="utf-8",
    )
    p = _run_rel(repo, state, cfg, str(fake_bin), 2)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "RELEASE_CHECK: CLAIMED_WITH_FAILURES" in p.stdout
    assert "NEXT_STAGE_CANARY" not in p.stdout
    assert p.stdout.rstrip("\n").endswith(release_summary_oracle.stdout_block(exp_lines))

    sidecar = json.loads(open(os.path.join(state, "receipts", "2-release-failures.json"), encoding="utf-8").read())
    assert sidecar["status"] == "CLAIMED_WITH_FAILURES"
    assert sidecar["lines"] == exp_lines
    assert "NEXT_STAGE_CANARY" not in json.dumps(sidecar)


def test_t16_09_release_check_symlink_log_ignored_and_secret_redacted(tmp_path):
    """T16-09 (R->G): symlink stage-1.log is never read; secrets in stage-2.log reasons are redacted."""
    repo, state, cfg = _setup_repo(tmp_path)
    pkg, spec_file = _make_fake_kickoff_t16(tmp_path)
    _seed_stage(repo, 2, str(spec_file))
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    _make_fake_docker_simple(str(fake_bin))

    secret_tok = "sk-" + "Z8" * 12
    target_canary = tmp_path / "host_secret.txt"
    target_canary.write_text(
        "=========================== short test summary info ============================\n"
        "FAILED stage_1/test_sym.py::test_sym - SYMLINK_HOST_CANARY_777\n",
        encoding="utf-8",
    )
    s2_log = (
        "=========================== short test summary info ============================\n"
        f"FAILED stage_2/test_sec.py::test_tok - leaked {secret_tok} in resp\n"
    )
    (pkg / "scenario.json").write_text(
        json.dumps({
            "report": {
                "state": "completed",
                "track": "demo",
                "stages": {"1": "fail", "2": "fail"},
                "highest_contiguous": 0,
                "claimed_stage": None,
                "overshoot": None,
            },
            "files": {"stage-2.log": s2_log},
            "symlinks": {"stage-1.log": str(target_canary)},
            "rc": 1,
        }),
        encoding="utf-8",
    )
    p = _run_rel(repo, state, cfg, str(fake_bin), 2)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "SYMLINK_HOST_CANARY_777" not in p.stdout
    assert "test_sym" not in p.stdout
    assert secret_tok not in p.stdout
    assert "[REDACTED-api-key]" in p.stdout

    sidecar_raw = open(os.path.join(state, "receipts", "2-release-failures.json"), encoding="utf-8").read()
    assert "SYMLINK_HOST_CANARY_777" not in sidecar_raw
    assert secret_tok not in sidecar_raw
    assert secretscan.scan(sidecar_raw, config=True) == []
    sc = json.loads(sidecar_raw)
    assert len(sc["lines"]) == 1
    assert sc["lines"][0].startswith("stage-2 FAILED stage_2/test_sec.py::test_tok - leaked [REDACTED-api-key]")


def test_t16_10_release_check_pass_and_overshoot_no_summary_no_sidecar(tmp_path):
    """T16-10 (G->G): PASS and OVERSHOOT emit no FAILURE_SUMMARIES, test names, STARTUP:, or sidecar."""
    repo, state, cfg = _setup_repo(tmp_path)
    pkg, spec_file = _make_fake_kickoff_t16(tmp_path)
    _seed_stage(repo, 2, str(spec_file))
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    _make_fake_docker_simple(str(fake_bin))

    logs = release_summary_oracle.EXTRACT_VECTORS[0][1]
    for mode, rep in (
        ("PASS", {
            "state": "completed",
            "track": "demo",
            "stages": {"1": "pass", "2": "pass"},
            "highest_contiguous": 2,
            "claimed_stage": "2",
            "overshoot": None,
        }),
        ("OVERSHOOT", {
            "state": "completed",
            "track": "demo",
            "stages": {"1": "pass", "2": "pass"},
            "highest_contiguous": 2,
            "claimed_stage": None,
            "overshoot": "3",
        }),
    ):
        (pkg / "scenario.json").write_text(json.dumps({"report": rep, "files": logs, "rc": 0}), encoding="utf-8")
        p = _run_rel(repo, state, cfg, str(fake_bin), 2)
        assert p.returncode == 0, p.stdout + p.stderr
        assert f"RELEASE_CHECK: {mode}" in p.stdout
        assert "FAILURE_SUMMARIES" not in p.stdout
        assert "STARTUP:" not in p.stdout
        assert "test_a.py" not in p.stdout
        assert "NEXT_STAGE_CANARY" not in p.stdout
        assert not os.path.exists(os.path.join(state, "receipts", "2-release-failures.json"))


def test_t16_11_craft_task_exact_failure_summaries_instruction(tmp_path):
    """T16-11 (R->G): CRAFT_REVIEW task includes the exact K16.7 FAILURE_SUMMARIES instruction."""
    repo, state, cfg = _setup_repo(tmp_path)
    pkg, spec_file = _make_fake_kickoff_t16(tmp_path)
    head_sha = _seed_stage(repo, 2, str(spec_file))

    expected = (
        "If bin/release-check prints FAILURE_SUMMARIES, turn each into a POLISH item anchored to a REQ id "
        "or a specification section and a file:line in stage-2/; never copy test names, test file paths or "
        "node ids into craft-review.md (the pre-commit hook refuses them)."
    )
    msg = format_message("@craft-reviewer", 2, "CRAFT", 1, head_sha, "stage-2/", "CRAFT_REVIEW", "NONE", ["Audit"])
    res = _preturn(repo, state, cfg, "craft-reviewer", "@lead-architect", "m-t16-11", msg)
    assert res["outcome"] == "WORK"
    assert expected in res["raw_output"], res["raw_output"]


def test_t16_12_hook_rejects_craft_review_with_sidecar_test_refs(tmp_path):
    """T16-12 (R->G): pre-commit hook rejects craft-review.md referencing sidecar node-id/path/components (count only)."""
    repo, state, cfg = _setup_repo(tmp_path)
    pkg, spec_file = _make_fake_kickoff_t16(tmp_path)
    _seed_stage(repo, 2, str(spec_file))

    sidecar_dir = os.path.join(state, "receipts")
    os.makedirs(sidecar_dir, exist_ok=True)
    sidecar_path = os.path.join(sidecar_dir, "2-release-failures.json")
    sidecar_doc = {
        "schema": "df.release_failures/1",
        "stage": 2,
        "status": "FAIL",
        "lines": [
            "stage-2 FAILED stage_2/test_alpha.py::TestSuite::test_check_auth - AssertionError: 401 != 200",
            "stage-2 ERROR stage_2/test_beta.py::t1 - short comp ignored",
        ],
    }
    open(sidecar_path, "w", encoding="utf-8").write(json.dumps(sidecar_doc))

    c_env = dict(_env(repo, state, cfg, "craft-reviewer", {"DF_TURN": "1"}), **gitops.ident_env("craft-reviewer"))

    def _try_commit(md_text: str) -> subprocess.CompletedProcess:
        _write(repo, "review/stage-2/craft-review.md", md_text)
        subprocess.run(["git", "-C", repo, "add", "review/stage-2/craft-review.md"], check=True)
        res = subprocess.run(
            ["git", "-C", repo, "commit", "-m", "S2/CRAFT/A1/CRAFT_REVIEW -> CRAFT_POLISH in:B"],
            env=c_env,
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            subprocess.run(["git", "-C", repo, "reset", "-q"], check=True)
        return res

    # 1. Full node-id rejected; error prints count only (never echoes token)
    for bad_token in (
        "stage_2/test_alpha.py::TestSuite::test_check_auth",
        "stage_2/test_alpha.py",
        "TestSuite",
        "test_check_auth",
    ):
        r = _try_commit(f"VERDICT: POLISH\n- Fix issue seen in {bad_token} at stage-2/app.py:10\n")
        assert r.returncode != 0, f"expected hook refusal for {bad_token!r}"
        combined = r.stdout + r.stderr
        assert bad_token not in combined, f"hook echoed forbidden token {bad_token!r}: {combined}"
        assert "1" in combined or "2" in combined or "3" in combined or "4" in combined

    # 2. Short component (<6 chars, e.g. 't1') and clean REQ-anchored prose accepted
    r_ok = _try_commit("VERDICT: POLISH\n- REQ-01: enforce status code at stage-2/app.py:12 (ref t1)\n")
    assert r_ok.returncode == 0, r_ok.stdout + r_ok.stderr

    # 3. Without sidecar, no check blocks test-like strings
    os.unlink(sidecar_path)
    r_no_sc = _try_commit("VERDICT: POLISH\n- Mention stage_2/test_alpha.py and test_check_auth freely\n")
    assert r_no_sc.returncode == 0, r_no_sc.stdout + r_no_sc.stderr
