"""V1.3.7 Batch 4 live Docker tests (T16-D1; T18-D1..D3 added in Commit T18a)."""
from __future__ import annotations

import os
import subprocess
import uuid

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _build_health_img(ctx_dir: str, tag: str, body_repr: str) -> None:
    os.makedirs(ctx_dir, exist_ok=True)
    server_py = (
        "import http.server, os\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def do_GET(self):\n"
        f"        b = {body_repr}\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Length', str(len(b)))\n"
        "        self.end_headers()\n"
        "        self.wfile.write(b)\n"
        "http.server.HTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8080'))), H).serve_forever()\n"
    )
    open(os.path.join(ctx_dir, "srv.py"), "w", encoding="utf-8").write(server_py)
    open(os.path.join(ctx_dir, "Dockerfile"), "w", encoding="utf-8").write(
        "FROM python:3.12-alpine\n"
        "COPY srv.py /srv.py\n"
        "USER 65532:65532\n"
        'CMD ["python3", "/srv.py"]\n'
    )
    subprocess.run(["docker", "build", "--pull=false", "-t", tag, ctx_dir], check=True, capture_output=True)


def test_t16_d1_live_phase_a_strict_vs_legacy_docker(tmp_path):
    """T16-D1 (R->G, Docker): image b'ok' fails strict and passes legacy; image {'status':'ok'} passes strict."""
    uid = uuid.uuid4().hex[:8]
    tag_ok = f"df-t16d1-ok:{uid}"
    tag_json = f"df-t16d1-json:{uid}"
    airgap = os.path.join(REPO_ROOT, "bin", "lib", "airgap.sh")
    run_ids = [f"t16d1-a-{uid}", f"t16d1-b-{uid}", f"t16d1-c-{uid}"]

    try:
        _build_health_img(str(tmp_path / "img_ok"), tag_ok, "b'ok'")
        _build_health_img(str(tmp_path / "img_json"), tag_json, "b'{\"status\":\"ok\"}'")

        env_strict = dict(os.environ, DF_HEALTH_REQUIRE_STATUS_OK="1")
        env_legacy = dict(os.environ)
        env_legacy.pop("DF_HEALTH_REQUIRE_STATUS_OK", None)

        # 1. b"ok" with strict=1 -> FAIL
        r1 = subprocess.run(
            [airgap, "phase-a", tag_ok, "http", "/health", run_ids[0], "10"],
            env=env_strict,
            capture_output=True,
            text=True,
        )
        assert r1.returncode != 0, f"expected strict failure on b'ok', got: {r1.stdout + r1.stderr}"
        assert 'http 200 without {"status": "ok"}' in r1.stderr

        # 2. b"ok" without strict -> PASS
        r2 = subprocess.run(
            [airgap, "phase-a", tag_ok, "http", "/health", run_ids[1], "10"],
            env=env_legacy,
            capture_output=True,
            text=True,
        )
        assert r2.returncode == 0, r2.stdout + r2.stderr

        # 3. {"status":"ok"} with strict=1 -> PASS
        r3 = subprocess.run(
            [airgap, "phase-a", tag_json, "http", "/health", run_ids[2], "10"],
            env=env_strict,
            capture_output=True,
            text=True,
        )
        assert r3.returncode == 0, r3.stdout + r3.stderr

        # 4. Zero labeled containers left behind
        for rid in run_ids:
            ps = subprocess.run(
                ["docker", "ps", "-aq", "--filter", f"label=darkfactory.run={rid}"],
                capture_output=True,
                text=True,
                check=True,
            )
            assert ps.stdout.strip() == "", f"stray containers for {rid}: {ps.stdout}"
    finally:
        for rid in run_ids:
            subprocess.run([airgap, "sweep", rid], capture_output=True)
        subprocess.run(["docker", "rmi", "-f", tag_ok, tag_json], capture_output=True)


def _seed_live_bench_repo(tmp_path, run_py_code: str, *, materials_text: str | None = None, baseline_env_hdr: str = ""):
    import hashlib, json, sys
    sys.path.insert(0, os.path.join(REPO_ROOT, "bin", "lib"))
    from dfref import gitops
    from dfref.atomic import write_json
    from dfturn import materials

    repo = str(tmp_path / "repo")
    state = str(tmp_path / "state")
    cfg = str(tmp_path / "config.json")
    allow_file = str(tmp_path / "base-images.txt")
    os.makedirs(repo, exist_ok=True)
    os.makedirs(state, exist_ok=True)
    open(allow_file, "w", encoding="utf-8").write("python:3.12-alpine\n")
    write_json(cfg, {"health_require_status_ok": True, "allow_build_net": False, "bench_seeds": 3, "bench_timeout_s": 120})

    subprocess.run(["git", "-C", repo, "init", "-q"], check=True)
    open(os.path.join(repo, ".gitignore"), "w", encoding="utf-8").write("__pycache__/\n*.pyc\n")

    os.makedirs(os.path.join(repo, "plan/stage-1"), exist_ok=True)
    os.makedirs(os.path.join(repo, "stage-1/bench"), exist_ok=True)
    ledger = (
        "INTERFACE: http\n"
        "HEALTH: /health\n"
        "REQUEST_LIMIT: none\n"
        "CONCURRENCY_LIMIT: none\n"
        "SCORE_OBJECTIVE: maximise live score\n"
        f"{baseline_env_hdr}"
        'REQ-01 | NEW | GET /health returns ok | GET /health 200 | "health"\n'
    )
    open(os.path.join(repo, "plan/stage-1/ledger.md"), "w", encoding="utf-8").write(ledger)
    st = {"schema": "df.plan/1.2", "stage": 1, "status": "OPEN", "interface": "http", "health": "/health", "current": "WO-01", "wo_order": ["WO-01"], "wo": {}}
    if materials_text is not None:
        os.makedirs(os.path.join(repo, "plan/stage-1/materials"), exist_ok=True)
        open(os.path.join(repo, "plan/stage-1/materials/ref.txt"), "w", encoding="utf-8").write(materials_text)
        sha = hashlib.sha256(materials_text.encode("utf-8")).hexdigest()
        dig = materials.digest({"ref.txt": sha})
        materials.write_meta(state, {"schema": "df.materials/1", "dir": "/k", "stages": {"1": {"files": {"ref.txt": sha}, "sha256": dig}}})
        st["materials"] = {"files": 1, "sha256": dig}
    open(os.path.join(repo, "plan/stage-1/state.json"), "w", encoding="utf-8").write(json.dumps(st, indent=2) + "\n")

    srv_py = (
        "import http.server, json, os\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def do_GET(self):\n"
        "        if self.path == '/health':\n"
        "            b = json.dumps({'status': 'ok'}).encode()\n"
        "        else:\n"
        "            sc = 10 if os.environ.get('POLICY') == 'start' else 25\n"
        "            b = json.dumps({'score': sc}).encode()\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'application/json')\n"
        "        self.send_header('Content-Length', str(len(b)))\n"
        "        self.end_headers()\n"
        "        self.wfile.write(b)\n"
        "http.server.HTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8080'))), H).serve_forever()\n"
    )
    open(os.path.join(repo, "stage-1/srv.py"), "w", encoding="utf-8").write(srv_py)
    open(os.path.join(repo, "stage-1/Dockerfile"), "w", encoding="utf-8").write(
        'FROM python:3.12-alpine\nCOPY srv.py /srv.py\nUSER 65532:65532\nCMD ["python3", "/srv.py"]\n'
    )
    open(os.path.join(repo, "stage-1/bench/run.py"), "w", encoding="utf-8").write(run_py_code)
    subprocess.run(["git", "-C", repo, "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", repo, "commit", "-q", "-m", "OPERATOR: seed live bench"],
        check=True,
        env=dict(os.environ, **gitops.ident_env("operator"), DF_STATE=state),
    )
    tree = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD:stage-1"], check=True, capture_output=True, text=True).stdout.strip()
    return repo, state, cfg, allow_file, f"df-cand-c:{tree[:16]}"


def _assert_no_bench_resources():
    ps = subprocess.run(["docker", "ps", "-aq", "--filter", "label=darkfactory.run"], capture_output=True, text=True, check=True)
    for cid in [c.strip() for c in ps.stdout.splitlines() if c.strip()]:
        lbl = subprocess.run(["docker", "inspect", "--format", '{{index .Config.Labels "darkfactory.run"}}', cid], capture_output=True, text=True).stdout.strip()
        assert not lbl.startswith("bench-"), f"stray bench container {cid} ({lbl})"
    nets = subprocess.run(["docker", "network", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=True)
    stray_nets = [n.strip() for n in nets.stdout.splitlines() if n.strip().startswith("df-bench-")]
    assert not stray_nets, f"stray bench networks: {stray_nets}"


def test_t18_d1_live_bin_bench_pass_egress_blocked_and_f1_container_inspect(tmp_path):
    """T18-D1 (R->G, Docker): live bin/bench with baseline, httpx, /materials, blocked egress, 0 canary in all 3 containers, clean sweep."""
    import json, sys, time

    run_py = (
        "import json, os, socket, time, httpx\n"
        'seeds = [int(x) for x in os.environ["SEEDS"].split(",")]\n'
        'mat = open(os.path.join(os.environ["MATERIALS_DIR"], "ref.txt"), encoding="utf-8").read().strip()\n'
        'assert mat == "bonus=5", f"bad mat {mat!r}"\n'
        'bonus = int(mat.split("=")[1])\n'
        'c_val = httpx.get(os.environ["TARGET_BASE_URL"] + "/eval", timeout=5.0).json()["score"] + bonus\n'
        'b_val = httpx.get(os.environ["BASELINE_BASE_URL"] + "/eval", timeout=5.0).json()["score"]\n'
        "egress_blocked = False\n"
        "try:\n"
        '    s = socket.create_connection(("1.1.1.1", 80), timeout=1.0)\n'
        "    s.close()\n"
        "except OSError:\n"
        "    egress_blocked = True\n"
        "time.sleep(1.5)\n"
        'per = [{"seed": sd, "value": float(c_val), "baseline_value": float(b_val), "broken": 0, "late": 0} for sd in seeds]\n'
        'doc = {"value": float(c_val), "baseline_value": float(b_val), "broken": 0, "late": 0, "seeds": len(seeds), "per_seed": per}\n'
        'open(os.path.join(os.environ["OUT"], "score.json"), "w", encoding="utf-8").write(json.dumps(doc))\n'
        'open(os.path.join(os.environ["OUT"], "diagnostics.txt"), "w", encoding="utf-8").write(\n'
        '    f"EGRESS_BLOCKED={1 if egress_blocked else 0} seed={seeds[0]}\\n"\n'
        ")\n"
    )
    repo, state, cfg, allow_file, cand_tag = _seed_live_bench_repo(
        tmp_path, run_py, materials_text="bonus=5\n", baseline_env_hdr="BASELINE_ENV: POLICY=start\n"
    )
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("DF_"):
            env.pop(k, None)
    canaries = {
        "BAND_API_KEY": "CANARY_LIVE_BAND_9991",
        "OPENROUTER_API_KEY": "CANARY_LIVE_OR_9992",
        "OPENCODE_SERVER_PASSWORD": "CANARY_LIVE_OC_9993",
        "DF_CANARY_TOKEN": "CANARY_LIVE_TOK_9994",
    }
    env.update(DF_REPO=repo, DF_STATE=state, DF_CONFIG=cfg, DF_SEAT="core-builder", DF_BASE_IMAGES_FILE=allow_file, **canaries)

    seen_roles = {}
    try:
        proc = subprocess.Popen(
            [sys.executable, os.path.join(REPO_ROOT, "bin", "bench"), "1"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            cwd=repo,
        )
        deadline = time.monotonic() + 90
        while proc.poll() is None and time.monotonic() < deadline:
            ps = subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True)
            for nm in (ps.stdout or "").splitlines():
                nm = nm.strip()
                if nm.startswith("df-bench-1-") and nm not in seen_roles:
                    ins = subprocess.run(["docker", "inspect", "--format", "{{json .Config.Env}}", nm], capture_output=True, text=True)
                    if ins.returncode == 0 and ins.stdout.strip():
                        seen_roles[nm] = json.loads(ins.stdout.strip())
            if len(seen_roles) >= 3:
                break
            time.sleep(0.15)
        stdout, stderr = proc.communicate(timeout=120)
        assert proc.returncode == 0, stdout + stderr
        assert "BENCH: PASS value=30 baseline=10 delta=20 broken=0 late=0 seeds=3" in stdout
        assert "EGRESS_BLOCKED=1" in stdout
        assert "[seed]" in stdout
        rec = json.loads(open(os.path.join(state, "receipts", "1-bench.json"), encoding="utf-8").read())
        assert rec["status"] == "PASS" and rec["value"] > rec["baseline_value"]

        assert any(n.endswith("-cand") for n in seen_roles), f"missed cand: {list(seen_roles)}"
        assert any(n.endswith("-base") for n in seen_roles), f"missed base: {list(seen_roles)}"
        assert any(n.endswith("-run") for n in seen_roles), f"missed run: {list(seen_roles)}"
        for cname, cenv in seen_roles.items():
            joined = "\n".join(cenv or [])
            for ck, cv in canaries.items():
                assert ck not in joined and cv not in joined, f"canary {ck} leaked into {cname}: {cenv}"
        _assert_no_bench_resources()
    finally:
        subprocess.run(["docker", "rmi", "-f", cand_tag], capture_output=True)


def test_t18_d2_live_bin_bench_fail_redacts_secret_in_diagnostics(tmp_path):
    """T18-D2 (R->G, Docker): broken=1 -> FAIL and secret canary in diagnostics.txt is redacted while message stays readable."""
    import json, sys

    run_py = (
        "import json, os\n"
        'seeds = [int(x) for x in os.environ["SEEDS"].split(",")]\n'
        'tok = "sk" + "-" + ("a" * 32)\n'
        'per = [{"seed": sd, "value": 1.0, "broken": (1 if i == 0 else 0), "late": 0} for i, sd in enumerate(seeds)]\n'
        'doc = {"value": 1.0, "broken": 1, "late": 0, "seeds": len(seeds), "per_seed": per}\n'
        'open(os.path.join(os.environ["OUT"], "score.json"), "w", encoding="utf-8").write(json.dumps(doc))\n'
        'open(os.path.join(os.environ["OUT"], "diagnostics.txt"), "w", encoding="utf-8").write(\n'
        '    f"case failure: invalid response code; auth={tok}\\n"\n'
        ")\n"
    )
    repo, state, cfg, allow_file, cand_tag = _seed_live_bench_repo(tmp_path, run_py)
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("DF_"):
            env.pop(k, None)
    env.update(DF_REPO=repo, DF_STATE=state, DF_CONFIG=cfg, DF_SEAT="core-builder", DF_BASE_IMAGES_FILE=allow_file)
    try:
        p = subprocess.run([sys.executable, os.path.join(REPO_ROOT, "bin", "bench"), "1"], capture_output=True, text=True, env=env, cwd=repo, timeout=120)
        assert p.returncode == 1, p.stdout + p.stderr
        assert "BENCH: FAIL value=1 baseline=n/a delta=n/a broken=1 late=0 seeds=3" in p.stdout
        assert "BENCH_DIAGNOSTICS:" in p.stdout
        assert "case failure: invalid response code;" in p.stdout
        secret_tok = "sk" + "-" + ("a" * 32)
        assert secret_tok not in p.stdout
        rec = json.loads(open(os.path.join(state, "receipts", "1-bench.json"), encoding="utf-8").read())
        assert rec["status"] == "FAIL" and rec["broken"] == 1
        _assert_no_bench_resources()
    finally:
        subprocess.run(["docker", "rmi", "-f", cand_tag], capture_output=True)


def test_t18_d3_live_bin_bench_timeout_sweeps_cleanly(tmp_path):
    """T18-D3 (R->G, Docker): DF_BENCH_TIMEOUT=5 with sleeping run.py -> TIMEOUT and clean sweep."""
    import json, sys

    run_py = "import time\ntime.sleep(60)\n"
    repo, state, cfg, allow_file, cand_tag = _seed_live_bench_repo(tmp_path, run_py)
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("DF_"):
            env.pop(k, None)
    env.update(DF_REPO=repo, DF_STATE=state, DF_CONFIG=cfg, DF_SEAT="core-builder", DF_BASE_IMAGES_FILE=allow_file, DF_BENCH_TIMEOUT="5")
    try:
        p = subprocess.run([sys.executable, os.path.join(REPO_ROOT, "bin", "bench"), "1"], capture_output=True, text=True, env=env, cwd=repo, timeout=120)
        assert p.returncode == 1, p.stdout + p.stderr
        assert "BENCH: TIMEOUT" in p.stdout
        rec = json.loads(open(os.path.join(state, "receipts", "1-bench.json"), encoding="utf-8").read())
        assert rec["status"] == "TIMEOUT"
        _assert_no_bench_resources()
    finally:
        subprocess.run(["docker", "rmi", "-f", cand_tag], capture_output=True)
